# nl2sql-agent

Two layers on one engine, local only (Ollama `qwen3:4b`, no cloud API):

- **Release 1 product — NL2SQL: Local AI Database Analyst.** A FastAPI + React app
  that connects a SQLite file from your own machine read-only, answers questions
  in plain English, shows the SQL that ran and the real rows, keeps conversation
  context for follow-ups, and exposes execution traces. Start with `./scripts/run_app.sh`.
- **Research engine (Stages 0–5).** An eval-gated text-to-SQL agent measured on
  Spider 1.0 dev: frozen eval set → schema catalog → schema linker → guarded
  execution with repair → result-set evaluator → 368 traced runs. Its numbers are
  below and are unchanged by Release 1.

## Release 1 — Local AI Database Analyst

    pip install -r requirements-app.txt        # fastapi, uvicorn, pydantic (+ pytest, httpx)
    ollama serve & ollama pull qwen3:4b        # local model
    python3 examples/make_sample_db.py         # optional demo database
    ./scripts/run_app.sh                       # builds the frontend if needed → http://127.0.0.1:8765

What it does: connect a local SQLite file read-only (allowed-roots path policy,
SQLite header check, content fingerprint for the catalog cache) → schema catalog →
BM25 + FK schema linker → local qwen3:4b writes SQL → guarded executor (read-only
URI, SELECT/WITH only, SQLite authorizer + `query_only`, row cap, timeout, ≤2
repairs) → deterministic answer summary + result table + syntax-highlighted SQL +
attempts/error classes + timings → trace file and question history under
`data/app/`. Follow-ups carry the previous SQL/columns as prompt context; the LLM
never executes SQL. Cancellation, honest stage progress, CSV export, copy SQL and
row limits are in the UI.

Docs: [User guide](docs/USER_GUIDE.md) · [Security](docs/SECURITY.md) ·
[API](docs/API.md) · [Architecture](docs/RELEASE1_ARCHITECTURE.md) ·
[Implementation plan + verification log](docs/RELEASE1_IMPLEMENTATION_PLAN.md)

### Release 1.1 — Milestone 1 (database correctness & security foundations)

Implemented on top of Release 1 (228 tests pass; research evidence unchanged):

- SQLite **views** are discovered, rendered, linked and queryable read-only.
- **Linker fallback**: zero-match questions get a deterministic candidate set
  (recorded in `meta.link_fallback`) instead of an empty schema; empty/denied
  databases return an explicit `no_schema_objects` answer.
- **WAL-aware catalog fingerprint**: the whole database file + `-wal` file are
  hashed; committed WAL writes, checkpoints and file replacement invalidate the
  cached catalog. Catalog builds run inside one read snapshot and are cached only
  when the fingerprint is stable across the build.
- **Security rejections are terminal**: writes/DDL/multi-statement/permission
  violations end as status `security_rejection` with no repair model call.
- **Per-database table/column allow-list** policy (`data/app/policies/<db_id>.json`,
  `NL2SQL_ACCESS_MODE`, `NL2SQL_POLICY_DIR`), enforced in the visible schema, the
  SQLite authorizer (aliases, joins, subqueries, views) and API responses;
  malformed policies fail closed (`422 policy_invalid`). In restricted mode the
  visible catalog, API and prompts expose no data-derived values, statistics or
  table row counts (row counts are unknown — never 0); the sidebar shows
  "rows unknown" and the access mode.
- **Prompt-injection hardening** for product prompts: escaped, delimited
  `<database_schema>` / `<conversation_context>` blocks, a system guard rule and
  bounded/neutralised values (mitigation only — executor remains the boundary).

Docs: [1.1 architecture](docs/RELEASE1_1_ARCHITECTURE.md) ·
[M1 implementation report](docs/RELEASE1_1_M1_IMPLEMENTATION_REPORT.md) ·
[M1 correction report](docs/RELEASE1_1_M1_CORRECTION_REPORT.md) ·
[M1 final privacy correction](docs/RELEASE1_1_M1_FINAL_PRIVACY_CORRECTION_REPORT.md) ·
[1.1 baseline audit](docs/RELEASE1_1_BASELINE_AUDIT.md) ·
[1.1 plan](docs/RELEASE1_1_IMPLEMENTATION_PLAN.md)

Tests: `python3 -m pytest` → 228 tests (unit, integration with a scripted fake
LLM, API guards, acceptance journey, research regression, plus M1 views /
fallback / WAL fingerprint / catalog stability / security-rejection /
prompt-guard / plan-guard / policy / restricted-privacy suites). Two live checks were
run against real Ollama `qwen3:4b` through the API and the browser UI (see the
verification log).

