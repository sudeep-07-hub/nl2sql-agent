# Release 1 Implementation Plan — milestones & verification

Rules: one milestone = one coherent commit; every milestone ends with a
command whose real output is inspected; no push to GitHub (not authorised);
frozen eval data and benchmark semantics untouched.

| # | milestone | deliverable | verification (real command/output) |
|---|---|---|---|
| M0 | Audit + docs | `docs/RELEASE1_ARCHITECTURE.md`, this file | file exists; audit numbers match `git log`, `ls` |
| M1 | Engine extensions | `connect_ro_file`, `build_catalog_conn`, `GuardedExecutor.run_path` + authorizer + `query_only`, conversation-context slot, `Agent.run` kwargs, `capture_rows` | quick unit probes; then re-run `scripts/06_evaluate.py --policy direct --policy plan` and compare with `results/stage4_eval.json` (must be identical) |
| M2 | Product backend services | `src/nl2sql/app/{settings,db_manager,catalog_store,sessions,formatter,traces,query_service}.py` | `pytest tests/test_connection.py tests/test_query_service.py` |
| M3 | API | `src/nl2sql/api/app.py`, models, middleware, static mount | `pytest tests/test_api.py`; live `curl /api/health` |
| M4 | Frontend | `frontend/` (Vite React TS, CSS themes, lucide icons) | `npm install && npm run build` exit 0; served from backend `/` |
| M5 | Tests | unit + integration (mock LLM) + acceptance flow + research regression | `pytest -q` all green; one live Ollama run through the API |
| M6 | Docs + final audit | `README.md` update, `docs/USER_GUIDE.md`, `docs/SECURITY.md`, `docs/API.md`, README quickstart | docs exist; acceptance checklist walked; final report |

## M1 details (engine extensions, additive only)

1. `evaldata.connect_ro_file(path) -> sqlite3.Connection` — `file:<path>?mode=ro`,
   same `text_factory`; `connect_ro(db_id)` calls it.
2. `catalog.build_catalog_conn(con, db_id)` — body of today's `build_catalog`;
   `build_catalog(db_id)` opens `connect_ro` and calls it. Output dict identical.
3. `executor.GuardedExecutor`:
   - `_READ_ACTIONS = {SQLITE_SELECT, SQLITE_READ, SQLITE_FUNCTION, SQLITE_RECURSIVE}`;
     authorizer returns `SQLITE_OK` for these, `SQLITE_DENY` otherwise;
   - `con.execute("PRAGMA query_only = ON")` before running;
   - `run_path(db_file, sql)` = validation + `connect_ro_file` + the existing
     progress-handler timeout / fetchmany row cap; `run(db_id, sql)` resolves
     Spider path and calls `run_path`.
4. `prompts.build_user_sql(..., conversation_context=None)` — inserts a
   `### Conversation context (previous turns)` block after the schema; text
   instructs the model to treat "those / that / only the ones" as a follow-up
   to the last SQL and otherwise ignore the block.
5. `agent.Agent.run(item, policy="direct", *, catalog=None, index=None,
   conversation_context=None, on_stage=None, capture_rows=False)`:
   - `link_with(question, catalog, index)`; `link()` delegates;
   - `on_stage(stage, **info)` called at `retrieving_schema`, `planning`,
     `generating`, `validating`, `executing`, `repairing` (exceptions
     propagate → cancellation);
   - `capture_rows=True` puts `trace["result_rows"]` (JSON-safe) + `columns`
     into the trace on success.
   - all new args optional → scripts 04/05/06/11 unchanged.

Acceptance: `06_evaluate.py` reproduces `results/stage4_eval.json` numbers
(direct 83.0%, plan 64.0%, refusal 93.3% / 80.0%, labels identical).

## M2 details (product services)

- `settings.Settings` dataclass from env: `app_data_dir` (`NL2SQL_APP_DATA`,
  default `data/app`), `db_roots` (`NL2SQL_DB_ROOTS`, default `[~]`),
  `model`, `ollama_url`, `num_predict` (`NL2SQL_NUM_PREDICT`, default 1536),
  `max_rows` (`NL2SQL_MAX_ROWS`, default 2000), `timeout_s` (`NL2SQL_QUERY_TIMEOUT_S`,
  default 10), `policy` (fixed `direct` for Release 1), `version`.
