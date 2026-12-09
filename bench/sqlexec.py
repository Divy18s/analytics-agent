"""Run SQL on a benchmark database: read-only connection, time limit, row limit."""
from __future__ import annotations

import time

from bench.data import Task, connect_ro

MAX_ROWS = 10_000


def run_sql(task: Task, sql: str, timeout_s: float = 30.0) -> tuple[list[tuple] | None, str]:
    """Returns (rows, error). The connection is opened read-only (mode=ro), so writes fail."""
    con = connect_ro(task.db_path)
    deadline = time.time() + timeout_s
    con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10_000)
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(MAX_ROWS)
        return [tuple(r) for r in rows], ""
    except Exception as e:
        msg = "timeout" if time.time() > deadline else f"{type(e).__name__}: {e}"
        return None, msg[:300]
    finally:
        con.close()


_gold_cache: dict[str, list[tuple]] = {}


def gold_rows(task: Task) -> list[tuple]:
    if task.task_id not in _gold_cache:
        rows, err = run_sql(task, task.gold_sql, timeout_s=120)
        if rows is None:
            raise RuntimeError(f"gold SQL failed for {task.task_id}: {err}")
        _gold_cache[task.task_id] = rows
    return _gold_cache[task.task_id]
