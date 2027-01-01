// Shared API types (mirror src/nl2sql/api + query_service payloads).

export type QueryStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'cannot_answer'
  | 'failed'
  | 'cancelled'
  | 'security_rejection';

export const TERMINAL: QueryStatus[] = ['completed', 'cannot_answer', 'failed', 'cancelled', 'security_rejection'];

export interface DbAccessInfo {
  mode: string;
  source: string;
  tables_allowed?: number;
  column_restricted?: boolean;
}

export interface DbSummary {
  tables: number;
  views?: number;
  columns: number;
  rows: number | null;   // null = unknown (restricted catalogs / view-only); never a fabricated 0
  join_edges: number;
  columns_with_values?: number;
  date_columns?: number;
  value_entries?: number;
  schema_chars?: number;
}

export interface DatabaseInfo {
  name: string;
  path: string;
  db_id: string;
  fingerprint: string;
  read_only: boolean;
  connected_utc: string;
  summary: DbSummary;
  access?: DbAccessInfo;
}

export interface DbStatus {
  connected: boolean;
  database: DatabaseInfo | null;
  catalog?: { cached: boolean };
}

export interface ColumnInfo {
  name: string;
  type: string;
  pk: boolean;
  notnull: boolean;
  kind: string;
  fk?: { table: string; column: string | null } | null;
}

export interface SchemaTable {
  name: string;
  type?: string;
  row_count: number | null;
  columns: ColumnInfo[];
}

export interface SchemaResponse {
  database: DatabaseInfo;
  tables: SchemaTable[];
  join_graph: unknown[];
}

export interface Attempt {
  step: number;
  sql: string;
  ok: boolean;
  error: string | null;
  error_type?: string;
  rows: number | null;
  truncated?: boolean | null;
  exec_ms: number;
}

export interface QueryAnswer {
  kind: 'table' | 'scalar' | 'message';
  summary: string;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  limits?: { max_rows: number };
}

export interface QueryMeta {
  policy?: string;
  model?: string;
  database?: { name: string; db_id: string };
  access?: DbAccessInfo;
  answer_type?: string;
  linked_tables?: string[];
  link_scores?: Record<string, number>;
  link_fallback?: unknown;
  security_rejection?: unknown;
  schema_chars?: number | null;
  prompt_chars?: number | null;
  repair_stopped?: string | null;
  llm_calls?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  cached_calls?: number;
  llm_ms?: number | null;
  elapsed_ms?: number;
  started_utc?: string | null;
  finished_utc?: string | null;
  plan?: unknown;
}

export interface QueryPayload {
  query_id: string;
  conversation_id: string;
  status: QueryStatus;
  stage: string;
  question: string;
  created_utc?: string;
  answer: QueryAnswer | null;
  sql: { final: string | null; attempts: Attempt[]; validation: string } | null;
  meta: QueryMeta;
  trace_ref: string | null;
  error: { code: string; message: string } | null;
}

export interface HistoryItem {
  query_id: string;
  conversation_id: string;
  timestamp: string;
  database: string;
  db_id: string;
  question: string;
  status: QueryStatus;
  answer_type: string | null;
  elapsed_ms: number | null;
  row_count: number | null;
}

export interface ModelStatus {
  ollama_reachable: boolean;
  configured_model: string;
  model_available: boolean;
  available_models: string[];
  url: string;
  error?: string;
}

export interface AppStatus {
  app: { name: string; version: string };
  database: DbStatus;
  model: { configured: string; url: string };
  limits: { max_rows: number; timeout_s: number; num_predict: number };
  frontend_built: boolean;
}

/** One user turn as held by the UI (question + live or final payload). */
export interface Turn {
  key: string;
  question: string;
  conversationId: string | null;
  queryId: string | null;
  payload: QueryPayload | null;
  running: boolean;
  error: string | null;
  startedAt: number;
}
