# User guide — NL2SQL: Local AI Database Analyst (Release 1)

A local app that lets you ask questions about a SQLite database in plain English.
It shows the SQL it generated, runs it read-only, and displays the real results.
Nothing leaves your machine: the model runs in Ollama and the database file stays
where it is.

## 1. Requirements

- macOS / Linux / Windows with Python 3.10+ (tested on 3.13).
- Python packages: `pip install -r requirements-app.txt`
  (fastapi, uvicorn, pydantic, pytest, httpx).
- Node.js 18+ and npm — only to build the frontend the first time.
- Ollama running locally with the model pulled:

      ollama serve
      ollama pull qwen3:4b

## 2. Start the application

From the repository root, one command:

    ./scripts/run_app.sh

It builds `frontend/dist` on the first run (npm install + vite build) and then
serves the app and the API on **http://127.0.0.1:8765**. Open that address in a
browser. Change the port with `NL2SQL_PORT=9000 ./scripts/run_app.sh`.

Development mode (hot reload), two terminals:

    # terminal 1 — backend
    PYTHONPATH=src python3 -m uvicorn nl2sql.api.app:app --host 127.0.0.1 --port 8765

    # terminal 2 — frontend (proxies /api to the backend)
    cd frontend && npm run dev          # http://localhost:5173

## 3. Connect a database

1. In the sidebar, type the path of a SQLite file, e.g.
   `/Users/you/data/company.db` (or a relative path; it resolves from the repo root/your home).
2. Press **Connect read-only**. The backend checks the path is inside the allowed
   folders (`NL2SQL_DB_ROOTS`, default: your home folder), that the file exists,
   starts with the SQLite header, and opens read-only. It then builds (or reuses
   from cache) the schema catalog.
3. On success the sidebar shows the database name, path, **Read-only** badge,
   table/column/row counts, and the table explorer. A fingerprint of the file is
   used, so if the database changes later, reconnecting rebuilds the catalog.

A demo database ships in the repo: `python3 examples/make_sample_db.py`, then
connect `examples/sample_company.db`.

Disconnect at any time; the source file is never modified or copied.

## 4. Ask questions

Type in the composer at the bottom and press **Enter** (Shift+Enter = new line).
While the local model works you see the real backend stage:

    Preparing question → Retrieving relevant schema → Generating SQL →
    Validating query safety → Running query → (Repairing SQL after an error) → done

Inference is local and slow (qwen3:4b ≈ 8–19 tokens/s; a simple question usually
takes 30–90 seconds on a laptop). **Cancel** stops the run at the next step
boundary — a model call already in flight is not interrupted mid-generation.
Only one question runs at a time; the composer prevents duplicate submissions.

## 5. Reading an answer card

- **Status chip** — Completed / Cannot answer / Failed / Cancelled.
- **Summary** — deterministic: built only from the rows that were returned
  (e.g. `COUNT(*): 8`, `1 row returned — name, total_salary`,
  `Query executed successfully and returned no rows.`). It never invents prose.
- **Result table** — the actual rows, scrollable; `NULL` cells are marked.
- **Truncation banner** — if the result hit the row cap (default 2000,
  `NL2SQL_MAX_ROWS`), the card says so; it never pretends the rows are complete.
- **Copy SQL / Copy result / Export CSV** — CSV is built in the browser from the
  returned rows; no database write is involved.
- **SQL panel** — the SQL that was actually executed, syntax-highlighted. If the
  first attempt failed and was repaired, **SQL attempts** lists each attempt with
  its error and error class (`missing_column`, `sql_syntax`, `timeout`, ...).
- **Execution details** — model, policy, linked tables with linker scores,
  timings, token counts, validation state, query id.

## 6. Follow-up questions

Ask a follow-up in the same conversation, e.g. *"How many rows are in orders?"*
then *"Now only the ones with status paid."* The previous successful SQL and
column names are added to the prompt as a **Conversation context** block and the
model is told to treat "those / that / only the ones" as a follow-up. The schema
is re-linked, the SQL is generated fresh, validated and executed again — the old
SQL is never executed again or edited in place.

**New conversation** (sidebar footer) clears the follow-up context without
deleting history. If a reference is genuinely ambiguous the model answers
`Cannot answer` instead of guessing.

## 7. History and traces

- Recent queries in the sidebar: question, status dot, time; click one to put
  the question back into the composer. Full history: `GET /api/history`.
- Every query gets a trace file `data/app/traces/<query_id>.json` with SQL,
  attempts, linked tables, timings, token counts and validation state. Full
  result rows and previews are **not** written to disk by default
  (`NL2SQL_PERSIST_ROWS=1` opts in).
- The trash button in the sidebar footer deletes local history and trace files
  after a confirmation. It never touches the database.

## 8. Configuration (environment variables)

