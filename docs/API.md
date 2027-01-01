# API reference — Release 1

Base URL (default): `http://127.0.0.1:8765`. All `/api` routes are JSON.
Interactive docs: `/api/docs` (Swagger UI), `/api/openapi.json`.

## Conventions

- **CSRF header**: every `POST` / `DELETE` under `/api` must send
  `X-Requested-With: nl2sql-analyst`; otherwise `400 {"detail":{"code":"missing_request_header", ...}}`.
- **Origin**: requests carrying `Origin` must match the allowed origins
  (`http://localhost:5173`, `http://127.0.0.1:5173`, `http://localhost:4173`,
  `http://127.0.0.1:4173`) or the server's own origin; otherwise `403 forbidden_origin`.
- **Loopback only**: non-local clients get `403 forbidden_client`.
- **Errors** share one shape:

      {"detail": {"code": "no_database", "message": "Connect a SQLite database first."}}

  Codes used: `invalid_request` (422), `path_not_allowed` (403), `database_not_found`
  (404), `not_sqlite` (422), `policy_invalid` (422 — a configured access policy is
  malformed, unreadable (fail closed) or references objects missing from the
  database; the error message is generic), `catalog_unstable` (503 — the database
  kept changing while its catalog was being built; nothing was cached or
  activated and any previous connection remains active), `no_database` (409),
  `query_not_found` (404), `forbidden_origin` / `forbidden_client` (403),
  `missing_request_header` (400), `query_failed` (in a job payload).

- **Long-running queries are jobs**: `POST /api/query` returns `202` with a
  `query_id`; the client polls `GET /api/query/{query_id}` every ~600 ms until
  `status` is terminal (`completed | cannot_answer | failed | cancelled |
  security_rejection`).

- **Release 1.1 M1 payload notes**: `database.access` is
  `{mode: "unrestricted"|"restricted", source: "default"|"file"|"config",
  tables_allowed?, column_restricted?}`; `summary.views` counts catalogued
  views; `tables`/`schema` entries carry `type: "table"|"view"` (views have
  `row_count: null`); in restricted mode every table/view `row_count` is `null`
  and `summary.rows` is `null` (unknown — never a fabricated 0; schema rendering
  shows `rows unknown`); `meta` adds `access`, `link_fallback` (null or
  `{mode:"fallback", reason, tables}`) and `security_rejection` (null or
  `{reason, source}`); `meta.answer_type` adds `security_rejection` and
  `no_schema_objects`; `sql.validation` is `refused` for security rejections.

## Endpoints

| method | path | purpose |
|---|---|---|
| GET | `/api/health` | liveness: `{status:"ok", name, version, time}` |
| GET | `/api/status` | app, database status, model config, limits, frontend_built |
| GET | `/api/model/status` | Ollama reachability + model pulled check |
| POST | `/api/database/connect` | connect a read-only SQLite file (body: `{path}`) |
| GET | `/api/database/status` | `{connected, database?, catalog?}` |
| POST | `/api/database/disconnect` | drop the active connection |
| GET | `/api/database/schema` | sanitised schema (no sample rows / value dicts) |
| GET | `/api/database/tables` | `{tables:[{name,type,row_count,column_count}]}` (views and restricted-mode tables: `row_count:null` = unknown, never 0) |
| POST | `/api/query` | submit a question → `202 {query_id, conversation_id, status, stage}` |
| GET | `/api/query/{query_id}` | live state or terminal payload |
| POST | `/api/query/{query_id}/cancel` | request cancellation at the next stage boundary |
| GET | `/api/history` | `{items:[…]}` newest first (local app history) |
| DELETE | `/api/history` | clear local history + trace files (never the DB) |
| GET | `/api/traces/{query_id}` | persisted trace JSON for a query |
| GET | `/` | built frontend (when `frontend/dist/index.html` exists) |

