"""Run a list of benchmark jobs one after another, waiting out API limits instead of stopping.

  python -m bench.queue dev     # all dev runs
  python -m bench.queue test    # final test runs (each once, with --final)
Each job is resumable, so the queue can be restarted at any time.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

from bench.data import ROOT

JOBS = {   # (system, split, limit; 0 = all)
    "dev": [("single_sql", "bird_dev", 0), ("multi_agent", "bird_dev", 0), ("multi_agent_nocritic", "bird_dev", 0),
            ("old_agent", "bird_dev", 0)],
    "test": [("multi_agent", "bird_test", 0), ("single_sql", "bird_test", 0), ("multi_agent_nocritic", "bird_test", 0),
             ("multi_agent", "spider_test", 0), ("single_sql", "spider_test", 0),
             ("multi_agent_nocritic", "spider_test", 0)],
    # free-tier plan (EVAL_PROTOCOL change log, 2026-12-09)
    "devcheck": [("single_sql", "bird_dev", 0), ("multi_agent", "bird_dev", 40)],
    "small": [("multi_agent", "bird_test_small", 0), ("single_sql", "bird_test_small", 0),
              ("multi_agent", "spider_test_small", 0), ("single_sql", "spider_test_small", 0),
              ("multi_agent_nocritic", "bird_test_small", 0), ("old_agent", "bird_dev", 40)],
}
REPORTS = {"dev": ["bird_dev"], "devcheck": ["bird_dev"], "test": ["bird_test", "spider_test"],
           "small": ["bird_test_small", "spider_test_small", "bird_dev"]}


def main() -> None:
    which = sys.argv[1] if len(sys.argv) > 1 else "dev"
    env = {**os.environ, "BENCH_WAIT_ON_DAILY_LIMIT": "1", "PYTHONIOENCODING": "utf-8"}
    for system, split, limit in JOBS[which]:
        cmd = [sys.executable, "-X", "utf8", "-m", "bench.run", "--system", system, "--split", split]
        if split != "bird_dev":
            cmd.append("--final")
        if limit:
            cmd += ["--limit", str(limit)]
        print(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {system} on {split} ===", flush=True)
        r = subprocess.run(cmd, cwd=ROOT, env=env)
        if r.returncode != 0:
            print(f"job failed with code {r.returncode}; continuing with the next job", flush=True)
    for split in REPORTS[which]:
        subprocess.run([sys.executable, "-X", "utf8", "-m", "bench.report", "--split", split], cwd=ROOT, env=env)
    print(f"\n=== queue '{which}' finished {time.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)


if __name__ == "__main__":
    main()