## Headline results (research engine — unchanged)

Frozen eval set: 100 answerable dev questions (20 DBs, 39 easy / 41 medium /
20 hard by a structural complexity proxy) + 15 hand-written unanswerable
questions. Metric is execution accuracy (EX): the candidate's result set must
equal the gold result set.

| policy  | budget mode          | EX (100 answerable) | refusal (15 unanswerable) | overall (115) |
|---------|----------------------|---------------------|---------------------------|---------------|
| direct  | strict (1536 tokens) | 46/100 = 46.0%      | 14/15 = 93.3%             | 52.2%         |
| direct  | with 4096 retry      | **83/100 = 83.0%**  | **14/15 = 93.3%**         | **84.4%**     |
| plan    | strict (1536 tokens) | 20/100 = 20.0%      | 6/15 = 40.0%              | 22.6%         |
| plan    | with 4096 retry      | 64/100 = 64.0%      | 12/15 = 80.0%             | 66.1%         |

With the retry pass, direct by complexity bucket: easy 36/39 = 92.3%,
medium 35/41 = 85.4%, hard 12/20 = 60.0%.

Cost at the same protocol: direct 197,833 completion tokens, mean 144 s model
time per item; plan 427,817 tokens, mean 273 s. The plan→JSON→SQL decomposition
costs 2.2× the tokens and is 19 points worse. It stays as a switchable policy
and is reported as a negative result, not as the default.

## How it works

    question ──► schema linker ──► rendered schema (catalog) ──► qwen3:4b ──► SQL
                  BM25 + values          top-3 tables,                   │
                  + names + FK           types, values, FKs              ▼
                                                              guarded executor
                                                       read-only · SELECT/WITH ·
                                                       single stmt · row cap · timeout
                                                                  │
                                                    error ──► repair (≤2 attempts)
                                                                  │
                                                                  ▼
                                                  evaluator: result-set EX,
                                                  refusal scoring, failure labels

1. **Eval set** (`scripts/00_prepare_eval_set.py`): 100 answerable questions,
   5 per DB (one DB is short in Spider dev → top-up from others, asserted
   total = 100), 15 unanswerable questions, every gold SQL executed once at
   freeze time. Spider dev ships no hardness label, so `complexity` is a
   structural proxy from the gold SQL (nested SELECT / set-op / HAVING → hard;
   join / aggregate / GROUP BY → medium; else easy).
2. **Catalog** (`src/nl2sql/catalog.py`, `scripts/02_build_catalog.py`): per
   table row count; columns with type / notnull / PK / FK target / distinct /
   nulls / numeric min–max / date-format detection / low-cardinality value
   dictionary (≤40 distinct) / 3 sample rows; FK join graph; `sqlite_%` tables
   skipped. Across the 20 eval DBs: 80 tables, 439 columns, 64 FK edges,
   3,480 value entries; rendered schema 0.7–8.2k chars.
   `render_schema` keeps prompts small: numbers as ranges (never enumerated
   ids/years), text values capped at 20, PK values never listed.
3. **Value dictionary** (`find_value_mentions`): exact 1–3-word spans plus
   fuzzy matches (difflib ≥ 0.88); fuzzy hits that only wrap an exact hit are
   dropped. 25/100 questions contain at least one literal that matches a
   stored value — that is why this module exists.
4. **Schema linker** (`src/nl2sql/linker.py`, `scripts/03_linker_eval.py`):
   BM25 (k1 1.5, b 0.75) over table-name + column-name tokens, boosts for an
   exact table-name phrase (+3) and value mentions (+2 per column), FK
   neighbour expansion at 0.4 × seed score from the top-2 seeds.
5. **Generator + executor** (`agent.py`, `executor.py`, `prompts.py`):
   `direct` = schema + question → SQL; `plan` = schema + question → JSON plan →
   SQL. Executor enforces read-only opens, SELECT/WITH only, single statement,
   forbidden-keyword scan, 5,000-row cap, 5 s timeout. On a SQLite error the
   error text and the attempted SQL go back to the model for up to 2 repairs.
6. **Evaluator** (`evaluator.py`, `scripts/06_evaluate.py`): result sets as
   multisets unless the gold SQL has ORDER BY; values canonicalised within a
   row (column order ignored); numbers and numeric-looking strings compared
   within 1e-3; strings case-insensitive after strip; NULL = NULL only.
   Refusal is correct only on unanswerable items. One primary label per miss.

## Results in detail

Schema linking (full recall@k = every gold table inside the top-k):

