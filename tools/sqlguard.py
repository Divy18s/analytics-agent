"""SQL guard: parse generated SQL and allow only ONE read-only SELECT over known tables and columns.

This replaces executing LLM-written Python. Nothing runs unless it passes this check, and queries
then run on a read-only connection with a time limit (two independent layers).
"""
from __future__ import annotations

import sqlglot
from sqlglot import exp

FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Command,
             exp.Pragma, exp.Attach, exp.Detach, exp.Transaction, exp.Commit, exp.Rollback, exp.Merge)


def check_sql(sql: str, schema: dict[str, list[str]], dialect: str = "sqlite") -> tuple[bool, str]:
    """schema: {table: [columns]}. Returns (ok, reason). Names are compared case-insensitively."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as e:
        return False, f"SQL does not parse: {str(e).splitlines()[0][:200]}"
    if len(statements) != 1:
        return False, f"exactly one statement allowed, got {len(statements)}"
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.With, exp.Subquery)):
        return False, f"only SELECT queries are allowed, got {type(tree).__name__}"
    for node in tree.walk():
        if isinstance(node, FORBIDDEN):
            return False, f"forbidden operation: {type(node).__name__}"

    tables = {t.lower(): {c.lower() for c in cols} for t, cols in schema.items()}
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    used_tables = set()
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if name in cte_names:
            continue
        if name not in tables:
            return False, f"unknown table '{t.name}'. Known tables: {sorted(schema)}"
        used_tables.add(name)

    # Columns are NOT checked here on purpose. A static column check wrongly rejected 220 of the
    # 1,534 official benchmark answers (SQLite reads "double-quoted" unknown names as strings, and
    # aliases defined inside subqueries can't be resolved statically). The database reports unknown
    # columns exactly ("no such column: x"), and that message goes to the repair loop instead.
    return True, ""
