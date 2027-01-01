import { useState } from 'react';
import {
  AlertTriangle, Database, Loader2, Lock, Moon, Plus, Sun, Table2, Trash2, Unlock, Unplug,
} from 'lucide-react';
import type { DbAccessInfo, DbStatus, HistoryItem, ModelStatus, SchemaResponse } from '../types';
import { accessModeView, formatRowCount, shortTime } from '../utils';

export function ModelPill({ model }: { model: ModelStatus | null }) {
  if (!model) return <span className="pill"><span className="dot" /> Checking model…</span>;
  if (!model.ollama_reachable) {
    return (
      <span className="pill bad" title={model.error ?? 'Ollama is not reachable'}>
        <span className="dot" /> Ollama offline
      </span>
    );
  }
  if (!model.model_available) {
    return (
      <span className="pill warn" title={`Available models: ${model.available_models.join(', ') || 'none'}`}>
        <span className="dot" /> {model.configured_model} not pulled
      </span>
    );
  }
  return (
    <span className="pill ok" title={`${model.configured_model} @ ${model.url}`}>
      <span className="dot" /> {model.configured_model} ready
    </span>
  );
}

/** Persistent access-mode indicator (read-only execution vs table/column allow-list). */
export function AccessModeNote({ access }: { access?: DbAccessInfo | null }) {
  const view = accessModeView(access);
  const Icon = view.mode === 'restricted' ? Lock : view.mode === 'unrestricted' ? Unlock : AlertTriangle;
  return (
    <div className={`access-mode ${view.mode}`} role="status" aria-live="polite" data-access-mode={view.mode}>
      <div className="access-title">
        <Icon size={12} aria-hidden="true" />
        <span>{view.label}</span>
      </div>
      <div className="access-detail">{view.detail}</div>
    </div>
  );
}

interface SidebarProps {
  db: DbStatus | null;
  schema: SchemaResponse | null;
  model: ModelStatus | null;
  history: HistoryItem[];
  theme: 'dark' | 'light';
  connecting: boolean;
  connectError: string | null;
  onConnect: (path: string) => void;
  onDisconnect: () => void;
  onNewConversation: () => void;
  onToggleTheme: () => void;
  onClearHistory: () => void;
  onPickQuestion: (q: string) => void;
}

export function Sidebar(props: SidebarProps) {
  const { db, schema, model, history, theme, connecting, connectError } = props;
  const [path, setPath] = useState('');
  const connected = !!(db?.connected && db.database);
  const database = db?.database ?? null;

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark"><Database size={16} /></div>
        <div>
          <div className="brand-name">NL2SQL Analyst</div>
          <div className="brand-sub">local · read-only</div>
        </div>
      </div>

      <div className="sidebar-scroll">
        <div className="side-section">
          <div className="side-title">Model</div>
          <div><ModelPill model={model} /></div>
        </div>

        <div className="side-section">
          <div className="side-title">Database</div>
          {connected && database ? (
            <div className="db-card">
              <div className="row">
                <span className="name">{database.name}</span>
                <span className="pill ok"><span className="dot" /> Connected</span>
              </div>
              <div className="path" title={database.path}>{database.path}</div>
              <div className="row">
                <span className="meta">
                  {database.summary.tables} tables · {database.summary.columns} cols · {formatRowCount(database.summary.rows)}
                </span>
                <span className="pill ok">Read-only</span>
              </div>
              <AccessModeNote access={database.access} />
              <div>
                <button className="btn small" onClick={props.onDisconnect}>
                  <Unplug size={13} /> Disconnect
                </button>
              </div>
            </div>
          ) : (
            <form
              className="field"
              onSubmit={(e) => {
                e.preventDefault();
                if (path.trim() && !connecting) props.onConnect(path.trim());
              }}
            >
              <label className="hint" htmlFor="dbfile">Path to a SQLite file on this machine</label>
              <input
                id="dbfile"
                className="input mono"
                placeholder="/Users/you/data/company.db"
                value={path}
                onChange={(e) => setPath(e.target.value)}
                spellCheck={false}
                autoComplete="off"
              />
              {connectError && <div className="error-text">{connectError}</div>}
              <button className="btn primary" type="submit" disabled={connecting || !path.trim()}>
                {connecting ? <Loader2 size={14} className="spin" /> : <Database size={14} />}
                Connect read-only
              </button>
              <div className="hint">
                Only files inside the folders configured in <code>NL2SQL_DB_ROOTS</code> (default: your home folder) are accepted.
              </div>
            </form>
          )}
        </div>

        {connected && schema && (
          <div className="side-section">
            <div className="side-title">Tables ({schema.tables.length})</div>
            <div className="tables">
              {schema.tables.map((t) => (
                <details className="tbl-item" key={t.name}>
                  <summary>
                    <span className="tbl-name">
                      <Table2 size={12} style={{ verticalAlign: '-1px', marginRight: 5 }} />
                      {t.name}
                    </span>
                    <span className="tag">{t.type === 'view' ? 'view' : formatRowCount(t.row_count)}</span>
                  </summary>
                  <div className="tbl-cols">
                    {t.columns.map((c) => (
                      <div className="tbl-col" key={c.name}>
                        <span className="cname">{c.name}</span>
                        <span className="ctype">{c.type || 'TEXT'}</span>
                        {c.pk && <span className="tag pk">PK</span>}
                        {c.fk && (
                          <span className="tag fk" title={`references ${c.fk.table}.${c.fk.column ?? '?'}`}>FK</span>
                        )}
                      </div>
                    ))}
                  </div>
                </details>
              ))}
            </div>
          </div>
        )}

        <div className="side-section">
          <div className="side-title">Recent queries</div>
          {history.length === 0 ? (
            <div className="hint">No questions yet.</div>
          ) : (
            <div className="recent">
              {history.slice(0, 12).map((h) => (
                <button
                  className="recent-item"
                  key={h.query_id}
                  onClick={() => props.onPickQuestion(h.question)}
                  title="Put this question back in the composer"
                >
                  <span className={`sdot ${h.status}`} />
                  <span className="q">{h.question}</span>
                  <span className="t">{shortTime(h.timestamp)}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="side-footer">
        <button className="btn small" onClick={props.onNewConversation} title="Start a fresh conversation (clears follow-up context)">
          <Plus size={13} /> New conversation
        </button>
        <span style={{ flex: 1 }} />
        <button className="btn small ghost" onClick={props.onToggleTheme} title="Toggle light/dark theme">
          {theme === 'dark' ? <Sun size={13} /> : <Moon size={13} />}
        </button>
        <button
          className="btn small ghost danger"
          onClick={props.onClearHistory}
          disabled={history.length === 0}
          title="Delete local history and traces (never touches the database)"
        >
          <Trash2 size={13} />
        </button>
      </div>
    </aside>
  );
}
