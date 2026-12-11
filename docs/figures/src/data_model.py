import sys

from common import svg, table, text

OUT = sys.argv[1]
b = []
def T(*a, **k):
    s, h = table(*a, **k)
    b.append(s)
    return h

# column headers
for x, w, t in [(20, 210, "SHARED AND PER-SERIES"), (270, 230, "IMAGING SPINE"), (590, 240, "ANNOTATIONS"),
                (870, 310, "VOCABULARY, AUDIT, MIRRORS")]:
    b.append(text(x, 50, t, "col"))
    b.append(f'<line x1="{x}" y1="58" x2="{x+w}" y2="58" stroke="#e3e6eb"/>')

# imaging spine
T(270, 70, 230, "dataset", [("PK", "slug", "text"), ("UQ", "name", "text"), (None, "clinical_table", "text"),
  (None, "clinical_id_column", "text"), (None, "timepoint_strategy", "text")], "ing", "registry")
T(270, 229, 230, "patient", [("PK", "patient_key", "text"), (None, "patient_id", "text"), ("FK", "dataset", "text"),
  (None, "subject_id", "text"), (None, "stroke_date", "ts"), (None, "import_label", "text")], "ing", "one per enrollment")
T(270, 405, 230, "image_study", [("PK", "studyinstanceuid", "text"), ("FK", "patient_key", "owner"),
  (None, "subject_id", "text"), (None, "modalities", "text[]"), (None, "timepoint, episode", ""),
  (None, "study_relpath", "text"), (None, "archive_volume", "text")], "ing")
T(270, 598, 230, "image_series", [("PK", "seriesinstanceuid", "text"), ("FK", "studyinstanceuid", "text"),
  ("FK", "patient_key", "owner"), (None, "modality", "text"), (None, "series_label", "CTA_1"),
  (None, "number_of_slices", "int"), (None, "dicom_dir_relpath", "text"), (None, "dicom_archive_relpath", "text")], "ing")
# spine links: one -> many
for y1, y2 in [(189, 229), (365, 405), (558, 598)]:
    b.append(f'<path class="er" d="M385,{y1} V{y2}" marker-start="url(#one)" marker-end="url(#many)"/>')

# satellites
T(20, 87, 210, "<slug>_clinical_data", [(None, "~registered id column"), (None, "~episode date"),
  (None, "~clinical variables …")], "ing", "optional")
b.append('<path class="er" d="M230,130 H270" marker-start="url(#one)" marker-end="url(#one)"/>')
T(20, 340, 210, "study_member", [("PK", "studyinstanceuid", "text"), ("PK", "patient_key", "text"),
  (None, "created_at", "ts")], "ing", "shared imaging")
b.append('<path class="er" d="M230,352 H270" marker-start="url(#many)" marker-end="url(#one)"/>')
b.append('<path class="er" d="M230,415 H270" marker-start="url(#many)" marker-end="url(#one)"/>')
T(20, 445, 210, "study_visibility", [(None, "studyinstanceuid", "text"), (None, "patient_key", "text"),
  (None, "is_owner", "bool")], "der", "view", dashed=True)
b.append('<path class="wire dash" d="M230,490 H268" stroke="#a9b1bc" style="stroke:#a9b1bc"/>')
b.append(text(20, 547, "owners ∪ members: the one rule for", "lab"))
b.append(text(20, 559, "joining patients to imaging", "lab"))
T(20, 598, 210, "series_dicom_tags", [("PK", "seriesinstanceuid", "text"), (None, "tags", "jsonb, GIN"),
  (None, "same_position_count", "int"), (None, "distinct_kernels", ""), (None, "n_instances_scanned", "int")], "ing", "every header")
b.append('<path class="er" d="M230,640 H270" marker-start="url(#one)" marker-end="url(#one)"/>')
T(20, 735, 210, "series_cache_state", [("PK", "seriesinstanceuid", "text"), (None, "~warm or cold"),
  (None, "~extracted paths")], "der", "hot cache")
b.append('<path class="er" d="M230,757 H270" marker-start="url(#one)" marker-end="url(#one)"/>')

# annotations + bus to the three levels
T(590, 405, 240, "annotations", [("PK", "id", "serial"), ("FK", "label", "text"), (None, "level", "pat|study|ser"),
  (None, "patient_key | *uid", "entity"), (None, "value", "text"), (None, "notes", "text"),
  (None, "created_by, created_at", "")], "web", "one value per entity")
b.append('<path class="er" d="M590,480 H545"  marker-start="url(#many)"/>')
b.append('<path class="er" d="M545,297 V683"/>')
for y, lv in [(297, "patient"), (470, "study"), (683, "series")]:
    b.append(f'<path class="er" d="M545,{y} H500" marker-end="url(#one)"/>')
    b.append(f'<text x="523" y="{y-5}" text-anchor="middle" style="font-size:9px;font-style:italic;fill:#7e3bb3">{lv}</text>')
b.append('<circle cx="545" cy="480" r="2.4" fill="#7e3bb3"/>')

