# Release 1 Architecture — NL2SQL Local AI Database Analyst

Status: written before implementation (Phase 0 audit), updated as milestones land.
Repo audited at commit `f9cb433` (clean, `main` == `origin/main`).

## 1. What exists (audit of `f9cb433`)

| area | file | state |
|---|---|---|
| config (paths, model, seed, limits) | `src/nl2sql/config.py` | complete, read env `OLLAMA_URL`, `NL2SQL_MODEL` |
| Ollama adapter (think split, cache, token counts) | `src/nl2sql/llm.py` | complete; `think=True` default; sha256 prompt cache |
| parsing (SQL fence, JSON object, refusal) | `src/nl2sql/parsing.py` | complete |
| Spider + eval-set access, read-only connect | `src/nl2sql/evaldata.py` | complete; `connect_ro(db_id)` is Spider-only |
| catalog (stats, value dict, renderer, mentions) | `src/nl2sql/catalog.py` | complete; `build_catalog(db_id)` is Spider-only |
| linker (BM25, boosts, FK expansion, union catalog) | `src/nl2sql/linker.py` | complete |
| prompts (direct / plan / repair) | `src/nl2sql/prompts.py` | complete; no conversation context slot yet |
| executor (validate_sql, GuardedExecutor) | `src/nl2sql/executor.py` | complete; no SQLite authorizer yet, no path-based entrypoint |
| agent (link → generate → execute → repair, trace) | `src/nl2sql/agent.py` | complete; catalog/executor hardwired to Spider db_id |
| evaluator (multiset EX, labels, refusals) | `src/nl2sql/evaluator.py` | complete, do not touch semantics |
| scripts 00–11 | `scripts/` | complete; benchmark evidence in `results/` |
| frozen eval set | `data/eval/eval_set.json` | complete, must not change |
| tests | — | **none** |
| API / product layer | — | **none** |
| frontend | — | **none** |
| docs | — | **none** (README only) |

Decisions from the audit:

- **Stage 3 is implemented, not missing.** `agent.py` (link → prompt → generate →
  guarded execute → ≤2 repairs → trace), `executor.py`, `prompts.py`, JSONL
  traces and runners all exist and were exercised for 368 benchmark runs. The
  Release 1 work is to *extend* these, not re-implement them.
- **Three Spider-specific assumptions block reuse by the product:**
  1. `evaldata.connect_ro(db_id)` resolves `data/raw/spider/database/<db_id>/…`;
  2. `catalog.build_catalog(db_id)` and `catalog.load_catalog(db_id)` read the
     Spider paths / `data/catalog/`;
  3. `GuardedExecutor.run(db_id, sql)` resolves the same Spider path.
  Fix by *adding* path-based siblings (`connect_ro_file`, `build_catalog_conn`,
  `GuardedExecutor.run_path`) and keeping the `db_id` functions as wrappers, so
  scripts 00–11 keep byte-identical behaviour.
- **Research vs product separation.** Benchmark artefacts stay in
  `data/catalog/`, `data/cache/llm/`, `results/`. Product state goes to
  `data/app/` (user-database catalogs, traces, history) — gitignored, deletable.
- **Technical debt found:** (a) `Agent` reads its catalog/executor from Spider
  globals, so the product needs optional injected `catalog` / executor; (b) no
  progress callback in the agent — needed for honest UI stage indicators;
  (c) executor guard is keyword/regex-based only — Release 1 adds a SQLite
  authorizer + `PRAGMA query_only`; (d) `trace["rows_preview"]` is 3 rows only —
  the product needs the full returned rows, so `Agent.run` gets an opt-in
  `capture_rows`; (e) no tests of any kind; (f) `requirements.txt` is empty
  (stdlib only) — Release 1 adds a separate `requirements-app.txt`.

## 2. Target architecture

    Browser (React + TS + Vite; dark-first, light theme)
       │  fetch JSON + X-Requested-With: nl2sql-analyst
       ▼
    FastAPI app  (src/nl2sql/api/app.py, bound 127.0.0.1:8765)
       │  origin allowlist · loopback client check · pydantic request models
       ▼
    App services (src/nl2sql/app/)
       ├── db_manager.ConnectionManager ──► catalog_store (fingerprint cache)
       │        path validation → allowed roots → SQLite header → read-only URI
       ├── sessions.ConversationStore (in-memory, per conversation_id)
       ├── query_service.QueryService
       │        submit → thread → Agent.run(catalog=…, index=…,
       │        conversation_context=…, on_stage=…, capture_rows=True)
       │        cancel flag between stages · 600 ms polling from the UI
       ├── formatter (deterministic summary text; never invents data)
       ├── traces (data/app/traces/<query_id>.json; history.jsonl)
       └── reuse of the research engine unchanged:
            linker.rank_tables · catalog.render_schema · prompts · llm.OllamaClient
            executor.GuardedExecutor (now + authorizer) · agent.Agent

