import sys
from xml.sax.saxutils import escape as esc

from common import svg, text

OUT = sys.argv[1]
b = []
def panel(x, w, letter, title):
    b.append(f'<text class="pl" x="{x}" y="52">{letter}</text>')
    b.append(text(x + 16, 51, title, "col"))
    b.append(f'<line x1="{x}" y1="60" x2="{x+w}" y2="60" stroke="#e3e6eb"/>')
panel(20, 370, "a", "SAME LAYOUT ON EVERY ROOT")
panel(430, 370, "b", "HOT AND COLD, INDEX FIXED")
panel(840, 340, "c", "DISKS AND BACKUPS")

# ---- a: layout tree
def chip(x, y, w, fill, stroke, tcol, name, sub):
    b.append(f'<rect x="{x}" y="{y}" width="{w}" height="40" rx="6" fill="{fill}" stroke="{stroke}"/>')
    b.append(f'<text class="mh" x="{x+10}" y="{y+17}" style="fill:{tcol}">{esc(name)}</text>')
    b.append(text(x + 10, y + 32, sub, "lab"))
chip(20, 78, 176, "#e3f4ea", "#3cb371", "#257a4b", "dicom_data_root", "loose DICOM, the warm copy")
chip(206, 78, 184, "#fff3d6", "#e0a21f", "#9a6a12", "archive volume", "tar.zst, the canonical copy")
b.append('<path class="wire" d="M108,118 V130 H298 V118" stroke="#a9b1bc" style="stroke:#a9b1bc"/>')
b.append('<path class="wire" d="M203,130 V146" marker-end="url(#ar)"/>')
b.append(text(210, 142, "same relative path", "lab"))
rows = [(0, "<root>/", ""), (1, "crisp2-lvo/", "dataset slug"), (2, "2-005/", "patient_id"),
        (3, "1.2.840.…/", "StudyInstanceUID"), (4, "CTA 2.0 CE/", "series description"),
        (5, "1.2.840.…/", "SeriesInstanceUID"), (6, "DICOM/", "loose files, warm root"),
        (6, "DICOM.tar.zst", "one archive, volume")]
y0, dy, ind, x0 = 168, 27, 20, 40
last = {}
for i, (lv, name, desc) in enumerate(rows):
    y = y0 + i * dy
    x = x0 + lv * ind
    if lv:
        py = last[lv - 1]
        px = x0 + (lv - 1) * ind + 5
        b.append(f'<path d="M{px},{py+5} V{y-4} H{x-4}" fill="none" stroke="#b9c0ca" stroke-width="1"/>')
    col = {6: ("#257a4b" if name == "DICOM/" else "#9a6a12")}.get(lv, "#1d2128")
    wgt = "700" if lv == 6 else "400"
    b.append(f'<text class="m" x="{x}" y="{y}" style="font-size:10.5px;fill:{col};font-weight:{wgt}">{esc(name)}</text>')
    if desc:
        b.append(f'<line x1="{x + len(name)*6.4 + 6}" y1="{y-3.5}" x2="262" y2="{y-3.5}" stroke="#eceef1" stroke-dasharray="1.5 2.5"/>')
        b.append(text(268, y, desc, "lab"))
    last[lv] = y
b.append(text(20, 398, "image_series stores both absolute paths, and readers", "lab"))
b.append(text(20, 411, "never rebuild them: re-owning a study moves no files.", "lab"))

# ---- b: state machine
def state(x, y, w, fill, stroke, tcol, name, sub):
    b.append(f'<rect x="{x}" y="{y}" width="{w}" height="50" rx="25" fill="{fill}" stroke="{stroke}" stroke-width="1.2" filter="url(#sh)"/>')
    b.append(f'<text class="hd" x="{x+w/2}" y="{y+22}" text-anchor="middle" style="fill:{tcol}">{name}</text>')
    b.append(text(x + w / 2, y + 37, sub, "lab", "middle"))
