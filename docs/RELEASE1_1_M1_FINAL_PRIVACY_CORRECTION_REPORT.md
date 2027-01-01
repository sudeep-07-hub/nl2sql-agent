# Release 1.1 — M1 Final Privacy Correction Report
## Restricted Row-Count Exposure & Documentation Consistency

Scope: eliminate restricted-mode table/view cardinality exposure identified in the
final M1 code review; correct two documentation inconsistencies (README test
count, implementation-plan status statement). No Milestone 2 work, no
architecture/feature changes, no commits or Git mutations.

---

## A. Executive summary

- **What was exposed:** in restricted mode `apply_policy()` copied table
  metadata with `new_t = dict(t)`, so every allowed table kept its original
  `row_count` (e.g. `987654`, `12345`). That number flowed into the visible
  catalog, `catalog_summary()` (`rows` total), `render_schema()` (`TABLE name
  (rows=N)`, hence the model prompt), the tables/schema/status APIs and the
  sidebar UI ("`N rows`"). Views already had `row_count=None`; only base tables
  leaked.
- **Why it mattered:** row count is data-derived information (exact table
  cardinality, often sensitive). Restricted-mode contract states the visible
  catalog exposes structural metadata only — no sample rows, no value
  dictionaries, no data-derived statistics. Worse, after clearing `row_count`,
  the old summary logic `sum(int(t.get("row_count") or 0))` would have turned
  unknown into `0` (an incorrect total), so every consumer had to be fixed, not
  just the single assignment.
- **What changed:**
  - `apply_policy()` sets `row_count = None` on every visible table and view
    (raw catalog untouched; unrestricted mode untouched).
  - `catalog_summary()` computes total rows from known base-table counts only;
    if any base table count is unknown → `rows: null` (never 0); empty catalog
    → 0; view-only catalog → null.
  - `render_schema()` prints `TABLE name (rows unknown)` when `row_count` is
    `None` (never `rows=None` / `rows=0`); views keep
    `VIEW name (read-only view; rows unknown)`.
  - `fallback_tables()` ordering treats unknown counts as a separate group after
    known counts; restricted fallback is deterministic name order (base tables
    before views) instead of row-count order — documented and tested.
  - Frontend `formatRowCount()` renders `rows unknown` for `null`/`undefined`
    (summary + table tags); `DbSummary.rows` typed `number | null`; real `0`
    still renders "0 rows".
  - README updated to the actual validated **228** test count (two current-status
    occurrences) and notes restricted row-count privacy.
  - `docs/RELEASE1_1_IMPLEMENTATION_PLAN.md`: removed the outdated
    "Nothing in this document has been implemented" block, replaced with a
    historical-proposal note + explicit current M1 status (M1 implemented;
    nothing outside M1 implemented; R11-004/005/006/007/011–021 remain
    proposals).
- **Task complete:** yes — P1–P14 all pass. Tests: **228 passed**; TypeScript
  clean; production build OK; research regression `ALL_MATCH: True`; live
  browser verification of restricted/unrestricted UI; `git diff --check` clean.
- **No commits, pushes, resets, rebases, stashes or discarded changes.**

---

## B. Root cause

1. **`src/nl2sql/app/policy.py` — `apply_policy()` (restricted branch):**
   after filtering columns it built `new_t = dict(t)` and replaced `columns`,
   `fks`, `sample_rows` — but never `row_count`, so the original value survived.
   Column-level `values`/statistics had already been cleared; table-level
   cardinality was not.
