export type ColumnKind = "numeric" | "temporal" | "categorical" | "text" | "boolean";

export interface Column {
  name: string;
  dtype: string;
  kind: ColumnKind;
  nulls: number;
  distinct: number;
  samples: string[];
  min?: string | number | null;
  max?: string | number | null;
}

export interface QualityIssue {
  severity: "error" | "warning" | "info";
  type: string;
  column: string | null;
  message: string;
  count?: number;
}

export interface Table {
  name: string;
  source_file: string;
  rows: number;
  columns: Column[];
  quality: { score: number; issues: QualityIssue[] };
}

export interface ChartSpec {
  type: "bar" | "horizontal_bar" | "stacked_bar" | "line" | "area" | "pie" | "scatter" | "histogram";
  title: string;
  x: string;
  y: string[];
  data: Record<string, string | number | null>[];
  x_label?: string;
  y_label?: string;
  highlight?: (string | number)[];
  sql?: string;
  span?: number;
}

export interface Step {
  kind: "thinking" | "tool_call" | "tool_result" | "narration";
  text: string;
  tool?: string;
  error?: boolean;
  open?: boolean;
}

export type Artifact =
  | { type: "sql"; data: { sql: string; purpose?: string; pandas?: string | null; rows?: number; ms?: number; cached?: boolean } }
  | { type: "table"; data: { columns: string[]; rows: unknown[][]; total_rows: number; truncated: boolean } }
  | { type: "chart"; data: ChartSpec }
  | { type: "anomalies"; data: AnomalyReport }
  | { type: "forecast"; data: ForecastResult }
  | { type: "profile"; data: Record<string, unknown> };

export interface AnomalyItem {
  id?: string;
  row?: number | string;
  label?: string;
  group?: string | null;
  value: number;
  expected?: number;
  change_pct?: number | null;
  score: number;
  severity: "high" | "medium";
  reason: string;
  context?: Record<string, unknown>;
}

export interface AnomalyReport {
  method: string;
  column: string;
  table?: string;
  checked: number;
  flagged: number;
  shown: number;
  threshold: number;
  baseline: Record<string, unknown>;
  items: AnomalyItem[];
  notes: string[];
}

export interface ForecastResult {
  model: string;
  freq: string;
  history_periods: number;
  backtest_mape_pct: number | null;
  forecast: { period: string; label: string; forecast: number; low_80: number; high_80: number }[];
  notes: string[];
}

export interface Message {
  id: string;
  question: string;
  answer: string;
  streaming: boolean;
  mode?: string;
  steps: Step[];
  artifacts: Artifact[];
  followups: string[];
  notice?: string;
  error?: string;
  latency_ms?: number;
  usage?: Record<string, number>;
}

export interface SessionState {
  session_id: string;
  tables: Table[];
  turns: {
    id: string;
    question: string;
    answer: string;
    mode: string;
    steps: Step[];
    artifacts: Artifact[];
    latency_ms: number;
    usage: Record<string, number>;
    error: string | null;
  }[];
}

export interface Dashboard {
  table: string;
  kpis: { label: string; value: number | null; format: "int" | "num" | "pct" }[];
  charts: ChartSpec[];
  quality: Table["quality"];
}

export interface Health {
  status: string;
  mode: "llm" | "offline";
  model: string | null;
  provider?: string | null;
}
