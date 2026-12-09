import { useRef, useState } from "react";
import {
  Calendar,
  ChevronDown,
  Database,
  Eye,
  FileUp,
  Hash,
  Loader2,
  ToggleLeft,
  Trash2,
  Type,
  Tags,
  Sparkles,
} from "lucide-react";
import type { Column, Table } from "../types";

const KIND_ICON: Record<Column["kind"], React.ReactNode> = {
  numeric: <Hash size={12} />,
  temporal: <Calendar size={12} />,
  categorical: <Tags size={12} />,
  text: <Type size={12} />,
  boolean: <ToggleLeft size={12} />,
};

function scoreClass(score: number) {
  return score >= 85 ? "good" : score >= 60 ? "warn" : "bad";
}

function TableItem({ table, onPreview, onDelete }: { table: Table; onPreview: () => void; onDelete: () => void }) {
  const [open, setOpen] = useState(false);
  const issues = table.quality.issues.filter((i) => i.severity !== "info");
  return (
    <li className={`table-item ${open ? "open" : ""}`}>
      <div className="table-row">
        <button className="table-name" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          <ChevronDown size={14} className="chev" />
          <span className="mono">{table.name}</span>
        </button>
        <span className={`score ${scoreClass(table.quality.score)}`} title="Data-quality score">
          {table.quality.score}
        </span>
      </div>
      <div className="table-meta">
        {table.rows.toLocaleString()} rows · {table.columns.length} cols
        <span className="table-actions">
          <button className="icon-btn" title="Preview rows" onClick={onPreview}>
            <Eye size={14} />
          </button>
          <button className="icon-btn" title="Remove table" onClick={onDelete}>
            <Trash2 size={14} />
          </button>
        </span>
      </div>
      {open && (
        <div className="table-detail">
          <ul className="columns">
            {table.columns.map((c) => (
              <li key={c.name} title={`${c.dtype} · ${c.distinct} distinct${c.nulls ? ` · ${c.nulls} missing` : ""}`}>
                <span className={`kind ${c.kind}`}>{KIND_ICON[c.kind]}</span>
                <span className="mono">{c.name}</span>
                {c.nulls > 0 && <span className="nulls">{c.nulls} null</span>}
              </li>
            ))}
          </ul>
          {issues.length > 0 && (
            <ul className="issues">
              {issues.map((i, k) => (
                <li key={k} className={i.severity}>
                  {i.column ? <span className="mono">{i.column}</span> : "rows"}: {i.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

export function Sidebar({
  tables,
  busy,
  uploadMessages,
  onUpload,
  onSamples,
  onPreview,
  onDelete,
}: {
  tables: Table[];
  busy: boolean;
  uploadMessages: { ok: boolean; text: string }[];
  onUpload: (files: File[]) => void;
  onSamples: () => void;
  onPreview: (t: string) => void;
  onDelete: (t: string) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);

  return (
    <aside className="sidebar">
      <div className="brand">
        <span className="logo">
          <svg viewBox="0 0 32 32" width="26" height="26" aria-hidden>
            <rect width="32" height="32" rx="8" fill="var(--accent)" />
            <path d="M9 21V13M16 21V9M23 21v-5" stroke="#fff" strokeWidth="3" strokeLinecap="round" />
          </svg>
        </span>
        <div>
          <div className="brand-name">DataLens</div>
          <div className="brand-sub">AI data analyst</div>
        </div>
      </div>

      <div
        className={`dropzone ${drag ? "drag" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          const files = Array.from(e.dataTransfer.files);
          if (files.length) onUpload(files);
        }}
        onClick={() => input.current?.click()}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && input.current?.click()}
      >
        {busy ? <Loader2 size={20} className="spin" /> : <FileUp size={20} />}
        <div className="dz-title">Drop CSV files here</div>
        <div className="dz-sub">or click to browse · multiple files OK</div>
        <input
          ref={input}
          type="file"
          accept=".csv,text/csv"
          multiple
          hidden
          onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            if (files.length) onUpload(files);
            e.target.value = "";
          }}
        />
      </div>
      <button className="btn ghost full" onClick={onSamples} disabled={busy}>
        <Sparkles size={14} /> Load sample datasets
      </button>

      {uploadMessages.length > 0 && (
        <ul className="upload-log">
          {uploadMessages.map((m, i) => (
            <li key={i} className={m.ok ? "ok" : "err"}>
              {m.text}
            </li>
          ))}
        </ul>
      )}

      <div className="section-label">
        <Database size={13} /> Tables {tables.length > 0 && <span className="count">{tables.length}</span>}
      </div>
      {tables.length === 0 ? (
        <p className="empty-note">No data yet. Upload a CSV or load the samples to start.</p>
      ) : (
        <ul className="tables">
          {tables.map((t) => (
            <TableItem key={t.name} table={t} onPreview={() => onPreview(t.name)} onDelete={() => onDelete(t.name)} />
          ))}
        </ul>
      )}
      <div className="sidebar-foot">Tables are joinable by shared columns — ask across files.</div>
    </aside>
  );
}