# design rules panel
b.append('<rect x="590" y="78" width="200" height="240" rx="6" fill="#f6f7f9" stroke="#d4d8de"/>')
b.append(text(604, 98, "DESIGN RULES", "col"))
rules = [("Enrollment, not person", ["patient_key = slug__patient_id;", "subject_id links one person"]),
         ("One join rule", ["patients to imaging only through", "study_visibility"]),
         ("Stored paths are the truth", ["never rebuilt from identifiers"]),
         ("Clinical variables are labels", ["patient-level annotations,", "never new columns"])]
y = 122
for i, (h, ls) in enumerate(rules):
    b.append(f'<circle cx="611" cy="{y-4}" r="7" fill="#7e3bb3"/><text x="611" y="{y-0.5}" text-anchor="middle" style="font-size:9px;font-weight:700;fill:#fff">{i+1}</text>')
    b.append(text(624, y, h, "bb"))
    for j, ln in enumerate(ls):
        b.append(text(624, y + 15 + 13*j, ln, "lab"))
    y += 22 + 13*len(ls) + 8

# vocabulary, audit, mirrors
T(870, 70, 310, "label_definitions", [("PK", "id", "serial"), ("UQ", "name", "text"),
  (None, "level", "patient|study|series"), (None, "datatype", "bool|int|text|select"),
  (None, "instrument", "grouping"), (None, "edit_policy, edit_users", "who may write")], "web", "label registry")
b.append('<path class="er" d="M812,405 V140 H870" marker-start="url(#many)" marker-end="url(#one)"/>')
T(870, 246, 310, "label_value_options", [("PK", "label, value", "text"), (None, "~controlled vocabulary per select label")], "web")
b.append('<path class="er" d="M1025,206 V246" marker-start="url(#one)" marker-end="url(#many)"/>')
T(870, 405, 310, "annotations_history", [("PK", "history_id", "bigserial"), (None, "annotation_id", "int"),
  (None, "operation", "I | U | D"), (None, "value_before, value_after", "text"),
  (None, "operation_by", "text"), (None, "operation_at", "timestamptz")], "der", "trigger, append-only")
b.append('<path class="er" d="M830,450 H870" marker-start="url(#one)" marker-end="url(#many)"/>')
T(870, 580, 310, "*_labelled", [(None, "patient_labelled", "per enrollment"), (None, "image_study_labelled", "per study"),
  (None, "image_series_labelled", "per series"), (None, "~source columns + one column per label"),
  (None, "~refreshed after every label write")], "der", "mirrors for export")
b.append('<path class="wire" d="M710,558 V630 H868" marker-end="url(#ar)"/>')
b.append(text(790, 623, "pivot", "lab", "middle"))

# a cohort in one query
b.append('<rect x="870" y="725" width="310" height="126" rx="6" fill="#f6f7f9" stroke="#d4d8de"/>')
b.append(text(884, 745, "A COHORT IS ONE QUERY", "col"))
sql = ["SELECT s.seriesinstanceuid, s.dicom_archive_relpath", "FROM patient_labelled p",
       "JOIN study_visibility v", "  ON v.patient_key = p.patient_key", "JOIN image_series_labelled s",
       "  ON s.studyinstanceuid = v.studyinstanceuid", "WHERE p.dataset = 'CRISP2/LVO'", "  AND s.series_label = 'CTA_1';"]
kw = ("SELECT", "FROM", "JOIN", "ON", "WHERE", "AND")
from xml.sax.saxutils import escape as esc

for i, line in enumerate(sql):
    head, *rest = line.lstrip().split(" ", 1)
    ind = line[:len(line) - len(line.lstrip())]
    t = (f'{esc(ind)}<tspan style="fill:#7e3bb3;font-weight:700">{head}</tspan> {esc(rest[0])}' if head in kw else esc(line))
    b.append(f'<text class="m" x="884" y="{765 + i*11.2:.1f}" style="font-size:8.6px" xml:space="preserve">{t}</text>')

# legend
lg = 878
b.append(f'<line x1="20" y1="{lg-16}" x2="1180" y2="{lg-16}" stroke="#e3e6eb"/>')
items = [("#2a5db0", "written at ingestion"), ("#3cb371", "written through the web app (users, scripts)"),
         ("#a9b1bc", "derived: view, trigger, mirror, cache")]
x = 20
for c, t in items:
    b.append(f'<rect x="{x}" y="{lg-9}" width="4" height="12" rx="2" fill="{c}"/>')
    b.append(text(x + 10, lg, t, "lab"))
    x += 10 + len(t) * 5.0 + 40
b.append(f'<path class="er" d="M{x},{lg-3} H{x+34}" marker-start="url(#one)" marker-end="url(#many)"/>')
b.append(text(x + 42, lg, "one to many", "lab"))
x += 42 + 80
b.append(text(x, lg, "PK / FK / UQ: primary, foreign, unique key. Columns abridged.", "lab"))

open(OUT, "w").write(svg(1200, 862, "\n".join(b), y0=28))