| variant (per-DB, 100 questions) | full@1 | full@3 | full@5 | partial@3 |
|---|---|---|---|---|
| bm25 | 64.0% | 93.0% | 95.0% | 96.8% |
| bm25 + value + name | 64.0% | 97.0% | 97.0% | 98.5% |
| full (+ FK expansion) | 64.0% | 100.0% | 100.0% | 100.0% |

Small schemas flatter that number (Spider dev DBs average 4 tables). On the
three DBs with more than 5 tables (car_1 6, dog_kennels 8,
student_transcripts_tracking 11; 15 questions): bm25 full@3 86.7% →
bm25+value+name 100%.

Union-schema stress test: one synthetic schema holding all tables of all 166
Spider DBs (873 tables), BM25 + name boost, db_id removed from the scoring
document: full@1 55.0%, full@3 79.0%, full@5 83.0%, full@10 87.0%,
partial@3 86.8% — analytic random baseline full@3 0.2%.

Budget ladder (the failure that dominated everything):

- At 1536 `num_predict`, qwen3:4b spends the whole budget reasoning and emits
  empty content: 51/115 direct items and 78/115 plan items ended
  `done_reason=length` with no SQL. Strict numbers measure the budget, not the
  model.
- Retry only the failed ids at 4096: direct 43/51 converted to SQL (EX 46.0 →
  83.0%); plan 87 retried (EX 20.0 → 64.0%).
- `think: "low"` did not shorten the reasoning. A handful of questions spiral
  past 4096 tokens (direct still has 7 no_sql).
- The retry is cached and resumable: 51 direct retries ~3–4 h of model time,
  87 plan retries ~8 h wall mostly because the machine slept.

Error analysis — direct with-retry, 17 answerable misses (manual reading):

- 7 `no_sql`: budget spirals on convoluted questions (q008, q013, q040, q043,
  q072, q077, q086).
- 3 gold contradictions: q001 asks for result but the gold SQL omits it, q009
  asks 8 cylinders but gold filters `Cylinders = 4`, q028 asks dogs that have
  received treatment while gold returns the `NOT IN` set.
- 4 ambiguous phrasings + 1 context-dependent question: q002 ("most total
  injuries" → gold orders by `count(*)`), q055 (sort direction + extra
  COUNT column), q067 (UNION vs `IN`), q092 ("less than any" → gold uses
  `max`), q069 ("belonging to that code" with no antecedent).
- 2 genuine model errors: q080 picks `series_name` as the channel, q094 adds
  an unrequested `IsOfficial` filter and drops `DISTINCT`.
- Unanswerable set: 14/15 refused; u013 (poker bracelet) got fabricated SQL.

So roughly half the misses look like evaluation-set noise rather than agent
errors. 1/115 items needed an execution repair and the repair succeeded.

## Reproduce

Requires Ollama with `qwen3:4b` at localhost:11434, Python 3 (stdlib only),
Kaggle CLI with credentials, ~900 MB disk.

    kaggle datasets download -d jeromeblanchet/yale-universitys-spider-10-nlp-dataset \
      -p data/raw --unzip                # Spider 1.0 (875 MB)
    python3 scripts/00_prepare_eval_set.py          # frozen eval set
    python3 scripts/02_build_catalog.py             # catalogs (data/catalog/*.json)
    python3 scripts/03_linker_eval.py               # recall@k ablation + union test
    python3 scripts/04_smoke_agent.py               # guardrails + 3-item smoke
    python3 scripts/05_run_agent.py --policy direct # 115 items → results/traces/direct.jsonl
    python3 scripts/05_run_agent.py --policy direct --num-predict 4096 \
        --select-no-sql-from results/traces/direct.jsonl \
        --out results/traces/direct_retry.jsonl     # budget-ladder retry
    python3 scripts/05_run_agent.py --policy plan   # second policy
    python3 scripts/06_evaluate.py --policy direct --policy plan
    python3 scripts/09_stage5_report.py             # experiments table + misses

Model calls are cached by sha256 of the full request in `data/cache/llm/` and
traces are appended per item, so every run resumes where it stopped.
`scripts/07_trace_stats.py` prints answer-type and done_reason distributions;
`scripts/08_drop_trace_errors.py` removes a timed-out trace line so the resume
logic re-runs it; `python3 scripts/11_demo.py` runs one question end to end
(default: cached eval item q011; pass `--db`/`--question` for a new one).

