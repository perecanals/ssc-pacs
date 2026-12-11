"""Shared SVG style and helpers for the documentation diagrams in docs/figures/ (see docs/figures/README.md)."""
from xml.sax.saxutils import escape as esc

STYLE = """<style>
  text{font-family:Helvetica,Arial,"Liberation Sans",sans-serif;fill:#1d2128}
  .col{font-size:10.5px;font-weight:700;letter-spacing:1.6px;fill:#6b7380}
  .pl{font-size:15px;font-weight:700}
  .hd{font-size:12.5px;font-weight:700}
  .b{font-size:11.5px}
  .bb{font-size:11.5px;font-weight:700}
  .s{font-size:10.5px;fill:#6b7380}
  .lab{font-size:9.5px;fill:#6b7380}
  .m{font-family:Menlo,ui-monospace,monospace;font-size:9.6px;fill:#1d2128}
  .mh{font-family:Menlo,ui-monospace,monospace;font-size:11px;font-weight:700}
  .ty{font-family:Menlo,ui-monospace,monospace;font-size:8.8px;fill:#8d97a5}
  .d{font-size:10px;fill:#4f5a68;font-style:italic}
  .card{fill:#fff;stroke-width:1}
  .src{stroke:#8d97a5}.src-h{fill:#eef0f3}.src-t{fill:#4f5a68}
  .ing{stroke:#2a5db0}.ing-h{fill:#e6edf8}.ing-t{fill:#2a5db0}
  .sql{stroke:#9b55d0}.sql-h{fill:#f3e9fb}.sql-t{fill:#7e3bb3}
  .arc{stroke:#e0a21f}.arc-h{fill:#fff3d6}.arc-t{fill:#9a6a12}
  .acc{stroke:#3cb371}.acc-h{fill:#e3f4ea}.acc-t{fill:#257a4b}
  .out{stroke:#c8504a}.out-h{fill:#f8e6e5}.out-t{fill:#a63c37}
  .wire{fill:none;stroke:#4a5260;stroke-width:1.1}
  .er{fill:none;stroke:#7e3bb3;stroke-width:1.1}
  .dash{stroke-dasharray:4 3}
</style>"""

DEFS = """<defs>
  <marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,1.2 L9,5 L0,8.8 z" fill="#4a5260"/></marker>
  <marker id="arP" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,1.2 L9,5 L0,8.8 z" fill="#7e3bb3"/></marker>
  <marker id="many" viewBox="0 0 12 12" refX="12" refY="6" markerWidth="12" markerHeight="12" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M1,6 L12,1 M1,6 L12,6 M1,6 L12,11 M1,1 V11" fill="none" stroke="#7e3bb3" stroke-width="1.1"/></marker>
  <marker id="one" viewBox="0 0 12 12" refX="12" refY="6" markerWidth="12" markerHeight="12" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M4,1 V11 M8,1 V11" fill="none" stroke="#7e3bb3" stroke-width="1.1"/></marker>
  <filter id="sh" x="-6%" y="-6%" width="112%" height="116%"><feDropShadow dx="0" dy="1.5" stdDeviation="2.2" flood-color="#1d2128" flood-opacity="0.10"/></filter>
</defs>"""


def svg(w, h, body, y0=0):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 {y0} {w} {h}">\n'
            f'{STYLE}\n{DEFS}\n<rect y="{y0}" width="{w}" height="{h}" fill="#fff"/>\n{body}\n</svg>\n')


def head(x, y, w, cls, r=6, hh=26):
    """Tinted header strip with rounded top corners, inside a card at (x, y)."""
    return (f'<path class="{cls}-h" d="M{x+r},{y+.5} h{w-2*r} a{r-.5},{r-.5} 0 0 1 {r-.5},{r-.5} '
            f'v{hh-r} h{-(w-1)} v{-(hh-r)} a{r-.5},{r-.5} 0 0 1 {r-.5},{-(r-.5)}z"/>')


def card(x, y, w, h, cls, title, right=None, dashed=False, shadow=True):
    d = ' dash' if dashed else ''
    f = ' filter="url(#sh)"' if shadow and not dashed else ''
    out = [f'<rect class="card {cls}{d}" x="{x}" y="{y}" width="{w}" height="{h}" rx="6"{f}/>', head(x, y, w, cls),
           f'<text class="hd {cls}-t" x="{x+12}" y="{y+18}">{esc(title)}</text>']
    if right:
        out.append(f'<text class="lab" x="{x+w-10}" y="{y+18}" text-anchor="end">{esc(right)}</text>')
    return '\n'.join(out)


ACCENT = {"ing": "#2a5db0", "web": "#3cb371", "der": "#a9b1bc"}
ROW = 17


def table(x, y, w, name, rows, accent="ing", tag=None, dashed=False):
    """ER table: mono name in a purple header, a coloured left bar (who writes it), key badges,
    column names in mono (or italic sans for descriptive rows), types right-aligned."""
    h = 26 + ROW * len(rows) + 8
    d = ' stroke-dasharray="4 3"' if dashed else ''
    f = '' if dashed else ' filter="url(#sh)"'
    o = [f'<g><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="#fff" stroke="#b78ae0"{d}{f}/>',
         f'<path d="M{x+5},{y+.5} h{w-10} a4.5,4.5 0 0 1 4.5,4.5 v21 h{-(w-1)} v-21 a4.5,4.5 0 0 1 4.5,-4.5z" fill="#f3e9fb"/>',
         f'<rect x="{x}" y="{y}" width="4" height="{h}" rx="2" fill="{ACCENT[accent]}"/>',
         f'<text class="mh" x="{x+12}" y="{y+17.5}" fill="#7e3bb3" style="fill:#7e3bb3">{esc(name)}</text>']
    if tag:
        o.append(f'<text class="lab" x="{x+w-9}" y="{y+17}" text-anchor="end">{esc(tag)}</text>')
    for i, r in enumerate(rows):
        key, col, typ = (r + (None, None))[:3] if isinstance(r, tuple) else (None, r, None)
        ty = y + 26 + 13 + i * ROW
        cx = x + 12
        if key:
            colr = {"PK": "#7e3bb3", "FK": "#2a5db0", "UQ": "#6b7380"}[key]
            o.append(f'<rect x="{cx}" y="{ty-9.5}" width="20" height="12" rx="2.5" fill="none" stroke="{colr}" stroke-width=".8"/>'
                     f'<text x="{cx+10}" y="{ty-0.5}" text-anchor="middle" style="font-size:7.6px;font-weight:700;fill:{colr}">{key}</text>')
        tx = cx + 26
        if col.startswith('~'):
            o.append(f'<text class="d" x="{tx}" y="{ty}">{esc(col[1:])}</text>')
        else:
            o.append(f'<text class="m" x="{tx}" y="{ty}">{esc(col)}</text>')
        if typ:
            o.append(f'<text class="ty" x="{x+w-9}" y="{ty}" text-anchor="end">{esc(typ)}</text>')
        if i < len(rows) - 1:
            o.append(f'<line x1="{x+8}" y1="{ty+5}" x2="{x+w-6}" y2="{ty+5}" stroke="#f1ebf7"/>')
    o.append('</g>')
    return '\n'.join(o), h


def text(x, y, s, cls="s", anchor=None, extra=""):
    a = f' text-anchor="{anchor}"' if anchor else ''
    return f'<text class="{cls}" x="{x}" y="{y}"{a}{extra}>{esc(s)}</text>'
