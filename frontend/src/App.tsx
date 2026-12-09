import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowUp, Download, LayoutDashboard, Loader2, MessageSquare, Moon, Square, Sun, X } from "lucide-react";
import { api, ApiError, streamChat } from "./api";
import type { Health, Message, SessionState, Step, Table } from "./types";
import { ThemeContext, useTheme } from "./theme";
import { Sidebar } from "./components/Sidebar";
import { AnswerCard } from "./components/AnswerCard";
import { Dashboard } from "./components/Dashboard";
import { DataTable } from "./components/DataTable";

const EXAMPLES = [
  "Which region generated the highest revenue?",
  "Show monthly sales trends.",
  "Which products are underperforming?",
  "What are the top five customers?",
  "Detect anomalies in the dataset.",
  "Forecast revenue for the next 3 months.",
];

function turnsToMessages(s: SessionState): Message[] {
  return s.turns.map((t) => ({
    id: t.id,
    question: t.question,
    answer: t.answer,
    streaming: false,
    mode: t.mode,
    steps: t.steps,
    artifacts: t.artifacts,
    followups: [],
    latency_ms: t.latency_ms,
    usage: t.usage,
    error: t.error ?? undefined,
  }));
}

export default function App() {
  const [theme, toggleTheme] = useTheme();
  const [health, setHealth] = useState<Health | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [tables, setTables] = useState<Table[]>([]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [view, setView] = useState<"chat" | "dashboard">("chat");
  const [input, setInput] = useState("");
  const [busyUpload, setBusyUpload] = useState(false);
  const [uploadLog, setUploadLog] = useState<{ ok: boolean; text: string }[]>([]);
  const [preview, setPreview] = useState<{ name: string; columns: string[]; rows: unknown[][]; total: number } | null>(null);
  const [fatal, setFatal] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const streaming = messages.some((m) => m.streaming);

  // ---- session bootstrap (survives reloads while the server keeps the session)
  useEffect(() => {
    api.health().then(setHealth).catch(() => setFatal("Can't reach the DataLens API. Is the backend running on :8000?"));
    const saved = localStorage.getItem("datalens-session");
    const boot = async () => {
      try {
        if (saved) {
          const s = await api.getSession(saved);
          setSessionId(s.session_id);
          setTables(s.tables);
          setMessages(turnsToMessages(s));
          return;
        }
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) throw e;
      }
      const s = await api.createSession();
      localStorage.setItem("datalens-session", s.session_id);
      setSessionId(s.session_id);
      setTables([]);
      setMessages([]);
    };
    boot().catch((e) => setFatal(String(e.message ?? e)));
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  const newSession = async () => {
    abortRef.current?.abort();
    const s = await api.createSession();
    localStorage.setItem("datalens-session", s.session_id);
    setSessionId(s.session_id);
    setTables([]);
    setMessages([]);
    setUploadLog([]);
  };

  const logResults = (results: { filename: string; ok: boolean; table?: string; rows?: number; error?: string }[]) =>
    setUploadLog(
      results.map((r) => ({
        ok: r.ok,
        text: r.ok ? `${r.filename} → ${r.table} (${r.rows?.toLocaleString()} rows)` : `${r.filename}: ${r.error}`,
      })),
    );

  const upload = async (files: File[]) => {
    if (!sessionId) return;
    setBusyUpload(true);
    try {
      const res = await api.upload(sessionId, files);
      setTables(res.tables);
      logResults(res.results);
    } catch (e: any) {
      setUploadLog([{ ok: false, text: e.message }]);
    } finally {
      setBusyUpload(false);
    }
  };

  const loadSamples = async () => {
    if (!sessionId) return;
    setBusyUpload(true);
    try {
      const res = await api.loadSamples(sessionId);
      setTables(res.tables);
      logResults(res.results);
    } catch (e: any) {
      setUploadLog([{ ok: false, text: e.message }]);
    } finally {
      setBusyUpload(false);
    }
  };

  const removeTable = async (name: string) => {
    if (!sessionId) return;
    const s = await api.deleteTable(sessionId, name);
    setTables(s.tables);
  };

  const openPreview = async (name: string) => {
    if (!sessionId) return;
    const p = await api.preview(sessionId, name);
    setPreview({ name, columns: p.columns, rows: p.rows, total: p.total_rows });
  };

  const patch = (id: string, fn: (m: Message) => Message) =>
    setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m)));

  const ask = useCallback(
    async (question: string) => {
      const q = question.trim();
      if (!q || !sessionId || streaming) return;
      setView("chat");
      setInput("");
      const id = crypto.randomUUID();
      setMessages((ms) => [...ms, { id, question: q, answer: "", streaming: true, steps: [], artifacts: [], followups: [] }]);
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      try {
        await streamChat(
          sessionId,
          q,
          (type, data) => {
            patch(id, (m) => {
              switch (type) {
                case "start":
                  return { ...m, mode: data.mode };
                case "thinking": {
                  const last = m.steps[m.steps.length - 1];
                  if (last?.kind === "thinking" && last.open) {
                    const steps = [...m.steps];
                    steps[steps.length - 1] = { ...last, text: last.text + data.text };
                    return { ...m, steps };
                  }
                  return { ...m, steps: [...m.steps, { kind: "thinking", text: data.text, open: true }] };
                }
                case "thinking_end": {
                  const last = m.steps[m.steps.length - 1];
                  if (last?.open) {
                    const steps = [...m.steps];
                    steps[steps.length - 1] = { ...last, open: false };
                    return { ...m, steps };
                  }
                  return m;
                }
                case "step":
                  return { ...m, steps: [...m.steps, data as Step] };
                case "narration":
                  // Text streamed before tool calls is narration: move it into the trace.
                  return { ...m, answer: "", steps: [...m.steps, { kind: "narration", text: data.text }] };
                case "token":
                  return { ...m, answer: m.answer + data.text };
                case "sql":
                case "table":
                case "chart":
                case "anomalies":
                case "forecast":
                  return { ...m, artifacts: [...m.artifacts, { type, data } as any] };
                case "notice":
                  return { ...m, notice: data.text };
                case "error":
                  return { ...m, error: data.message };
                case "done":
                  return {
                    ...m,
                    streaming: false,
                    answer: data.answer || m.answer,
                    followups: data.followups ?? [],
                    mode: data.mode,
                    latency_ms: data.latency_ms,
                    usage: data.usage,
                  };
                default:
                  return m;
              }
            });
          },
          ctrl.signal,
        );
      } catch (e: any) {
        if (e.name !== "AbortError") patch(id, (m) => ({ ...m, error: e.message }));
        if (e instanceof ApiError && e.status === 404) {
          patch(id, (m) => ({ ...m, error: "Your session expired. Start a new session and reload the data." }));
        }
      } finally {
        patch(id, (m) => ({ ...m, streaming: false }));
      }
    },
    [sessionId, streaming],
  );

  const stop = () => abortRef.current?.abort();

  return (
    <ThemeContext.Provider value={theme}>
      <div className="app">
        <Sidebar
          tables={tables}
          busy={busyUpload}
          uploadMessages={uploadLog}
          onUpload={upload}
          onSamples={loadSamples}
          onPreview={openPreview}
          onDelete={removeTable}
        />
        <main className="main">
          <header className="topbar">
            <nav className="tabs" role="tablist">
              <button role="tab" aria-selected={view === "chat"} className={view === "chat" ? "active" : ""} onClick={() => setView("chat")}>
                <MessageSquare size={15} /> Ask
              </button>
              <button
                role="tab"
                aria-selected={view === "dashboard"}
                className={view === "dashboard" ? "active" : ""}
                onClick={() => setView("dashboard")}
              >
                <LayoutDashboard size={15} /> Dashboard
              </button>
            </nav>
            <div className="topbar-right">
              {health && (
                <span className={`mode-pill ${health.mode}`} title={health.mode === "llm" ? `LLM tool-calling agent (${health.provider})` : "No API key: deterministic offline analyst"}>
                  <span className="dot" /> {health.mode === "llm" ? health.model : "Offline mode"}
                </span>
              )}
              {sessionId && messages.length > 0 && (
                <div className="export">
                  <a className="btn ghost" href={api.exportUrl(sessionId, "html")} download>
                    <Download size={14} /> Report
                  </a>
                  <a className="btn ghost" href={api.exportUrl(sessionId, "md")} download title="Markdown">
                    .md
                  </a>
                </div>
              )}
              <button className="btn ghost" onClick={newSession} title="Start a new session">
                New session
              </button>
              <button className="icon-btn" onClick={toggleTheme} title="Toggle theme" aria-label="Toggle theme">
                {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
              </button>
            </div>
          </header>

          {fatal && <div className="error-box banner">{fatal}</div>}

          {view === "dashboard" && sessionId ? (
            <Dashboard sessionId={sessionId} tables={tables} />
          ) : (
            <>
              <section className="conversation">
                {messages.length === 0 ? (
                  <div className="empty">
                    <h1>Ask your data anything.</h1>
                    <p>
                      Upload one or more CSVs, then ask in plain English. Every answer is backed by a real query you can
                      inspect, with charts, anomaly explanations and the reasoning behind it.
                    </p>
                    {tables.length === 0 && (
                      <button className="btn primary" onClick={loadSamples} disabled={busyUpload || !sessionId}>
                        {busyUpload ? <Loader2 size={15} className="spin" /> : null} Try it with sample sales data
                      </button>
                    )}
                    <div className="examples">
                      {EXAMPLES.map((e) => (
                        <button key={e} className="chip" disabled={!tables.length} onClick={() => ask(e)}>
                          {e}
                        </button>
                      ))}
                    </div>
                  </div>
                ) : (
                  messages.map((m) => <AnswerCard key={m.id} msg={m} onAsk={ask} />)
                )}
                <div ref={bottomRef} />
              </section>
              <form
                className="composer"
                onSubmit={(e) => {
                  e.preventDefault();
                  ask(input);
                }}
              >
                <textarea
                  value={input}
                  placeholder={tables.length ? "Ask a question about your data…" : "Load data first, then ask a question…"}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      ask(input);
                    }
                  }}
                  rows={1}
                  aria-label="Question"
                  disabled={!sessionId}
                />
                {streaming ? (
                  <button type="button" className="send stop" onClick={stop} title="Stop">
                    <Square size={14} />
                  </button>
                ) : (
                  <button type="submit" className="send" disabled={!input.trim() || !tables.length} title="Send">
                    <ArrowUp size={16} />
                  </button>
                )}
              </form>
            </>
          )}
        </main>

        {preview && (
          <div className="modal-backdrop" onClick={() => setPreview(null)}>
            <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label={`Preview of ${preview.name}`}>
              <header>
                <strong className="mono">{preview.name}</strong>
                <span className="muted small">
                  first {preview.rows.length} of {preview.total.toLocaleString()} rows
                </span>
                <button className="icon-btn" onClick={() => setPreview(null)} aria-label="Close">
                  <X size={16} />
                </button>
              </header>
              <DataTable columns={preview.columns} rows={preview.rows} maxHeight={520} />
            </div>
          </div>
        )}
      </div>
    </ThemeContext.Provider>
  );
}
