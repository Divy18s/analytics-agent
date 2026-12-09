"""Benchmark tasks (BIRD Mini-Dev, Spider dev), frozen splits and database helpers."""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "benchmarks" / "raw"
SPLITS_FILE = ROOT / "benchmarks" / "splits.json"
BIRD_DB_DIR = RAW / "bird" / "dev_20240627" / "dev_databases"
BIRD_QUESTIONS = RAW / "bird" / "minidev" / "data" / "mini_dev_sqlite.jsonl"
SPIDER_DIR = RAW / "spider" / "spider_data"

SEED = 20261209
BIRD_DEV_DBS = ["student_club", "superhero", "toxicology"]   # small DBs; the other 8 are test
SPIDER_TEST_SAMPLE = 300                                       # stratified by database


@dataclass(frozen=True)
class Task:
    task_id: str
    benchmark: str      # bird | spider
    db_id: str
    question: str
    evidence: str       # BIRD "external knowledge" hint ('' for Spider)
    gold_sql: str
    difficulty: str

    @property
    def db_path(self) -> Path:
        if self.benchmark == "bird":
            return BIRD_DB_DIR / self.db_id / f"{self.db_id}.sqlite"
        return SPIDER_DIR / "database" / self.db_id / f"{self.db_id}.sqlite"

    @property
    def full_question(self) -> str:
        return f"{self.question}\nHint: {self.evidence}" if self.evidence else self.question


def connect_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    con.text_factory = lambda b: b.decode("utf-8", errors="replace")
    return con


@lru_cache(maxsize=1)
def bird_tasks() -> list[Task]:
    out = []
    for line in BIRD_QUESTIONS.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        out.append(Task(f"bird-{r['question_id']}", "bird", r["db_id"], r["question"],
                        r.get("evidence") or "", r["SQL"], r["difficulty"]))
    return out


@lru_cache(maxsize=1)
def spider_tasks() -> list[Task]:
    rows = json.loads((SPIDER_DIR / "dev.json").read_text(encoding="utf-8"))
    out = []
    for i, r in enumerate(rows):
        out.append(Task(f"spider-{i}", "spider", r["db_id"], r["question"], "", r["query"], ""))
    return out


def gold_runs(task: Task) -> bool:
    try:
        con = connect_ro(task.db_path)
        con.execute(task.gold_sql).fetchall()
        return True
    except Exception:
        return False
    finally:
        con.close()


def make_splits() -> dict:
    """Run once. Splits by DATABASE so test databases are never seen during development."""
    bird = bird_tasks()
    spider = [t for t in spider_tasks() if gold_runs(t)]
    by_db: dict[str, list[str]] = {}
    for t in spider:
        by_db.setdefault(t.db_id, []).append(t.task_id)
    rng = random.Random(SEED)
    total = len(spider)
    sample = []
    for db in sorted(by_db):
        ids = sorted(by_db[db], key=lambda s: int(s.split("-")[1]))
        rng.shuffle(ids)
        k = max(1, round(SPIDER_TEST_SAMPLE * len(ids) / total))
        sample += ids[:k]
    splits = {
        "seed": SEED,
        "bird_dev": [t.task_id for t in bird if t.db_id in BIRD_DEV_DBS],
        "bird_test": [t.task_id for t in bird if t.db_id not in BIRD_DEV_DBS],
        "spider_test": sorted(sample, key=lambda s: int(s.split("-")[1])),
        "spider_excluded_gold_errors": [t.task_id for t in spider_tasks() if t not in spider],
    }
    splits["checksum"] = hashlib.sha256(json.dumps(splits, sort_keys=True).encode()).hexdigest()[:16]
    return splits


def make_small_splits(splits: dict, bird_n: int = 100, spider_n: int = 50) -> dict:
    """Smaller held-out samples for the free API tier, drawn from the frozen test splits.
    Stratified by database (proportional, at least 3 per database), fixed seed."""
    def sample(ids: list[str], pool: list[Task], n: int, min_per_db: int) -> list[str]:
        by_db: dict[str, list[str]] = {}
        index = {t.task_id: t for t in pool}
        for i in ids:
            by_db.setdefault(index[i].db_id, []).append(i)
        rng = random.Random(SEED + 1)
        out = []
        for db in sorted(by_db):
            group = sorted(by_db[db], key=lambda s: int(s.split("-")[1]))
            rng.shuffle(group)
            k = max(min_per_db, round(n * len(group) / len(ids)))
            out += group[: min(k, len(group))]
        return sorted(out, key=lambda s: int(s.split("-")[1]))
    small = {"bird_test_small": sample(splits["bird_test"], bird_tasks(), bird_n, 3),
             "spider_test_small": sample(splits["spider_test"], spider_tasks(), spider_n, 2)}
    small["small_checksum"] = hashlib.sha256(json.dumps(small, sort_keys=True).encode()).hexdigest()[:16]
    return small


@lru_cache(maxsize=1)
def load_splits() -> dict:
    return json.loads(SPLITS_FILE.read_text(encoding="utf-8"))


def split_tasks(name: str) -> list[Task]:
    ids = set(load_splits()[name])
    pool = bird_tasks() if name.startswith("bird") else spider_tasks()
    return [t for t in pool if t.task_id in ids]


# ---------------- schema helpers ----------------

def table_names(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def create_statements(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name") if r[0]]


def declared_foreign_keys(con: sqlite3.Connection) -> list[dict]:
    """Foreign keys declared in the database itself (PRAGMA foreign_key_list)."""
    out = []
    for t in table_names(con):
        for r in con.execute(f'PRAGMA foreign_key_list("{t}")'):
            # r: id, seq, table, from, to, on_update, on_delete, match
            out.append({"table": t, "column": r[3], "ref_table": r[2], "ref_column": r[4]})
    return out


def load_tables(path: Path, max_rows: int | None = None) -> dict[str, pd.DataFrame]:
    con = connect_ro(path)
    try:
        lim = f" LIMIT {max_rows}" if max_rows else ""
        return {t: pd.read_sql_query(f'SELECT * FROM "{t}"{lim}', con) for t in table_names(con)}
    finally:
        con.close()
