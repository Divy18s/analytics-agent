"""The multi-agent workflow, built as a LangGraph state graph.

    schema ─► sql ─► guard ─► execute ─► critic ─┬─ accept ──► approval ─► answer
               ▲       │          │               ├─ revise ──► sql   (feedback = critic's issues)
               │       └─ error ──┴── error ──────┤             (max 3 SQL attempts in total)
               └───────────────────────────────────┘
                                                  └─ ask_user ─► clarify ─► sql (interactive)

Which path a question takes is decided at run time by the guard, the database and the Critic agent's
verdict. In interactive mode (the app) the graph pauses for the user with LangGraph `interrupt`:
to answer a clarifying question, or to approve a low-confidence answer. In batch mode (benchmarks)
nothing pauses; cases that would have gone to a human are flagged (`needs_human`) so we can measure
how accurate the auto-accepted answers are.
"""
from __future__ import annotations

import re
from typing import Callable, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from sqlagent import critic as C
from sqlagent import llm
from sqlagent.db import Database, QueryResult
from sqlagent.schema import Schema
from tools.sqlguard import check_sql

MAX_SQL_ATTEMPTS = 3
MAX_SCHEMA_CHARS = 14_000   # above this, the Schema agent first picks the relevant tables

LLMFn = Callable[[str, str], dict]


class AgentState(TypedDict, total=False):
    question: str
    hint: str
    history: list            # earlier (question, sql) turns of this conversation
    interactive: bool
    use_critic: bool
    schema_text: str
    sql: str
    attempts: int
    feedback: str
    columns: list
    rows: list
    error: str
    warnings: list
    verdict: dict
    needs_human: bool
    human_reason: str
    status: str              # answered | failed
    path: list
    calls: int
    prompt_tokens: int
    completion_tokens: int


SQL_SYSTEM = """You are the SQL Agent in a data-analysis team. Write ONE {dialect} SELECT query that \
answers the user's question, using only the tables and columns in the schema.
Rules:
- Return exactly what is asked: only the requested columns, nothing extra.
- Use the hint's definitions and formulas exactly when a hint is given.
- Join tables through the listed foreign keys.
- Avoid double counting: if a join repeats rows, aggregate before the join or use COUNT(DISTINCT ...).
- Do not add filters the question does not ask for.
- Quote names that contain spaces or symbols with double quotes.
Return only the SQL in a ```sql code block."""

TABLE_PICK_SYSTEM = """You are the Schema Agent. Given a question and the list of tables with their columns, \
return the tables needed to answer it, as JSON: {"tables": ["..."]}. Include tables needed for joins."""


def _sql_from(text: str) -> str:
    m = re.findall(r"```(?:sql)?\s*(.*?)```", text or "", flags=re.S | re.I)
    return (m[-1] if m else (text or "")).strip().rstrip(";").strip()


def _tables_in(sql: str, schema: Schema) -> list[str]:
    names = {t.lower(): t for t in schema.db.tables()}
    found = [names[w.lower()] for w in re.findall(r'[A-Za-z_][\w]*', sql) if w.lower() in names]
    return list(dict.fromkeys(found))


