import sys

from common import svg, text

OUT = sys.argv[1]
b = []
W, H = 3408, 2142
iw = 860
ih = iw * H / W
ix, iy = 20, 40
k = iw / 2408  # marker coordinates are in the 2408-px display frame
b.append(f'<rect x="{ix-1}" y="{iy-1}" width="{iw+2}" height="{ih+2}" rx="4" fill="#fff" stroke="#d4d8de" filter="url(#sh)"/>')
b.append(f'<image href="web_app_screenshot.jpg" x="{ix}" y="{iy}" width="{iw}" height="{ih:.1f}" preserveAspectRatio="xMidYMid meet"/>')
marks = [(292, 150), (300, 333), (292, 473), (2290, 168), (2386, 478), (640, 718)]
for i, (mx, my) in enumerate(marks):
    x, y = ix + mx * k, iy + my * k
    b.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="11" fill="#c8504a" stroke="#fff" stroke-width="2" filter="url(#sh)"/>')
    b.append(f'<text x="{x:.1f}" y="{y+4:.1f}" text-anchor="middle" style="font-size:11px;font-weight:700;fill:#fff">{i+1}</text>')
items = [("Dataset and batch filters", ["each user sees only the datasets", "granted to them"]),
         ("Automatic classification", ["series type and timepoint, machine-", "derived at ingestion, read-only"]),
         ("Annotation labels", ["grouped by instrument, with counts;", "one click filters the table"]),
         ("Patient → study → series", ["one table, label columns editable", "in place, filters per column"]),
         ("Decompress on demand", ["cold series warm from the archive;", "the row shows when it is ready"]),
         ("OHIF in the pane", ["the selected series, beside the", "table: label while you look"])]
x0 = ix + iw + 30
b.append(text(x0, 52, "THE WEB APP", "col"))
b.append(f'<line x1="{x0}" y1="60" x2="1180" y2="60" stroke="#e3e6eb"/>')
y = 88
for i, (h, ls) in enumerate(items):
    b.append(f'<circle cx="{x0+9}" cy="{y-4}" r="9" fill="#c8504a"/>')
    b.append(f'<text x="{x0+9}" y="{y}" text-anchor="middle" style="font-size:10px;font-weight:700;fill:#fff">{i+1}</text>')
    b.append(text(x0 + 26, y, h, "bb"))
    for j, ln in enumerate(ls):
        b.append(text(x0 + 26, y + 16 + 13 * j, ln, "lab"))
    y += 76
b.append(text(x0, y + 4, "Screenshot of the deployed system,", "lab"))
b.append(text(x0, y + 17, "research data already de-identified.", "lab"))
open(OUT, "w").write(svg(1200, int(ih + 40), "\n".join(b), y0=20))
