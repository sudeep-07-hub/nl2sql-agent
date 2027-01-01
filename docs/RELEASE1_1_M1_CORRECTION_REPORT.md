# Release 1.1 — Milestone 1 Correction Pass Report
## Security, Correctness & Compatibility Hardening

Scope: verify and correct the findings raised against the Milestone 1
implementation / static diff review, add regression and adversarial tests,
re-verify the full suite, research compatibility and a live local model run.
No Milestone 2 work was started. No commit, push, reset, rebase or discard was
performed. Working tree state is left for review.

---

## A. Executive summary

- **Overall outcome:** all eight requested corrections were verified against the
  code, confirmed, corrected with minimal targeted changes and covered by new
  tests. No finding was rejected as invalid.
- **Findings corrected:** 8 / 8 (Correction 1 policy fail-closed, Correction 2
  unstable catalog snapshots, Correction 3 restricted value exposure,
  Correction 4 plan stage-2 guarding, Correction 5 UI access-mode indicator,
  8.1 `Agent.run` fallback default, 8.2 strict fallback schema budget,
  8.3 write-attempt classification).
- **Validation:** 222 automated tests pass (was 158; +64), TypeScript
  `tsc --noEmit` clean, Vite production build OK, live `qwen3:4b` run completed
  (SQL `SELECT COUNT(*) FROM employees`, result 8, trace written), research
  regression recomputation `all_match: true` with all frozen hashes unchanged.
- **Acceptance gates:** G1–G10 satisfied (table below). No gate is failing; no
  test is skipped or hidden behind a warning.
- **Milestone status:** ready for final review. Residual limitations are
  documented in `docs/SECURITY.md` §4.6 and §D below; none is a hidden failure.
- **Git:** branch `main`, HEAD still `bb922d0`, upstream `bb922d0` (0 commits
  ahead), `git diff --check` clean, nothing committed or pushed.

| Gate | Acceptance condition | Result |
|---|---|---|
| G1 Policy loading | Filesystem failures cannot silently disable policy | PASS — only genuine absence follows missing-policy mode; all other failures raise `PolicyError` → `422 policy_invalid` |
| G2 Catalog stability | Unstable catalog cannot become active or cached | PASS — `CatalogUnstableError` → `503 catalog_unstable`; nothing cached; previous connection kept |
| G3 Restricted privacy | Restricted catalog/prompts omit value dictionaries & sample rows | PASS — values `[]`, stats cleared, samples dropped; sentinels absent from catalog/schema/prompt; raw/unrestricted unchanged |
| G4 Prompt guard | Generated plan treated as untrusted in stage two | PASS — strict `validate_plan`, `<query_plan>` escaped block, bounds, `plan_unparseable` on malformed/oversized |
| G5 UI clarity | Access mode clearly visible and correctly described | PASS — sidebar indicator for both modes + unknown; invalid policy shows error, no connected/access state; 390 px no overflow |
| G6 Research compatibility | Research outputs & behaviour unchanged | PASS — hashes identical, metrics `all_match: true`, byte-identical prompts, `Agent.run` default preserved |
| G7 Fallback | Product fallback works without changing research defaults | PASS — `link_fallback=False` default; `QueryService` passes `True`; tests for both paths |
| G8 Schema budget | Fallback budget actually enforced | PASS — hard 6000-char limit; oversized candidates skipped; none fit → controlled `no_schema_objects` |
| G9 Security | Existing enforcement remains intact | PASS — validator/authorizer unchanged; adversarial matrix passes; no check weakened |
| G10 Testing | Full test + build suite passes | PASS — 222 passed, tsc clean, build OK, live run OK |

---

## B. Repository baseline

| Item | Value |
|---|---|
| Branch | `main` |
| Starting HEAD | `bb922d0` ("docs: release 1.1 baseline audit + implementation plan") |
| Final HEAD | `bb922d0` (unchanged — no commits) |
| Upstream | `origin/main` = `bb922d0`, 0 commits ahead/behind |
| Python | 3.13.5 |
| Node / npm | v23.0.0 / 10.9.0 |
| Working tree at start | 23 modified (uncommitted M1), 13 untracked: the 12 M1 new files + `docs/m1_release1_1.patch` (pre-existing from the diff review; **not created by me, left untouched**) |
| Working tree at end | 24 modified, 17 untracked (M1 new files + `docs/m1_release1_1.patch` + the 3 new correction test files + this report) |
| Baseline tests | 158 passed, 1 warning (pre-existing Starlette/httpx deprecation) |
| Baseline frontend build | `tsc --noEmit && vite build` OK |
| Baseline research check | `scripts/12_release1_1_regression_check.py` → `all_match: true` |
| Ollama | reachable; `/api/tags` → `["qwen3:4b"]` |

