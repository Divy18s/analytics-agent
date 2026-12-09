"""Build the results report from results/benchmarks/*.jsonl.

  python -m bench.report --split bird_test_small

- Accuracy per system on all questions it finished, with a 95% bootstrap CI over questions.
- Paired comparisons only on the questions BOTH systems finished: difference with a paired bootstrap CI
  and an exact McNemar test; Holm correction over the comparisons shown.
- Human-on-the-loop: for the multi-agent system, accuracy of answers it accepted on its own vs the
  ones it flagged for a person.
"""
from __future__ import annotations

import argparse
import json
from itertools import combinations

import numpy as np

from bench import stats as S
from bench.data import ROOT

RESULTS = ROOT / "results" / "benchmarks"
NAMES = {"single_sql": "Single LLM call (baseline)", "old_agent": "Original pandas agent",
         "multi_agent": "Multi-agent (new)", "multi_agent_nocritic": "Multi-agent without Critic"}
ORDER = ["multi_agent", "multi_agent_nocritic", "single_sql", "old_agent"]


def _acc(t, p):
    return float(np.mean(np.asarray(p, dtype=object) == np.asarray(t, dtype=object)))


def load(split: str) -> dict[str, list[dict]]:
    out = {}
    for f in sorted(RESULTS.glob(f"*__{split}__r0.jsonl")):
        rs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        if rs:
            out[f.name.split("__")[0]] = rs
    return dict(sorted(out.items(), key=lambda kv: ORDER.index(kv[0]) if kv[0] in ORDER else 99))


def ci(values: list[int], ids: list[str]) -> dict:
    return S.cluster_bootstrap_ci(_acc, [1] * len(values), values, ids)


def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def fmt(c: dict) -> str:
    return f"{pct(c['estimate'])} [{100 * c['ci_low']:.1f}, {100 * c['ci_high']:.1f}]"


def build(split: str) -> tuple[str, dict]:
    data = load(split)
    summary: dict = {"split": split, "systems": {}, "comparisons": []}
    L = [f"# Results: {split}", "",
         "Execution accuracy: the answer's rows equal the official answer's rows (BIRD's metric). "
         "Lenient also accepts extra columns. 95% confidence intervals by bootstrap over questions.", "",
         "| System | Questions | Accuracy (strict) [95% CI] | Lenient | LLM calls / question | Tokens / question |",
         "|---|---|---|---|---|---|"]
    for name, rs in data.items():
        ids = [r["task_id"] for r in rs]
        st, le = ci([int(r["strict"]) for r in rs], ids), ci([int(r["lenient"]) for r in rs], ids)
        calls = np.mean([r["calls"] for r in rs])
        tok = np.mean([r["prompt_tokens"] + r["completion_tokens"] for r in rs])
        L.append(f"| {NAMES.get(name, name)} | {len(rs)} | {fmt(st)} | {fmt(le)} | {calls:.1f} | {tok:,.0f} |")
        summary["systems"][name] = {"n": len(rs), "strict": st, "lenient": le, "calls": float(calls),
                                    "tokens": float(tok)}

    pairs = [(a, b) for a, b in combinations(data, 2)]
    if pairs:
        rows, pvals = [], {}
        for a, b in pairs:
            ra = {r["task_id"]: r for r in data[a]}
            rb = {r["task_id"]: r for r in data[b]}
            common = sorted(set(ra) & set(rb))
            if len(common) < 10:
                continue
            ca = [int(ra[i]["strict"]) for i in common]
            cb = [int(rb[i]["strict"]) for i in common]
            d = S.paired_bootstrap_diff(_acc, [1] * len(common), ca, cb, common)
            m = S.mcnemar_exact([bool(x) for x in ca], [bool(x) for x in cb])
            key = f"{a} vs {b}"
            pvals[key] = m["p_value"]
            rows.append((key, a, b, len(common), np.mean(ca), np.mean(cb), d, m))
        adj = S.holm(pvals) if pvals else {}
        if rows:
            L += ["", "## Paired comparisons (same questions)", "",
                  "| A vs B | Questions | A | B | Difference A-B [95% CI] | Only A right | Only B right | p (McNemar) | p (Holm) |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for key, a, b, n, aa, bb, d, m in rows:
            L.append(f"| {NAMES.get(a, a)} vs {NAMES.get(b, b)} | {n} | {pct(aa)} | {pct(bb)} | "
                     f"{100 * d['diff']:+.1f} pts [{100 * d['ci_low']:+.1f}, {100 * d['ci_high']:+.1f}] | "
                     f"{m['a_only_correct']} | {m['b_only_correct']} | {m['p_value']:.3g} | "
                     f"{adj[key]['p_adjusted']:.3g} |")
            summary["comparisons"].append({"a": a, "b": b, "n": n, "acc_a": aa, "acc_b": bb, "diff": d,
                                           "mcnemar": m, "p_holm": adj[key]["p_adjusted"]})

    if "multi_agent" in data:
        rs = data["multi_agent"]
        auto = [r for r in rs if not r.get("needs_human")]
        flag = [r for r in rs if r.get("needs_human")]
        L += ["", "## Human on the loop (multi-agent system)", "",
              "| | Questions | Share | Accuracy |", "|---|---|---|---|"]
        for label, sub in (("Accepted automatically", auto), ("Flagged for a person", flag)):
            if sub:
                c = ci([int(r["strict"]) for r in sub], [r["task_id"] for r in sub])
                L.append(f"| {label} | {len(sub)} | {pct(len(sub) / len(rs))} | {fmt(c)} |")
        summary["human"] = {"auto_n": len(auto), "flag_n": len(flag),
                            "auto_acc": float(np.mean([r["strict"] for r in auto])) if auto else None,
                            "flag_acc": float(np.mean([r["strict"] for r in flag])) if flag else None}
        paths = [len(r.get("path", [])) for r in rs]
        revised = sum("revise" in r.get("path", []) for r in rs)
        retried = sum(r.get("path", []).count("feedback") > 0 for r in rs)
        failed = sum(r["n_pred_rows"] is None for r in rs)
        L += ["", "## How the agent's path varied", "",
              f"- Steps per question: min {min(paths)}, median {int(np.median(paths))}, max {max(paths)}",
              f"- Critic sent the query back for revision: {revised} of {len(rs)} questions ({pct(revised / len(rs))})",
              f"- Query repaired after a guard or database error: {retried} ({pct(retried / len(rs))})",
              f"- No valid query after 3 attempts: {failed} ({pct(failed / len(rs))})"]
        summary["paths"] = {"revised": revised, "retried": retried, "failed": failed}

    dbs = sorted({r["db_id"] for rs in data.values() for r in rs})
    if len(dbs) > 1:
        L += ["", "## By database (strict accuracy)", "",
              "| Database | " + " | ".join(NAMES.get(n, n) for n in data) + " |", "|---|" + "---|" * len(data)]
        for db in dbs:
            cells = []
            for rs in data.values():
                sub = [r["strict"] for r in rs if r["db_id"] == db]
                cells.append(f"{pct(np.mean(sub))} (n={len(sub)})" if sub else "-")
            L.append(f"| {db} | " + " | ".join(cells) + " |")
    return "\n".join(L) + "\n", summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="bird_dev")
    a = ap.parse_args()
    md, summary = build(a.split)
    (RESULTS / f"REPORT_{a.split}.md").write_text(md, encoding="utf-8")
    (RESULTS / f"summary_{a.split}.json").write_text(json.dumps(summary, indent=1, default=float), encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
