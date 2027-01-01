import { useEffect, useState } from 'react';
import {
  AlertTriangle, Ban, Check, ChevronDown, ChevronUp, Copy, Database, Download,
  FileCode2, Loader2, XCircle,
} from 'lucide-react';
import type { Turn } from '../types';
import {
  copyText, downloadText, formatCell, formatMs, highlightSql, rowsToCsv, rowsToTsv,
  shortTime,
} from '../utils';

const STATUS_LABEL: Record<string, string> = {
  completed: 'Completed', cannot_answer: 'Cannot answer', failed: 'Failed',
  cancelled: 'Cancelled', running: 'Running', queued: 'Queued',
  security_rejection: 'Blocked (security)',
};
const STATUS_CLASS: Record<string, string> = {
  completed: 'ok', cannot_answer: 'warn', failed: 'bad', cancelled: '', running: 'accent', queued: 'accent',
  security_rejection: 'bad',
};

export function AnswerCard({ turn, onCancel }: { turn: Turn; onCancel: () => void }) {
  const p = turn.payload;
  const [showDetails, setShowDetails] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const running = turn.running;

  useEffect(() => {
    if (!running) return;
    setElapsed(Math.floor((Date.now() - turn.startedAt) / 1000));
    const id = window.setInterval(
      () => setElapsed(Math.floor((Date.now() - turn.startedAt) / 1000)), 500);
    return () => window.clearInterval(id);
  }, [running, turn.startedAt]);

  async function doCopy(label: string, text: string) {
    const ok = await copyText(text);
    if (ok) {
      setCopied(label);
      window.setTimeout(() => setCopied((c) => (c === label ? null : c)), 1500);
    }
  }

  if (running) {
    const stage = p?.stage || 'preparing';
    return (
      <div className="a-card">
        <div className="stage">
          <span className="spinner" />
          <span>{STAGE_LABEL[stage] || stage}</span>
          <span className="elapsed">{elapsed}s</span>
          <button className="btn small ghost" onClick={onCancel} title="Stop at the next step boundary">
            Cancel
          </button>
        </div>
        <div className="hint">
          Local inference is slow (qwen3:4b ≈ 8–19 tokens/s); the stage above is reported by the backend.
        </div>
      </div>
    );
  }

  if (turn.error) {
    return (
      <div className="a-card">
        <div className="a-head">
          <span className="pill bad"><XCircle size={12} /> Error</span>
        </div>
        <div className="error-text">{turn.error}</div>
      </div>
    );
  }
  if (!p) return null;

  const answer = p.answer;
  const sql = p.sql;
  const attempts = sql?.attempts ?? [];
  const finalSql = sql?.final || '';
  const rows = answer?.rows ?? [];
  const cols = answer?.columns ?? [];
  const canCopyResult = cols.length > 0 && (rows.length > 0 || !!answer);
  const showAttempts = attempts.length > 1 || (attempts.length === 1 && !finalSql);
  const meta = p.meta || {};

  return (
    <div className="a-card">
      <div className="a-head">
        <span className={`pill ${STATUS_CLASS[p.status] || ''}`}>
          {p.status === 'completed' && <Check size={12} />}
          {p.status === 'failed' && <XCircle size={12} />}
          {p.status === 'cannot_answer' && <Ban size={12} />}
          {STATUS_LABEL[p.status] || p.status}
        </span>
        <span className="hint">
          {formatMs(meta.elapsed_ms)} · {shortTime(meta.finished_utc || undefined)} · {p.query_id}
        </span>
      </div>

      {answer && (
        <div className={`a-summary ${answer.kind === 'message' ? 'muted' : ''}`}>
          {answer.kind === 'message' && <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />}
          {answer.summary}
        </div>
      )}

      {answer && p.status === 'completed' && cols.length > 0 && (
        rows.length > 0 ? (
          <div className="result-wrap">
            <table className="result">
              <thead>
                <tr>{cols.map((c, i) => <th key={i}>{c}</th>)}</tr>
              </thead>
              <tbody>
                {rows.slice(0, 1000).map((r, i) => (
                  <tr key={i}>
                    {r.map((v, j) => (
                      <td key={j} className={v === null || v === undefined ? 'null' : (typeof v === 'number' ? 'num' : '')}>
                        {formatCell(v)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="hint">The query returned no rows.</div>
        )
      )}

      {answer?.truncated && (
        <div className="trunc-banner">
          Result truncated at {answer.row_count} rows (limit {answer.limits?.max_rows ?? '—'}). More rows exist —
          add a WHERE clause or an aggregate, or raise NL2SQL_MAX_ROWS.
        </div>
      )}

      <div className="actions">
        {finalSql && (
          <button className="btn small" onClick={() => doCopy('sql', finalSql)}>
            {copied === 'sql' ? <Check size={13} /> : <Copy size={13} />} Copy SQL
          </button>
        )}
        {canCopyResult && rows.length > 0 && (
          <button className="btn small" onClick={() => doCopy('rows', rowsToTsv(cols, rows))}>
            {copied === 'rows' ? <Check size={13} /> : <Copy size={13} />} Copy result
          </button>
        )}
        {cols.length > 0 && (
          <button
            className="btn small"
            onClick={() => downloadText(`nl2sql-${p.query_id}.csv`, rowsToCsv(cols, rows), 'text/csv')}
          >
            <Download size={13} /> Export CSV
          </button>
        )}
        <span className="spacer" />
        <button className="link-btn" onClick={() => setShowDetails((v) => !v)}>
          {showDetails ? <ChevronUp size={13} /> : <ChevronDown size={13} />}{' '}
          {showDetails ? 'Hide details' : 'Execution details'}
        </button>
      </div>

      {showAttempts && (
        <div className="sql-panel">
          <div className="sql-head">
            <span><FileCode2 size={12} style={{ verticalAlign: '-2px', marginRight: 5 }} />
              SQL attempts ({attempts.length})</span>
            <span>final: {sql?.validation}</span>
          </div>
          {attempts.map((a) => (
            <div className="attempt" key={a.step}>
              <div className="attempt-head">
                <span className={`pill ${a.ok ? 'ok' : 'bad'}`}>Attempt {a.step + 1}</span>
                <span className="hint">
                  {a.ok ? `${a.rows ?? 0} rows${a.truncated ? ' (truncated)' : ''} · ${formatMs(a.exec_ms)}`
                        : 'failed'}
                </span>
                {!a.ok && a.error_type && a.error_type !== 'none' && (
                  <span className="tag" title="error class">{a.error_type}</span>
                )}
              </div>
              <pre dangerouslySetInnerHTML={{ __html: highlightSql(a.sql) }} />
              {a.error && <div className="err mono">{a.error}</div>}
            </div>
          ))}
        </div>
      )}

      {finalSql && (
        <div className="sql-panel">
          <div className="sql-head">
            <span><FileCode2 size={12} style={{ verticalAlign: '-2px', marginRight: 5 }} />
              {p.status === 'completed' ? 'SQL executed' : 'Last SQL attempted'}</span>
            <button className="link-btn" onClick={() => doCopy('sql', finalSql)}>
              {copied === 'sql' ? 'Copied' : 'Copy'}
            </button>
          </div>
          <pre className="sql-body" dangerouslySetInnerHTML={{ __html: highlightSql(finalSql) }} />
        </div>
      )}

      {showDetails && (
        <>
          <div className="details-grid">
            <Detail k="Model" v={`${meta.model ?? '—'} (${meta.policy ?? 'direct'})`} />
            <Detail k="Database" v={meta.database?.name ?? '—'} />
            <Detail k="Linked tables"
              v={(meta.linked_tables ?? []).map(
                (t) => `${t} (${(meta.link_scores?.[t] ?? 0).toFixed(2)})`).join(', ') || '—'} />
            <Detail k="Schema block" v={`${meta.schema_chars ?? '—'} chars`} />
            <Detail k="Model calls" v={`${meta.llm_calls ?? 0} (${meta.cached_calls ?? 0} cached)`} />
            <Detail k="Tokens" v={`${meta.prompt_tokens ?? 0} prompt + ${meta.completion_tokens ?? 0} completion`} />
            <Detail k="LLM time" v={formatMs(meta.llm_ms ?? undefined)} />
            <Detail k="Wall time" v={formatMs(meta.elapsed_ms)} />
            <Detail k="Validation" v={sql?.validation ?? 'not executed'} />
            <Detail k="Query id" v={p.query_id} />
            <Detail k="Started" v={shortTime(meta.started_utc)} />
            <Detail k="Finished" v={shortTime(meta.finished_utc)} />
          </div>
          {meta.plan !== null && meta.plan !== undefined && (
            <pre className="details-json">{JSON.stringify(meta.plan, null, 2)}</pre>
          )}
        </>
      )}
    </div>
  );
}

const STAGE_LABEL: Record<string, string> = {
  preparing: 'Preparing question',
  queued: 'Queued',
  retrieving_schema: 'Retrieving relevant schema',
  planning: 'Planning the query',
  generating: 'Generating SQL',
  validating: 'Validating query safety',
  executing: 'Running query',
  repairing: 'Repairing SQL after an error',
};

function Detail({ k, v }: { k: string; v: string }) {
  return (
    <div className="detail">
      <span className="k">{k}</span>
      <span className="v">{v}</span>
    </div>
  );
}
