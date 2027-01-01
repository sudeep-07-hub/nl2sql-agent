// Small pure helpers: SQL highlighting, CSV/TSV, clipboard, formatting.
import type { DbAccessInfo } from './types';

export function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

const SQL_KEYWORDS = new Set([
  'SELECT', 'FROM', 'WHERE', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER', 'FULL', 'CROSS',
  'ON', 'GROUP', 'BY', 'ORDER', 'HAVING', 'LIMIT', 'OFFSET', 'AS', 'AND', 'OR', 'NOT',
  'IN', 'IS', 'NULL', 'LIKE', 'BETWEEN', 'DISTINCT', 'CASE', 'WHEN', 'THEN', 'ELSE', 'END',
  'UNION', 'ALL', 'WITH', 'RECURSIVE', 'ASC', 'DESC', 'EXISTS', 'CAST', 'INSERT', 'UPDATE',
  'DELETE', 'CREATE', 'TABLE', 'VALUES', 'INTO', 'SET', 'INTERSECT', 'EXCEPT', 'GLOB',
]);

const SQL_FUNCS = new Set([
  'COUNT', 'SUM', 'AVG', 'MIN', 'MAX', 'COALESCE', 'IFNULL', 'NULLIF', 'LENGTH', 'LOWER',
  'UPPER', 'SUBSTR', 'ROUND', 'ABS', 'STRFTIME', 'DATE', 'GROUP_CONCAT', 'TOTAL', 'TYPEOF',
  'ROW_NUMBER', 'RANK', 'DENSE_RANK', 'OVER', 'PARTITION',
]);

const TOKEN_RE =
  /(--[^\n]*|\/\*[\s\S]*?\*\/)|('(?:[^']|'')*')|("(?:[^"]|"")*")|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)|(\s+)|([\s\S])/g;

/** Escape and wrap SQL tokens in span.tok-* classes (safe for innerHTML). */
export function highlightSql(sql: string): string {
  let out = '';
  let m: RegExpExecArray | null;
  TOKEN_RE.lastIndex = 0;
  while ((m = TOKEN_RE.exec(sql)) !== null) {
    const [tok, comment, single, quoted, num, word] = m;
    let cls = '';
    if (comment) cls = 'tok-comment';
    else if (single) cls = 'tok-string';
    else if (quoted) cls = 'tok-ident';
    else if (num) cls = 'tok-number';
    else if (word) {
      const up = word.toUpperCase();
      if (SQL_KEYWORDS.has(up)) cls = 'tok-keyword';
      else if (SQL_FUNCS.has(up)) cls = 'tok-fn';
    }
    out += cls ? `<span class="${cls}">${escapeHtml(tok)}</span>` : escapeHtml(tok);
  }
  return out;
}

export function csvCell(v: unknown): string {
  if (v === null || v === undefined) return '';
  let s = typeof v === 'object' ? JSON.stringify(v) : String(v);
  s = s.replace(/\r?\n/g, ' ');
  if (/[",]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

export function rowsToCsv(columns: string[], rows: unknown[][]): string {
  const lines = [columns.map(csvCell).join(',')];
  for (const r of rows) lines.push(r.map(csvCell).join(','));
  return lines.join('\r\n') + '\r\n';
}

export function rowsToTsv(columns: string[], rows: unknown[][]): string {
  const cell = (v: unknown) => {
    if (v === null || v === undefined) return '';
    return (typeof v === 'object' ? JSON.stringify(v) : String(v)).replace(/\r?\n/g, ' ');
  };
  const lines = [columns.map(cell).join('\t')];
  for (const r of rows) lines.push(r.map(cell).join('\t'));
  return lines.join('\n');
}

export function downloadText(filename: string, text: string, mime: string): void {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 500);
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* fall through */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

export function formatMs(ms?: number | null): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`;
}

/**
 * Row-count label for catalog metadata (tables, sidebar summary).
 * null/undefined = unknown cardinality (e.g. restricted catalogs): show
 * "rows unknown" -- never substitute 0. A real 0 is still shown as "0 rows".
 */
export function formatRowCount(n?: number | null): string {
  if (n === null || n === undefined || Number.isNaN(n)) return 'rows unknown';
  return `${n} rows`;
}

export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return 'NULL';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

export function shortTime(iso?: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export const STAGE_LABELS: Record<string, string> = {
  preparing: 'Preparing question',
  queued: 'Queued',
  retrieving_schema: 'Retrieving relevant schema',
  planning: 'Planning the query',
  generating: 'Generating SQL',
  validating: 'Validating query safety',
  executing: 'Running query',
  repairing: 'Repairing SQL after an error',
  completed: 'Completed',
  cannot_answer: 'Cannot answer',
  failed: 'Failed',
  cancelled: 'Cancelled',
  security_rejection: 'Blocked (security)',
};

export type AccessTone = 'restricted' | 'unrestricted' | 'unknown';

export interface AccessModeView {
  mode: AccessTone;
  label: string;
  detail: string;
}

/**
 * Human-readable access-mode indicator for the connected database.
 * "Read-only" (no writes) and "access policy" (table/column allow-list) are
 * different properties: never show the two as one. Unknown/missing access
 * metadata is reported as unknown -- never as restricted.
 */
export function accessModeView(access?: DbAccessInfo | null): AccessModeView {
  if (access?.mode === 'restricted') {
    return {
      mode: 'restricted',
      label: 'Read-only · Restricted access',
      detail: 'Queries are limited by the configured table and column access policy.',
    };
  }
  if (access?.mode === 'unrestricted') {
    return {
      mode: 'unrestricted',
      label: 'Read-only · Unrestricted database access',
      detail:
        'Queries cannot modify the database, but no table or column allow-list is configured. '
        + 'All database objects available to the application may be read.',
    };
  }
  return {
    mode: 'unknown',
    label: 'Read-only · access mode unknown',
    detail:
      'The access-policy status could not be determined. Do not assume table or column '
      + 'restrictions are active.',
  };
}
