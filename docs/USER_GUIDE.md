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