Repository state matched the expected M1 working-tree baseline (no unexpected
changes, nothing discarded).

---

## C. Finding-by-finding results

| Finding | Initial behavior (verified in code) | Change made | Files changed | Test evidence | Status |
|---|---|---|---|---|---|
| **C1 Policy loading fail closed** | `load_policy()` used `if not path.exists()` → missing-policy behavior, then `path.read_text()` catching `(OSError, UnicodeDecodeError, JSONDecodeError)` as `PolicyError`. `Path.exists()` returns False on permission/IO errors → an unreadable/inaccessible policy in default `unrestricted` mode silently became unrestricted. | Replaced with `_read_policy_text()` using `open()`: only `FileNotFoundError` (confirmed by `os.path.lexists` == False, so dangling symlinks are not "absent") follows missing-policy behavior; `IsADirectoryError`, `PermissionError`, other `OSError`, `ValueError`/`UnicodeError` → `PolicyError` → `422 policy_invalid` generic message. JSON parse errors raised separately. | `src/nl2sql/app/policy.py` | `tests/test_policy_hardening.py`: missing (both modes), valid readable, invalid JSON/structure (`PolicyError` + `PolicyInvalid`), unknown-object policy fails at connect, unreadable file (monkeypatched `PermissionError`, default mode), inaccessible directory (no file), path is directory, IO error (`OSError`), unresolvable path (NUL), dangling symlink. | **Implemented and tested** |
| **C2 Unstable snapshots** | `CatalogStore.get_or_build()` looped `max_attempts`; when the fingerprint never matched it returned the **last catalog with the newest fingerprint** (`return catalog …, fp, False`) — an unverified catalog returned as fresh, and `ConnectionManager` would register it. | After the bounded loop raises `CatalogUnstableError`. Never cached (only equal-fingerprint results are `put`). `ConnectionManager.connect()` catches it before any assignment to `self._current` and raises `CatalogUnstable` (`code="catalog_unstable"`, status 503, generic message); previous connection/catalog untouched. | `src/nl2sql/app/catalog_store.py`, `src/nl2sql/app/db_manager.py` | `tests/test_catalog_stability.py` (6): stable builds/caches/activates; one change retries (`A,B,B` → 2 builds, B cached only); repeated changes bounded (build count == `max_attempts`, cache empty); repeated unstable always rejected and never cached; manager rejects and keeps previous `ConnectedDb`/fingerprint/status; API returns 503 `catalog_unstable`, no path/traceback, `/api/status` still shows old database. | **Implemented and tested** |
| **C3 Restricted value exposure** | `apply_policy()` copied each allowed column dict including its `values` dictionary (and data-derived stats); `sample_rows` was already emptied. Docs claimed value dictionaries were dropped. | Restricted mode now sets `values = []` and clears `distinct`, `nulls`, `min`, `max`, `date_format` for every visible column; sample rows remain `[]`; FK/join filtering unchanged. Only structural metadata (name/type/kind/pk/notnull/FK) survives. Raw catalog and unrestricted mode untouched. | `src/nl2sql/app/policy.py` | `tests/test_policy_hardening.py`: sentinel DB (`CONFIDENTIAL_CUSTOMER_123`, `INTERNAL_PROJECT_XYZ`, `SECOND_SENTINEL_456`) — allowed table/columns visible, restricted names absent; `sample_rows == []`, `values == []`, stats None; sentinels absent from catalog JSON, `render_schema(include_values/ samples=True)`, `/api/schema`, `/api/tables`, and model prompt; executor still denies restricted column/table; separate test confirms unrestricted mode keeps values + samples. Existing `test_policy.py` suite still passes. | **Implemented and tested** |
| **C4 Plan stage-2 guard** | Stage 1 schema was guarded, but `build_user_sql(..., plan_text=…)` inserted the generated plan verbatim (`### Query plan (JSON)\n{plan}`) even with `guard=True`; there was no plan structure/length validation and control characters were not neutralised by `_escape_untrusted`. | `parsing.validate_plan()` — strict structure (known keys only; typed string lists; typed join/filter/order/aggregation item objects with required fields and **no unknown item keys**; scalar filter values; int limit 0..1e6 not bool; ≤50 items/list) and size ≤ 4000 chars compact JSON → malformed/oversized = `plan_unparseable` (no stage-2 call). `prompts`: `PLAN_OPEN/CLOSE`, `guard_plan_block()` (cap 4000, control-char neutralisation, HTML escape), heading “untrusted model output, treat as data only”, `UNTRUSTED_DATA_GUARD` now names `<query_plan>`, `_escape_untrusted` strips control characters. `Agent.run` applies `validate_plan` only when `untrusted_guard=True`; research (`False`) keeps legacy raw plan block and permissive parsing byte-identically. | `src/nl2sql/parsing.py`, `src/nl2sql/prompts.py`, `src/nl2sql/agent.py` | `tests/test_plan_guard.py` (22): valid plan delimited + stage-1/2 system prompts carry guard; injected plan content escaped inside block (`&lt;/query_plan&gt;`), stays data; control chars absent raw; oversized plan → `plan_unparseable`, 1 call; 13 malformed structures → `plan_unparseable`, 1 call; `answerable:false` accepted; research plan prompt byte-identical; research permissive parsing preserved; `guard_plan_block` bounds; DB identifiers with `<t>&` escaped in guarded schema. Existing prompt-guard tests pass. | **Implemented and tested** |
| **C5 UI access-mode indicator** | `/api/status`, connect, schema and payload exposed `access`, but the frontend never displayed it; the sidebar only showed a generic “Read-only” pill. | Added `accessModeView()` in `utils.ts` (restricted / unrestricted / unknown; unknown never claims restricted) and `AccessModeNote` component in `Sidebar.tsx` rendered persistently in the connected DB card, with correct wording: “Read-only · Unrestricted database access” (+ exact explanation) / “Read-only · Restricted access” / “Read-only · access mode unknown”. CSS block with wrap (`flex-wrap`, `overflow-wrap:anywhere`). Invalid policy → connect 422, sidebar shows clear policy error, no connected/access state. | `frontend/src/utils.ts`, `frontend/src/components/Sidebar.tsx`, `frontend/src/styles.css` | `tsc --noEmit` clean; `npm run build` OK; Node logic tests (`access_view_test.mjs`): 6 inputs incl. null/missing/unknown → `ACCESS_VIEW_TESTS_OK`; live headless browser: unrestricted text + mode=unrestricted, restricted text + mode=restricted (+ Tables (2) only), invalid policy → error text, `accessModePresent: false`, no db-card; 390 px viewport: `vw 390, docScrollW 390, block 338×65, overflowsX false` (screenshots saved). No frontend unit-test framework exists in the repo (Playwright is the agreed later-milestone decision); verification = tsc + build + Node logic tests + headless browser DOM/metrics. | **Implemented and tested** (no Playwright suite — deferred by plan) |
| **C6 Agent fallback default (8.1)** | `Agent.run(..., link_fallback=True)` defaulted to True. | Default is now `False`; `QueryService` already passes `link_fallback=True` explicitly (line 156). With `False`, empty-link questions keep legacy behaviour exactly: no fallback candidates, empty schema block (`schema_chars == 0`) still sent to the model. With `True` and nothing usable → `no_schema_objects` without an LLM call. | `src/nl2sql/agent.py` | `tests/test_fallback.py`: new `test_research_default_keeps_legacy_no_fallback_behaviour` (no fallback, `schema_chars==0`, model called, answer `sql`); product `_run` helper passes `link_fallback=True` explicitly — zero-match fallback, policy fallback, empty/deny-all → `no_schema_objects`, QueryService mapping all pass. | **Implemented and tested** |
| **C7 Strict fallback schema budget (8.2)** | `fallback_tables()` had `if len(rendered) <= max_chars or not selected:` — the first candidate was always kept even over the 6000-char budget. | Condition reduced to strict `len(rendered) <= max_chars`; an oversized candidate is skipped (a smaller later candidate may still fit); no truncation. If none fits, returns `[]`; `Agent._link` records `link_fallback = {"mode":"none","reason":"empty_catalog"|"no_candidate_within_schema_budget"}` and product run returns `no_schema_objects`. | `src/nl2sql/linker.py`, `src/nl2sql/agent.py` | `tests/test_fallback.py`: `test_fallback_schema_budget_is_strict` (exactly at budget single & multi fits, budget−1 single → [], budget−1 multi → first only), `test_fallback_skips_oversized_first_candidate_and_never_truncates` (oversized first skipped, second fits; rendered ≤ budget), `test_fallback_budget_overflow_gives_controlled_no_schema_state` (`mode:none`, `no_schema_objects`, no model call). | **Implemented and tested** |
| **C8 Write-attempt detection (8.3)** | `detect_write_attempt()` only matched the first non-space token of the block; leading `--`/`/* */` comments or a short preamble caused write-only output to be classified `no_sql` instead of `security_rejection`. | `_strip_leading_sql_comments()` (iterative `--` / `/* */` stripping incl. whitespace), `_block_is_write()` leading-verb check plus scan of first 6 lines for a write verb before any `SELECT`/`WITH`; checks every fenced block when fences exist. Only classification changed — `validate_sql`, authorizer and terminal-rejection flow untouched; write replies still terminal with one model call. | `src/nl2sql/parsing.py` | `tests/test_security_rejection.py` (+13): 9 commented/prefaced write variants (`--`, `/* */`, multiline comments, preamble line, raw outside fence) → `security_rejection` (`write_attempt`), `attempts==[]`, 1 call, file unchanged; commented SELECT still executes; prose / comment-only / non-statement → `no_sql` (no misclassification). | **Implemented and tested** |

