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
- Every repaired SQL passes the same three layers again.
- **Release 1.1 (R11-008):** a security rejection (validator, access policy or
  read-only authorizer) is terminal: it records `security_rejection`, makes no
  further model call and is never fed back into the repair loop. Plain write-only
  model output that never yields SELECT/WITH SQL is also a `security_rejection`
  (not `no_sql`). A guardrail rejection can therefore never be "repaired" into
  an unrestricted query.
- `CANNOT_ANSWER`, empty output (`no_sql`), SQLite execution errors (`sql_failed`,
  repairable) and security rejections are distinct terminal states; nothing is
  silently executed.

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

## 4. Release 1.1 Milestone 1 additions (database correctness & access control)

Architecture details: `docs/RELEASE1_1_ARCHITECTURE.md`.

### 4.1 SQLite views
Views are catalogued from `sqlite_master` (`type='view'`) with columns from
`PRAGMA table_info(view)` only — view contents are never queried to describe
them, no statistics/sample rows/value dictionaries are collected, and no
relationships are invented. A view whose definition cannot be resolved is
skipped and recorded in the catalog's `warnings`. The executor still runs them
through the same read-only connection, authorizer, timeout and row cap. A view
never bypasses the access policy (§4.3): SQLite reports its underlying table
reads to the authorizer too.

### 4.2 Catalog identity: WAL-aware fingerprint
`app/catalog_store.py` hashes the **whole main database file and the whole
`-wal` file when present** (plus size) — the old "first+last 4 MB for >64 MB"
sampling is gone. Committed-but-uncheckpointed WAL transactions change the
fingerprint; a checkpoint also changes it (rebuild is conservative but safe).
The catalog is built inside one read transaction (`BEGIN` … read-only snapshot)
and cached only if the fingerprint is identical before and after the build.
If the database keeps changing for every bounded attempt (default 3),
`CatalogStore.get_or_build()` raises `CatalogUnstableError`; `connect` returns
`503 catalog_unstable` with a generic message, nothing is cached, and any
previously active connection stays active and unchanged (an unstable catalog can
never become active). Limit: a commit that lands after the final fingerprint
read is caught on the next connect — closing that window would need a write
lock, which a read-only tool must not take. Cost is linear (~64 ms per 85 MB
here, vs ~6 ms sampled before); see the M1 report.

### 4.3 Per-database access policy (R11-009)
Read-only execution is still **not** authorization. A per-database policy can
restrict which tables/views and columns are visible and readable:

- Location: `<policy_dir>/<db_id>.json`; default `<app_data>/policies`
  (`NL2SQL_POLICY_DIR`). `db_id` is the stable path-derived identity the app
  shows in `/api/database/status`. Different files have different identities;
  replacing the file at the same path keeps the policy, re-validated on connect.
- Format: `{"version": 1, "allowed_tables": {"departments": "*",
  "employees": ["id", "name", "role"]}}` (optional informational keys
  `note`, `database`; unknown keys rejected).
- Modes: **unrestricted** (default, `NL2SQL_ACCESS_MODE=unrestricted`, no policy
  file — legacy Release 1 behaviour, explicitly labelled `mode: unrestricted`),
  **restricted** from a policy file, or **restricted** deny-all under
  `NL2SQL_ACCESS_MODE=restricted` with no file. Invalid `NL2SQL_ACCESS_MODE`
  fails at startup.
- Fail closed: an unreadable, non-JSON, unknown-shape, or unknown-object policy
  makes `connect` return `422 policy_invalid` with a generic message (no table,
  column, path or content echoes) and the database does not become current. It
  never silently falls back to unrestricted. **Only a genuinely absent file**
  (`FileNotFoundError` where no directory entry exists) follows the configured
  missing-policy behaviour; `Path.exists()` is not used to decide absence
  because it reports permission/IO failures as missing. Unreadable file,
  inaccessible directory, path that is a directory, dangling symlink,
  unresolvable/invalid path, I/O error and invalid UTF-8 all raise `PolicyError`
  → fail closed (`policy_invalid`).
- Enforcement: (A) the visible catalog (schema API, tables, summary, linker,
  index, prompt schema) is filtered; **sample rows are dropped, every visible
  column's value dictionary is emptied (`values: []`) together with its
  data-derived statistics (`distinct`, `nulls`, `min`, `max`, `date_format`),
  and every visible table/view has `row_count = None` (unknown cardinality) in
  restricted mode** — all data-derived cardinality is removed, never replaced by
  0; `catalog_summary()` reports `rows: null` when any base table's count is
  unknown (an empty catalog is genuinely 0; a view-only catalog is unknown);
  `render_schema()` prints `TABLE name (rows unknown)`; fallback ordering treats
  unknown counts as a separate group after known counts (so restricted fallback
  is deterministic name order: base tables before views). Only structural
  metadata (name, type, key/FK flags) remains, so values cannot reach schema
  rendering, summaries or prompts indirectly; the raw catalog on disk is
  untouched; (B) the executor authorizer
  checks every `SQLITE_READ(table, column)` (aliases, joins, subqueries, CTEs
  and view expansions all report their real tables/columns); denials return a
  typed rejection with a generic message, never the denied names; (C) API
  responses expose only the filtered schema and an `access` summary.
