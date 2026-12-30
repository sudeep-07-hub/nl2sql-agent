// Thin fetch wrapper. Every state-changing call carries the CSRF-style header
// the backend requires (X-Requested-With: nl2sql-analyst).

import type {
  AppStatus, DatabaseInfo, DbStatus, HistoryItem, ModelStatus, QueryPayload,
  QueryStatus, SchemaResponse,
} from './types';

const CSRF_HEADERS = { 'X-Requested-With': 'nl2sql-analyst' };

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(message: string, code: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method || 'GET').toUpperCase();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(method !== 'GET' ? CSRF_HEADERS : {}),
    ...((init.headers as Record<string, string>) || {}),
  };
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers });
  } catch {
    throw new ApiError('Cannot reach the backend. Is the NL2SQL server running?', 'network_error', 0);
  }
  if (!res.ok) {
    let code = 'error';
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      const detail = body?.detail;
      if (typeof detail === 'string') message = detail;
      else if (detail?.message) { message = detail.message; code = detail.code || code; }
    } catch { /* non-JSON error body */ }
    throw new ApiError(message, code, res.status);
  }
  return res.json() as Promise<T>;
}

export const api = {
  status: () => request<AppStatus>('/api/status'),
  modelStatus: () => request<ModelStatus>('/api/model/status'),

  dbStatus: () => request<DbStatus>('/api/database/status'),
  connect: (path: string) => request<{
    connected: boolean; database: DatabaseInfo; tables: string[];
    catalog: { cached: boolean }; summary: DatabaseInfo['summary'];
  }>('/api/database/connect', { method: 'POST', body: JSON.stringify({ path }) }),
  disconnect: () => request<{ connected: boolean }>('/api/database/disconnect', { method: 'POST' }),
  schema: () => request<SchemaResponse>('/api/database/schema'),

  ask: (question: string, conversationId: string | null) =>
    request<{ query_id: string; conversation_id: string; status: QueryStatus; stage: string }>(
      '/api/query', {
        method: 'POST',
        body: JSON.stringify({ question, conversation_id: conversationId }),
      }),
  query: (id: string) => request<QueryPayload>(`/api/query/${encodeURIComponent(id)}`),
  cancel: (id: string) =>
    request<{ query_id: string; cancel_requested: boolean; status: QueryStatus }>(
      `/api/query/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),

  history: () => request<{ items: HistoryItem[] }>('/api/history'),
  clearHistory: () => request<{ cleared: boolean; removed_traces: number }>(
    '/api/history', { method: 'DELETE' }),
  trace: (id: string) => request<Record<string, unknown>>(`/api/traces/${encodeURIComponent(id)}`),
};
