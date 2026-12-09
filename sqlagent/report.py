"""Report Agent: a short plain-English insight about the result.

The numbers it may quote are computed here with pandas (row count, top row, mean/min/max of the value
column) and passed in, so the LLM only phrases facts it is given.
"""
from __future__ import annotations

import pandas as pd

from sqlagent import llm

SYSTEM = ("You are the Report Agent. Write at most 2 short sentences for a business user: the main finding, "
          "then one comparison. Use ONLY the numbers given in 'Facts'. No jargon, no new claims.")


def facts(df: pd.DataFrame) -> dict:
    out = {"rows": len(df), "columns": list(df.columns)}
    if df.empty:
        return out
    out["first_row"] = {str(k): (round(v, 4) if isinstance(v, float) else v) for k, v in df.iloc[0].items()}
    num = df.select_dtypes("number")
    if not num.empty and len(df) > 1:
        c = num.columns[-1]
        out["value_column"] = c
        out.update({"mean": round(float(num[c].mean()), 4), "min": round(float(num[c].min()), 4),
                    "max": round(float(num[c].max()), 4)})
    return out


def insight(question: str, df: pd.DataFrame) -> str:
    f = facts(df)
    if df.empty:
        return "The query returned no rows."
    r = llm.chat(SYSTEM, f"Question: {question}\nFacts: {f}")
    return r["content"] or (f"{f['rows']} row(s). First row: {f.get('first_row')}.")
