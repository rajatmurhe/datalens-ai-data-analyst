import { useContext, useMemo, useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Table2, BarChart3 } from "lucide-react";
import type { ChartSpec } from "../types";
import { ThemeContext, chartTheme, type ChartTheme } from "../theme";
import { fmtAxis, fmtCategory, fmtNumber, humanize } from "../format";
import { DataTable } from "./DataTable";

const MAX_BAR = 24;

function TooltipBox({ active, payload, label, spec }: any) {
  if (!active || !payload?.length) return null;
  const rows = payload.filter((p: any) => p.value !== null && p.value !== undefined && p.dataKey !== "band");
  const band = payload.find((p: any) => p.dataKey === "band");
  return (
    <div className="chart-tooltip">
      <div className="chart-tooltip-label">{fmtCategory(label ?? payload[0]?.payload?.[spec.x])}</div>
      {rows.map((p: any) => (
        <div key={p.dataKey} className="chart-tooltip-row">
          <span className="key-line" style={{ background: p.color ?? p.payload?.fill }} />
          <strong>{fmtNumber(p.value)}</strong>
          <span>{humanize(String(p.name ?? p.dataKey))}</span>
        </div>
      ))}
      {band?.value && (
        <div className="chart-tooltip-row muted">80% range {fmtNumber(band.value[0])} – {fmtNumber(band.value[1])}</div>
      )}
    </div>
  );
}

function axisProps(t: ChartTheme) {
  return {
    stroke: t.grid,
    tick: { fill: t.axis, fontSize: 11 },
    tickLine: false,
    axisLine: { stroke: t.grid },
  };
}

