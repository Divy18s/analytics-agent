# Analytics Agent: multi-agent SQL analyst

Ask questions about your data in plain English. Upload CSV files or a SQLite database; a team of
agents, orchestrated with **LangGraph**, writes SQL, checks it, runs it read-only, reviews the answer,
and asks you when it is unsure.

```
question ─► Schema agent ─► SQL agent ─► SQL guard ─► run (read-only) ─► Critic agent ─┬─ accept ─► answer
                               ▲             │              │                          ├─ revise ─► SQL agent
                               └─── error ───┴──── error ───┘                          └─ unsure ─► ask you
```

## What each part does
| Part | Type | Job |
|---|---|---|
| Schema agent | tool (+ LLM for very large schemas) | Describes tables, columns, sample values and how tables link. Uses the database's declared foreign keys; for CSV uploads it infers links and checks them on the data (one side unique, ≥90% of values match). BFS finds join paths. |
| SQL agent | LLM | Writes one SELECT query from the schema, the question, earlier turns of the conversation, and any feedback. |
| SQL guard | code | Parses the SQL (sqlglot) and allows only a single read-only SELECT on known tables. Accepts all 1,534 official BIRD/Spider answers; blocks writes, multiple statements, ATTACH/PRAGMA/COPY/INSTALL. |
| Run | code | Read-only SQLite connection, or DuckDB with file access switched off; 30 s time limit. Errors go back to the SQL agent (max 3 attempts). |
| Critic agent | code + LLM | Automatic checks (double counting after joins, measured on the data; empty/NULL results), then an LLM review: right columns, no unrequested filters, hint definitions used. Decides accept / revise / ask the user. |
| Human checkpoint | LangGraph `interrupt` | Pauses to ask a clarifying question or to get approval for a low-confidence answer, then resumes. |
| Report agent | LLM | Two-sentence insight; numbers are computed in pandas and passed in. |
| Memory | state | The last three question/SQL pairs are given to the SQL agent, so follow-up questions work. |

The earlier pandas version is kept as `app_classic.py` / `graph.py` and is evaluated as a baseline.

## Run
```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
# .env:  GROQ_API_KEY=...
.venv\Scripts\python.exe -X utf8 -m streamlit run app.py
.venv\Scripts\python.exe -m pytest -q
```

## Evaluation
Public benchmarks with expert-written questions and answers (CC BY-SA 4.0):
**BIRD Mini-Dev** (500 questions, 11 databases) and **Spider** dev (1,034 questions, 20 databases).
Development uses 3 BIRD databases; the final test uses the **8 other BIRD databases and Spider**, never
seen during development. Score = execution accuracy (same result rows as the official answer).
Rules, statistics and limitations: [benchmarks/EVAL_PROTOCOL.md](benchmarks/EVAL_PROTOCOL.md).

```powershell
.venv\Scripts\python.exe -m bench.queue dev      # development runs
.venv\Scripts\python.exe -m bench.queue test     # final test runs (once)
.venv\Scripts\python.exe -m bench.report --split bird_test
```

Results: see `results/benchmarks/REPORT_*.md` (filled in by the runs).

## Data sources
- BIRD: Li et al., *Can LLM Already Serve as a Database Interface?* NeurIPS 2023. https://bird-bench.github.io
- Spider: Yu et al., EMNLP 2018. https://yale-lily.github.io/spider
