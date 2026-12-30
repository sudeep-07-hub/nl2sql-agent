# Security notes — NL2SQL: Local AI Database Analyst (Release 1)

Scope: a single-user, localhost-only application. The threat model is "the model
or a web page should not be able to write to my database, read outside its allowed
folders, or drive arbitrary execution", not "defend against other users of the
same account" (any local process running as you can read your files anyway).

## 1. What is protected

- The user's SQLite database (must never be opened for writing or modified).
- The filesystem outside `NL2SQL_DB_ROOTS` (default: the user's home folder).
- The HTTP API from arbitrary web origins and non-local clients.
- The LLM: it never executes SQL. Only the guarded executor touches SQLite.
- Result data: full rows are shown to the user but not persisted to traces by default.

## 2. Defence layers

### Filesystem / connection (`src/nl2sql/app/db_manager.py`)
1. `ConnectRequest.path` is expanded and resolved (`Path.resolve()`), so `..`
   and symlinks are resolved before the check.
2. The resolved path must be the root itself or inside one of `settings.db_roots`
   (env `NL2SQL_DB_ROOTS`; default `[Path.home()]`). Otherwise 403 `path_not_allowed`.
3. Must exist, be a regular file (not a directory), be readable.
4. First 16 bytes must equal `b"SQLite format 3\x00"`; else 422 `not_sqlite`.
5. A probe query (`SELECT count(*) FROM sqlite_master`) on a read-only connection
   confirms SQLite can open it.
6. Connections use `sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)`
   (URI percent-encoding, read-only mode). The file is never copied.
7. Error bodies never include the absolute path or raw exception text.

### SQL execution (`src/nl2sql/executor.py`)
Three independent layers — if one were bypassed the others still hold:

1. **`validate_sql`** — after scrubbing string literals, quoted identifiers and
   comments: the first token must be `SELECT` or `WITH`; the statement must be a
   single statement (no `;` inside); a keyword scan rejects INSERT/UPDATE/DELETE/
   DROP/ALTER/CREATE/REPLACE/ATTACH/DETACH/PRAGMA/VACUUM/REINDEX/ANALYZE/
   BEGIN/COMMIT/ROLLBACK/SAVEPOINT/RELEASE anywhere outside literals. A `WITH …
   DELETE` is caught here.
2. **SQLite authorizer** — `read_only_authorizer` returns `SQLITE_OK` only for
   `SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`, `SQLITE_RECURSIVE`; every
   other action (INSERT/UPDATE/DELETE/CREATE/PRAGMA/TRANSACTION/…) returns
   `SQLITE_DENY`. This is enforced by SQLite itself at prepare/step time.
3. **Read-only URI + `PRAGMA query_only=ON`** — the engine refuses writes with
   "attempt to write a readonly database" even without the authorizer.

Limits: `fetchmany(max_rows + 1)` → `truncated` flag (research 5000 rows, app
2000, env `NL2SQL_MAX_ROWS`); wall-clock timeout via `set_progress_handler`
(research 5 s, app 10 s, env `NL2SQL_QUERY_TIMEOUT_S`) → "interrupted".
Python's `sqlite3` does not enable `load_extension` by default; `enable_load_extension`
is never called.

### Repair loop (`src/nl2sql/agent.py`)
- At most 2 repair attempts; feedback is the SQLite error string + previous SQL.
- Stops early if the same error repeats.
- Every repaired SQL passes the same three layers again — a guardrail rejection
  cannot be "repaired" into an unrestricted query.
- Guardrail rejection, `CANNOT_ANSWER`, empty output (`no_sql`) and unanswerable
  results are distinct terminal states; nothing is silently executed.

### HTTP API (`src/nl2sql/api/app.py`)
- Bind to 127.0.0.1 in `scripts/run_app.sh` and docs.
- Middleware rejects non-loopback client addresses (403 `forbidden_client`).
- `Origin` on `/api` requests must be in the allow-list (`http://localhost:5173`,
  `http://127.0.0.1:5173`, `http://localhost:4173`, `http://127.0.0.1:4173`) or
  equal the request's own origin (built frontend at 127.0.0.1:8765). Else 403.
- CORS allow-list matches the same origins; methods GET/POST/DELETE; headers
  Content-Type and X-Requested-With only; credentials off.
- State-changing calls (POST/DELETE/PUT/PATCH) must carry
  `X-Requested-With: nl2sql-analyst`. Custom headers require a CORS preflight,
  and HTML forms cannot send them → blocks classic CSRF.
- Pydantic models bound every request (`ConnectRequest.path` ≤ 4096 chars,
  `QueryRequest.question` ≤ 4000, `conversation_id` ≤ 64, `policy` ∈ {direct, plan});
  the service additionally caps question length (default 2000) and validates
  empty questions.
- Consistent error envelope `{"detail": {"code", "message"}}`; validation errors
  are summarised (no raw stack traces). Unhandled job exceptions are captured in
  the background thread and surfaced as a generic message; the detailed error
  stays in the server log / trace file.
- The API exposes no parameter that can run arbitrary SQL, choose a path outside
  the policy, or disable a guard. `POST /api/query` only accepts a question and
  conversation id.

### Data at rest
- App state is under `data/app/`: `catalogs/catalog-<fingerprint>.json` (schema
  stats and value dictionaries), `traces/<query_id>.json`, `history.jsonl`.
- Traces contain SQL, attempts, linked tables, timings, token counts — **not**
  result rows or row previews (`NL2SQL_PERSIST_ROWS=1` opts in).
- `DELETE /api/history` removes only `data/app/traces/*.json` and `history.jsonl`;
  it cannot touch the connected database or `results/`.
- The schema endpoint (`/api/database/schema`) omits sample rows and value
  dictionaries; the UI only shows column names, types, PK/FK flags.
- Ollama responses are cached by SHA-256 of the request payload under
  `data/cache/llm/` (research + product share the cache; contains prompts/schema
  blocks and model outputs — treat it as local data like the DB).

## 3. Residual risks / honest notes

- **Local trust**: any process already running as your user can talk to the API on
  loopback and read your files; the app cannot defend against the account itself.
- **Model output is untrusted text** — it is parsed (SQL fence extraction,
  JSON plan extraction) but only ever executed through the guards above; it is
  rendered in the UI as escaped text (SQL highlighting escapes every token).
- **Prompt injection through database content**: table/column names and value
  dictionaries are attacker-influenced if the DB is attacker-controlled. The
  prompt instruction hierarchy cannot make an LLM immune to a hostile schema; the
  executor is the boundary that matters (read-only, authorizer, caps).
- **Denial of service**: a pathological query is bounded by the timeout and row
  cap, but repeated expensive questions can keep the single-threaded model busy;
  the UI enforces one running question and supports cancel between stages.
- **In-flight model call cannot be aborted** by Cancel; it finishes server-side
  and its result is discarded at the next stage check.
- **No auth**: the app assumes single-user localhost. Do not expose port 8765 to
  a network (especially with `--host 0.0.0.0`, which the docs never suggest).
- **Regex/keyword validation is not a SQL parser**: the authorizer and read-only
  URI are what make it safe; a future adapter (Postgres/MySQL) would need its own
  equivalent enforcement before the LLM is pointed at it.
- Intel/AMD/ARM macOS/Linux tested manually; Windows was not run in this environment.

## 4. What to check if you audit this

    python3 -m pytest tests/test_security.py tests/test_connection.py tests/test_api.py
    # 80 tests cover: validate_sql allow/deny lists, authorizer deny on raw
    # connections, timeout interruption, row cap, path policy, origin/CSRF guards.