state(445, 110, 140, "#fff3d6", "#e0a21f", "#9a6a12", "Cold", "archive only")
state(645, 110, 140, "#fff3d6", "#e0a21f", "#9a6a12", "Warming", "extracting, verified")
b.append('')
state(545, 215, 140, "#e3f4ea", "#3cb371", "#257a4b", "Hot", "loose files in place")
b.append('<path class="wire" d="M585,135 H643" marker-end="url(#ar)"/>')
b.append(text(615, 104, "opened in OHIF", "lab", "middle"))
b.append(text(615, 116, "or Decompress", "lab", "middle"))
b.append('<path class="wire" d="M735,160 C735,195 720,240 687,240" marker-end="url(#ar)"/>')
b.append(text(740, 205, "ready", "lab"))
b.append('<path class="wire" d="M545,240 C505,240 495,195 495,162" marker-end="url(#ar)"/>')
b.append(text(442, 205, "evicted: TTL", "lab"))
b.append(text(442, 217, "or on request", "lab"))
# the fixed index
b.append('<rect x="445" y="306" width="340" height="46" rx="6" fill="#f3e9fb" stroke="#9b55d0"/>')
b.append('<text class="hd sql-t" x="461" y="325">Orthanc index: the same in every state</text>')
b.append('<text class="m" x="461" y="341" style="fill:#7e3bb3">patched indexer, RemoveMissingFiles: false</text>')
b.append('<path d="M615,265 V304" fill="none" stroke="#c9a6ea" stroke-width="1" stroke-dasharray="2 3"/>')
b.append(text(445, 382, "Viewing works the moment the files return: no re-ingestion,", "lab"))
b.append(text(445, 395, "no index change. Designed for ~1–2% of series in regular use,", "lab"))
b.append(text(445, 408, "so the warm set stays small as the archive grows.", "lab"))

# ---- c: disks and backups
for i, (name, on) in enumerate([("disk1", True), ("disk2", True), ("disk3", False)]):
    x = 840 + i * 116
    st = "#e0a21f" if on else "#b9c0ca"
    fill = "#fff3d6" if on else "#f6f7f9"
    dash = '' if on else ' stroke-dasharray="4 3"'
    b.append(f'<rect x="{x}" y="78" width="104" height="58" rx="6" fill="{fill}" stroke="{st}"{dash}/>')
    b.append(f'<text class="mh" x="{x+10}" y="97" style="fill:{"#9a6a12" if on else "#8d97a5"}">{name}</text>')
    b.append(f'<circle cx="{x+90}" cy="93" r="4" fill="{"#3cb371" if on else "#c8504a"}"/>')
    b.append(text(x + 10, 113, ".ssc-volume" if on else "no sentinel", "lab", extra=' style="font-family:Menlo,monospace;font-size:8.8px"'))
    b.append(text(x + 10, 127, "online" if on else "offline", "lab"))
b.append(text(840, 156, "One study per volume. An offline disk disables only its", "lab"))
b.append(text(840, 169, "own warming, deletion and backup; the service still starts.", "lab"))

b.append(text(840, 198, "BACKUPS", "col"))
items = [("daily", "#2a5db0", "#e6edf8", "Both databases", "pg_dump with checksum sidecars"),
         ("daily", "#2a5db0", "#e6edf8", "Orthanc storage volume", "OHIF reports (SR/SEG), indexer state"),
         ("opt-in", "#7e3bb3", "#f3e9fb", "Remote, restic over SFTP", "encrypted, versioned; one snapshot per disk"),
         ("never", "#8d97a5", "#eef0f3", "Warm tree", "rebuilt from the archives on demand")]
for i, (tag, c, f, h, s) in enumerate(items):
    y = 222 + i * 46
    b.append(f'<rect x="840" y="{y-11}" width="50" height="17" rx="8.5" fill="{f}" stroke="{c}" stroke-width=".8"/>')
    b.append(f'<text x="865" y="{y+1.5}" text-anchor="middle" style="font-size:9px;font-weight:700;fill:{c}">{tag}</text>')
    b.append(text(900, y + 1, h, "bb"))
    b.append(text(900, y + 16, s, "lab"))
    if i < len(items) - 1:
        b.append(f'<line x1="840" y1="{y+28}" x2="1180" y2="{y+28}" stroke="#eceef1"/>')
b.append(text(840, 408, "Restores follow a written runbook; integrity jobs reconcile", "lab"))
b.append(text(840, 421, "catalog, index and disk.", "lab"))

open(OUT, "w").write(svg(1200, 412, "\n".join(b), y0=28))