| variable | default | meaning |
|---|---|---|
| `NL2SQL_APP_DATA` | `data/app` | where app catalogs, traces and history live |
| `NL2SQL_DB_ROOTS` | your home folder | `:`-separated folders the app may read databases from |
| `NL2SQL_MODEL` | `qwen3:4b` | Ollama model name |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama endpoint |
| `NL2SQL_NUM_PREDICT` | `1536` | reasoning + SQL token budget; raise to 4096 if you see frequent `no_sql` (2–4× slower) |
| `NL2SQL_MAX_ROWS` | `2000` | display row cap |
| `NL2SQL_QUERY_TIMEOUT_S` | `10` | per-query SQLite timeout |
| `NL2SQL_POLICY` | `direct` | `direct` (schema → SQL) or `plan` (JSON plan → SQL; measured worse in the benchmark) |
| `NL2SQL_PERSIST_ROWS` | `0` | `1` = keep full result rows in trace files |
| `NL2SQL_ACCESS_MODE` | `unrestricted` | default access mode for databases **without** a policy file: `unrestricted` (Release 1 compatibility) or `restricted` (deny everything until a policy file lists objects) |
| `NL2SQL_POLICY_DIR` | `<app_data>/policies` | folder holding per-database access policy files |

## 9. Troubleshooting

| symptom | cause / fix |
|---|---|
| "Ollama offline" pill | start Ollama (`ollama serve`); check `OLLAMA_URL` |
| "qwen3:4b not pulled" | `ollama pull qwen3:4b` (the app never downloads models itself) |
| "That path is outside the folders this app may read" | add the folder to `NL2SQL_DB_ROOTS` (colon-separated) |
| "not a SQLite database" | the file does not start with the SQLite header |
| Card says "did not return a SQL statement" (`no_sql`) | the 4B model ran out of reasoning budget; rephrase, or set `NL2SQL_NUM_PREDICT=4096` |
| Card says "Cannot answer" | the linked schema does not contain what the question needs |
| "The query failed inside the backend" | check the server terminal and the trace file; the message stays generic in the UI on purpose |
| Table truncated | add LIMIT/filters, aggregate, or raise `NL2SQL_MAX_ROWS` |

## 10. Known limitations (Release 1)

- SQLite only; one active database connection at a time.
- Conversation state and running jobs live in process memory — restarting the
  backend clears them (history and traces persist on disk).
- Cancel takes effect at the next stage boundary, not inside a running model call.
- No dedicated clarification dialogue: ambiguity yields SQL or `Cannot answer`.
- The default 1536-token budget makes the local model produce empty output on
  roughly 40% of Spider-dev-style questions — the honest status is `Failed /
  no_sql`. Raising `NL2SQL_NUM_PREDICT` to 4096 lifted the benchmark's execution
  accuracy from 46% to 83% at 2–4× the latency (see README benchmark section).
- `plan` policy is available but measured 19 points worse than `direct` at 2.2×
  the tokens on the benchmark; keep `direct`.

## 11. Views, fallback and the catalog cache (Release 1.1 M1)

- **SQLite views are discovered like tables** and shown in the sidebar/table
  explorer with a `view` tag (row count unknown). They are listed in the schema
  prompt as `VIEW name (read-only view; rows unknown)`, can be linked and queried
  read-only. Views are described from metadata only (no rows are scanned to
  count them) and broken views are skipped with a note in the catalog.
- **Linker fallback:** if a question shares no words with any table/column/value
  (e.g. "Which team has the highest payroll?"), the app no longer sends an empty
  schema. It deterministically picks up to 3 connected tables and records
  `meta.link_fallback = {"mode": "fallback", "reason": "no_lexical_match", ...}`
  in the answer metadata — never presented as a relevance match. If the database
  has no accessible tables/views at all, the answer is a distinct
  `no_schema_objects` ("cannot answer" chip) and no model call is made.
- **Catalog freshness:** the catalog cache key is now a WAL-aware content
  fingerprint — the whole database file plus the `-wal` file when present. Edits
  committed in WAL mode (before or after a checkpoint), checkpoints, file
  replacement and any byte change are detected; the catalog is rebuilt on the
  next connect. Reconnecting an unchanged database still reuses the cache.
  Cost: the entire file is hashed (≈64 ms for an 85 MB database, ≈0.07 ms for
  16 KB) — see `docs/RELEASE1_1_M1_IMPLEMENTATION_REPORT.md` §13 for numbers.
- The app checks the fingerprint before and after building a catalog and retries
  if a writer committed in between, so a cached catalog always belongs to the
  state it was built from. If the database keeps changing through every retry,
  connecting fails with a `catalog_unstable` error (503) and nothing is cached
  or activated — a previously connected database stays as it was. A commit that
  lands right after the final check is picked up on the next connect.
- **Fallback schema budget:** the 6,000-character limit is hard. A fallback
  candidate that would exceed it is skipped (never truncated or emitted as a
  malformed schema); if nothing fits, the answer is `no_schema_objects` with
  `meta.link_fallback.mode = "none"` and no model call is made.

