import { fmtCell, humanize } from "../format";

export function DataTable({
  columns,
  rows,
  maxHeight = 320,
  footer,
}: {
  columns: string[];
  rows: unknown[][];
  maxHeight?: number;
  footer?: string;
}) {
  return (
    <div className="data-table-wrap" style={{ maxHeight }}>
      <table className="data-table">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{humanize(c)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={typeof v === "number" ? "num" : undefined}>
                  {fmtCell(v)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {footer && <div className="data-table-footer">{footer}</div>}
    </div>
  );
}