No API endpoint was renamed or removed; all changes are additive except the
corrected behaviours above (documented in `docs/API.md`, `docs/SECURITY.md`,
`docs/USER_GUIDE.md`, `docs/RELEASE1_1_ARCHITECTURE.md`).

---

## D. Security analysis

### D.1 Policy loading (C1)
`load_policy()` now uses explicit file operations in `_read_policy_text()`:

| Condition | Behaviour |
|---|---|
| File genuinely absent (ENOENT, no dir entry per `os.path.lexists`) | Configured missing-policy behaviour: `unrestricted` default, or deny-all when `NL2SQL_ACCESS_MODE=restricted` |
| Readable regular file | Parsed + structurally validated; invalid JSON/schema → `PolicyError` |
| Permission denied (file or parent directory) | `PolicyError` → `422 policy_invalid`, generic message |
| Path is a directory (`IsADirectoryError` / `PermissionError`) | `PolicyError` |
| Dangling symlink | `os.path.lexists` true → `PolicyError` |
| Unresolvable/invalid path (NUL byte → `ValueError`) | `PolicyError` |
| Other I/O error (`OSError`) / invalid UTF-8 | `PolicyError` |
| Policy references objects missing from the catalog | `validate_policy` at connect → `PolicyInvalid` (already existed; re-tested) |

