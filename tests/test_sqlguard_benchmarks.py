"""Regression: the guard must accept every official benchmark answer (1,534 queries).
Skipped when the benchmark databases are not downloaded."""
import pytest

from bench.data import BIRD_DB_DIR, bird_tasks, connect_ro, spider_tasks, table_names
from tools.sqlguard import check_sql

pytestmark = pytest.mark.skipif(not BIRD_DB_DIR.exists(), reason="benchmarks not downloaded")


def test_guard_accepts_all_gold_queries():
    schemas, rejected = {}, []
    for t in bird_tasks() + spider_tasks():
        if t.db_path not in schemas:
            con = connect_ro(t.db_path)
            schemas[t.db_path] = {tb: [r[1] for r in con.execute(f'PRAGMA table_info("{tb}")')]
                                  for tb in table_names(con)}
            con.close()
        ok, why = check_sql(t.gold_sql, schemas[t.db_path])
        if not ok:
            rejected.append((t.task_id, why))
    assert not rejected, rejected[:5]