## Examples

    BASE=http://127.0.0.1:8765
    H='-H Content-Type:application/json -H X-Requested-With:nl2sql-analyst'

    curl -s $BASE/api/health
    curl -s $BASE/api/model/status
    curl -s $H -X POST -d '{"path":"/Users/you/data/company.db"}' $BASE/api/database/connect
    curl -s $BASE/api/database/schema
    curl -s $BASE/api/database/tables

    # ask a question
    curl -s $H -X POST -d '{"question":"How many employees are there?"}' $BASE/api/query
    # → {"query_id":"q-1a2b…","conversation_id":"c-9f8e…","status":"queued","stage":"preparing"}

    curl -s $BASE/api/query/q-1a2b… | python3 -m json.tool

    # follow-up in the same conversation
    curl -s $H -X POST -d '{"question":"Now only the active ones","conversation_id":"c-9f8e…"}' $BASE/api/query

    # cancel / history / trace / clear
    curl -s $H -X POST $BASE/api/query/q-1a2b…/cancel
    curl -s $BASE/api/history
    curl -s $BASE/api/traces/q-1a2b…
    curl -s $H -X DELETE $BASE/api/history

## Request models

    ConnectRequest { path: string (1..4096) }
    QueryRequest   { question: string (1..4000),
                     conversation_id?: string (≤64),   // omit to start a new conversation
                     policy?: "direct" | "plan" }      // default: settings.policy = "direct"

## Query payload (terminal)

    {
      "query_id": "q-…", "conversation_id": "c-…",
      "status": "completed" | "cannot_answer" | "failed" | "cancelled" | "security_rejection",
      "stage": "completed" | …, "question": "…",
      "answer": {
        "kind": "table" | "scalar" | "message",
        "summary": "1 row returned — name, total_salary",
        "columns": ["name", "total_salary"],
        "rows": [["Engineering", 328000]],
        "row_count": 1, "truncated": false,
        "limits": {"max_rows": 2000}
      },
      "sql": {
        "final": "SELECT …",
        "attempts": [{"step":0, "sql":"…", "ok":true, "error":null, "error_type":"none",
                      "rows":1, "truncated":false, "exec_ms":2.1}],
        "validation": "ok" | "refused" | "not_executed"
      },
      "meta": {
        "policy":"direct", "model":"qwen3:4b", "database":{"name":"shop.db","db_id":"…"},
        "access":{"mode":"unrestricted","source":"default"},
        "answer_type":"sql"|"cannot_answer"|"no_sql"|"sql_failed"|"security_rejection"|"no_schema_objects"|…,
        "linked_tables":["employees","departments"],
        "link_scores":{"employees":6.448},
        "link_fallback":null,
        "security_rejection":null,
        "schema_chars":1181, "prompt_chars":…,
        "repair_stopped": null, "last_error_type":"none",
        "llm_calls":1, "prompt_tokens":608, "completion_tokens":335, "cached_calls":0,
        "llm_ms":60000.0, "elapsed_ms":60097.8,
        "started_utc":"…", "finished_utc":"…", "plan": null
      },
      "trace_ref": "/api/traces/q-…", "error": null
    }

While running, the same `GET /api/query/{id}` returns
`{query_id, conversation_id, status:"running", stage:"generating", question,
created_utc, answer:null, sql:null, meta:{elapsed_ms,…}, trace_ref, error}` —
`stage` comes from the agent's real stage callback, not a timer.

`status: "cannot_answer"` means the model/schema refused; it is different from
`completed` with `row_count: 0` (an answerable question that returned zero rows).

## Trace file (persisted)

`data/app/traces/<query_id>.json` keeps the agent trace: `id, db_id, question,
policy, linked_tables, link_scores, schema_chars, llm[] (stage, tokens, latency,
done_reason), attempts[], answer, final_sql, exec_ok, row_count,
row_count_truncated, columns, started_utc, finished_utc`, plus `query_id`,
`conversation_id`, `database{name, db_id, fingerprint}`. `result_rows` and
`rows_preview` are stripped unless `NL2SQL_PERSIST_ROWS=1`.

## History entry

    {"query_id","conversation_id","timestamp","database","db_id","question",
     "status","answer_type","elapsed_ms","row_count"}
