"""Baseline B0: one LLM call that writes SQL from the schema (standard text-to-SQL baseline)."""
from __future__ import annotations

import re

from bench import llm
from bench.data import Task, connect_ro, create_statements, table_names
from bench.sqlexec import run_sql

SYSTEM = ("You are an expert SQLite analyst. Write ONE SQLite SELECT query that answers the question. "
          "Return only the SQL inside a ```sql code block. Select only the columns the question asks for.")

_schema_cache: dict[str, str] = {}


def schema_text(task: Task, sample_rows: int = 3) -> str:
    if task.db_id in _schema_cache:
        return _schema_cache[task.db_id]
    con = connect_ro(task.db_path)
    try:
        parts = []
        for name, ddl in zip(table_names(con), create_statements(con)):
            rows = con.execute(f'SELECT * FROM "{name}" LIMIT {sample_rows}').fetchall()
            sample = "\n".join("  " + " | ".join(str(v)[:40] for v in r) for r in rows)
            parts.append(f"{ddl};\n/* {sample_rows} example rows:\n{sample}\n*/")
        _schema_cache[task.db_id] = "\n\n".join(parts)
    finally:
        con.close()
    return _schema_cache[task.db_id]


def extract_sql(text: str) -> str:
    m = re.findall(r"```(?:sql)?\s*(.*?)```", text, flags=re.S | re.I)
    sql = (m[-1] if m else text).strip()
    return sql.rstrip(";").strip()


def solve(task: Task, run: int = 0) -> dict:
    user = f"Database schema:\n{schema_text(task)}\n\nQuestion: {task.full_question}"
    r = llm.chat(SYSTEM, user, run=run)
    sql = extract_sql(r["content"])
    rows, err = run_sql(task, sql) if sql else (None, r["error"] or "empty response")
    return {"rows": rows, "error": err, "sql": sql, "calls": 1,
            "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
            "llm_latency_s": r["latency_s"], "cached": r["cached"]}
