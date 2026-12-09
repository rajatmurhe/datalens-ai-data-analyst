import { useState } from "react";
import { AlertTriangle, Check, Copy, TrendingUp } from "lucide-react";
import type { AnomalyReport, Artifact, ForecastResult } from "../types";
import { fmtNumber } from "../format";
import { ChartView } from "./ChartView";
import { DataTable } from "./DataTable";

export function SqlPanel({ sql, pandas, meta }: { sql: string; pandas?: string | null; meta?: string }) {
  const [tab, setTab] = useState<"sql" | "pandas">("sql");
  const [copied, setCopied] = useState(false);
  const code = tab === "sql" ? sql : pandas ?? "";
  const copy = async () => {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  };
  return (
    <div className="code-panel">
      <div className="code-tabs">
        <button className={tab === "sql" ? "active" : ""} onClick={() => setTab("sql")}>SQL</button>
        {pandas && (
          <button className={tab === "pandas" ? "active" : ""} onClick={() => setTab("pandas")}>Pandas</button>
        )}
        {meta && <span className="code-meta">{meta}</span>}
        <button className="icon-btn copy" onClick={copy} title="Copy code">
          {copied ? <Check size={14} /> : <Copy size={14} />}
        </button>
      </div>
      <pre><code>{code}</code></pre>
    </div>
  );
}

export function AnomalyList({ report }: { report: AnomalyReport }) {
  const periods = report.items.some((i) => i.label);
  return (
    <div className="anomaly-card">
      <div className="anomaly-head">
        <AlertTriangle size={15} />
        <strong>
          {report.flagged} {periods ? "unusual periods" : "unusual values"}
        </strong>
        <span className="muted">
          in {report.column} · {report.checked.toLocaleString()} {periods ? "periods" : "rows"} checked · {report.method}
        </span>
      </div>
      {report.items.length === 0 ? (
        <p className="muted small">{report.notes[0] ?? "Nothing unusual found."}</p>
      ) : (
        <ul className="anomaly-items">
          {report.items.slice(0, 8).map((item, i) => (
            <li key={i}>
              <span className={`sev ${item.severity}`}>{item.severity}</span>
              <div>
                <div className="anomaly-title">
                  {item.id ?? item.label ?? `row ${item.row}`}
                  {item.group ? <span className="muted"> · {item.group}</span> : null}
                  <span className="anomaly-value">{fmtNumber(item.value)}</span>
                </div>
                <div className="anomaly-reason">{item.reason}</div>
              </div>
            </li>
          ))}
        </ul>
      )}
      {report.notes.length > 0 && report.items.length > 0 && (
        <ul className="notes">{report.notes.slice(0, 2).map((n, i) => <li key={i}>{n}</li>)}</ul>
      )}
    </div>
  );
}

export function ForecastTable({ result }: { result: ForecastResult }) {
  return (
    <div className="forecast-card">
      <div className="anomaly-head">
        <TrendingUp size={15} />
        <strong>{result.model}</strong>
        <span className="muted">
          {result.history_periods} {result.freq}s of history
          {result.backtest_mape_pct != null && ` · backtest error ${result.backtest_mape_pct}% MAPE`}
        </span>
      </div>
      <DataTable
        columns={["period", "forecast", "low (80%)", "high (80%)"]}
        rows={result.forecast.map((r) => [r.label, r.forecast, r.low_80, r.high_80])}
        maxHeight={200}
      />
    </div>
  );
}

/** Render artifacts in a reading order: charts, anomalies/forecast, then code and raw data. */
export function ArtifactList({ artifacts }: { artifacts: Artifact[] }) {
  const charts = artifacts.filter((a) => a.type === "chart");
  const anomalies = artifacts.filter((a) => a.type === "anomalies");
  const forecasts = artifacts.filter((a) => a.type === "forecast");
  const sqls = artifacts.filter((a) => a.type === "sql");
  const tables = artifacts.filter((a) => a.type === "table");
  const [showData, setShowData] = useState(false);
  const lastTable = tables[tables.length - 1];

  return (
    <div className="artifacts">
      {charts.length > 0 && (
        <div className={`chart-grid ${charts.length > 1 ? "two" : ""}`}>
          {charts.map((c, i) => c.type === "chart" && <ChartView key={i} spec={c.data} />)}
        </div>
      )}
      {anomalies.map((a, i) => a.type === "anomalies" && <AnomalyList key={`a${i}`} report={a.data} />)}
      {forecasts.map((f, i) => f.type === "forecast" && <ForecastTable key={`f${i}`} result={f.data} />)}
      {sqls.map(
        (s, i) =>
          s.type === "sql" && (
            <SqlPanel
              key={`s${i}`}
              sql={s.data.sql}
              pandas={s.data.pandas}
              meta={[s.data.purpose, s.data.rows != null ? `${s.data.rows} rows` : null, s.data.ms != null ? `${s.data.ms} ms${s.data.cached ? " · cached" : ""}` : null]
                .filter(Boolean)
                .join(" · ")}
            />
          ),
      )}
      {lastTable && lastTable.type === "table" && (
        <div className="result-data">
          <button className="link-btn" onClick={() => setShowData((v) => !v)}>
            {showData ? "Hide" : "Show"} result data ({lastTable.data.total_rows} rows)
          </button>
          {showData && (
            <DataTable
              columns={lastTable.data.columns}
              rows={lastTable.data.rows}
              footer={lastTable.data.truncated ? "Result capped — refine the query to see everything." : undefined}
            />
          )}
        </div>
      )}
    </div>
  );
}