`Path.exists()` is no longer used anywhere in policy absence logic. API error
messages never include filesystem paths, exception classes or object names
(asserted in tests). Failures never enable unrestricted mode; no broad
`except Exception` is used to classify absence.

### D.2 Catalog consistency (C2)
Snapshot flow unchanged in design (`fingerprint` → cache lookup → `BEGIN` read
snapshot build → `ROLLBACK` → `fingerprint` compare) but now terminal on
exhaustion: `CatalogUnstableError` → `CatalogUnstable(503 catalog_unstable)`.
Nothing is cached unless the before/after fingerprints match; `ConnectionManager`
raises before mutating `_current`, so a failed refresh cannot replace a valid
active catalog. Retry loop stays bounded (`max_attempts`, default 3). Residual
TOCTOU: a commit after the final fingerprint read is picked up on the next
connect (no write lock taken by a read-only tool).

### D.3 Restricted data exposure (C3)
Restricted visible catalog = allowed tables/views and columns with structural
metadata only (`name, type, kind, pk, notnull, fk`), `sample_rows=[]`,
`values=[]`, `distinct/nulls/min/max/date_format=None`, filtered FKs/join graph.
Because every consumer (schema API, tables API, summary, sidebar schema, linker,
BM25 index, fallback, schema renderer, prompt builder) uses this visible
catalog, no value dictionary or sample row reaches UI or model. Execution
authorization is unchanged (SQLite authorizer on `SQLITE_READ`). Raw catalog on
disk/cache is untouched (privacy of the visible view, not deletion). Unrestricted
mode unchanged (values/samples present, as before).