- `db_manager.ConnectionManager`: `connect(path)`, `disconnect()`, `status()`,
  `schema()` (no sample rows / value dictionaries in the API response),
  `tables()`, `.current` (path, db_id, fingerprint, catalog, summary,
  connected_ts). Errors → `ValueError` subclasses with safe messages
  (`PathNotAllowed`, `NotSqlite`, `NotReadable`).
- `catalog_store`: `fingerprint(path)` = sha256 over file content (≤64 MB) or
  head+tail 4 MB + size; catalog JSON at `<app_data>/catalogs/<fp>.json`
  `{fingerprint, db_id, created_utc, catalog}`; `get_or_build`.
- `sessions.ConversationStore`: `context_text(conv_id)` renders last ≤2
  successful turns; `record_turn(conv_id, …)`; `reset(conv_id)`.
- `formatter.format_answer(trace, rows)` → `{kind, summary}` deterministic.
- `traces`: `write_trace(query_id, trace)` (strips rows by default, keeps
  preview 3 rows), `append_history(entry)`, `list_history(limit)`,
  `clear_all()`, `read_trace(query_id)`.
- `query_service.QueryService`: `submit(question, conversation_id, policy)` →
  `{query_id, status}`; `get(query_id)`; `cancel(query_id)`; thread runs
  `Agent.run` with injected catalog/index/executor, stage callback, capture
  rows; assembles payload; writes trace + history; cancellation checked at
  every stage boundary. Owns an in-memory `Runner` protocol (`client.chat`,
  `client.tags`) so tests inject a fake.

## M3 details (API)

`src/nl2sql/api/app.py`:
- `create_app(settings=None, client=None) -> FastAPI`; module `app = create_app()`.
- Routes: `GET /api/health`, `GET /api/status`, `GET /api/model/status`,
  `POST /api/database/connect`, `GET /api/database/status`,
  `POST /api/database/disconnect`, `GET /api/database/schema`,
  `GET /api/database/tables`, `POST /api/query` (202), `GET /api/query/{id}`,
  `POST /api/query/{id}/cancel`, `GET /api/history`, `DELETE /api/history`,
  `GET /api/traces/{query_id}`.
- Middleware: loopback client allow-list; Origin check vs allow-list
  (`http://localhost:5173`, `http://127.0.0.1:5173`, `http://localhost:4173`,
  `http://127.0.0.1:4173`, same-origin); POST/DELETE require
  `X-Requested-With: nl2sql-analyst`; CORS for the same origins; consistent
  error body `{"detail": {"code", "message"}}` via exception handlers.
- Static: if `frontend/dist` exists, mount `StaticFiles(html=True)` at `/`
  after API routes.

## M4 details (frontend)

React 18 + TypeScript + Vite 6, plain CSS with CSS variables (dark default +
light toggle), `lucide-react` icons, no state library. Components:
`Sidebar` (brand, model pill, connection card, table explorer, recent queries,
footer: new conversation, theme, clear history), `ConnectionPanel`,
`TableExplorer`, `Workspace` (empty state / conversation thread),
`AnswerCard` (status, summary, table, actions, SQL panel, details, attempts),
`SqlBlock` (lightweight highlighter), `Composer` (textarea, send, cancel),
`StageIndicator`. `api.ts` fetch wrapper adds the CSRF header; polling at
600 ms; CSV built in-browser from returned rows.

## M5 details (tests)

`tests/` with `pytest` + FastAPI `TestClient`; `conftest.py` sets
`NL2SQL_APP_DATA`/`NL2SQL_DB_ROOTS` to tmp dirs and builds a temp SQLite DB.
`FakeLLM` queue: each `chat` pops the next canned response (records messages).
Suites: connection, executor security (validate + authorizer + timeout + cap),
catalog store invalidation, prompts/agent (direct, repair, cannot_answer,
no_sql, conversation context, capture_rows, stage events), query service, API
(contracts, CSRF/origin, 404s), acceptance flow (connect → schema → ask →
poll → follow-up → history → trace → clear), research regression (frozen eval
set counts, catalog JSON identical for a Spider DB, `11_demo.py` cached run,
evaluator on saved traces == results/stage4_eval.json). Live Ollama test is
marked `@pytest.mark.live` and skipped unless `NL2SQL_LIVE=1`.

## M6 details (docs)

