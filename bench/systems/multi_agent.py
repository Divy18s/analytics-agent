"""The new multi-agent SQL system (sqlagent), batch mode, with the Critic agent."""
from __future__ import annotations

from bench.data import Task
from sqlagent import agent as A
from sqlagent import llm
from sqlagent.db import SQLiteDatabase
from sqlagent.schema import Schema

USE_CRITIC = True
_graphs: dict[tuple, object] = {}
_run = {"i": 0}


def _graph(task: Task):
    key = (task.db_id,)
    if key not in _graphs:
        db = SQLiteDatabase(task.db_path)
        _graphs.clear()
        _graphs[key] = A.build_graph(db, Schema.build(db), llm_fn=lambda s, u: llm.chat(s, u, run=_run["i"]))
    return _graphs[key]


def solve(task: Task, run: int = 0) -> dict:
    _run["i"] = run
    s = A.ask(_graph(task), task.question, hint=task.evidence, use_critic=USE_CRITIC)
    answered = s.get("status") == "answered"
    return {"rows": s.get("rows") if answered else None, "error": "" if answered else s.get("error", "failed"),
            "sql": s.get("sql", ""), "calls": s.get("calls", 0), "prompt_tokens": s.get("prompt_tokens", 0),
            "completion_tokens": s.get("completion_tokens", 0), "path": s.get("path", []),
            "attempts": s.get("attempts", 0), "needs_human": bool(s.get("needs_human")),
            "human_reason": (s.get("human_reason") or "")[:300], "warnings": s.get("warnings", []),
            "verdict": s.get("verdict", {}), "llm_latency_s": 0, "cached": False}