- The policy is read at connect time and held by the active connection: editing
  the policy file takes effect on the next reconnect. The current connection is
  not silently changed mid-session.
- Views are fail-closed: a view works only if the policy allows the view and
  its columns **and** every underlying table/column it reads.
- `column == ""` reads (`COUNT(*)`, rowid access) are allowed for an allowed
  table; row counts of allowed tables are not restricted.

### 4.4 Security rejection behaviour
`ExecResult.rejected/reject_reason` are set by the guards, not by string
matching: `validator` (write/DDL keyword, multi-statement, non-SELECT/WITH),
`access_policy`, `disallowed_operation`. A write-only model reply that never
becomes SELECT/WITH is detected by `parsing.detect_write_attempt`. All of these
end the run as `status = security_rejection` with `meta.answer_type =
security_rejection`, `sql.validation = refused`, attempt `error_type =
permission`, and **no repair model call**. Payload history/trace record it; the
statement is never used as conversation context.

### 4.5 Prompt-injection hardening and its limits (R11-010)
Product prompts (`QueryService` → `Agent.run(untrusted_guard=True)`) neutralise
control characters, escape `& < >` in database-derived text and wrap the schema
in `<database_schema>…</database_schema>` (≤12 000 chars) and conversation
context in `<conversation_context>…</conversation_context>` (≤4 000 chars); a
security rule appended to the system prompt says that text is untrusted data,
never instructions. Catalog values are truncated to 60 chars with control
characters neutralised; sample rows are never put in prompts. **Plan mode,
stage 2:** the plan generated in stage 1 is untrusted model output too —
`validate_plan()` rejects malformed/unknown-key/oversized (> 4000 chars) plans
as `plan_unparseable` (no SQL-stage call), and valid plans are inserted only
inside `<query_plan>…</query_plan>` (escaped, bounded) under a heading that
identifies the plan as untrusted data. Delimiters are not a security boundary:
**these measures reduce risk; they do not prevent prompt injection.** A 4B model
can still be persuaded by hostile values or plans. The authoritative boundaries
remain the read-only validator/authorizer and the access policy; tests confirm a
manipulated model (or an injected plan) cannot write or read restricted data.
Research prompts are byte-identical (the guard is opt-in and plan validation is
skipped when it is off).

### 4.6 Remaining limitations after M1 (incl. correction pass)
- Prompt injection is mitigated, not eliminated (schema, context and plan stages).
- The plan-stage guard applies to the optional `plan` policy in product mode
  only; guarded stage 2 is still prompt-level mitigation — the executor stays
  the boundary.
- Views over restricted underlying objects are denied (fail closed) rather than
  delegated; column-level view policies are not more granular than base tables.
- WAL fingerprinting reads the full files: linear cost on multi-GB databases.
- A commit after the final fingerprint read is seen on the next connect.
- Policy files are read at connect time: edits/revocations take effect on the
  next reconnect, not mid-connection.
- The on-disk catalog cache (raw catalog for the fingerprint) still contains
  sample rows/value dictionaries/row counts under the same OS-file trust as the
  source DB; restricted mode filters them out of the visible catalog, API and
  prompts.
- In restricted mode row counts are unknown everywhere (`row_count: null`,
  summary `rows: null`, `rows unknown` in schema/UI). Fallback candidate ordering
  therefore no longer uses row counts there and is deterministic name order
  (base tables before views) — a deliberate, tested behaviour change vs
  unrestricted mode, where known counts still order candidates.
- `COUNT(*)` and rowid access are permitted for allowed tables.
- Policy files are local JSON owned by the OS user; there is no separate policy
  editor UI/API. Filesystem failures are fail-closed; OS-level read access to
  the database file itself is outside the application's control.
- The access-mode indicator reflects the application's own read-only + policy
  model; it does not claim complete authorization against OS-level access paths.

## 5. What to check if you audit this

    python3 -m pytest
    # 228 tests: validate_sql allow/deny lists, authorizer (read-only + access
    # policy), timeout/row cap, path policy, origin/CSRF, views, linker fallback
    # + strict budget, WAL fingerprint, catalog snapshot stability, security
    # rejection terminality + write-attempt classification, prompt guard, plan
    # guard/validation, policy loading fail-closed, restricted value + row-count
    # privacy.

## 4.7 Release 1.1 M1 test coverage added
`tests/test_views.py` (6), `tests/test_fallback.py` (11), `tests/test_fingerprint.py` (8),
`tests/test_security_rejection.py` (33), `tests/test_prompt_guard.py` (6),
`tests/test_policy.py` (22), `tests/test_m1_integration.py` (9), plus the
correction pass: `tests/test_policy_hardening.py` (25),
`tests/test_catalog_stability.py` (6), `tests/test_plan_guard.py` (22).