README: Release 1 section + quickstart (`./scripts/run_app.sh`), architecture
doc links; `docs/USER_GUIDE.md`; `docs/SECURITY.md`; `docs/API.md`; final
report in chat (audit, files, reused modules, deps, workflow, security, tests,
regression, limitations, startup, git log).

## Verification log (filled as milestones land)

- **M0** audit + docs. `docs/RELEASE1_ARCHITECTURE.md`, `docs/RELEASE1_IMPLEMENTATION_PLAN.md`;
  audit found Stage 3 implemented (agent/executor/prompts + 368 benchmark traces) and listed the
  Spider-specific assumptions to generalise. Commit `b2e3d20`.
- **M1** engine extensions (additive). Probe output: catalog builder byte-identical for
  `concert_singer`; authorizer blocks INSERT/UPDATE/DELETE/CREATE/PRAGMA on a raw read-only
  connection; `run_path` row cap (2 of 5, truncated) and timeout (`interrupted`) verified;
  `SELECT 1; DROP` / `WITH … DELETE` blocked by `validate_sql`. Regression: re-ran
  `scripts/06_evaluate.py --policy direct --policy plan` → `results/stage4_eval.json`
  **byte-identical** to the pre-change file (direct 83.0%, plan 64.0%, refusal 93.3% / 80.0%);
  `scripts/11_demo.py --id q011` still answers from cache. Commit `2e5b0ac`.
- **M2–M3** product backend + API. `pytest` → 80 passed, 1 warning (Starlette httpx
  deprecation notice only). Live checks against the running server: `/api/health` ok,
  `/api/model/status` `ollama_reachable:true, model_available:true`, `/` served the built
  frontend (title "NL2SQL — Local AI Database Analyst"), connect on
  `examples/sample_company.db` → `connected:true, read_only:true`, 3 tables / 16 cols / 20
  rows, `GET /api/database/schema` listed departments(3), employees(7), orders(6) columns.
- **M4** frontend. `npm run build` → `tsc --noEmit` clean, vite 6.4.6 built
  `dist/index.html` + `assets/index-*.js` (175 kB, 56 kB gzip) + CSS (12 kB). Browser checks:
  UI at 1440×900 shows sidebar (model pill `qwen3:4b ready`, DB card with Read-only badge,
  table explorer, recent queries), workspace, composer. Typed a question in the real UI,
  clicked Ask: card showed `Completed`, table `Engineering | 328000`, SQL panel
  `SELECT departments.name, SUM(employees.salary) … LIMIT 1`, actions (Copy SQL / Copy result /
  Export CSV / Execution details). A narrow 750 px viewport switched to the stacked responsive
  layout as designed.
- **M5** live model through the API: `POST /api/query` "How many employees are there?" with real
  Ollama `qwen3:4b` → polled `running/generating` → `completed` in 60.1 s, 335 completion
  tokens, SQL `SELECT COUNT(*) FROM employees`, answer `COUNT(*): 8`, linked tables
  `employees, departments, orders`. Follow-up/repair/no_sql/cancel paths are covered by the
  scripted-LLM tests (`tests/test_query_service.py`, `tests/test_agent_prompts.py`).
- **M6** docs + final audit. README Release 1 section, `docs/USER_GUIDE.md`,
  `docs/SECURITY.md`, `docs/API.md`; acceptance checklist walked below.

### Release 1 acceptance checklist (see final report in chat for the full list)

Core: launches (run_app.sh) ✓ · frontend↔backend ✓ (same-origin + Vite proxy) · connect ✓ ·
validation ✓ · catalog ✓ · linker integrated ✓ · NL questions ✓ · LLM adapter ✓ (real Ollama) ·
schema-context SQL ✓ · validation ✓ · read-only execution ✓ · repair ✓ (tests) ·
unanswerable state ✓ · accurate results ✓ · SQL inspect/copy ✓ · follow-up context ✓ ·
history ✓ · traces ✓ · CSV export ✓ (UI, client-side from returned rows).
Security: source DB never opened for writes ✓ (mode=ro + query_only + authorizer + tests) ·
writes blocked at DB level ✓ · no arbitrary SQL execution endpoint ✓ · timeout ✓ · row limits ✓ ·
local API protections ✓ (loopback, origin, CSRF header) · results not persisted by default ✓.
Quality: 80 tests pass ✓ · research regression byte-identical ✓ · CLI scripts unchanged ✓ ·
docs complete ✓ · no mock in the app ✓ (fake LLM exists only in tests).
