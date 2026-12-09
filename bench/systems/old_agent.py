"""Baseline: the CURRENT analytics agent (main branch logic), run unchanged on benchmark databases.

What is changed, only so every system is compared under identical conditions:
- its LLM function `agents.llm._call` is routed to bench.llm.chat (same model, settings and cache
  as every other system, instead of its own failover list and max_tokens=800);
- the Storyteller is skipped (`narrate` -> None): the insight text is not scored and costs tokens.
Everything else (profiler, name-based join candidates, planner, validator, heuristic fallback,
pandas code generation, exec with blocklist, 3-attempt repair) is the original code.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import agents.llm as agent_llm          # noqa: E402
import graph                            # noqa: E402
from bench import llm                   # noqa: E402
from bench.data import Task, load_tables  # noqa: E402
from tools.profiler import profile_all  # noqa: E402

_state = {"run": 0, "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "latency": 0.0, "cached": True}


def _patched_call(system: str, user: str):
    r = llm.chat(system, user, run=_state["run"])
    _state["calls"] += 1
    _state["prompt_tokens"] += r["prompt_tokens"]
    _state["completion_tokens"] += r["completion_tokens"]
    _state["latency"] += r["latency_s"]
    _state["cached"] = _state["cached"] and r["cached"]
    agent_llm.last_error = r["error"]
    return r["content"] or None


agent_llm._call = _patched_call
agent_llm.narrate = lambda q, csv_head: None

_db_cache: dict[str, tuple[dict, dict]] = {}


def _datasets(task: Task):
    if task.db_id not in _db_cache:
        tables = load_tables(task.db_path)
        _db_cache.clear()                 # keep one database in memory at a time
        _db_cache[task.db_id] = (tables, profile_all(tables))
    return _db_cache[task.db_id]


def solve(task: Task, run: int = 0) -> dict:
    _state.update(run=run, calls=0, prompt_tokens=0, completion_tokens=0, latency=0.0, cached=True)
    tables, registry = _datasets(task)
    try:
        out = graph.run_query(tables, registry, task.full_question, source="eval")
        table, err = out["table"], out.get("error", "")
        rows = [tuple(r) for r in table.itertuples(index=False)] if not table.empty else []
        code, trace = out.get("code", ""), out.get("trace", [])
    except Exception as e:                # a crash is a wrong answer, recorded
        rows, err, code, trace = None, f"crash: {type(e).__name__}: {e}"[:300], "", []
    return {"rows": rows, "error": err, "sql": code, "trace": trace[-6:], "calls": _state["calls"],
            "prompt_tokens": _state["prompt_tokens"], "completion_tokens": _state["completion_tokens"],
            "llm_latency_s": round(_state["latency"], 2), "cached": _state["cached"]}