Data flow for one question:

    POST /api/query {question, conversation_id}
      → 202 {query_id}                       (job starts in a thread)
      → GET /api/query/{id} while running     (status + real stage)
      → terminal payload: answer {kind, summary, columns, rows, row_count,
        truncated}, sql {final, attempts[]}, meta {linked tables, scores,
        model, timings, tokens, query_id}, trace_ref
    Follow-up: the conversation turn (previous question + SQL + columns) is
    rendered into the prompt's "Conversation context" block; schema linking,
    generation, validation and execution are redone from scratch.
    The LLM never executes SQL; only GuardedExecutor does, read-only.

## 3. Component responsibilities & boundaries

| component | owns | must not |
|---|---|---|
| `db_manager` | path policy (allowed roots), file validation, fingerprint, connect/disconnect state, catalog lifecycle | write to the user DB, copy it, log full paths in errors |
| `catalog_store` | fingerprint → catalog JSON under `data/app/catalogs/` | use mtime alone; build a second catalog implementation |
| `sessions` | turn history per `conversation_id`, context text | store result rows, share across conversations |
| `query_service` | job records, stage state, cancellation, result assembly, formatter hook | import FastAPI, invent answers |
| `formatter` | deterministic 1–2 sentence summaries from actual rows | generate prose the data doesn't support |
| `traces` | `data/app/traces/*.json`, `data/app/history.jsonl`, delete-all | touch `results/` benchmark traces or the user DB |
| `api/app.py` | HTTP contracts, validation, CORS/origin/loopback/CSRF header, static frontend | contain SQL or prompts |
| `executor.GuardedExecutor` | validation + authorizer + timeout + row cap | be bypassed by any API parameter |
| frontend | rendering, polling, CSV client-side, copy buttons | talk to SQLite or Ollama directly |

## 4. Security boundaries

1. **Filesystem**: `ConnectRequest.path` is resolved (`Path.expanduser().resolve()`)
   and must fall under `NL2SQL_DB_ROOTS` (default: user home). Must be a regular
   file whose first 16 bytes are `SQLite format 3\0`. Errors return generic
   messages; the resolved absolute path is only shown to the user in
   `/api/database/status` (their own machine, their own app), never in logs.
2. **Database**: every connection is `file:<path>?mode=ro` with the UTF-8
   tolerant `text_factory`. The executor additionally installs a SQLite
   authorizer allowing only `SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`,
   `SQLITE_RECURSIVE`, and sets `PRAGMA query_only=ON`. Writes are impossible at
   the engine level even if validation were bypassed.
3. **SQL**: `validate_sql` (first token SELECT/WITH, single statement after
   scrubbing literals/comments, forbidden keyword scan) stays as layer 1;
   authorizer is layer 2; read-only URI is layer 3. A guarded write attempt is
   never repaired into something runnable.
4. **Model**: only the backend calls Ollama on localhost; responses cached by
   prompt hash; reasoning text is never shown as the answer.
5. **HTTP**: bind 127.0.0.1; loopback client check; CORS allowlist for the Vite
   dev origins; POST/DELETE require header `X-Requested-With: nl2sql-analyst`
   (forces preflight cross-origin and blocks form-based CSRF); pydantic length
   limits on question/path; history/trace deletion scoped to `data/app/` only.

## 5. Integration points (code that changes)

| file | change | compatibility |
|---|---|---|
| `evaldata.py` | add `connect_ro_file(path)`; `connect_ro(db_id)` delegates | additive |
| `catalog.py` | extract `build_catalog_conn(con, db_id)`; `build_catalog(db_id)` calls it | identical output |
| `executor.py` | add authorizer + `query_only`; add `run_path(path, sql)`; `run(db_id,…)` delegates | stricter security, same results |
| `prompts.py` | add optional `conversation_context` to `build_user_sql` | default None = old prompt |
| `agent.py` | add optional kwargs to `run`: `catalog`, `index`, `conversation_context`, `on_stage`, `capture_rows`; add `link_with` | old calls unchanged |
| new `src/nl2sql/app/*` | product services | additive |
| new `src/nl2sql/api/*` | FastAPI app | additive |
| new `frontend/` | React/Vite app | additive |
| new `tests/` | pytest suite | additive |
| `requirements-app.txt` | fastapi, uvicorn, pydantic, pytest, httpx | research stays stdlib-only |

## 6. Known limitations carried into Release 1

- Default model budget stays 1536 tokens (`NUM_PREDICT`), so ~44% of questions
  can end in an honest `no_sql` state; the UI reports this as a failure with
  the reason, and `NL2SQL_NUM_PREDICT` (env) can raise it to 4096 at 2–4×
  latency. The budget ladder fix is benchmark evidence, not silently applied.
- Cancellation takes effect at the next stage boundary; an in-flight Ollama
  HTTP request is not aborted mid-generation.
- Conversations and job records live in process memory; restarting the backend
  clears them (traces and the question history persist on disk).
- SQLite only; PostgreSQL/MySQL adapters are out of scope. The boundary is
  `ConnectionManager` + `PathGuardedExecutor`, so an adapter would slot in there.
- One active database connection at a time.
- Result rows are capped (default 2000, env `NL2SQL_MAX_ROWS`); truncation is
  explicit in the payload and UI.