2. **Propagation paths (all traced before/after):**
   - `ConnectedDb.catalog` = visible catalog → consumers below.
   - `Render_schema(cat)` → `TABLE {n} (rows={t['row_count']})` — printed the real
     number into the schema prompt (`Agent` prompt context) for every restricted
     table.
   - `catalog_summary(visible)` at connect → `summary["rows"]` = sum of
     `row_count` → `/api/status`, `/api/database/status`, `/api/database/connect`,
     `/api/database/schema`, and the UI database summary line.
   - `ConnectionManager.tables()` / `.schema()` pass `t.get("row_count")`
     directly to `/api/database/tables` and `/api/database/schema`.
   - `fallback_tables()` sorted candidates using `-(int(row_count or 0))`; in
     restricted mode retained counts influenced candidate order.
   - Frontend `Sidebar.tsx`: `${t.row_count} rows` per table tag and
     `{database.summary.rows} rows` in the meta line (a cleared value would have
     rendered "null rows" / "0 rows").
   - Trace/payload: `QueryService` meta contains no catalog summary, but the
     schema text it prompts with came from the leaking renderer — verified after
     the fix that prompts, payloads and trace files contain no sentinel counts.
3. **Aggregate hazard:** `catalog_summary()` used
   `sum(int(t.get("row_count") or 0) for t in tabs)`; simply clearing
   `row_count` would have reported a total of `0` rows (a fabricated "empty
   database" signal) instead of "unknown".

---

## C. Implementation

Files changed (code + tests + docs):

| File | Change |
|---|---|
| `src/nl2sql/app/policy.py` | `new_t["row_count"] = None` for every visible table/view in restricted mode; docstring documents unknown cardinality; raw catalog untouched. |
| `src/nl2sql/catalog.py` | `catalog_summary()`: `rows` = sum of known base-table counts; `None` if any base table count unknown; view-only catalog → `None`; empty catalog → `0`. `render_schema()`: `elif t.get("row_count") is None:` → `TABLE name (rows unknown)`. |
| `src/nl2sql/linker.py` | `fallback_tables()`: explicit `_count_key` — known counts first (desc), unknown counts (`None`) in one group after them; base tables before views, name asc. Docstring updated. |
| `frontend/src/types.ts` | `DbSummary.rows: number | null`. |
| `frontend/src/utils.ts` | new `formatRowCount(n)` → `'rows unknown'` for null/undefined/NaN, `${n} rows` otherwise (real 0 → "0 rows"). |
| `frontend/src/components/Sidebar.tsx` | meta line and non-view table tags use `formatRowCount(...)`; no raw `${row_count} rows`. |
| `tests/test_policy_hardening.py` | +6 regression tests (see §E) incl. module-scoped 1.77 M-row sentinel DB fixture (row counts 987654 / 12345 / 765432). |
| `tests/test_policy.py` | updated the restricted summary expectation from `rows == 2` to `rows is None` (old assertion encoded the now-corrected leak). No test deleted or skipped. |
| `README.md` | test count 158 → 228 in both current-status statements; restricted row-count privacy bullet; final-report link. |
| `docs/RELEASE1_1_IMPLEMENTATION_PLAN.md` | outdated "Nothing in this document has been implemented" replaced by historical-proposal note + explicit M1 current status. |
| `docs/SECURITY.md`, `docs/RELEASE1_1_ARCHITECTURE.md`, `docs/USER_GUIDE.md`, `docs/API.md`, `docs/RELEASE1_1_M1_CORRECTION_REPORT.md` | consistent restricted row-count behavior, summary/API nullable semantics, fallback ordering note, limitations, addendum, updated test counts. |
| `docs/RELEASE1_1_M1_FINAL_PRIVACY_CORRECTION_REPORT.md` | this report. |

**Exact behavior before → after**

| Surface | Before (restricted) | After (restricted) | Unrestricted |
|---|---|---|---|
| `apply_policy()` table entry | `row_count: 987654` | `row_count: None` | `987654` unchanged |
| View entry | `row_count: None` | `row_count: None` (explicit) | `None` unchanged |
| `catalog_summary()["rows"]` | `2` (or sum of allowed) | `None` (unknown; never 0) | unchanged sum of known table counts |
| `render_schema()` table line | `TABLE big_public (rows=987654)` | `TABLE big_public (rows unknown)` (no `rows=None`, no `rows=0`) | `TABLE ... (rows=987654)` unchanged |
| `/api/database/tables` | `row_count: 987654` | `row_count: null` | ints unchanged |
| `/api/database/schema` | `row_count: 987654` | `row_count: null` | ints unchanged |
| summary APIs/UI | `rows: 987654...` / `N rows` | `rows: null` / `rows unknown` | `rows: 1765431` / counts unchanged |
| Model prompt schema | counts present | `rows unknown`; no sentinel digits | counts present (renderer unchanged) |
| Fallback ordering | FK degree → row count desc → view → name | FK degree → unknown group → base before view → name asc (name order for restricted) | known counts order unchanged |

**Fallback-ordering implication (documented & tested):** with all row counts
unknown, restricted fallback candidates are ordered deterministically by FK
degree, then base tables before views, then name ascending. For the fixture DB:
unrestricted `["big_public", "hidden_big", "small_public", "public_view"]`
(vs restricted `["big_public", "small_public", "public_view"]`). This is a
deliberate privacy-driven change; no hidden count influences selection.
Structural metadata (names, types, PK/NOT NULL/FK flags, allowed relationships,
filtered join graph) is preserved exactly as before — SQL generation contract
unchanged.

---

## D. Privacy verification

| Surface | Restricted mode result | Unrestricted mode result |
|---|---|---|
| Visible catalog (`apply_policy`) | All visible tables/views have `row_count: None` (`big_public`, `small_public`, `public_view`); `hidden_big` absent; samples/`values` empty; structural metadata present; sentinel counts absent from catalog JSON; raw catalog still has 987654/765432/12345 (untouched) | Unrestricted catalog unchanged: `big_public=987654`, `hidden_big=765432`, `small_public=12345`, `public_view=None`; samples/values present |
| Schema renderer (`render_schema`) | `TABLE big_public (rows unknown)`, `TABLE small_public (rows unknown)`, `VIEW public_view (read-only view; rows unknown)`; no `rows=None`, no `rows=0`, no 987654/12345/765432 | `TABLE big_public (rows=987654)`, `TABLE small_public (rows=12345)`, `TABLE hidden_big (rows=765432)` unchanged |
| Database summary (`catalog_summary`, `ConnectedDb.summary`) | `rows: None` (unknown, not 0, no partial sum); `tables=2`, `views=1`, `columns=6`, `columns_with_values=0`, `value_entries=0`, `join_edges=0`; no sentinel digits in JSON | `rows: 1765431` (= 987654+12345+765432); `tables=3`, `views=1` unchanged; empty catalog → 0; view-only/mixed-unknown → `None` |
| Tables API (`GET /api/database/tables`) | Every entry `row_count: null` (tables and view); `column_count` structural intact; body contains no 987654/12345/765432 | `big_public 987654`, `small_public 12345`, `hidden_big 765432`, `public_view null`; "987654" present |
| Schema API (`GET /api/database/schema`) | Every table `row_count: null`; `database.summary.rows: null`; no sentinel digits | `big_public.row_count == 987654`; summary total 1765431 |
| Status / connect APIs (`/api/status`, `/api/database/status`, `/api/database/connect`) | `database.summary.rows: null`, `summary.rows: null`, tables list names only (`["big_public","small_public","public_view"]`); no sentinel digits | summary rows 1765431; tables list includes `hidden_big` |
| Model prompt (lexical + zero-match fallback, guarded product path, via `QueryService`) | Contains `rows unknown`, `TABLE small_public (rows unknown)`, fallback prompt `TABLE big_public (rows unknown)` + all 3 visible objects; no `rows=None`/`rows=0`; sentinel counts absent; `hidden_big` absent | Unrestricted prompt schema uses unchanged renderer (known counts shown) — verified via renderer test; no code path changed for known counts |
| Query payload & trace files | Payload JSON and all persisted trace JSON / history contain no sentinel counts; answer rows from the fake query returned normally `[[1]]`; access `restricted` recorded | Unrestricted code unchanged |
| Frontend (sidebar; headless browser on built dist) | Meta "2 tables · 6 cols · rows unknown"; table tags `["rows unknown", "rows unknown", "view"]`; sidebar contains no "0 rows" and no 987654/12345; access mode `restricted`; 390 px viewport: `vw 390, docScrollW 390, overflowsX false`, same text | Meta "2 tables · 6 cols · 999999 rows"; tags `["987654 rows", "12345 rows", "view"]`; access mode `unrestricted` |

Traced full flow: `Raw Catalog → apply_policy() → Visible Catalog → Catalog
Summary → Schema Rendering → Linker → Fallback → Prompt Assembly → API Response
→ Frontend → (payload/trace)`. Hidden row counts cannot reappear; the raw
catalog and unrestricted mode remain unchanged.

---

## E. Test evidence

### New regression tests (tests/test_policy_hardening.py, +6 → 25 in file)

Sentinel fixture DB (`rowcount.db`, ~1.77 M rows): `big_public` = 987654 rows,
`small_public` = 12345 rows, `hidden_big` = 765432 rows (restricted away),
view `public_view`; policy allows `big_public(id,note)`, `small_public(id,label)`,
`public_view(id,note)`.

1. `test_apply_policy_clears_visible_row_counts_and_keeps_raw_catalog` — P1/P2/P9:
   unrestricted raw counts exact; restricted visible table+view `row_count is
   None`; structural metadata (columns, PK, empty values/samples) intact; raw
   catalog unchanged; visible catalog JSON free of sentinel counts.
2. `test_schema_renderer_unknown_rows_restricted_and_real_rows_unrestricted` —
   P3/P8: `rows unknown` lines, no `rows=None`/`rows=0`/sentinel; unrestricted
   shows real counts; `hidden_big` absent when restricted.
3. `test_summary_unknown_rows_restricted_and_unchanged_unrestricted` — P4/P8:
   restricted `rows is None` (not 0), structural counts kept; unrestricted total
   1765431; empty catalog 0; view-only None; mixed known+unknown None.
4. `test_api_endpoints_hide_restricted_row_counts_and_keep_unrestricted` —
   P3–P5/P8: `/api/database/connect`, `/api/database/tables`,
   `/api/database/schema`, `/api/database/status`, `/api/status` bodies contain
   no sentinel counts in restricted mode; every `row_count` null and
   `summary.rows` null; unrestricted responses keep 987654/12345/765432 and
   total.
5. `test_restricted_prompt_payload_and_trace_never_expose_row_counts` — P6:
   real `QueryService` runs (lexical question + zero-match fallback question);
   captured prompts contain `rows unknown` and no sentinel counts/`rows=None`/`0`;
   payload JSON and persisted trace files contain no sentinel counts; fallback
   prompt includes all three visible objects.
6. `test_restricted_fallback_order_uses_no_hidden_row_counts` — fallback order
   differs restricted (name order) vs unrestricted (row-count order); restricted
   order deterministic; rendered fallback schema shows 3× `rows unknown`, no
   counts.
   Plus updated assertion in `tests/test_policy.py`
   (`cur.summary["rows"] is None`).

### Full suite

    $ python3 -m pytest
    228 passed, 1 warning in 9.25s

(was 222 before this correction; +6 new tests; existing suite unchanged except
the one corrected restricted-summary expectation; no skips, no xfails; warning is
the pre-existing Starlette/httpx deprecation.)

### Frontend

    $ cd frontend && npx tsc --noEmit   → TSC_OK
    $ npm run build                      → dist/assets/index-D5-vkHP5.js 177.47 kB (gzip 56.77 kB),
                                           dist/assets/index-48zhG5dj.css 12.67 kB, built in 1.16 s

Node logic tests for `formatRowCount` (`scratch/rowcount_view_test.mjs`):
null / undefined / NaN → `rows unknown`; 987654 → `987654 rows`; 12345 →
`12345 rows`; 0 → `0 rows` (real zero preserved); `ROWCOUNT_VIEW_TESTS_OK`;
access-mode helper unchanged.

Headless-browser verification against the running app (uvicorn + built dist,
scratch DB with 987654/12345 rows, restricted policy on one copy, plain copy for
unrestricted):

    RESTRICTED meta: "2 tables · 6 cols · rows unknown"
    RESTRICTED tags: ['rows unknown', 'rows unknown', 'view']   (access: restricted)
    has rows unknown: True | has 0 rows: False | has 987654: False | has 12345: False
    UNRESTRICTED meta: "2 tables · 6 cols · 999999 rows"
    UNRESTRICTED tags: ['987654 rows', '12345 rows', 'view']   (access: unrestricted)
    NARROW 390: vw 390, docScrollW 390, overflowsX False

Screenshots: `scratch/ui_rc/ui_restricted_unknown_rows.png`,
`ui_unrestricted_real_rows.png`, `ui_restricted_unknown_rows_narrow.png`.

### Research compatibility

    $ python3 scripts/12_release1_1_regression_check.py → ALL_MATCH: True

Eval-set SHA-256 `7260be83…`, stage-2 `46f85ca4…`, stage-4 `d0cc4f97…` unchanged;
direct 0.46/0.83 (refusal 93.33%), plan 0.20/0.64 (refusal 40/80%), E1 0.93/1.00,
E2 0.79 @873 tables; 368 traces unchanged; research prompt tests and Agent
compatibility tests pass. No eval/benchmark/trace/output file modified.

---

## F. Documentation changes

1. **README.md** — updated both current test-count statements 158 → 228
   (Release 1.1 M1 summary line and `Tests:` stat line); added restricted
   row-count/privacy wording to the M1 policy bullet; added final-privacy report
   link; test-suite description mentions catalog stability / plan-guard /
   restricted-privacy suites. Historical numbers elsewhere untouched.
2. **docs/RELEASE1_1_IMPLEMENTATION_PLAN.md** — the outdated
   "Status: proposal for review … Nothing in this document has been implemented"
   block was replaced with a **Historical proposal (audit-time baseline)** note
   that keeps the body as historical context and states explicitly: approved M1
   scope (R11-001/002/003/008/009/010) is implemented, tested and documented
   (links to the three M1 reports); nothing outside M1 is implemented
   (R11-004/005/006/007/011–021 remain proposals for later milestones). Added an
   M1 final-privacy status block. Milestone sections remain unchanged as
   historical proposals; no M2+ item is claimed implemented.
3. **Consistency updates** — `docs/SECURITY.md` (§4.3 Layer A, §4.6 limitations,
   test counts 222→228 / policy_hardening 25), `docs/RELEASE1_1_ARCHITECTURE.md`
   (Layer A, fallback ordering, renderer/summary/API/UI behavior),
   `docs/USER_GUIDE.md` (§12 restricted mode row counts/fallback ordering),
   `docs/API.md` (tables `row_count:null`, restricted `summary.rows:null`),
   `docs/RELEASE1_1_M1_CORRECTION_REPORT.md` (addendum noting this correction and
   current 228 count). All consistent with the implementation.

---

## G. Remaining limitations

- The raw catalog cache on disk (`<app_data>/catalogs/catalog-*.json`) still
  contains the unfiltered catalog including row counts, sample rows and value
  dictionaries, under the same OS-file trust as the source database; restricted
  mode filters them from the visible catalog, API, prompts and UI only (documented).
- Restricted fallback ordering no longer uses row counts (unknown); it is
  deterministic name order (base tables before views). Documented and tested.
- View row counts are always unknown (by design, `None`).
- `COUNT(*)`/rowid remain allowed on allowed tables; a user who explicitly asks
  a query against allowed data receives the query result (the allowed data
  contract — not metadata exposure). Restricted `COUNT(*)` on hidden objects is
  still denied.
- Access policy remains connect-time snapshotted (edits apply on reconnect);
  prompt-injection measures remain mitigations; full-file fingerprinting is
  linear. No new limitation introduced by this correction.
- Frontend has no unit-test framework; UI evidence = `tsc --noEmit`, production
  build, Node logic tests and headless-browser DOM/metrics/screenshots.
- Pre-existing untracked diff-review artefacts `docs/m1_release1_1.patch` and
  `docs/m1_correction_full.patch` were left untouched.

---

## H. Git state

- Branch `main`; HEAD `bb922d0`; upstream `origin/main` = `bb922d0`; **0 commits
  ahead** — no commit, push, reset, rebase, stash or discard was performed.
- Working tree: 24 modified tracked files (full uncommitted M1 + correction-pass
  + privacy changes) and 19 untracked entries (16 M1/new files + 2 pre-existing
  patch artefacts + this report); nothing staged.
- `git diff --check` → no output, exit 0.
- `git diff --stat` tracked: **24 files changed, +1298 / −129** (includes all
  uncommitted M1 work; this privacy pass added edits to `catalog.py`,
  `linker.py`, frontend files, README/docs and the untracked `policy.py`,
  `test_policy.py`, `test_policy_hardening.py`).
- Changed in this correction: `src/nl2sql/app/policy.py` (new/untracked),
  `src/nl2sql/catalog.py`, `src/nl2sql/linker.py`, `frontend/src/types.ts`,
  `frontend/src/utils.ts`, `frontend/src/components/Sidebar.tsx`,
  `tests/test_policy.py`, `tests/test_policy_hardening.py`, `README.md`,
  `docs/RELEASE1_1_IMPLEMENTATION_PLAN.md`, `docs/SECURITY.md`,
  `docs/RELEASE1_1_ARCHITECTURE.md`, `docs/USER_GUIDE.md`, `docs/API.md`,
  `docs/RELEASE1_1_M1_CORRECTION_REPORT.md`; new file
  `docs/RELEASE1_1_M1_FINAL_PRIVACY_CORRECTION_REPORT.md`.
- Pre-existing untracked `docs/m1_release1_1.patch` and
  `docs/m1_correction_full.patch`: untouched.

---

## Acceptance criteria

| ID | Requirement | Result |
|---|---|---|
| P1 | Restricted table row counts are `None` | PASS (policy transformation + connect tests) |
| P2 | Restricted view row counts are `None` | PASS |
| P3 | Schema output: no original row-count exposure | PASS (`rows unknown`, no sentinel/None/0) |
| P4 | Summary output: no original or derived row-count exposure | PASS (`rows: null`, never 0) |
| P5 | Tables API: no original row-count exposure | PASS (all `row_count: null`, bodies clean) |
| P6 | Prompt context: no original row-count exposure | PASS (lexical + fallback prompts, payload, traces) |
| P7 | Frontend: unknown is not presented as zero | PASS (Node + headless browser: "rows unknown") |
| P8 | Unrestricted mode original row counts remain | PASS (987654 / 12345 / 765432, total 1765431) |
| P9 | Raw catalog remains unchanged | PASS (raw object + raw cache untouched) |
| P10 | Regression suite passes | PASS (228 passed, 1 pre-existing warning) |
| P11 | Research compatibility `ALL_MATCH: True` | PASS |
| P12 | README current test count accurate | PASS (228; verified after final run) |
| P13 | Implementation plan no contradictory status | PASS (historical note + explicit M1 status) |
| P14 | Git hygiene | PASS (`git diff --check` clean; no staging/commit) |

Classification: **implemented and tested** — P1–P14, code + tests + docs.
**Implemented but not fully verified:** none. **Not implemented:** M2+ items
(deferred by scope). **Blocked:** none. **Deferred intentionally:** Playwright
suite (no frontend test framework, agreed later milestone).
