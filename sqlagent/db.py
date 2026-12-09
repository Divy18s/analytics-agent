"""One database interface for the agent, whatever the user brings.

- A SQLite file  -> opened read-only (mode=ro), with its declared foreign keys.
- CSV files      -> loaded as tables into an in-memory DuckDB; external file access is then switched off.
Queries run with a time limit and a row limit. Writes are impossible on SQLite (read-only connection)
and are blocked before execution by the SQL guard in both cases.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

MAX_ROWS = 10_000


@dataclass
class QueryResult:
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.error

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=self.columns)


class Database:
    dialect: str = "sqlite"

    def tables(self) -> list[str]: ...
    def columns(self, table: str) -> list[tuple[str, str]]: ...
    def declared_foreign_keys(self) -> list[dict]: return []
    def run(self, sql: str, timeout_s: float = 30.0, max_rows: int = MAX_ROWS) -> QueryResult: ...

    # ---- shared helpers (cached) ----
    def row_count(self, table: str) -> int:
        key = ("rows", table)
        if key not in self._cache:
            r = self.run(f'SELECT COUNT(*) FROM "{table}"', timeout_s=60)
            self._cache[key] = r.rows[0][0] if r.ok else 0
        return self._cache[key]

    def sample_values(self, table: str, column: str, k: int = 3) -> list:
        key = ("sample", table, column)
        if key not in self._cache:
            r = self.run(f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT {k}',
                         timeout_s=20)
            self._cache[key] = [x[0] for x in r.rows] if r.ok else []
        return self._cache[key]

    def is_unique(self, table: str, column: str) -> bool:
        """True if the column has no repeated non-null values (it can act as the 'one' side of a join)."""
        key = ("unique", table.lower(), column.lower())
        if key not in self._cache:
            r = self.run(f'SELECT COUNT("{column}") = COUNT(DISTINCT "{column}") FROM "{table}"', timeout_s=60)
            self._cache[key] = bool(r.rows[0][0]) if r.ok else False
        return self._cache[key]

    def value_containment(self, child: tuple[str, str], parent: tuple[str, str], sample: int = 500) -> float:
        """Share of distinct child values (sampled) that exist in the parent column."""
        (ct, cc), (pt, pc) = child, parent
        sql = (f'SELECT AVG(CASE WHEN p."{pc}" IS NOT NULL THEN 1.0 ELSE 0.0 END) FROM '
               f'(SELECT DISTINCT "{cc}" AS v FROM "{ct}" WHERE "{cc}" IS NOT NULL LIMIT {sample}) c '
               f'LEFT JOIN (SELECT DISTINCT "{pc}" FROM "{pt}") p ON c.v = p."{pc}"')
        r = self.run(sql, timeout_s=60)
        return float(r.rows[0][0] or 0) if r.ok and r.rows else 0.0


class SQLiteDatabase(Database):
    dialect = "sqlite"

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._cache: dict = {}

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
        con.text_factory = lambda b: b.decode("utf-8", errors="replace")
        return con

    def tables(self) -> list[str]:
        if "tables" not in self._cache:
            con = self._connect()
            self._cache["tables"] = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            con.close()
        return self._cache["tables"]

    def columns(self, table: str) -> list[tuple[str, str]]:
        key = ("cols", table)
        if key not in self._cache:
            con = self._connect()
            self._cache[key] = [(r[1], r[2] or "") for r in con.execute(f'PRAGMA table_info("{table}")')]
            con.close()
        return self._cache[key]

    def declared_foreign_keys(self) -> list[dict]:
        if "fks" not in self._cache:
            con = self._connect()
            out = []
            for t in self.tables():
                for r in con.execute(f'PRAGMA foreign_key_list("{t}")'):
                    ref_col = r[4]
                    if ref_col is None:      # FK to the parent's primary key
                        pk = [c[1] for c in con.execute(f'PRAGMA table_info("{r[2]}")') if c[5]]
                        ref_col = pk[0] if pk else None
                    if ref_col:
                        out.append({"table": t, "column": r[3], "ref_table": r[2], "ref_column": ref_col})
            con.close()
            self._cache["fks"] = out
        return self._cache["fks"]

    def run(self, sql: str, timeout_s: float = 30.0, max_rows: int = MAX_ROWS) -> QueryResult:
        con = self._connect()
        t0 = time.time()
        deadline = t0 + timeout_s
        con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10_000)
        try:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description or []]
            rows = [tuple(r) for r in cur.fetchmany(max_rows)]
            return QueryResult(cols, rows, "", time.time() - t0)
        except Exception as e:
            msg = "query timed out" if time.time() > deadline else f"{type(e).__name__}: {e}"
            return QueryResult(error=msg[:400], seconds=time.time() - t0)
        finally:
            con.close()


def _safe_table_name(name: str) -> str:
    stem = Path(name).stem
    s = re.sub(r"\W+", "_", stem).strip("_").lower() or "table"
    return "t_" + s if s[0].isdigit() else s


class DuckDBDatabase(Database):
    """Uploaded CSVs (or DataFrames) as tables in an in-memory DuckDB."""
    dialect = "duckdb"

    def __init__(self, frames: dict[str, pd.DataFrame]):
        import duckdb
        self._cache: dict = {}
        self.con = duckdb.connect(":memory:")
        self.table_map = {}
        for name, df in frames.items():
            t = _safe_table_name(name)
            self.con.register("_tmp", df)
            self.con.execute(f'CREATE TABLE "{t}" AS SELECT * FROM _tmp')
            self.con.unregister("_tmp")
            self.table_map[name] = t
        # From here on the database cannot read or write files on this machine.
        self.con.execute("SET enable_external_access = false")
        self.con.execute("SET lock_configuration = true")
        self._lock = threading.Lock()

    def tables(self) -> list[str]:
        return sorted(self.table_map.values())

    def columns(self, table: str) -> list[tuple[str, str]]:
        key = ("cols", table)
        if key not in self._cache:
            rows = self.con.execute(
                "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? "
                "ORDER BY ordinal_position", [table]).fetchall()
            self._cache[key] = [(r[0], r[1]) for r in rows]
        return self._cache[key]

    def run(self, sql: str, timeout_s: float = 30.0, max_rows: int = MAX_ROWS) -> QueryResult:
        t0 = time.time()
        timer = threading.Timer(timeout_s, self.con.interrupt)
        with self._lock:
            timer.start()
            try:
                cur = self.con.execute(sql)
                cols = [d[0] for d in cur.description or []]
                rows = [tuple(r) for r in cur.fetchmany(max_rows)]
                return QueryResult(cols, rows, "", time.time() - t0)
            except Exception as e:
                msg = "query timed out" if time.time() - t0 >= timeout_s else f"{type(e).__name__}: {e}"
                return QueryResult(error=msg[:400], seconds=time.time() - t0)
            finally:
                timer.cancel()
