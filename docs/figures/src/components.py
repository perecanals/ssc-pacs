"""Block diagram of the components and the two ways data leaves the platform."""
import sys

from common import svg, text

OUT = sys.argv[1]
b = []
W, H = 180, 66
BAR = {"src": "#8d97a5", "ing": "#2a5db0", "sql": "#9b55d0", "arc": "#e0a21f", "acc": "#3cb371", "out": "#c8504a"}


def block(x, y, cls, title, sub, sub2=None, w=W):
    b.append(f'<rect class="card {cls}" x="{x}" y="{y}" width="{w}" height="{H}" rx="8" filter="url(#sh)"/>')
    b.append(f'<rect x="{x}" y="{y}" width="5" height="{H}" rx="2.5" fill="{BAR[cls]}"/>')
    b.append(f'<text class="hd {cls}-t" x="{x+16}" y="{y+25}">{title}</text>')
    b.append(text(x + 16, y + 42, sub, "lab", extra=' style="font-size:10px"'))
    if sub2:
        b.append(text(x + 16, y + 55, sub2, "lab", extra=' style="font-size:10px"'))


def arrow(d, both=False, dash=False, color=None):
    s = ' marker-start="url(#ar)"' if both else ''
    c = ' dash' if dash else ''
    st = f' style="stroke:{color}"' if color else ''
    b.append(f'<path class="wire{c}" d="{d}" marker-end="url(#ar)"{s}{st}/>')


R1, R2, R3 = 60, 200, 340
C1, C2, C3, C4, C5 = 20, 250, 490, 760, 1000
block(C1, R2, "src", "Raw data", "DICOM exports, clinical", "tables, label sheets")
block(C2, R2, "ing", "Ingestion + admin", "one YAML per batch;", "admin scripts for the rest")
block(C3, R1, "arc", "Archive volumes", "one tar.zst per series,", "on one or more disks")
block(C3, R2, "sql", "Research database", "PostgreSQL: the catalog,", "headers, labels, history")
block(C4, R1, "acc", "Orthanc + OHIF", "index and DICOMweb over", "the archive; the viewer")
block(C4, R2, "acc", "Web app", "browse, label, view;", "interactive exports")
block(C4, R3, "out", "Batch extraction", "Python: read-only SQL role,", "reads the archive directly")
block(C5, R2, "src", "Researchers", "in the browser,", "through an SSH tunnel", w=180)
block(C5, R3, "out", "Datasets", "cohort tables, NIfTI / DICOM,", "CSV, training sets", w=180)

arrow(f"M{C1+W},{R2+33} H{C2-2}")
arrow(f"M{C2+W},{R2+22} H{C3-2}")                       # metadata
b.append(text((C2 + W + C3) / 2, R2 + 15, "metadata", "lab", "middle"))
arrow(f"M{C2+90},{R2} V{R1+33} H{C3-2}")  # pixels
b.append(text(C2 + 98, R1 + 26, "pixels", "lab"))
# catalog <-> archive: stored paths
b.append(f'<path d="M{C3+60},{R2} V{R1+H+2}" fill="none" stroke="#9b55d0" stroke-width="1.4" marker-end="url(#arP)"/>')
b.append(text(C3 + 68, R1 + H + 30, "stored paths: every", "lab", extra=' style="fill:#7e3bb3"'))
b.append(text(C3 + 68, R1 + H + 42, "file addressed by the catalog", "lab", extra=' style="fill:#7e3bb3"'))
arrow(f"M{C3+W},{R1+33} H{C4-2}")
b.append(text((C3 + W + C4) / 2, R1 + 26, "read-only", "lab", "middle"))
arrow(f"M{C4+90},{R1+H} V{R2-2}")
b.append(text(C4 + 98, R1 + H + 42, "DICOMweb, proxied", "lab"))
arrow(f"M{C3+W},{R2+33} H{C4-2}", both=True)
b.append(text(C3 + W + 8, R2 + 26, "read, write", "lab"))
arrow(f"M{C5-2},{R2+33} H{C4+W+2}", both=True)
# batch extraction: SQL for the manifest, the archive for the pixels
arrow(f"M{C3+120},{R2+H} V{R3+22} H{C4-2}", color="#c8504a")
b.append(text(C3 + 128, R3 + 15, "cohort query", "lab", extra=' style="fill:#a63c37"'))
xl = C4 - 14
b.append(f'<path d="M{C3+W},{R1+50} H{xl} V{R2+28} a5,5 0 0 1 0,10 V{R3+44} H{C4-2}" fill="none" '
         f'stroke="#c8504a" stroke-width="1.1" marker-end="url(#ar)"/>')
b.append(text(xl - 6, R3 + 60, "stream tar.zst", "lab", "end", ' style="fill:#a63c37"'))
arrow(f"M{C4+W},{R3+33} H{C5-2}", color="#c8504a")
arrow(f"M{C4+W},{R2+52} H{C4+W+30} V{R3+14} H{C5-2}", dash=True)
b.append(text(C4 + W + 36, R3 - 12, "occasional exports", "lab"))
b.append(text(C1, R3 + 100, "Red: the batch path, used for most extraction. The web app is the interactive path. "
              "Orthanc's own index (orthanc_db) shares the PostgreSQL server.", "lab"))
open(OUT, "w").write(svg(1200, 412, "\n".join(b), y0=40))
