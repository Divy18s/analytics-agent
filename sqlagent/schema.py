"""Schema Agent's tools: describe the database and its join graph.

Foreign keys come from the database when it declares them (SQLite). For CSV uploads they are inferred:
a column pair is linked only if one side is unique (a key) and >= 90% of the other side's values
exist in it, checked on the actual data, not just matching names.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from sqlagent.db import Database

MIN_CONTAINMENT = 0.9


@dataclass
class ForeignKey:
    table: str
    column: str
    ref_table: str
    ref_column: str
    source: str = "declared"    # declared | inferred

    def __str__(self) -> str:
        return f"{self.table}.{self.column} -> {self.ref_table}.{self.ref_column}"


@dataclass
class Schema:
    db: Database
    fks: list[ForeignKey] = field(default_factory=list)

    @classmethod
    def build(cls, db: Database) -> "Schema":
        declared = [ForeignKey(**f) for f in db.declared_foreign_keys()]
        fks = declared if declared else infer_foreign_keys(db)
        known = {t.lower() for t in db.tables()}
        fks = [f for f in fks if f.table.lower() in known and f.ref_table.lower() in known]
        return cls(db, fks)

    # ---- join graph ----
    def neighbours(self, table: str) -> list[tuple[str, ForeignKey]]:
        out = []
        for f in self.fks:
            if f.table.lower() == table.lower():
                out.append((f.ref_table, f))
            elif f.ref_table.lower() == table.lower():
                out.append((f.table, f))
        return out

    def join_path(self, start: str, target: str) -> list[ForeignKey] | None:
        """Shortest chain of foreign keys between two tables (BFS: every join costs the same)."""
        prev: dict[str, tuple[str, ForeignKey] | None] = {start.lower(): None}
        q = deque([start])
        while q:
            cur = q.popleft()
            if cur.lower() == target.lower():
                path, node = [], cur.lower()
                while prev[node] is not None:
                    par, fk = prev[node]
                    path.append(fk)
                    node = par.lower()
                return path[::-1]
            for nb, fk in self.neighbours(cur):
                if nb.lower() not in prev:
                    prev[nb.lower()] = (cur, fk)
                    q.append(nb)
        return None

    # ---- text for the LLM ----
    def describe(self, tables: list[str] | None = None, samples: int = 3, max_len: int = 25) -> str:
        tables = tables or self.db.tables()
        lines = []
        for t in tables:
            cols = []
            for name, typ in self.db.columns(t):
                vals = self.db.sample_values(t, name, samples)
                ex = ", ".join(repr(v)[:max_len] for v in vals)
                q = f'"{name}"' if not name.isidentifier() else name
                cols.append(f"  {q} {typ}" + (f"  e.g. {ex}" if ex else ""))
            lines.append(f"TABLE {t} ({self.db.row_count(t)} rows)\n" + "\n".join(cols))
        sel = {x.lower() for x in tables}
        fk_lines = [str(f) for f in self.fks if f.table.lower() in sel and f.ref_table.lower() in sel]
        if fk_lines:
            lines.append("FOREIGN KEYS (join on these):\n" + "\n".join("  " + x for x in fk_lines))
        return "\n\n".join(lines)


def infer_foreign_keys(db: Database) -> list[ForeignKey]:
    """For databases without declared keys (CSV uploads)."""
    tables = db.tables()
    cols = {t: [c for c, _ in db.columns(t)] for t in tables}
    out = []
    for parent in tables:
        for pcol in cols[parent]:
            if not db.is_unique(parent, pcol):
                continue
            p_names = {pcol.lower()}
            if pcol.lower() == "id":                       # customers.id <- orders.customer_id
                base = parent.lower().rstrip("s")
                p_names |= {f"{base}_id", f"{parent.lower()}_id", f"{base}id"}
            for child in tables:
                if child == parent:
                    continue
                for ccol in cols[child]:
                    if ccol.lower() not in p_names:
                        continue
                    if db.is_unique(child, ccol) and pcol.lower() == ccol.lower() and child < parent:
                        continue                           # 1:1 same-name keys: keep one direction
                    if db.value_containment((child, ccol), (parent, pcol)) >= MIN_CONTAINMENT:
                        out.append(ForeignKey(child, ccol, parent, pcol, "inferred"))
    return out
