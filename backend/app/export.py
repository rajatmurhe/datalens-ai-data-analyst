"""Export a session's conversation as a Markdown or standalone HTML report."""

from __future__ import annotations

import html
import json
import time

from app.core.session import Session


def to_markdown(session: Session) -> str:
    out = ["# DataLens analysis report", "",
           f"_Generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}_", "",
           "## Data", ""]
    for t in session.tables.values():
        out.append(f"- **{t.name}** ({t.source_file}): {t.rows:,} rows × {len(t.columns)} columns, "
                   f"quality score {t.quality.get('score')}/100")
    for i, turn in enumerate(session.turns, start=1):
        out += ["", f"## {i}. {turn.question}", "", turn.answer or "_No answer._"]
        for a in turn.artifacts:
            if a["type"] == "sql":
                out += ["", "```sql", a["data"]["sql"], "```"]
            elif a["type"] == "chart":
                out += ["", f"_Chart: {a['data'].get('title', '')} ({a['data']['type']}, "
                            f"{len(a['data']['data'])} points)_"]
    return "\n".join(out) + "\n"


def to_html(session: Session) -> str:
    """Self-contained HTML; charts are drawn client-side from embedded specs."""
    md = to_markdown(session)
    charts = [a["data"] for t in session.turns for a in t.artifacts if a["type"] == "chart"]
    # Escape "</" so data values can never close the <script> element (stored XSS).
    specs_json = json.dumps(charts, default=str).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>DataLens report</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<script src="https://cdn.jsdelivr.net/npm/marked@12/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
 body{{font:15px/1.6 system-ui,-apple-system,Segoe UI,sans-serif;max-width:860px;margin:40px auto;
      padding:0 20px;color:#1d2433}}
 pre{{background:#f4f6fa;padding:12px;border-radius:8px;overflow:auto}}
 code{{font-family:ui-monospace,Menlo,monospace;font-size:13px}}
 h2{{margin-top:2.2em;border-top:1px solid #e5e8ef;padding-top:1em}}
 canvas{{margin:16px 0}}
</style></head><body>
<div id="report"></div>
<h2>Charts</h2><div id="charts"></div>
<script id="md" type="text/markdown">{html.escape(md)}</script>
<script>
 const md = document.getElementById('md').textContent;
 document.getElementById('report').innerHTML = marked.parse(md);
 const specs = {specs_json};
 const box = document.getElementById('charts');
 specs.forEach(s => {{
   const c = document.createElement('canvas'); box.appendChild(c);
   const type = {{horizontal_bar:'bar', stacked_bar:'bar', area:'line'}}[s.type] || s.type;
   new Chart(c, {{type, data: {{labels: s.data.map(d => d[s.x]),
     datasets: s.y.map(y => ({{label: y, data: s.data.map(d => d[y]), fill: s.type==='area'}}))}},
     options: {{indexAxis: s.type==='horizontal_bar' ? 'y' : 'x',
       plugins: {{title: {{display: true, text: s.title}}}}}}}});
 }});
</script></body></html>"""