export function ChartView({ spec, height = 280 }: { spec: ChartSpec; height?: number; compact?: boolean }) {
  const theme = useContext(ThemeContext);
  const t = chartTheme(theme);
  const [asTable, setAsTable] = useState(false);
  const highlight = useMemo(() => new Set((spec.highlight ?? []).map(String)), [spec.highlight]);
  const isForecast = spec.y.includes("forecast") && spec.y.includes("low_80");
  const series = isForecast ? ["actual", "forecast"] : spec.y;
  const data: Record<string, unknown>[] = useMemo(
    () => (isForecast ? spec.data.map((d) => ({ ...d, band: d.low_80 != null ? [d.low_80, d.high_80] : null })) : spec.data),
    [spec.data, isForecast],
  );
  const showLegend = series.length >= 2 && spec.type !== "pie";
  const color = (i: number) => t.series[i % t.series.length];
  const grid = <CartesianGrid stroke={t.grid} vertical={false} />;
  const tooltip = <Tooltip content={<TooltipBox spec={spec} />} cursor={{ stroke: t.axis, strokeWidth: 1, fill: "transparent" }} />;
  const legend = showLegend ? <Legend iconType="plainline" wrapperStyle={{ fontSize: 12, color: t.text }} formatter={(v) => <span style={{ color: t.text }}>{humanize(String(v))}</span>} /> : null;

  const anomalyDot = (key: string) => (props: any) => {
    const { cx, cy, payload } = props;
    if (!highlight.has(String(payload?.[spec.x])) || cx == null || cy == null || payload?.[key] == null) return <g key={`${key}-${cx}`} />;
    return <circle key={`${key}-${cx}`} cx={cx} cy={cy} r={5} fill={t.critical} stroke={t.surface} strokeWidth={2} />;
  };

  let chart: React.ReactElement;
  switch (spec.type) {
    case "horizontal_bar": {
      const longest = Math.max(...spec.data.map((d) => fmtCategory(d[spec.x]).length), 4);
      chart = (
        <BarChart data={data} layout="vertical" margin={{ left: 8, right: 24, top: 4, bottom: 4 }} barCategoryGap={4}>
          <CartesianGrid stroke={t.grid} horizontal={false} />
          <XAxis type="number" {...axisProps(t)} tickFormatter={fmtAxis} />
          <YAxis type="category" dataKey={spec.x} {...axisProps(t)} width={Math.min(170, longest * 6.6 + 12)} tickFormatter={fmtCategory} interval={0} />
          {tooltip}
          {legend}
          {series.map((k, i) => (
            <Bar isAnimationActive={false} key={k} dataKey={k} fill={color(i)} radius={[0, 4, 4, 0]} maxBarSize={MAX_BAR}>
              {spec.data.map((d, j) => (
                <Cell key={j} fill={highlight.has(String(d[spec.x])) ? t.critical : color(i)} />
              ))}
            </Bar>
          ))}
        </BarChart>
      );
      break;
    }
    case "bar":
    case "histogram":
    case "stacked_bar":
      chart = (
        <BarChart data={data} margin={{ left: 4, right: 12, top: 8, bottom: 4 }} barGap={2}>
          {grid}
          <XAxis dataKey={spec.x} {...axisProps(t)} tickFormatter={fmtCategory} interval="preserveStartEnd" minTickGap={8} />
          <YAxis {...axisProps(t)} tickFormatter={fmtAxis} width={52} />
          {tooltip}
          {legend}
          {series.map((k, i) => (
            <Bar isAnimationActive={false}
              key={k}
              dataKey={k}
              fill={color(i)}
              stackId={spec.type === "stacked_bar" ? "s" : undefined}
              radius={spec.type === "stacked_bar" && i < series.length - 1 ? 0 : [4, 4, 0, 0]}
              maxBarSize={MAX_BAR}
              stroke={spec.type === "stacked_bar" ? t.surface : undefined}
              strokeWidth={spec.type === "stacked_bar" ? 2 : 0}
            />
          ))}
        </BarChart>
      );
      break;
    case "pie":
      chart = (
        <PieChart>
          <Pie isAnimationActive={false}
            data={data}
            dataKey={series[0]}
            nameKey={spec.x}
            innerRadius="55%"
            outerRadius="85%"
            stroke={t.surface}
            strokeWidth={2}
           
          >
            {data.map((_, i) => (
              <Cell key={i} fill={color(i)} />
            ))}
          </Pie>
          <Tooltip content={<TooltipBox spec={spec} />} />
          <Legend layout="vertical" align="right" verticalAlign="middle" iconType="circle" wrapperStyle={{ fontSize: 12, color: t.text }} formatter={(v) => <span style={{ color: t.text }}>{fmtCategory(v)}</span>} />
        </PieChart>
      );
      break;
    case "scatter":
      chart = (
        <ScatterChart margin={{ left: 4, right: 12, top: 8, bottom: 4 }}>
          <CartesianGrid stroke={t.grid} />
          <XAxis dataKey={spec.x} type="number" name={spec.x} {...axisProps(t)} tickFormatter={fmtAxis} />
          <YAxis dataKey={series[0]} type="number" name={series[0]} {...axisProps(t)} tickFormatter={fmtAxis} width={52} />
          <Tooltip content={<TooltipBox spec={spec} />} />
          <Scatter isAnimationActive={false} data={data} fill={color(0)} stroke={t.surface} strokeWidth={2} />
        </ScatterChart>
      );
      break;
    case "area":
      chart = (
        <AreaChart data={data} margin={{ left: 4, right: 12, top: 8, bottom: 4 }}>
          {grid}
          <XAxis dataKey={spec.x} {...axisProps(t)} tickFormatter={fmtCategory} minTickGap={16} />
          <YAxis {...axisProps(t)} tickFormatter={fmtAxis} width={52} />
          {tooltip}
          {legend}
          {series.map((k, i) => (
            <Area isAnimationActive={false} key={k} type="monotone" dataKey={k} stroke={color(i)} strokeWidth={2} fill={color(i)} fillOpacity={0.1} dot={false} activeDot={{ r: 4, stroke: t.surface, strokeWidth: 2 }} />
          ))}
        </AreaChart>
      );
      break;
    default:
      chart = isForecast ? (
        <ComposedChart data={data} margin={{ left: 4, right: 12, top: 8, bottom: 4 }}>
          {grid}
          <XAxis dataKey={spec.x} {...axisProps(t)} tickFormatter={fmtCategory} minTickGap={16} />
          <YAxis {...axisProps(t)} tickFormatter={fmtAxis} width={52} />
          {tooltip}
          {legend}
          <Area isAnimationActive={false} dataKey="band" name="80% interval" stroke="none" fill={color(1)} fillOpacity={0.14} legendType="none" />
          <Line isAnimationActive={false} type="monotone" dataKey="actual" stroke={color(0)} strokeWidth={2} dot={false} />
          <Line isAnimationActive={false} type="monotone" dataKey="forecast" stroke={color(1)} strokeWidth={2} strokeDasharray="5 4" dot={{ r: 3, fill: color(1), stroke: t.surface, strokeWidth: 2 }} />
        </ComposedChart>
      ) : (
        <LineChart data={data} margin={{ left: 4, right: 12, top: 8, bottom: 4 }}>
          {grid}
          <XAxis dataKey={spec.x} {...axisProps(t)} tickFormatter={fmtCategory} minTickGap={16} />
          <YAxis {...axisProps(t)} tickFormatter={fmtAxis} width={52} />
          {tooltip}
          {legend}
          {series.map((k, i) => (
            <Line isAnimationActive={false}
              key={k}
              type="monotone"
              dataKey={k}
              stroke={color(i)}
              strokeWidth={2}
              strokeDasharray={k === "expected" ? "4 4" : undefined}
              dot={highlight.size ? anomalyDot(k) : false}
              activeDot={{ r: 4, stroke: t.surface, strokeWidth: 2 }}
            />
          ))}
        </LineChart>
      );
  }

  return (
    <figure className="chart-card">
      <figcaption>
        <span className="chart-title">{spec.title || humanize(`${spec.y.join(", ")} by ${spec.x}`)}</span>
        <button className="icon-btn" title={asTable ? "Show chart" : "Show as table"} onClick={() => setAsTable((v) => !v)}>
          {asTable ? <BarChart3 size={15} /> : <Table2 size={15} />}
        </button>
      </figcaption>
      {highlight.size > 0 && !asTable && (
        <div className="chart-note">
          <span className="dot critical" /> flagged as anomalous
        </div>
      )}
      {asTable ? (
        <DataTable columns={[spec.x, ...spec.y]} rows={spec.data.map((d) => [spec.x, ...spec.y].map((k) => d[k]))} maxHeight={height} />
      ) : (
        <div style={{ width: "100%", height }}>
          <ResponsiveContainer>{chart}</ResponsiveContainer>
        </div>
      )}
    </figure>
  );
}
