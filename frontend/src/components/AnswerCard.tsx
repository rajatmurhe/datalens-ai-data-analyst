import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertCircle,
  BarChart3,
  Brain,
  CheckCircle2,
  ChevronRight,
  Code2,
  Database,
  LineChart as LineIcon,
  Loader2,
  Search,
  Sparkles,
  TriangleAlert,
  XCircle,
} from "lucide-react";
import type { Message, Step } from "../types";
import { ArtifactList } from "./Artifacts";

const TOOL_ICON: Record<string, React.ReactNode> = {
  run_sql: <Database size={13} />,
  create_chart: <BarChart3 size={13} />,
  detect_anomalies: <TriangleAlert size={13} />,
  forecast: <LineIcon size={13} />,
  profile_dataset: <Search size={13} />,
  find_values: <Search size={13} />,
};

function stripFollowups(text: string): string {
  return text.replace(/^\s*[*_]*\s*follow[- ]?ups?\s*[*_]*\s*:.*$/im, "").trimEnd();
}

function Trace({ steps, streaming }: { steps: Step[]; streaming: boolean }) {
  const [open, setOpen] = useState(streaming);
  useEffect(() => {
    if (!streaming) setOpen(false);
  }, [streaming]);
  if (!steps.length) return null;
  const calls = steps.filter((s) => s.kind === "tool_call").length;
  return (
    <div className={`trace ${open ? "open" : ""}`}>
      <button className="trace-toggle" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <ChevronRight size={14} className="chev" />
        <Brain size={14} />
        <span>
          Reasoning · {calls} tool call{calls === 1 ? "" : "s"}
        </span>
        {streaming && <Loader2 size={13} className="spin" />}
      </button>
      {open && (
        <ol className="trace-steps">
          {steps.map((s, i) => (
            <li key={i} className={`trace-step ${s.kind} ${s.error ? "error" : ""}`}>
              <span className="trace-icon">
                {s.kind === "thinking" || s.kind === "narration" ? (
                  <Sparkles size={13} />
                ) : s.kind === "tool_result" ? (
                  s.error ? <XCircle size={13} /> : <CheckCircle2 size={13} />
                ) : (
                  TOOL_ICON[s.tool ?? ""] ?? <Code2 size={13} />
                )}
              </span>
              <span className="trace-text">
                {s.kind === "tool_call" && <code className="tool-name">{s.tool}</code>}
                {s.text}
              </span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function AnswerCard({ msg, onAsk }: { msg: Message; onAsk: (q: string) => void }) {
  const answer = stripFollowups(msg.answer);
  return (
    <div className="turn">
      <div className="question-bubble">{msg.question}</div>
      <article className="answer-card">
        <header className="answer-head">
          <span className="avatar">
            <Sparkles size={14} />
          </span>
          <span className="answer-by">DataLens</span>
          {msg.mode && <span className={`mode-pill ${msg.mode}`}>{msg.mode === "llm" ? "AI agent" : "Offline analyst"}</span>}
          {msg.latency_ms != null && !msg.streaming && <span className="muted small">{(msg.latency_ms / 1000).toFixed(1)}s</span>}
        </header>
        {msg.notice && (
          <div className="notice">
            <AlertCircle size={14} /> {msg.notice}
          </div>
        )}
        <Trace steps={msg.steps} streaming={msg.streaming} />
        {answer ? (
          <div className="markdown">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{answer}</ReactMarkdown>
          </div>
        ) : msg.streaming ? (
          <div className="typing">
            <span />
            <span />
            <span />
          </div>
        ) : null}
        {msg.error && (
          <div className="error-box">
            <AlertCircle size={14} /> {msg.error}
          </div>
        )}
        {msg.artifacts.length > 0 && <ArtifactList artifacts={msg.artifacts} />}
        {msg.followups.length > 0 && !msg.streaming && (
          <div className="followups">
            {msg.followups.map((f) => (
              <button key={f} className="chip" onClick={() => onAsk(f)}>
                {f}
              </button>
            ))}
          </div>
        )}
      </article>
    </div>
  );
}