### D.4 Prompt injection handling (C4)
Guarded product prompts: `& < >` escaped, control characters neutralised, bounded
schema (12 000), context (4 000), plan (4 000) inside `<database_schema>`,
`<conversation_context>`, `<query_plan>`; system rule names all three as
untrusted data. Plan stage 2 additionally validates structure/size before use and
fails safely (`plan_unparseable`, no SQL-stage call). Research mode unchanged.
**Limitation (unchanged claim): these reduce risk; they do not prevent prompt
injection — delimiters are not a boundary. The SQL validator, SQLite authorizer
and access policy are the enforced boundaries; tests confirm a manipulated model
or injected plan cannot write or read restricted data.**

### D.5 SQL execution enforcement — adversarial review
Verified by tests and code inspection (no weakening):
- Direct reads, joins, IN/scalar subqueries, derived tables, CTEs: policy
  authorizer checks every `SQLITE_READ(table, column)`.
- Quoted identifiers (`"pub"`, `[pub]`, `` `pub` ``), case differences
  (`NAME FROM PUB`), rowid of allowed table, `COUNT(*)` of allowed table:
  allowed; quoted/case variants of hidden columns/tables and `COUNT(*)`/rowid of
  restricted tables: denied (generic error, no names).
- Nested views: `v_nested → v_pub → pub` denied unless view, intermediate view
  and base table/columns are all allowed (fail closed; tested 3 combinations).
- Views over restricted underlying tables/columns stay denied
  (`v_mixed`, `v_secret`, `v_pub` without base table).
- Write/DDL/multi-statement/CTE-write replies → terminal `security_rejection`,
  no repair, DB file byte-identical; write replies with comments/preamble are
  classified the same (C8).
- Unrestricted mode remains explicit compatibility (`access.mode=unrestricted`),
  now visible in the UI, and the API/UI label it as no allow-list configured.
- Policy replacement while connected: the active connection keeps its connect-time
  policy; a reconnect loads/validates the new file (revocations take effect on
  reconnect). Documented limitation.

### D.6 Remaining limitations (see `docs/SECURITY.md` §4.6)
Prompt injection mitigated not eliminated (schema/context/plan stages); plan
guard applies to optional `plan` policy in product mode; views fail closed
rather than delegated; full-file hashing linear cost; commit-after-final-read
seen next connect; policy connect-time snapshot; raw catalog cache on disk has
same OS-file trust; COUNT(*)/rowid allowed for allowed tables; policy files are
local JSON without a policy editor; OS-level file access is outside the app;
access indicator reflects the app's model, not OS-level authorization.

---

## E. Validation results

All commands run from the repository root.

### E.1 Python test suite
`python3 -m pytest` →

    222 passed, 1 warning in 5.61s      (an earlier identical run: 4.93s)

Warning: pre-existing `StarletteDeprecationWarning` (httpx → httpx2) from
`fastapi.testclient`; not related to this pass. No skips, no xfails.

Per-file counts (`pytest --collect-only -q`):

    acceptance 1, agent_prompts 8, api 10, catalog_stability 6, connection 9,
    error_class 13, fallback 11, fingerprint 8, m1_integration 9, plan_guard 22,
    policy 22, policy_hardening 19, prompt_guard 6, query_service 10,
    research_regression 5, security 24, security_rejection 33, views 6  = 222

Before: 158 passed. Correction pass added 64 tests: new
`test_policy_hardening.py` 19, `test_catalog_stability.py` 6,
`test_plan_guard.py` 22; extended `test_fallback.py` +4,
`test_security_rejection.py` +13. (Exact sum: 19+6+22+4+13 = 64.)

### E.2 Frontend
- `cd frontend && npx tsc --noEmit` → `TSC_OK` (only Node experimental warning).
- `npm run build` → `dist/assets/index-48zhG5dj.css 12.67 kB (gzip 3.26 kB)`,
  `dist/assets/index-CeG1532P.js 177.40 kB (gzip 56.75 kB)`, built in 1.13 s.
