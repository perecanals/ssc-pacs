import sys
from xml.sax.saxutils import escape as esc

from common import svg, text

OUT = sys.argv[1]
b = []
b.append(text(20, 50, "FROM THE CATALOG TO A MODEL, AND BACK", "col"))
b.append('<line x1="20" y1="58" x2="824" y2="58" stroke="#e3e6eb"/>')
b.append(text(860, 50, "THE TOOL FOR EACH STEP", "col"))
b.append('<line x1="860" y1="58" x2="1180" y2="58" stroke="#e3e6eb"/>')

def glyph(kind, cx, cy, c):
    g = f'fill="none" stroke="{c}" stroke-width="1.3" stroke-linejoin="round" stroke-linecap="round"'
    if kind == "table":
        return (f'<g {g}><rect x="{cx-16}" y="{cy-12}" width="32" height="24" rx="2.5"/>'
                f'<path d="M{cx-16},{cy-4} H{cx+16} M{cx-16},{cy+4} H{cx+16} M{cx-5},{cy-12} V{cy+12}"/></g>')
    if kind == "list":
        return (f'<g {g}><path d="M{cx-11},{cy-14} H{cx+6} L{cx+12},{cy-8} V{cy+14} H{cx-11} Z M{cx+6},{cy-14} V{cy-8} H{cx+12}"/>'
                f'<path d="M{cx-6},{cy-3} H{cx+7} M{cx-6},{cy+3} H{cx+7} M{cx-6},{cy+9} H{cx+3}"/></g>')
    if kind == "box":
        return (f'<g {g}><path d="M{cx-15},{cy-6} L{cx},{cy-13} L{cx+15},{cy-6} L{cx},{cy+1} Z"/>'
                f'<path d="M{cx-15},{cy-6} V{cy+8} L{cx},{cy+15} L{cx+15},{cy+8} V{cy-6} M{cx},{cy+1} V{cy+15}"/></g>')
    if kind == "net":
        pts = [(-14, -9), (-14, 9), (0, -12), (0, 0), (0, 12), (14, 0)]
        lines = ''.join(f'M{cx+a},{cy+b2} L{cx+c2},{cy+d}' for a, b2 in pts[:2] for c2, d in pts[2:5]) + \
            ''.join(f'M{cx+a},{cy+b2} L{cx+14},{cy}' for a, b2 in pts[2:5])
        dots = ''.join(f'<circle cx="{cx+a}" cy="{cy+b2}" r="2.6" fill="#fff"/>' for a, b2 in pts)
        return f'<g {g}><path d="{lines}" stroke-width="0.8"/>{dots}</g>'
    if kind == "tag":
        return (f'<g {g}><path d="M{cx-14},{cy-10} H{cx+3} L{cx+14},{cy} L{cx+3},{cy+10} H{cx-14} Z"/>'
                f'<circle cx="{cx-7}" cy="{cy}" r="2.2"/></g>')

steps = [("table", "#7e3bb3", "#f3e9fb", "#9b55d0", "Select", ["a cohort with the export", "builder, or SQL with a", "read-only role"], "series_label = 'CTA_1'"),
         ("list", "#a63c37", "#f8e6e5", "#c8504a", "Manifest", ["volume, relative path and", "labels. The saved", "report is the provenance"], "volume · path · labels"),
         ("box", "#9a6a12", "#fff3d6", "#e0a21f", "Materialize", ["NIfTI straight from the", "archive, or warm the", "study first"], "tar.zst → .nii.gz"),
         ("net", "#a63c37", "#f8e6e5", "#c8504a", "Analyze", ["statistics or training on", "the cohort; split by", "subject_id"], "cohort → results"),
         ("tag", "#257a4b", "#e3f4ea", "#3cb371", "Write back", ["results become labels", "with their own edit", "policy"], "bulk_set_label_values")]
