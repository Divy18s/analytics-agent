"""Run one system on one split. Resumable: finished task ids are skipped.

  python -m bench.run --system single_sql --split bird_dev --run 0
  python -m bench.run --system old_agent  --split bird_dev --run 0 --limit 5
Test splits require --final and can be run only once per system and run index.
"""
from __future__ import annotations

import argparse
import importlib
import json
import subprocess
import time
from pathlib import Path

from bench import llm
from bench.data import ROOT, split_tasks
from bench.match import lenient_match, strict_match
from bench.sqlexec import gold_rows

RESULTS = ROOT / "results" / "benchmarks"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", required=True)
    ap.add_argument("--split", required=True, choices=["bird_dev", "bird_test", "spider_test", "bird_test_small", "spider_test_small"])
    ap.add_argument("--run", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--final", action="store_true", help="required for test splits")
    a = ap.parse_args()

    out_path = RESULTS / f"{a.system}__{a.split}__r{a.run}.jsonl"
    if a.split != "bird_dev":
        lock = RESULTS / "final" / f"{a.system}__{a.split}__r{a.run}.lock.json"
        if not a.final:
            raise SystemExit("test splits need --final (they are run once, at the end)")
        if lock.exists() and not out_path.exists():
            raise SystemExit(f"already run once: {lock}")
        lock.parent.mkdir(parents=True, exist_ok=True)
        commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
        lock.write_text(json.dumps({"started": time.strftime("%Y-%m-%d %H:%M:%S"), "commit": commit}))

    system = importlib.import_module(f"bench.systems.{a.system}")
    RESULTS.mkdir(parents=True, exist_ok=True)
    done = set()
    if out_path.exists():
        done = {json.loads(l)["task_id"] for l in out_path.read_text(encoding="utf-8").splitlines() if l.strip()}
    tasks = [t for t in split_tasks(a.split) if t.task_id not in done]
    if a.limit:
        tasks = tasks[: a.limit]
    print(f"{a.system} on {a.split} run {a.run}: {len(done)} done, {len(tasks)} to go", flush=True)

    with out_path.open("a", encoding="utf-8") as f:
        for i, t in enumerate(tasks, 1):
            t0 = time.time()
            try:
                r = system.solve(t, run=a.run)
            except llm.DailyLimitReached as e:
                print(f"daily API limit reached, stopping (resume later): {e}"[:300], flush=True)
                break
            gold = gold_rows(t)
            pred = r["rows"]
            rec = {
                "task_id": t.task_id, "db_id": t.db_id, "difficulty": t.difficulty,
                "strict": bool(pred is not None and strict_match(pred, gold)),
                "lenient": bool(pred is not None and lenient_match(pred, gold)),
                "n_pred_rows": None if pred is None else len(pred), "n_gold_rows": len(gold),
                "pred_head": None if pred is None else [list(map(str, x)) for x in pred[:5]],
                "gold_head": [list(map(str, x)) for x in gold[:5]],
                "wall_s": round(time.time() - t0, 2),
                **{k: v for k, v in r.items() if k != "rows"},
            }
            f.write(json.dumps(rec, default=str) + "\n")
            f.flush()
            print(f"[{i}/{len(tasks)}] {t.task_id} strict={rec['strict']} lenient={rec['lenient']} "
                  f"calls={rec['calls']} {rec['wall_s']}s {rec['error'][:60]}", flush=True)


if __name__ == "__main__":
    main()