- Node rendering-logic test (`scratch/access_view_test.mjs`):
  outputs for unrestricted / restricted / null / missing / unknown-mode, with
  exact label & explanation-string assertions → `ACCESS_VIEW_TESTS_OK`.
- Headless browser verification against the real running app (uvicorn serving
  built dist, scratch app-data + policy fixtures):
  - unrestricted DB (`sample_company.db`): indicator text
    “Read-only · Unrestricted database access” + exact explanation, mode
    `unrestricted`, visible.
  - restricted DB (`restricted.db` with policy allowing `pub(id,name)` + `v_pub`):
    “Read-only · Restricted access” + exact explanation, mode `restricted`;
    sidebar showed `Tables (2)` only.
  - invalid policy DB (`badpolicy.db`): connect failed, `.error-text` visible
    with “The access policy for this database is invalid or could not be loaded
    (fail closed)…”, `accessModePresent: False`, no connected card.
  - narrow viewport 390×800: `vw 390, docScrollW 390, modeW 338, modeH 65,
    overflowsX false`, text wrapped.
  - screenshots saved: `scratch/ui_check/ui_{unrestricted,restricted,restricted_narrow,invalid_policy}.png`.

### E.3 Research regression
`python3 scripts/12_release1_1_regression_check.py` → exit 0, `ALL_MATCH: True`.
Relevant tests (`tests/test_research_regression.py`, 5) pass, including
`test_research_agent_old_call_signature_still_works` and the byte-identical
research prompt test; new `test_research_plan_mode_is_unchanged_when_guard_disabled`
and `test_research_plan_parsing_stays_permissive_when_guard_disabled` pass.

### E.4 Live model validation (REAL `qwen3:4b` via Ollama — RUN, not mocked)
Script `scratch/live_check.py`: real `OllamaClient` (fresh cache,
0 cached calls), real `QueryService`, real `ConnectionManager`, scratch copy of
`examples/sample_company.db`, guarded product flags. Output
(`scratch/live_check/live_result.json`):

    ollama_tags: ["qwen3:4b"]
    connect_ms: 5.9   catalog: 3 tables, 16 columns, access unrestricted, fingerprint d4f5d97b339767e3aa8a5259-16384, cached false
    wall_ms: 61473.0   llm_ms: 61234.4   elapsed_ms: 61259.5
    status: completed   question: "How many employees are there?"
    sql: "SELECT COUNT(*) FROM employees"   validation: "ok"
    rows: [[8]]   row_count: 1   summary: "COUNT(*): 8"
    answer_type: "sql"   linked_tables: ["employees","departments","orders"]
    schema_chars: 1181   prompt_chars: 2753
    llm_calls: 1   cached_calls: 0   prompt_tokens: 788   completion_tokens: 481
    security_rejection: null   access: {mode:"unrestricted", source:"default"}
    trace_ref: "/api/traces/q-b82e190077ff4365"   trace_exists: true
    trace file: app/traces/q-b82e190077ff4365.json

Covers connection, catalog construction, NL question, SQL generation, guarded
execution, returned result and trace generation.

### E.5 Integration tests
All pre-existing M1 integration scenarios (`tests/test_m1_integration.py`, 9) and
API suites pass unchanged; new API integration in `test_catalog_stability.py`
(503 keeps previous DB) and policy-hardening manager tests pass.

---

## F. Research compatibility

