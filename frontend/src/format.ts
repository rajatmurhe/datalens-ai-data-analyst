const full = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 });
const whole = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

export function fmtNumber(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  return Math.abs(n) >= 100 ? whole.format(n) : full.format(n);
}

export function fmtAxis(v: unknown): string {
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return String(v ?? "");
  return Math.abs(n) >= 10_000 ? compact.format(n) : whole.format(n);
}

export function fmtKpi(v: number | null, format: "int" | "num" | "pct"): string {
  if (v === null || v === undefined) return "—";
  if (format === "pct") return `${v >= 0 ? "+" : ""}${(v * 100).toFixed(1)}%`;
  if (format === "int") return whole.format(v);
  return Math.abs(v) >= 1_000_000 ? compact.format(v) : fmtNumber(v);
}

/** Shorten ISO dates for axis labels: 2024-03-01 -> Mar 24 */
export function fmtCategory(v: unknown): string {
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}/.test(v)) {
    const d = new Date(v.slice(0, 10) + "T00:00:00Z");
    if (!Number.isNaN(d.getTime())) {
      return d.toLocaleDateString("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" });
    }
  }
  const s = String(v ?? "");
  return s.length > 22 ? s.slice(0, 21) + "…" : s;
}

export function fmtCell(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "number") return fmtNumber(v);
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}T00:00:00$/.test(v)) return v.slice(0, 10);
  return String(v);
}

export const humanize = (s: string) => s.replace(/_/g, " ");
