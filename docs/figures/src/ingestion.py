import sys
from xml.sax.saxutils import escape as esc

from common import svg, text

OUT = sys.argv[1]
b = []
b.append(text(20, 50, "ONE BATCH = ONE YAML; EACH CASE RUNS THE SEVEN STAGES", "col"))
b.append('<line x1="20" y1="58" x2="1180" y2="58" stroke="#e3e6eb"/>')
# input / output tokens
b.append('<rect x="20" y="74" width="336" height="34" rx="6" fill="#eef0f3" stroke="#8d97a5"/>')
b.append('<text class="m" x="32" y="95" style="font-size:10px">src_dir · dataset · import_label · archive_volume</text>')
b.append(text(368, 95, "per-patient folders in, catalog rows and archives out", "lab"))
# tray = per-case isolation
b.append('<rect x="14" y="122" width="1172" height="214" rx="10" fill="#f4f7fc" stroke="#c9d6ee" stroke-dasharray="5 4"/>')
b.append(text(28, 140, "per case: a failure is logged as JSON and stops that case only; an interrupted run resumes", "lab", extra=' style="fill:#2a5db0"'))
stages = [
  ("Discover", ["reads every header and", "buckets files by", "SeriesInstanceUID,", "not by folder"], "split and merged folders"),
  ("Own", ["groups series into studies;", "owner = enrollment;", "same person re-sending", "→ member of the study"], "another person: refused"),
  ("Filter", ["append: skip series", "already stored (UID and", "slice count); overwrite:", "replace the study"], "idempotent re-runs"),
  ("Copy", ["into slug / patient /", "study / series / UID;", "optional anonymization;", "name clashes renamed"], "nothing overwritten"),
  ("Compress", ["one tar.zst per series", "on the study's disk:", "built as .tmp, compared", "byte for byte, renamed"], "atomic, retriable"),
  ("Upsert", ["series, study, patient", "and every DICOM header", "(JSONB); ranks and", "timepoints recomputed"], "one transaction"),
  ("Register", ["index scan per case;", "label mirrors synced;", "source deleted only", "after a byte check"], "sanity pass at the end"),
]
w, gap, x0, y0 = 152, 13.33, 22, 154
for i, (t, lines, g) in enumerate(stages):
    x = x0 + i * (w + gap)
    b.append(f'<rect x="{x}" y="{y0}" width="{w}" height="166" rx="6" fill="#fff" stroke="#2a5db0" filter="url(#sh)"/>')
    b.append(f'<circle cx="{x+20}" cy="{y0+22}" r="10" fill="#2a5db0"/>')
    b.append(f'<text x="{x+20}" y="{y0+26}" text-anchor="middle" style="font-size:10.5px;font-weight:700;fill:#fff">{i+1}</text>')
    b.append(f'<text class="hd ing-t" x="{x+37}" y="{y0+26.5}">{t}</text>')
    for j, ln in enumerate(lines):
        b.append(text(x + 12, y0 + 54 + j * 15, ln, "lab", extra=' style="font-size:10px"'))
    b.append(f'<line x1="{x+10}" y1="{y0+122}" x2="{x+w-10}" y2="{y0+122}" stroke="#e6edf8"/>')
    b.append(f'<path d="M{x+13},{y0+142} l3.5,3.5 l6.5,-7" fill="none" stroke="#3cb371" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>')
    b.append(f'<text class="bb" x="{x+28}" y="{y0+146}" style="font-size:10px">{esc(g)}</text>')
    if i < len(stages) - 1:
        xa = x + w
        b.append(f'<path d="M{xa+2},{y0+83} l{gap-5},0" class="wire" marker-end="url(#ar)"/>')

# outputs
outs = [("#f3e9fb", "#9b55d0", "#7e3bb3", "research DB", "image_* · patient · tags"),
        ("#fff3d6", "#e0a21f", "#9a6a12", "archive volume", "one .tar.zst per series"),
        ("#e3f4ea", "#3cb371", "#257a4b", "Orthanc index", "viewable in OHIF at once"),
        ("#eef0f3", "#8d97a5", "#4f5a68", "run logs", "errors and failures as JSON")]
b.append(text(20, 366, "WRITES", "col"))
for i, (f, s, c, h, sub) in enumerate(outs):
    x = 96 + i * 272
    b.append(f'<rect x="{x}" y="350" width="252" height="34" rx="17" fill="{f}" stroke="{s}"/>')
    b.append(f'<text class="mh" x="{x+16}" y="371" style="fill:{c};font-size:10.5px">{h}</text>')
    b.append(text(x + 16 + len(h) * 6.6 + 10, 371, sub, "lab"))
open(OUT, "w").write(svg(1200, 374, "\n".join(b), y0=28))
