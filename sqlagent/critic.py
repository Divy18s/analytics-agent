"""Critic Agent: automatic checks on the query and its result, then an LLM review.

Automatic checks (no LLM):
- double counting: a SUM/AVG/COUNT over a column of table A after A is joined to B on a key that is
  unique in A but repeated in B (each A row is then counted once per matching B row).
  Uniqueness is measured on the actual data.
- empty result, or a result that is entirely NULL.
"""
from __future__ import annotations

import json
import re

import sqlglot
from sqlglot import exp

from sqlagent.db import Database, QueryResult


def _alias_map(tree: exp.Expression) -> dict[str, str]:
    m = {}
    for t in tree.find_all(exp.Table):
        m[t.alias_or_name.lower()] = t.name
        m[t.name.lower()] = t.name
    return m


def _resolve(col: exp.Column, aliases: dict[str, str], db: Database) -> str | None:
    q = col.table.lower() if col.table else ""
    if q:
        return aliases.get(q)
    owners = {t for t in set(aliases.values()) if any(c.lower() == col.name.lower() for c, _ in db.columns(t))}
    return owners.pop() if len(owners) == 1 else None


def double_counting_warnings(sql: str, db: Database) -> list[str]:
    try:
        tree = sqlglot.parse_one(sql, read=db.dialect)
    except Exception:
        return []
    aliases = _alias_map(tree)
    known = {t.lower() for t in db.tables()}
    aliases = {k: v for k, v in aliases.items() if v.lower() in known}
    pairs = []
    for j in tree.find_all(exp.Join):
        on = j.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            l, r = eq.left, eq.right
            if isinstance(l, exp.Column) and isinstance(r, exp.Column):
                lt, rt = _resolve(l, aliases, db), _resolve(r, aliases, db)
                if lt and rt and lt != rt:
                    pairs.append(((lt, l.name), (rt, r.name)))
    if not pairs:
        return []
    # An aggregate is at risk only if ALL its columns come from one table: SUM(price * qty) mixes the
    # "one" side (price) with the "many" side (qty), so it is computed per line and is fine.
    agg_tables = set()
    for agg in tree.find_all(exp.Sum, exp.Avg, exp.Count):
        if isinstance(agg.this, exp.Distinct) or isinstance(agg.this, exp.Star):
            continue
        cols = list(agg.find_all(exp.Column))
        owners = {_resolve(c, aliases, db) for c in cols}
        if len(owners) == 1 and None not in owners:
            t = owners.pop()
            agg_tables.add((t, type(agg).__name__.upper(), ", ".join(sorted({c.name for c in cols}))))
    out = []
    for (t1, c1), (t2, c2) in pairs:
        u1, u2 = db.is_unique(t1, c1), db.is_unique(t2, c2)
        for (one_t, one_c, many_t, many_c, one_u, many_u) in ((t1, c1, t2, c2, u1, u2), (t2, c2, t1, c1, u2, u1)):
            if one_u and not many_u:
                for (at, fn, acol) in agg_tables:
                    if at == one_t:
                        out.append(f"Possible double counting: {fn}({one_t}.{acol}) after joining {one_t} to "
                                   f"{many_t} on {one_t}.{one_c} = {many_t}.{many_c}. {many_t}.{many_c} repeats, "
                                   f"so each {one_t} row can be counted several times. Aggregate {one_t} before "
                                   f"the join, or use COUNT(DISTINCT ...) if counting {one_t} rows.")
    return sorted(set(out))


def result_warnings(res: QueryResult) -> list[str]:
    if not res.ok:
        return []
    if not res.rows:
        return ["The query returned no rows. Check filter values (exact spelling/case) and join conditions."]
    if all(v is None for row in res.rows for v in row):
        return ["Every value in the result is NULL."]
    return []


REVIEW_SYSTEM = """You are the Critic Agent in a data-analysis team. Decide whether the SQL query and its \
result correctly answer the user's question. Check:
1. It answers exactly what was asked: the requested columns only, in a sensible order, nothing extra.
2. Every condition in the question and hint is applied, and NO condition the user did not ask for is added.
3. Joins and aggregation do not double count.
4. Definitions and formulas given in the hint are used as written.
5. The result looks plausible.
Reply with JSON only:
{"verdict": "accept" | "revise" | "ask_user", "confidence": "high" | "low",
 "issues": ["..."], "question_to_user": ""}
Use "revise" only for a concrete error you can name. Use "ask_user" only when the question is genuinely \
ambiguous and the hint does not settle it. Set confidence "low" if you are unsure the answer is right."""


def review_prompt(question: str, hint: str, schema_text: str, sql: str, res: QueryResult,
                  warnings: list[str]) -> str:
    preview = "\n".join(" | ".join(str(v)[:40] for v in r) for r in res.rows[:10])
    return (f"Question: {question}\n" + (f"Hint: {hint}\n" if hint else "") +
            f"\nRelevant schema:\n{schema_text}\n\nSQL:\n{sql}\n\nResult columns: {res.columns}\n"
            f"Rows returned: {len(res.rows)}\nFirst rows:\n{preview or '(none)'}\n\n"
            f"Automatic checks: {warnings or 'no problems found'}")


def parse_verdict(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", flags=re.S)
    try:
        v = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        v = {}
    verdict = v.get("verdict") if v.get("verdict") in ("accept", "revise", "ask_user") else "accept"
    conf = v.get("confidence") if v.get("confidence") in ("high", "low") else "low"
    return {"verdict": verdict, "confidence": conf,
            "issues": [str(x) for x in v.get("issues", []) if x][:5],
            "question_to_user": str(v.get("question_to_user") or ""),
            "parsed": bool(v)}
