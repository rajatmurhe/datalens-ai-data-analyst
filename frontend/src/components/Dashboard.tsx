import { useEffect, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { api } from "../api";
import type { Dashboard as DashboardData, Table } from "../types";
import { fmtKpi, humanize } from "../format";
import { ChartView } from "./ChartView";

export function Dashboard({ sessionId, tables }: { sessionId: string; tables: Table[] }) {
  const largest = [...tables].sort((a, b) => b.rows - a.rows)[0]?.name;
  const [table, setTable] = useState<string | undefined>(largest);
  const [data, setData] = useState<DashboardData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!table || !tables.some((t) => t.name === table)) setTable(largest);
  }, [tables, table, largest]);

  const load = () => {
    if (!table) return;
    setLoading(true);
    setError(null);
    api
      .dashboard(sessionId, table)
      .then(setData)
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  };
  useEffect(load, [sessionId, table]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!tables.length) {
    return <div className="center-note">Load a dataset to generate a dashboard.</div>;
  }
  return (
    <div className="dashboard">
      <div className="dash-bar">
        <div>
          <h2>Dashboard</h2>
          <p className="muted small">Generated automatically from column roles: metric, date and dimensions.</p>
        </div>
        <div className="dash-controls">
          <select value={table} onChange={(e) => setTable(e.target.value)} aria-label="Table">
            {tables.map((t) => (
              <option key={t.name} value={t.name}>
                {t.name}
              </option>
            ))}
          </select>
          <button className="btn ghost" onClick={load} disabled={loading}>
            {loading ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />} Refresh
          </button>
        </div>
      </div>
      {error && <div className="error-box">{error}</div>}
      {data && (
        <>
          <div className="kpis">
            {data.kpis.map((k) => (
              <div className="kpi" key={k.label}>
                <div className="kpi-label">{humanize(k.label)}</div>
                <div className={`kpi-value ${k.format === "pct" ? (k.value! >= 0 ? "pos" : "neg") : ""}`}>
                  {fmtKpi(k.value, k.format)}
                </div>
              </div>
            ))}
          </div>
          <div className="dash-grid">
            {data.charts.map((c, i) => (
              <div key={i} className={c.span === 2 ? "span-2" : ""}>
                <ChartView spec={c} height={c.span === 2 ? 260 : 240} compact />
              </div>
            ))}
          </div>
          {data.quality.issues.length > 0 && (
            <div className="quality-panel">
              <h3>Data quality · {data.quality.score}/100</h3>
              <ul>
                {data.quality.issues.map((i, k) => (
                  <li key={k} className={i.severity}>
                    <span className={`sev ${i.severity}`}>{i.severity}</span>
                    {i.column ? <span className="mono">{i.column}</span> : "rows"} — {i.message}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}