w, gap, y0 = 144, 21, 78
for i, (k, c, f, s, t, lines, code) in enumerate(steps):
    x = 20 + i * (w + gap)
    b.append(f'<rect x="{x}" y="{y0}" width="{w}" height="196" rx="6" fill="#fff" stroke="{s}" filter="url(#sh)"/>')
    b.append(f'<path d="M{x+6},{y0+.5} h{w-12} a5.5,5.5 0 0 1 5.5,5.5 v52 h{-(w-1)} v-52 a5.5,5.5 0 0 1 5.5,-5.5z" fill="{f}"/>')
    b.append(glyph(k, x + w / 2, y0 + 30, c))
    b.append(f'<text x="{x+12}" y="{y0+82}" style="font-size:9.5px;font-weight:700;fill:{c}">{i+1}</text>')
    b.append(f'<text class="hd" x="{x+24}" y="{y0+82}" style="fill:{c}">{t}</text>')
    for j, ln in enumerate(lines):
        b.append(text(x + 12, y0 + 104 + j * 14, ln, "lab", extra=' style="font-size:10px"'))
    b.append(f'<rect x="{x+8}" y="{y0+160}" width="{w-16}" height="24" rx="4" fill="#f6f7f9" stroke="#e3e6eb"/>')
    b.append(f'<text class="m" x="{x+w/2}" y="{y0+175.5}" text-anchor="middle" style="font-size:8.4px">{esc(code)}</text>')
    if i < len(steps) - 1:
        b.append(f'<path class="wire" d="M{x+w+2},{y0+30} H{x+w+gap-2}" marker-end="url(#ar)"/>')
# loop back
xl, xr = 20 + 72, 20 + 4 * (w + gap) + 72
b.append(f'<path d="M{xr},{y0+196} V{y0+226} H{xl} V{y0+199}" fill="none" stroke="#3cb371" stroke-width="1.6" stroke-dasharray="5 3" marker-end="url(#arG)"/>')
b.append(f'<rect x="{(xl+xr)/2-178}" y="{y0+217}" width="356" height="18" fill="#fff"/>')
b.append(text((xl + xr) / 2, y0 + 230, "reviewed in the same table and viewer, then queryable like any label", "lab", "middle", ' style="fill:#257a4b"'))
b.append(text(20, 345, "Nothing is copied by hand: the catalog addresses every file, the export records the query, and the", "lab"))
b.append(text(20, 358, "archive serves the pixels. Each new analysis is one more script over the same three pieces.", "lab"))

# the tool for each step
rows = [("Select", "Data Exports page", "reference/data_exports.md"),
        ("", "read-only SQL from Python", "guides/direct_db_access.md"),
        ("Manifest", "archive_volume + dicom_archive_relpath", "reference/data_stores.md"),
        ("", "saved reports, export history", "reference/data_exports.md"),
        ("Materialize", "scripts/dicom/dicom_to_nifti.py", "recipes/dicom_processing.md"),
        ("Write back", "scripts/admin/bulk_set_label_values.py", "operations/commands.md"),
        ("Review", "the web app table and OHIF", "reference/web_app.md")]
y = 86
for i, (k, v, doc) in enumerate(rows):
    if k and i:
        b.append(f'<line x1="860" y1="{y-15}" x2="1180" y2="{y-15}" stroke="#eceef1"/>')
    if k:
        b.append(text(860, y, k, "bb", extra=' style="font-size:10.5px"'))
    b.append(f'<text class="m" x="940" y="{y}" style="font-size:9px">{esc(v)}</text>')
    b.append(text(940, y + 12, doc, "lab", extra=' style="font-size:8.8px;fill:#8d97a5"'))
    y += 36 if (i + 1 < len(rows) and rows[i + 1][0]) else 28
defs_extra = '<defs><marker id="arG" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,1.2 L9,5 L0,8.8 z" fill="#3cb371"/></marker></defs>'
open(OUT, "w").write(svg(1200, 344, defs_extra + "\n".join(b), y0=28))