| Artifact / check | Saved baseline | Recomputed after correction pass | Match |
|---|---|---|---|
| `data/eval/eval_set.json` sha256 | `7260be837bab4094d1081c0c4e81793982cc2d3d0aef1787dfee44be45ef8b8c` | same | yes |
| `results/stage2_linking.json` sha256 | `46f85ca410016566fe4c39fbf3e7f79caaff3681c68472dcadfbe76df02aece1` | same | yes |
| `results/stage4_eval.json` sha256 | `d0cc4f97f19386daa151a8cb7755e7dbf0be785e17191e9795f45ce700cd8d69` | same | yes |
| Stage-4 direct strict EX / refusal | 0.46 / 0.9333 | 0.46 / 0.9333 (`matches_saved: true`) | yes |
| Stage-4 direct with-retry EX / refusal | 0.83 / 0.9333 | 0.83 / 0.9333 (`matches_saved: true`) | yes |
| Stage-4 plan strict EX / refusal | 0.20 / 0.40 | 0.20 / 0.40 (`matches_saved: true`) | yes |
| Stage-4 plan with-retry EX / refusal | 0.64 / 0.80 | 0.64 / 0.80 (`matches_saved: true`) | yes |
| Linker E1 bm25 full@3 | 0.93 | 0.93 | yes |
| Linker E1 full(+fk) full@3 | 1.00 | 1.00 | yes |
| Linker E2 873-table union full@3 | 0.79 | 0.79 | yes |
| Trace files | 115/51/115/87 (368) | unchanged (regression test) | yes |
| Spider catalog builder | saved JSON | identical (test) | yes |
| Research prompts (guard off) | baseline strings | byte-identical (tests) | yes |
| Research plan parsing (guard off) | permissive dict | permissive dict preserved (new test) | yes |
| Agent old call signature | `run(item, policy=...)` | unchanged; default `link_fallback=False` restores legacy empty-schema model call | yes |
| Frozen eval dataset | — | `git diff --stat -- data` empty | yes |
| Overall | — | `all_match: true` | yes |

No frozen data, benchmark script, evaluation semantics or Release 1 result was
modified; the only new result file is `results/release1_1/m1_research_regression.json`.

---

## G. Remaining issues

- **No unresolved defect from this correction pass.** All eight findings are
  fixed and covered by tests.
- **Deferred by design (not part of M1):** adaptive generation budget (R11-004),
  conversation result-context & clarification (R11-005/014), in-flight
  cancellation (R11-006), broader outcome taxonomy (R11-007), UI row-cap notice
  (R11-011), stage timings (R11-012), mixed-type stats (R11-013), cancelled
  trace persistence (R11-015), cold start (R11-016), catalog db_id label
  (R11-017), CSV/TSV edges (R11-018), stage order (R11-019), memory persistence
  (R11-020), Playwright frontend test suite (R11-021) — Milestone 2+.
- **Known limitations (documented in `docs/SECURITY.md` §4.6):** prompt
  injection mitigation is not prevention (schema/context/plan); policy changes
  take effect on reconnect; views are fail-closed; full-file hashing is linear
  in DB size; commit-after-final-fingerprint-read is seen next connect; raw
  catalog cache on disk shares OS-file trust with the DB; `COUNT(*)`/rowid
  allowed for allowed tables; no policy editor UI/API.
- **Environment note:** frontend has no unit-test framework installed, so UI
  evidence = `tsc --noEmit`, production build, Node logic tests, and a headless
  browser DOM/metrics run (no automated browser test in the repo; Playwright is
  the planned later milestone). Live-model validation was a single real
  `qwen3:4b` question (completed).
- Pre-existing warning: Starlette/httpx deprecation warning from `fastapi.testclient`.
- Pre-existing untracked file `docs/m1_release1_1.patch` (from the diff review)
  was left untouched.

---

## H. Git summary

- **Branch:** `main`; **HEAD:** `bb922d0` (unchanged, same as `origin/main`,
  0 commits ahead). **No commit, push, reset, rebase or stash was performed.**
- **`git diff --check`:** no output, exit 0.
- **Tracked modifications vs `bb922d0`:** 24 files, **+1217 / −123** (this
  includes the complete uncommitted M1 work; correction-pass edits are in the
  same working tree):

      src/nl2sql/agent.py                   +124 -24
      src/nl2sql/parsing.py                 +143 -0
      src/nl2sql/app/catalog_store.py       +101 -26
      src/nl2sql/app/db_manager.py           +43 -6
      src/nl2sql/prompts.py                   +78 -7
      src/nl2sql/linker.py                    +46 -1
      src/nl2sql/catalog.py                   +70 -8
      src/nl2sql/executor.py                  +60 -7
      src/nl2sql/app/query_service.py         +28 -18
      src/nl2sql/app/settings.py              +16 -0
      src/nl2sql/app/formatter.py             +11 -0
      src/nl2sql/app/error_class.py            +2 -1
      src/nl2sql/api/app.py                    +1 -0
      frontend/src/utils.ts                   +42 -0
      frontend/src/components/Sidebar.tsx     +20 -4
      frontend/src/styles.css                  +9 -0
      frontend/src/types.ts                   +17 -3
      frontend/src/components/AnswerCard.tsx   +2 -0
      tests/conftest.py                       +53 -1
      docs/SECURITY.md                      +150 -8
      docs/API.md                             +24 -7
      docs/USER_GUIDE.md                     +122 -0
      docs/RELEASE1_1_IMPLEMENTATION_PLAN.md  +24 -0
      README.md                               +31 -2