def build_graph(db: Database, schema: Schema | None = None, llm_fn: LLMFn | None = None,
                checkpointer=None):
    """Compile the agent graph for one database. `llm_fn(system, user) -> {content, prompt_tokens, ...}`."""
    schema = schema or Schema.build(db)
    call = llm_fn or (lambda s, u: llm.chat(s, u))
    table_cols = {t: [c for c, _ in db.columns(t)] for t in db.tables()}

    def _llm(state: AgentState, system: str, user: str) -> tuple[str, dict]:
        r = call(system, user)
        upd = {"calls": state.get("calls", 0) + 1,
               "prompt_tokens": state.get("prompt_tokens", 0) + r.get("prompt_tokens", 0),
               "completion_tokens": state.get("completion_tokens", 0) + r.get("completion_tokens", 0)}
        return r.get("content") or "", upd

    def _path(state, name):
        return {"path": state.get("path", []) + [name]}

    # ---------------- agents and tools ----------------
    def schema_agent(state: AgentState):
        full = schema.describe()
        upd: dict = {}
        if len(full) > MAX_SCHEMA_CHARS:
            listing = "\n".join(f"{t}: {', '.join(cols)}" for t, cols in table_cols.items())
            text, upd = _llm(state, TABLE_PICK_SYSTEM, f"Question: {state['question']}\n\nTables:\n{listing}")
            picked = [t for t in re.findall(r'"([^"]+)"', text) if t in table_cols]
            if picked:                                   # add bridge tables on the join paths
                keep = list(dict.fromkeys(picked))
                for t in picked[1:]:
                    for fk in schema.join_path(picked[0], t) or []:
                        keep += [fk.table, fk.ref_table]
                full = schema.describe(list(dict.fromkeys(keep)))
        return {"schema_text": full, "attempts": 0, "feedback": "", **upd, **_path(state, "schema")}

    def sql_agent(state: AgentState):
        hist = state.get("history") or []
        parts = [f"Database schema:\n{state['schema_text']}"]
        if hist:
            parts.append("Earlier in this conversation:\n" +
                         "\n".join(f"Q: {q}\nSQL: {s}" for q, s in hist[-3:]))
        parts.append(f"Question: {state['question']}")
        if state.get("hint"):
            parts.append(f"Hint: {state['hint']}")
        if state.get("feedback"):
            parts.append(f"Your previous query:\n{state.get('sql', '')}\nProblem found:\n{state['feedback']}\n"
                         f"Write a corrected query.")
        text, upd = _llm(state, SQL_SYSTEM.format(dialect=db.dialect.upper() if db.dialect == "sqlite" else "DuckDB"),
                         "\n\n".join(parts))
        return {"sql": _sql_from(text), "attempts": state.get("attempts", 0) + 1, **upd, **_path(state, "sql")}

    def guard(state: AgentState):
        ok, reason = check_sql(state.get("sql", ""), table_cols, dialect=db.dialect)
        return {"error": "" if ok else f"Rejected by SQL guard: {reason}", **_path(state, "guard")}

    def execute(state: AgentState):
        res: QueryResult = db.run(state["sql"])
        return {"columns": res.columns, "rows": res.rows, "error": res.error, **_path(state, "execute")}

    def critic(state: AgentState):
        res = QueryResult(state.get("columns", []), state.get("rows", []), "")
        warnings = C.double_counting_warnings(state["sql"], db) + C.result_warnings(res)
        upd: dict = {"warnings": warnings}
        if state.get("use_critic", True):
            sub = _tables_in(state["sql"], schema) or None
            prompt = C.review_prompt(state["question"], state.get("hint", ""), schema.describe(sub),
                                     state["sql"], res, warnings)
            text, u = _llm(state, C.REVIEW_SYSTEM, prompt)
            upd.update(u)
            verdict = C.parse_verdict(text)
        else:   # ablation: automatic checks only
            verdict = {"verdict": "revise" if warnings else "accept", "confidence": "low" if warnings else "high",
                       "issues": warnings, "question_to_user": "", "parsed": False}
            if not warnings:
                verdict["verdict"] = "accept"
        return {"verdict": verdict, **upd, **_path(state, "critic")}

    def clarify(state: AgentState):
        q = state["verdict"].get("question_to_user") or "Could you clarify the question?"
        if state.get("interactive"):
            answer = interrupt({"type": "clarify", "question": q})
            return {"question": f"{state['question']}\nClarification from the user: {answer}",
                    "feedback": "", **_path(state, "clarify")}
        return {"needs_human": True, "human_reason": f"ambiguous: {q}", **_path(state, "clarify")}

    def approval(state: AgentState):
        v = state.get("verdict", {})
        low = v.get("confidence") == "low" or bool(state.get("warnings")) or v.get("verdict") == "revise"
        reason = state.get("human_reason") or ("low confidence: " + "; ".join(v.get("issues", []) or
                                                                              state.get("warnings", []))
                                               if low else "")
        upd = {"needs_human": bool(state.get("needs_human") or low), "human_reason": reason}
        if state.get("interactive") and low:
            decision = interrupt({"type": "approve", "sql": state["sql"], "reason": reason,
                                  "columns": state.get("columns"), "rows": (state.get("rows") or [])[:10]})
            if isinstance(decision, str) and decision.strip().lower() not in ("approve", "yes", "ok"):
                return {**upd, "feedback": f"The user asked for a change: {decision}", "needs_human": False,
                        **_path(state, "approval")}
            upd["needs_human"] = False
        return {**upd, "feedback": "", **_path(state, "approval")}

    def answer(state: AgentState):
        return {"status": "answered", **_path(state, "answer")}

    def fail(state: AgentState):
        return {"status": "failed", **_path(state, "fail")}

    # ---------------- routing ----------------
    def after_check(state: AgentState):
        if not state.get("error"):
            return "ok"
        return "retry" if state.get("attempts", 0) < MAX_SQL_ATTEMPTS else "give_up"

    def set_feedback(state: AgentState):
        return {"feedback": state["error"], **_path(state, "feedback")}

    def after_critic(state: AgentState):
        v = state["verdict"]["verdict"]
        if v == "revise" and state.get("attempts", 0) < MAX_SQL_ATTEMPTS:
            return "revise"
        if v == "ask_user":
            return "ask_user"
        return "accept"

    def critic_feedback(state: AgentState):
        issues = state["verdict"].get("issues") or state.get("warnings") or ["The result does not answer the question."]
        return {"feedback": "\n".join(f"- {i}" for i in issues), **_path(state, "revise")}

    def after_approval(state: AgentState):
        return "revise" if state.get("feedback") and state.get("attempts", 0) < MAX_SQL_ATTEMPTS + 2 else "done"

    def after_clarify(state: AgentState):
        return "rewrite" if state.get("interactive") else "continue"

    g = StateGraph(AgentState)
    for name, fn in [("schema", schema_agent), ("sql", sql_agent), ("guard", guard), ("execute", execute),
                     ("error_feedback", set_feedback), ("critic", critic), ("critic_feedback", critic_feedback),
                     ("clarify", clarify), ("approval", approval), ("answer", answer), ("fail", fail)]:
        g.add_node(name, fn)
    g.set_entry_point("schema")
    g.add_edge("schema", "sql")
    g.add_edge("sql", "guard")
    g.add_conditional_edges("guard", after_check, {"ok": "execute", "retry": "error_feedback", "give_up": "fail"})
    g.add_conditional_edges("execute", after_check, {"ok": "critic", "retry": "error_feedback", "give_up": "fail"})
    g.add_edge("error_feedback", "sql")
    g.add_conditional_edges("critic", after_critic,
                            {"revise": "critic_feedback", "ask_user": "clarify", "accept": "approval"})
    g.add_edge("critic_feedback", "sql")
    g.add_conditional_edges("clarify", after_clarify, {"rewrite": "sql", "continue": "approval"})
    g.add_conditional_edges("approval", after_approval, {"revise": "sql", "done": "answer"})
    g.add_edge("answer", END)
    g.add_edge("fail", END)
    return g.compile(checkpointer=checkpointer)


def ask(graph, question: str, hint: str = "", use_critic: bool = True, history: list | None = None) -> AgentState:
    """Batch mode: run one question to the end (no pauses)."""
    return graph.invoke({"question": question, "hint": hint, "history": history or [], "interactive": False,
                         "use_critic": use_critic, "path": [], "calls": 0, "prompt_tokens": 0,
                         "completion_tokens": 0}, {"recursion_limit": 60})


def interactive_graph(db: Database, schema: Schema | None = None, llm_fn: LLMFn | None = None):
    """For the app: graph with a checkpointer so it can pause for the user and resume."""
    return build_graph(db, schema, llm_fn, checkpointer=MemorySaver())
