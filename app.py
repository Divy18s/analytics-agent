"""Analytics Agent: ask questions about your data in plain English.

Upload CSV files (loaded into DuckDB) or a SQLite database. A LangGraph multi-agent workflow writes SQL,
checks it, runs it read-only, has a Critic agent review the answer, and asks you when it is unsure.
Run:  .venv\\Scripts\\python.exe -X utf8 -m streamlit run app.py
"""
from __future__ import annotations

import sys
import tempfile
import uuid
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
import streamlit as st
from langgraph.types import Command

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sqlagent import agent as A                          # noqa: E402
from sqlagent.db import DuckDBDatabase, SQLiteDatabase    # noqa: E402
from sqlagent.report import insight                       # noqa: E402
from sqlagent.schema import Schema                        # noqa: E402
from tools.charts import pick_chart                       # noqa: E402

st.set_page_config(page_title="Analytics Agent", layout="wide", page_icon="📊")
st.title("📊 Analytics Agent")
st.caption("Multi-agent SQL analyst: schema → SQL → guard → run (read-only) → critic → your approval when unsure")

ss = st.session_state
for k, v in {"messages": [], "history": [], "pending": None, "db_key": None}.items():
    ss.setdefault(k, v)

# ---------------- data source ----------------
with st.sidebar:
    st.header("Your data")
    kind = st.radio("Source", ["CSV files", "SQLite database"], horizontal=True)
    if kind == "CSV files":
        files = st.file_uploader("Upload 1+ CSV files", type=["csv"], accept_multiple_files=True)
        key = tuple(sorted(f.name for f in files)) if files else None
    else:
        dbfile = st.file_uploader("Upload a .sqlite / .db file", type=["sqlite", "db", "sqlite3"])
        key = dbfile.name if dbfile else None
    if st.button("Clear conversation"):
        ss.messages, ss.history, ss.pending = [], [], None
        st.rerun()

if key is None:
    st.info("Upload CSV files or a SQLite database in the sidebar to start.")
    st.stop()

if ss.db_key != key:
    with st.spinner("Loading data and finding how tables connect..."):
        if kind == "CSV files":
            db = DuckDBDatabase({f.name: pd.read_csv(f) for f in files})
        else:
            tmp = Path(tempfile.gettempdir()) / f"agent_{uuid.uuid4().hex}.sqlite"
            tmp.write_bytes(dbfile.getvalue())
            db = SQLiteDatabase(tmp)
        ss.schema = Schema.build(db)
        ss.db = db
        ss.graph = A.interactive_graph(db, ss.schema)
        ss.db_key, ss.messages, ss.history, ss.pending = key, [], [], None

with st.sidebar:
    st.subheader("Tables")
    for t in ss.db.tables():
        st.write(f"`{t}` · {ss.db.row_count(t):,} rows")
    if ss.schema.fks:
        st.subheader("Links between tables")
        for f in ss.schema.fks:
            st.write(f"`{f}` ({f.source})")


# ---------------- conversation ----------------
def render(msg: dict) -> None:
    with st.chat_message(msg["role"]):
        if msg["role"] == "user":
            st.markdown(f"**{msg['content']}**")
            return
        if msg.get("status") != "answered":
            st.error("I couldn't produce a valid query for this question. " + (msg.get("error") or ""))
        else:
            st.markdown(msg.get("insight", ""))
            df = msg["table"]
            st.dataframe(df, use_container_width=True)
            if len(df.columns) >= 2 and 1 < len(df) <= 200:
                kind_, fig = pick_chart(df)
                if kind_ != "none":
                    st.pyplot(fig)
                plt.close(fig)
        with st.expander("🛠️ SQL, agent path and checks"):
            st.code(msg.get("sql", ""), language="sql")
            st.write("**Path taken:** " + " → ".join(msg.get("path", [])))
            st.write(f"**LLM calls:** {msg.get('calls', 0)}")
            v = msg.get("verdict") or {}
            if v:
                st.write(f"**Critic:** {v.get('verdict')} (confidence {v.get('confidence')})")
                for i in v.get("issues", []):
                    st.write(f"- {i}")
            for w in msg.get("warnings") or []:
                st.warning(w)


for m in ss.messages:
    render(m)


def finish(state: dict, question: str) -> None:
    answered = state.get("status") == "answered"
    df = pd.DataFrame(state.get("rows") or [], columns=state.get("columns") or None) if answered else pd.DataFrame()
    msg = {"role": "assistant", "status": state.get("status"), "sql": state.get("sql", ""),
           "path": state.get("path", []), "calls": state.get("calls", 0), "verdict": state.get("verdict"),
           "warnings": state.get("warnings"), "error": state.get("error", ""), "table": df,
           "insight": insight(question, df) if answered else ""}
    ss.messages.append(msg)
    if answered:
        ss.history.append((question, state.get("sql", "")))


def step(payload, cfg, question: str) -> None:
    out = ss.graph.invoke(payload, cfg)
    if out.get("__interrupt__"):
        ss.pending = {"cfg": cfg, "question": question, "ask": out["__interrupt__"][0].value}
    else:
        ss.pending = None
        finish(out, question)


# Paused: the agent is waiting for the user (clarification or approval).
if ss.pending:
    ask = ss.pending["ask"]
    with st.chat_message("assistant"):
        if ask["type"] == "clarify":
            st.info(f"❓ {ask['question']}")
            reply = st.text_input("Your answer", key="clarify_in")
            if st.button("Send answer") and reply:
                with st.spinner("Rewriting the query..."):
                    step(Command(resume=reply), ss.pending["cfg"], ss.pending["question"])
                st.rerun()
        else:
            st.warning(f"⚠️ I'm not fully confident in this answer: {ask.get('reason', '')}")
            st.code(ask["sql"], language="sql")
            st.dataframe(pd.DataFrame(ask.get("rows") or [], columns=ask.get("columns") or None))
            c1, c2 = st.columns(2)
            change = c2.text_input("Or describe what to change", key="change_in")
            if c1.button("✅ Approve"):
                step(Command(resume="approve"), ss.pending["cfg"], ss.pending["question"])
                st.rerun()
            if c2.button("Send change") and change:
                with st.spinner("Revising..."):
                    step(Command(resume=change), ss.pending["cfg"], ss.pending["question"])
                st.rerun()

prompt = st.chat_input("Ask about your data, e.g. 'total revenue by month'", disabled=bool(ss.pending))
if prompt:
    ss.messages.append({"role": "user", "content": prompt})
    cfg = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 60}
    state = {"question": prompt, "hint": "", "history": ss.history[-3:], "interactive": True, "use_critic": True,
             "path": [], "calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    with st.spinner("Schema → SQL → checks → running → critic..."):
        step(state, cfg, prompt)
    st.rerun()
