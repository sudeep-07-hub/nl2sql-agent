import { useCallback, useEffect, useRef, useState } from 'react';
import { Database, Sparkles } from 'lucide-react';
import { api } from './api';
import { TERMINAL } from './types';
import type {
  DbStatus, HistoryItem, ModelStatus, QueryPayload, QueryStatus, SchemaResponse, Turn,
} from './types';
import { AnswerCard } from './components/AnswerCard';
import { Composer } from './components/Composer';
import { ModelPill, Sidebar } from './components/Sidebar';

const sleep = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

export default function App() {
  const [model, setModel] = useState<ModelStatus | null>(null);
  const [db, setDb] = useState<DbStatus | null>(null);
  const [schema, setSchema] = useState<SchemaResponse | null>(null);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [composer, setComposer] = useState('');
  const [connecting, setConnecting] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);
  const [theme, setTheme] = useState<'dark' | 'light'>(
    () => (localStorage.getItem('nl2sql-theme') === 'light' ? 'light' : 'dark'));
  const [backendError, setBackendError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const activeRef = useRef<string | null>(null);
  const threadRef = useRef<HTMLDivElement | null>(null);

  const connected = !!db?.connected;
  const running = turns.some((t) => t.running);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('nl2sql-theme', theme);
  }, [theme]);

  const refreshModel = useCallback(async () => {
    try { setModel(await api.modelStatus()); } catch { /* surfaced by /api/status check */ }
  }, []);

  const refreshHistory = useCallback(async () => {
    try { const h = await api.history(); setHistory(h.items); } catch { /* ignore */ }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const st = await api.status();
        if (cancelled) return;
        setBackendError(null);
        setDb(st.database);
        await refreshModel();
        if (st.database.connected) {
          try { setSchema(await api.schema()); } catch { /* ignore */ }
        }
        await refreshHistory();
      } catch (e) {
        if (!cancelled) setBackendError(e instanceof Error ? e.message : String(e));
      }
    })();
    const timer = window.setInterval(() => { refreshModel(); }, 20000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [refreshModel, refreshHistory]);

  useEffect(() => {
    const el = threadRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns]);

  function patchTurn(key: string, patch: Partial<Turn>) {
    setTurns((prev) => prev.map((t) => (t.key === key ? { ...t, ...patch } : t)));
  }

  async function handleConnect(path: string) {
    setConnecting(true);
    setConnectError(null);
    try {
      await api.connect(path);
      setDb(await api.dbStatus());
      setSchema(await api.schema());
      setTurns([]);
      setConversationId(null);
      setComposer('');
      setNotice(null);
      await refreshHistory();
    } catch (e) {
      setConnectError(e instanceof Error ? e.message : String(e));
    } finally {
      setConnecting(false);
    }
  }

  async function handleDisconnect() {
    try { await api.disconnect(); } catch { /* ignore */ }
    setDb({ connected: false, database: null });
    setSchema(null);
    setTurns([]);
    setConversationId(null);
    setComposer('');
    setNotice(null);
  }

  function handleNewConversation() {
    if (running) return;
    setTurns([]);
    setConversationId(null);
    setComposer('');
    setNotice(null);
  }

  async function handleToggleTheme() {
    setTheme((t) => (t === 'dark' ? 'light' : 'dark'));
  }

  async function handleClearHistory() {
    if (!window.confirm('Delete local question history and trace files? The database itself is never touched.')) return;
    try {
      const r = await api.clearHistory();
      await refreshHistory();
      setNotice(`Cleared local history (${r.removed_traces} trace files removed).`);
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  }

  async function pollQuery(key: string, qid: string) {
    try {
      for (;;) {
        await sleep(600);
        const p: QueryPayload = await api.query(qid);
        const done = TERMINAL.includes(p.status as QueryStatus);
        patchTurn(key, { payload: p, running: !done });
        if (done) break;
      }
      await refreshHistory();
    } catch (e) {
      patchTurn(key, { running: false, error: e instanceof Error ? e.message : String(e) });
    } finally {
      patchTurn(key, { running: false });
      if (activeRef.current === qid) activeRef.current = null;
    }
  }

  async function handleAsk() {
    const q = composer.trim();
    if (!q || activeRef.current) return;
    const key = `local-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    const turn: Turn = {
      key, question: q, conversationId, queryId: null, payload: null,
      running: true, error: null, startedAt: Date.now(),
    };
    setTurns((prev) => [...prev, turn]);
    setComposer('');
    setNotice(null);
    try {
      const sub = await api.ask(q, conversationId);
      activeRef.current = sub.query_id;
      patchTurn(key, { queryId: sub.query_id, conversationId: sub.conversation_id });
      setConversationId(sub.conversation_id);
      await pollQuery(key, sub.query_id);
    } catch (e) {
      patchTurn(key, { running: false, error: e instanceof Error ? e.message : String(e) });
    }
  }

  async function handleCancel() {
    const cur = turns.find((t) => t.running && t.queryId);
    if (!cur?.queryId) return;
    try { await api.cancel(cur.queryId); } catch { /* the poll loop will land on the terminal state */ }
  }

  const firstTable = schema?.tables[0];
  const firstCol = firstTable?.columns.find((c) => c.kind === 'text') ?? firstTable?.columns[0];
  const examples = [
    firstTable ? `How many rows are in ${firstTable.name}?` : 'How many rows are in each table?',
    firstTable ? `Show the first 5 rows of ${firstTable.name}.` : 'Show the first 5 rows of a table.',
    firstTable && firstCol
      ? `List the distinct values of ${firstCol.name} in ${firstTable.name}.`
      : 'List the distinct values of a column.',
  ];

  const showEmptyConnected = !backendError && connected && turns.length === 0;

  return (
    <div className="app">
      <Sidebar
        db={db}
        schema={schema}
        model={model}
        history={history}
        theme={theme}
        connecting={connecting}
        connectError={connectError}
        onConnect={handleConnect}
        onDisconnect={handleDisconnect}
        onNewConversation={handleNewConversation}
        onToggleTheme={handleToggleTheme}
        onClearHistory={handleClearHistory}
        onPickQuestion={(q) => setComposer(q)}
      />

      <main className="workspace">
        <header className="topbar">
          <div className="title">
            <h1>{db?.database?.name ?? 'NL2SQL — Local AI Database Analyst'}</h1>
            {db?.connected && <span className="pill accent">read-only</span>}
          </div>
          <div className="chips">
            {db?.database && <span className="pill">{db.database.summary.tables} tables</span>}
            <ModelPill model={model} />
          </div>
        </header>

        <div className="thread" ref={threadRef}>
          {backendError && (
            <div className="thread-inner">
              <div className="a-card">
                <div className="a-summary" style={{ color: 'var(--bad)' }}>{backendError}</div>
                <div className="hint">
                  Start the backend from the repo root: <code>./scripts/run_app.sh</code> (or
                  {' '}<code>PYTHONPATH=src python3 -m uvicorn nl2sql.api.app:app --port 8765</code>), then reload.
                </div>
              </div>
            </div>
          )}

          {!backendError && !connected && (
            <div className="empty">
              <Database size={34} />
              <h2>Ask your SQLite database questions in plain English</h2>
              <p>
                Connect a database file on this machine. The app reads its schema, lets a local model
                (Ollama <code>qwen3:4b</code>) write SQL, validates it, and runs it through a read-only
                guarded executor. Your database is never modified and nothing leaves this machine.
              </p>
              <p className="hint">
                Enter the path in the sidebar (for example <code>/Users/you/data/company.db</code>) and press
                {' '}<b>Connect read-only</b>.
              </p>
            </div>
          )}

          {showEmptyConnected && (
            <div className="empty">
              <Sparkles size={28} />
              <h2>Connected to {db?.database?.name}</h2>
              <p>Ask a question below — or start with one of these:</p>
              <div className="examples">
                {examples.map((ex) => (
                  <button key={ex} className="example" onClick={() => setComposer(ex)}>{ex}</button>
                ))}
              </div>
              <p className="hint">
                Follow-up questions keep the previous turn as context. Every answer shows the SQL that ran
                and its execution details.
              </p>
            </div>
          )}

          {turns.length > 0 && (
            <div className="thread-inner">
              {turns.map((t) => (
                <div className="turn" key={t.key}>
                  <div className="q-row"><div className="q-bubble">{t.question}</div></div>
                  <AnswerCard turn={t} onCancel={handleCancel} />
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="composer-wrap">
          {notice && <div className="notice" style={{ maxWidth: 980, margin: '0 auto 8px' }}>{notice}</div>}
          <Composer
            value={composer}
            onChange={setComposer}
            onSubmit={handleAsk}
            onCancel={handleCancel}
            running={running}
            disabled={!connected || !!backendError}
          />
          <div className="composer-hint">
            <span>Enter to ask · Shift+Enter for a new line · answers come from real query results, never invented text</span>
            <span>{running ? 'Running…' : `Local model: ${model?.configured_model ?? 'qwen3:4b'}`}</span>
          </div>
        </div>
      </main>
    </div>
  );
}