## Repository layout

    src/nl2sql/config.py      paths, seed, model options
    src/nl2sql/llm.py         Ollama chat adapter: deterministic options, prompt-hash cache
    src/nl2sql/parsing.py     SQL fence extraction, JSON object extraction, refusal detection
    src/nl2sql/evaldata.py    eval-set loader, read-only DB connection (UTF-8 tolerant)
    src/nl2sql/catalog.py     schema catalog, value dictionary, schema renderer
    src/nl2sql/linker.py      BM25 + boosts + FK expansion, gold-table extraction, union catalog
    src/nl2sql/prompts.py     direct / plan / repair prompts
    src/nl2sql/executor.py    GuardedExecutor + validate_sql
    src/nl2sql/agent.py       link → generate → execute → repair, trace dict
    src/nl2sql/evaluator.py   result-set EX, refusal scoring, failure labels
    scripts/00..06            stage pipeline (eval set, smoke, catalog, linker eval, agent, evaluate)
    scripts/07..11            diagnostics, stage-5 report, demo
    scripts/run_app.sh        Release 1 launcher: build frontend if needed, serve app + API on 127.0.0.1:8765
    data/eval/eval_set.json   frozen eval set (committed)
    results/                  stage reports + traces (committed; the evidence)

    Release 1 additions:

    src/nl2sql/app/           settings, db_manager (path policy, read-only), catalog_store (fingerprint cache),
                              sessions (follow-up context), formatter (deterministic summary),
                              traces (data/app), error_class, query_service (job + stages + cancel)
    src/nl2sql/api/app.py     FastAPI app: routes, CSRF/origin/loopback guards, static frontend mount
    frontend/                 React 18 + TypeScript + Vite 6, plain CSS (dark/light), lucide-react icons
    tests/                    pytest: connection, security, agent/prompts, query service, API, acceptance, regression
    examples/                 make_sample_db.py + sample_company.db (demo data)
    docs/                     USER_GUIDE, SECURITY, API, RELEASE1_ARCHITECTURE, RELEASE1_IMPLEMENTATION_PLAN
    data/app/                 runtime app state (gitignored): catalogs, traces, history.jsonl

## Limitations (read these before quoting the numbers)

- **Gold noise.** Spider 1.0 dev has defective gold SQL (q001, q009, q028
  above) and ambiguous questions; EX marks a per-question-correct answer wrong
  when the gold is wrong. No filtering was applied to the frozen set — the
  manual reading is in `results/stage5_experiments.md`.
- **EX is slightly lenient** relative to the official script: values are
  canonicalised within a row (column order ignored), strings compared
  case-insensitively, numeric tolerance 1e-3. It is stricter in one way: an
  extra column in the answer counts as a miss (q001, q055).
- **Strict numbers are a budget statement.** 46.0% (direct) / 20.0% (plan) at
  1536 tokens are dominated by empty `done_reason=length` outputs, not wrong
  SQL; always quote strict and with-retry together.
- **Single model, single seed, one run.** Temperature 0 and a fixed seed make
  reruns reproducible from cache, but there is no variance estimate.
- **The union-schema test is synthetic** (873 tables, no value dictionary or
  stats in the index, table names unique across DBs) — it measures retrieval
  scaling, not full-agent accuracy at that size.
- **Small effects sample.** The >5-table linker subset is 15 questions.
- **Retry cost is real.** The 4096 retry adds ~2–4× wall time per failed item;
  the 7 remaining no_sql items need more than 4096 tokens or a different
  approach.
- Untested: adversarial inputs against the executor; the guardrail scan is
  regex + keyword based, not a SQL parser.

## Résumé bullets

- Built an eval-gated text-to-SQL agent over SQLite (Spider 1.0 dev, 100
  questions + 15 unanswerable): schema catalog with value dictionaries, a
  BM25 + FK-expansion schema linker, a guarded read-only executor with a repair
  loop, and a result-set evaluator with a failure taxonomy — **83.0% execution
  accuracy, 93.3% refusal on unanswerable questions** (local `qwen3:4b`,
  +37 points over the fixed-budget baseline of 46.0%).
- Designed schema linking with value-mention and foreign-key signals: full
  recall@3 **93% → 100%** on 20 DBs and **79% at full@3 on an 873-table union
  schema** (random 0.2%), with per-signal ablations.
- Ran a budget-matched A/B of plan-then-SQL decomposition: the JSON-plan
  policy scored **64.0% vs 83.0% direct at 2.2× completion tokens**, so it was
  rejected and documented as a negative result instead of shipped.
- Diagnosed a local-model failure mode (reasoning-token exhaustion → empty
  output on 51/115 items) with a budget ladder (1536 → 4096 retry) that lifted
  execution accuracy 46.0% → 83.0%, and built resumable JSONL tracing plus a
  prompt-hash cache (368 evaluated runs).

## Attribution

Spider 1.0 (Yu et al., 2018), CC BY-SA 4.0, https://yale-lily.github.io/spider