## 12. Access policies — per-database table/column allow-list

By default (no policy file, `NL2SQL_ACCESS_MODE=unrestricted`) the app behaves
like Release 1: read-only access to every table. That mode is **compatibility,
not authorization** — it is reported as `access.mode = "unrestricted"`.

To restrict a database, create a policy file named after its `db_id` (shown in
the sidebar/`/api/database/status`, e.g. `sample_company_ab12cd`) inside the
policy folder (`data/app/policies/` by default):

    data/app/policies/<db_id>.json
    {
      "version": 1,
      "allowed_tables": {
        "departments": "*",
        "employees": ["id", "name", "role", "dept_id"]
      }
    }

- Tables/views not listed are invisible (schema, sidebar, linker, prompt) and
  cannot be queried. Columns not listed are hidden and reading them is denied —
  including through `SELECT *`, aliases, joins, subqueries, CTEs and views.
- `"*"` = all columns of that table. Column names must match the schema exactly;
  the policy is validated on every connect. Unknown tables/columns, bad JSON,
  wrong types or unknown keys → **connect fails with 422 `policy_invalid`** and
  the database is not connected (fail closed; the error names no tables/columns).
- Views are fail-closed: a view works only if the policy lists the view and its
  columns **and** all underlying tables/columns the view reads. If not, the
  query is blocked as a security rejection.
- `NL2SQL_ACCESS_MODE=restricted` with no policy file denies everything until a
  policy exists. Only `unrestricted` and `restricted` are accepted.
- `COUNT(*)` is allowed on allowed tables (row counts of allowed tables are not
  restricted).
- The policy applies per database path identity: other databases are unaffected;
  replacing the file at the same path keeps the policy (re-validated against the
  new schema).
- If a restricted query is refused, the answer shows the "Blocked (security)"
  chip and a generic message — restricted names never appear in errors.
- **Missing vs unreadable policy:** only a genuinely absent policy file uses the
  default mode (`unrestricted`, or deny-all when `NL2SQL_ACCESS_MODE=restricted`).
  An unreadable file, an inaccessible policy folder, a path that is a directory,
  a broken symlink or an I/O error fails the connection with `policy_invalid`
  (fail closed) — it never silently becomes unrestricted.
- **Restricted mode hides values:** the visible catalog, schema, sidebar, linker
  and prompts contain table/column names and structural metadata only. Sample
  rows, value dictionaries and derived statistics (distinct/null counts,
  ranges, dates) are removed for restricted databases — **including table row
  counts**: the visible catalog has `row_count = null` for every table and view,
  the schema prompt shows `rows unknown`, the database summary shows
  "rows unknown" (never a total, never 0), and the sidebar shows "rows unknown"
  instead of a count. Fallback candidate selection in restricted mode therefore
  uses deterministic name order (base tables before views) instead of row
  counts. The raw database and the raw catalog cache are not modified. Allowed
  columns can of course still be queried and their results (including a
  `COUNT(*)` you ask for) shown.
- **Policy edits** are read at connect time: changing the file takes effect on
  the next connect; the current connection keeps the policy it was opened with.
- **Access-mode indicator:** the connected database card always shows the mode
  — "Read-only · Unrestricted database access" (no allow-list configured;
  everything the app can see may be read) or "Read-only · Restricted access"
  (limited by the configured table/column policy). "Read-only" alone only means
  the database cannot be modified; it is not an allow-list. If policy loading
  fails, the connect shows the policy error and no access-mode/connected state.
  At narrow widths the note wraps below the database summary.

## 13. Security rejections

When the model proposes a write/DDL statement (`DELETE`, `UPDATE`, `INSERT`,
`CREATE`, `DROP`, `PRAGMA`, …), a multi-statement query, or a query touching
disallowed data, the run ends immediately with status **`security_rejection`**
(“Blocked (security)” chip):

- the statement is never executed and never sent back to the model for repair
  (exactly one model call is made);
- the attempted SQL and its error class (`permission`) are listed under the
  SQL attempts when the statement reached the validator;
- trace/history record `answer_type: security_rejection`; it never becomes
  follow-up context;
- ordinary SQLite errors (missing column, syntax, …) are still repaired as before.

## 14. Prompt-injection hardening (what it is and is not)

Database names and values are wrapped in `<database_schema>` tags with a system
instruction to treat them strictly as data; markup characters from the database
are escaped, control characters neutralised, long values are truncated. The
optional plan→SQL policy gets the same treatment for its generated plan: the
plan JSON is strictly validated/bounded and inserted only inside
`<query_plan>` tags as untrusted model output (malformed or oversized plans
fail safely as `plan_unparseable`). This **reduces** prompt-injection risk — it
does not eliminate it: a local 4B model can still be influenced by hostile
values or plans. The enforced boundary is the read-only SQL validator/authorizer
plus the access policy, not the prompt text. Research benchmark prompts are
unchanged.
