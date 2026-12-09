# Evaluation protocol: SQL multi-agent upgrade

Fixed on 2026-12-09, **before** the new agent was run on the benchmark (only a 3-question smoke test
on dev had been run). Changes go in the change log at the bottom, before any test run.

## Benchmarks (public, expert-written, CC BY-SA 4.0)
| Set | Questions | Databases | Use |
|---|---|---|---|
| BIRD Mini-Dev (2026 corrected release, sha256 926af2a0...) dev split | 119 | student_club, superhero, toxicology | development |
| BIRD Mini-Dev test split | 381 | the other 8 databases | final test, once |
| Spider dev (sample, stratified by database, seed 20261209) | 301 | all 20 | final test, once (second benchmark) |

Splits are by **database**: test databases are never used during development.
Frozen in `benchmarks/splits.json` (checksum 19186b791bb6c998).
All 1,534 official answer queries run without error on the databases.

## Systems
| ID | System | Dev | Test |
|---|---|---|---|
| B0 | Single LLM call writes SQL from the schema (standard text-to-SQL baseline) | yes | yes |
| B1 | Original analytics agent (pandas plan → code → exec), unchanged logic | yes | no (≈5 calls/question; too costly on the free API tier) |
| S | New multi-agent system (LangGraph): schema, SQL, guard, execute, critic, approval | yes | yes |
| S-noCritic | S without the LLM Critic (automatic checks only) | yes | yes |

All systems: `openai/gpt-oss-120b` on Groq, temperature 0, reasoning effort low, max 2,048 output tokens.
BIRD questions are given with their official hint ("evidence"), as in the standard BIRD setting.

## Metrics
- **Primary: execution accuracy (strict)**: the answer's set of rows equals the official answer's (BIRD's metric).
- Secondary: lenient accuracy (extra columns allowed); accuracy by database and difficulty;
  LLM calls, tokens and time per question.
- **Human on the loop:** share of answers S flags for human review (`needs_human`), and accuracy of
  auto-accepted vs flagged answers.

## Statistics
- 95% CIs by bootstrap over questions (2,000 resamples). Per-database tables instead of a
  database-level bootstrap (only 3 / 8 / 20 databases).
- Paired comparisons on the same questions: exact McNemar test + paired bootstrap CI of the difference.
- Primary hypotheses, Holm-corrected together: S vs B0 on BIRD-test; S vs B0 on Spider-test;
  S vs S-noCritic on BIRD-test; S vs S-noCritic on Spider-test.
  A difference is called significant only if the CI excludes 0 and the Holm-adjusted p < 0.05.

## Rules
- Prompts may be changed only after looking at **dev** results; every change is logged below.
- Test splits run once per system (`--final`, lock file with git commit).
- **One run per system** (budget: the free tier allows 1,000 requests/day and 8,000 tokens/minute).
  Run-to-run variation is therefore not measured; temperature 0 limits it. This is a stated limitation.

## Change log
- 2026-12-09: initial version.
- 2026-12-09 (before any S run on dev): double-counting check now fires only when every column inside the
  aggregate comes from the "one" side of the join (found a false alarm on SUM(price * quantity) while
  testing the app on the original CSVs, which are not part of any split).
- 2026-12-09 (budget; before any test run, after 77 dev questions of B0 only): no paid API key, so the
  final test is a **smaller held-out sample** drawn from the frozen test splits, stratified by database
  with a fixed seed (`make_small_splits`, checksum 554795776bbf08a4):
  - `bird_test_small`: 100 BIRD questions from the 8 test databases. Systems: S, B0, S-noCritic.
  - `spider_test_small`: 56 Spider questions from all 20 databases. Systems: S, B0.
  Dev check of S limited to the first 40 dev questions. B1 (old agent) on dev only, as budget allows.
  Primary hypotheses become: S vs B0 on bird_test_small; S vs B0 on spider_test_small;
  S vs S-noCritic on bird_test_small (Holm over these 3).
  Expected precision with ~100 questions: 95% CI about +/-10 points on accuracy; differences smaller
  than about 10 points may not be significant, and will be reported as such.