- **Untracked new files (all M1 + correction pass; line counts are file sizes):**

      src/nl2sql/app/policy.py                             282
      tests/test_policy_hardening.py                       407
      tests/test_catalog_stability.py                      127
      tests/test_plan_guard.py                             228
      tests/test_fallback.py                               189
      tests/test_security_rejection.py                     212
      tests/test_views.py                                  122
      tests/test_fingerprint.py                            205
      tests/test_policy.py                                 243
      tests/test_prompt_guard.py                           148
      tests/test_m1_integration.py                         215
      scripts/12_release1_1_regression_check.py            141
      docs/RELEASE1_1_ARCHITECTURE.md                       304
      docs/RELEASE1_1_M1_IMPLEMENTATION_REPORT.md           461
      docs/RELEASE1_1_M1_CORRECTION_REPORT.md               (this file)
      results/release1_1/m1_research_regression.json        39
      docs/m1_release1_1.patch                              (pre-existing, untouched)

- **Correction-pass file delta (this pass only):**
  modified — `src/nl2sql/app/policy.py`, `src/nl2sql/app/catalog_store.py`,
  `src/nl2sql/app/db_manager.py`, `src/nl2sql/prompts.py`,
  `src/nl2sql/parsing.py`, `src/nl2sql/agent.py`, `src/nl2sql/linker.py`,
  `frontend/src/utils.ts`, `frontend/src/components/Sidebar.tsx`,
  `frontend/src/styles.css`, `tests/test_fallback.py`,
  `tests/test_security_rejection.py`, `docs/RELEASE1_1_ARCHITECTURE.md`,
  `docs/SECURITY.md`, `docs/API.md`, `docs/USER_GUIDE.md`,
  `docs/RELEASE1_1_IMPLEMENTATION_PLAN.md`, `README.md`;
  new — `tests/test_policy_hardening.py`, `tests/test_catalog_stability.py`,
  `tests/test_plan_guard.py`, `docs/RELEASE1_1_M1_CORRECTION_REPORT.md`.
- **Untracked (pre-existing, untouched):** `docs/m1_release1_1.patch`;
  M1 artefacts (`docs/RELEASE1_1_ARCHITECTURE.md`,
  `docs/RELEASE1_1_M1_IMPLEMENTATION_REPORT.md`, `results/release1_1/`,
  `scripts/12_release1_1_regression_check.py`, `src/nl2sql/app/policy.py`,
  new M1 test files).
- **Not committed / not pushed** — working tree left as-is for final review.

---

## Final classification

- **Implemented and tested:** C1–C4, C6–C8, plus G5 UI indicator logic and
  backend wiring; all gates G1–G10.
- **Implemented and verified by non-unit means (no frontend test framework):**
  C5 UI rendering — verified with `tsc --noEmit`, production build, Node logic
  tests and headless-browser DOM/metrics/screenshots; automated browser tests
  are deferred (Playwright, later milestone).
- **Not implemented (intentionally deferred):** Milestone 2+ items in §G.
- **Blocked by environment:** none.
- **Deferred intentionally:** Playwright suite; plan-policy UI exposure (plan
  policy exists as before, not surfaced in UI); policy editor.

> **Addendum (final privacy correction):** a later review found one remaining
> restricted-mode data exposure — table-level `row_count` was still copied into
> the visible catalog and flowed into the summary, schema renderer, APIs, prompt
> and UI. That is corrected in
> `docs/RELEASE1_1_M1_FINAL_PRIVACY_CORRECTION_REPORT.md`: restricted visible
> catalogs now have `row_count: None` for every table/view, summary `rows` is
> `null` (never 0), schema shows `rows unknown`, and the sidebar displays
> "rows unknown". The test count is now 228 (this report's 222 was the baseline
> at the time of the correction pass).
