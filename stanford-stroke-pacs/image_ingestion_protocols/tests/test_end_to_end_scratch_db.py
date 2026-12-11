"""Synthetic 2-patient end-to-end exercise of ImageIngestionProtocol.

Gated: skipped unless SSC_INGEST_AUDIT=1 (needs local Postgres with the .env
credentials, same prerequisite as make test-backend). Creates a scratch
database (ssc_ingest_audit_test) whose schema is built from the Alembic
migrations (`alembic upgrade head`, the single source of truth for the
stanford-stroke DDL), drives the protocol class directly against scratch
dicom/cold roots — no executor, no Orthanc, no production paths — and drops the
database afterwards.

Run with: SSC_INGEST_AUDIT=1 pytest tests/test_end_to_end_scratch_db.py
"""

import os
import shutil
from pathlib import Path
from urllib.parse import quote_plus

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("SSC_INGEST_AUDIT") != "1",
    reason="integration exercise; set SSC_INGEST_AUDIT=1 (needs local Postgres)",
)

_PKG_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _PKG_DIR.parent          # stanford-stroke-pacs/
SCRATCH_DB = "ssc_ingest_audit_test"

STUDY_UIDS = {"11-001": "1.9.1.1", "11-002": "1.9.2.1"}
# Per patient: series A (3 own-folder instances + 1 stray in a mixed folder)
# and series B (1 instance in the mixed folder) -> 4 series, 2 studies total.
SERIES_UIDS = {
    "11-001": {"A": "1.9.1.10", "B": "1.9.1.20"},
    "11-002": {"A": "1.9.2.10", "B": "1.9.2.20"},
}
ACQ_DATE = {"11-001": "20260102", "11-002": "20260205"}


@pytest.fixture(autouse=True)
def no_live_orthanc(monkeypatch):
    from image_ingestion_protocol import ImageIngestionProtocol

    monkeypatch.setattr(
        ImageIngestionProtocol, "_reset_orthanc_study_for_overwrite",
        staticmethod(lambda uid: None),
    )


def _env_creds():
    from dotenv import load_dotenv

    load_dotenv(dotenv_path=_REPO_ROOT / ".env")
    return {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": os.getenv("DB_PORT", "5432"),
        "user": os.getenv("DB_USER"),
        "password": os.getenv("DB_PASSWORD"),
    }


def _alembic_upgrade(database_url):
    """Build the full stanford-stroke schema in the scratch DB from the Alembic
    migrations — the single source of truth for the DDL. env.py honours
    DATABASE_URL for scratch runs, so we point it at the scratch DB and run
    `upgrade head` exactly as a fresh install would."""
    from alembic import command
    from alembic.config import Config

    alembic_ini = _REPO_ROOT / "alembic.ini"
    prev = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    try:
        command.upgrade(Config(str(alembic_ini)), "head")
    finally:
        if prev is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev


@pytest.fixture(scope="module")
def scratch_engine(roots):
    import psycopg2
    from sqlalchemy import create_engine, text

    creds = _env_creds()
    admin = psycopg2.connect(dbname="postgres", **{k: v for k, v in creds.items()})
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {SCRATCH_DB}")
        cur.execute(f"CREATE DATABASE {SCRATCH_DB}")
    admin.close()

    scratch_url = (
        f"postgresql://{quote_plus(creds['user'])}:{quote_plus(creds['password'])}"
        f"@{creds['host']}:{creds['port']}/{SCRATCH_DB}"
    )
    # Full schema (upstream image_series/image_study/patient + clinical_data
    # + web-app tables) straight from the migrations — no hand-maintained mirror.
    _alembic_upgrade(scratch_url)

    from imaging_paths import path_options
    from volume_helpers import make_volumes
    engine = create_engine(scratch_url, connect_args={"options": path_options(roots / "dicom_root", make_volumes(roots, "cold_root"))})
    with engine.begin() as conn:
        # Ingestion requires a registered dataset (Alembic 0026).
        conn.execute(text(
            "INSERT INTO dataset (slug, name) VALUES ('audit', 'audit'), "
            "('other', 'OTHER/DS')"))
        # audit's clinical table (Alembic 0027), with the CRISP2 puncture
        # columns its timepoint strategy reads. 11-001 clinically matched (and
        # punctured shortly after its imaging); 11-002 deliberately unmatched.
        conn.execute(text(
            "CREATE TABLE audit_clinical_data (study_id text PRIMARY KEY, "
            "stroke_date text, procedure_time text, receiving_arrival_time text, "
            "time_recognized text)"))
        conn.execute(text(
            "INSERT INTO audit_clinical_data (study_id, stroke_date, procedure_time) "
            "VALUES ('11-001', '2026-01-01', '2026-01-02 12:00:00')"))
        conn.execute(text(
            "UPDATE dataset SET clinical_table = 'audit_clinical_data', "
            "clinical_id_column = 'study_id', clinical_date_column = 'stroke_date', "
            "timepoint_strategy = 'audit_procedure' WHERE slug = 'audit'"))

    from autolabels import ANCHORS

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(ANCHORS, "audit_procedure", (("procedure_time", 0),))
        yield engine

    engine.dispose()
    admin = psycopg2.connect(dbname="postgres", **{k: v for k, v in creds.items()})
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)")
    admin.close()


def _write_case(src_root, patient_id):
    import pydicom
    from test_image_ingestion_grouping import _write_dcm

    case = src_root / patient_id
    study = STUDY_UIDS[patient_id]
    uids = SERIES_UIDS[patient_id]
    specs = [
        (case / "series_a" / "a1.dcm", uids["A"], 100, 1, "SERIES_A"),
        (case / "series_a" / "a2.dcm", uids["A"], 100, 2, "SERIES_A"),
        (case / "series_a" / "a3.dcm", uids["A"], 100, 3, "SERIES_A"),
        (case / "mixed" / "a_stray.dcm", uids["A"], 100, 4, "SERIES_A"),
        (case / "mixed" / "b1.dcm", uids["B"], 200, 1, "SERIES_B"),
    ]
    for path, series_uid, number, instance, desc in specs:
        _write_dcm(path, series_uid, number, instance, study_uid=study,
                   series_desc=desc, patient_id=patient_id)
        # Stamp an acquisition date so patient.stroke_date is derivable.
        ds = pydicom.dcmread(str(path))
        ds.AcquisitionDate = ACQ_DATE[patient_id]
        ds.AcquisitionTime = "101500"
        ds.save_as(str(path))
    return case


def _manifest(root):
    return sorted(
        (str(p.relative_to(root)), p.stat().st_size)
        for p in Path(root).rglob("*") if p.is_file()
    )


@pytest.fixture(scope="module")
def roots(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("ingest_audit")
    (scratch / "src").mkdir()
    (scratch / "dicom_root").mkdir()
    (scratch / "cold_root").mkdir()
    return scratch


def _run_case(scratch, engine, patient_id, import_id=1, overwrite=False,
              dataset="audit", case_dir=None, on_patient_mismatch="refuse", archive="cold_root", volumes=None):
    from image_ingestion_protocol import ImageIngestionProtocol

    proto = ImageIngestionProtocol(
        str(case_dir or scratch / "src" / patient_id), engine,
        import_id=import_id, import_label="audit_batch", dataset=dataset,
        cold_archive_root=str(scratch / archive), compress_workers=2,
        on_patient_mismatch=on_patient_mismatch,
    )
    from volume_helpers import make_volumes

    proto.archive_volumes = volumes or make_volumes(scratch, "cold_root", "second")
    proto.base_dir = str(scratch / "dicom_root")
    return proto.execute_image_ingestion_protocol(overwrite_if_exists=overwrite)


def test_end_to_end_two_patients(roots, scratch_engine, capsys):
    from sqlalchemy import text

    from image_ingestion_protocol import ImageIngestionProtocol

    for pid in ("11-001", "11-002"):
        _write_case(roots / "src", pid)
    src_manifest = _manifest(roots / "src")

    results = {pid: _run_case(roots, scratch_engine, pid)
               for pid in ("11-001", "11-002")}
    out = capsys.readouterr().out

    for pid, res in results.items():
        assert res["studyinstanceuids"] == [STUDY_UIDS[pid]]
        assert res["seriesinstanceuids"] == sorted(SERIES_UIDS[pid].values())
        assert res["skipped_existing_seriesinstanceuids"] == []
    # 11-002 has no clinical row -> warned, still ingested.
    assert "11-002 has no row in audit_clinical_data" in out

    with scratch_engine.begin() as conn:
        series = conn.execute(text(
            "SELECT seriesinstanceuid, dicom_dir_relpath, dicom_archive_relpath, "
            "number_of_slices, compressed_size_mb, decompressed_size_mb "
            "FROM image_series ORDER BY seriesinstanceuid")).mappings().all()
        studies = conn.execute(text(
            "SELECT studyinstanceuid, compressed_size_mb, decompressed_size_mb "
            "FROM image_study ORDER BY studyinstanceuid")).mappings().all()
        patients = conn.execute(text(
            "SELECT patient_id, patient_key, subject_id, stroke_date, dataset, "
            "import_label FROM patient ORDER BY patient_id")).mappings().all()
        owners = conn.execute(text(
            "SELECT DISTINCT patient_key, subject_id FROM image_series")).all()

    assert len(series) == 4
    for row in series:
        # <root>/<dataset slug>/<patient_id>/<StudyUID>/… in both trees.
        assert row["dicom_dir_relpath"].startswith("audit/")
        assert row["dicom_archive_relpath"].startswith("audit/")
        ImageIngestionProtocol._verify_archive(
            str(roots / "cold_root" / row["dicom_archive_relpath"]), row["number_of_slices"])
        # Sizes recorded (synthetic files are tiny -> may round to 0.0 MB).
        assert row["compressed_size_mb"] is not None
        assert row["decompressed_size_mb"] is not None
    by_uid = {r["seriesinstanceuid"]: r for r in series}
    for pid in ("11-001", "11-002"):
        assert by_uid[SERIES_UIDS[pid]["A"]]["number_of_slices"] == 4  # merged
        assert by_uid[SERIES_UIDS[pid]["B"]]["number_of_slices"] == 1

    assert len(studies) == 2
    for row in studies:
        # Rollup stamped non-NULL only when every child series has sizes.
        assert row["compressed_size_mb"] is not None
        assert row["decompressed_size_mb"] is not None

    assert [p["patient_id"] for p in patients] == ["11-001", "11-002"]
    for p in patients:
        # stroke_date = MIN(image_study.acquisitiondatetime), imaging-derived.
        assert p["stroke_date"].strftime("%Y%m%d") == ACQ_DATE[p["patient_id"]]
        # One enrollment in the batch's dataset; its own subject.
        assert p["dataset"] == "audit"
        assert p["patient_key"] == p["subject_id"] == f"audit__{p['patient_id']}"
        assert p["import_label"] == "audit_batch"
    assert sorted(owners) == [("audit__11-001", "audit__11-001"),
                              ("audit__11-002", "audit__11-002")]

    # Source tree untouched.
    assert _manifest(roots / "src") == src_manifest


def test_idempotent_rerun_skips_everything(roots, scratch_engine):
    archives = sorted((roots / "cold_root").rglob("*.tar.zst"))
    mtimes_before = [a.stat().st_mtime_ns for a in archives]

    for pid in ("11-001", "11-002"):
        res = _run_case(roots, scratch_engine, pid)
        assert res["seriesinstanceuids"] == []
        assert res["skipped_existing_seriesinstanceuids"] == sorted(
            SERIES_UIDS[pid].values())

    assert [a.stat().st_mtime_ns for a in archives] == mtimes_before


def test_drift_series_reingested_alone(roots, scratch_engine):
    from sqlalchemy import text
    from test_image_ingestion_grouping import _write_dcm

    # One extra instance appears in 11-001's series A source -> drift.
    pid = "11-001"
    _write_dcm(roots / "src" / pid / "series_a" / "a5.dcm",
               SERIES_UIDS[pid]["A"], 100, 5, study_uid=STUDY_UIDS[pid],
               series_desc="SERIES_A", patient_id=pid)

    res = _run_case(roots, scratch_engine, pid)
    assert res["seriesinstanceuids"] == [SERIES_UIDS[pid]["A"]]
    assert res["skipped_existing_seriesinstanceuids"] == [SERIES_UIDS[pid]["B"]]

    with scratch_engine.begin() as conn:
        n = conn.execute(
            text("SELECT number_of_slices FROM image_series "
                 "WHERE seriesinstanceuid = :uid"),
            {"uid": SERIES_UIDS[pid]["A"]},
        ).scalar()
    assert n == 5


def test_batch_sync_mirrors_patients(roots, scratch_engine):
    """The end-of-batch mirror sync must cover the patient level too: before it
    did, every patient first ingested after a full mirror rebuild was missing
    from patient_labelled (and so from data exports)."""
    import logging

    from sqlalchemy import text

    from execute_image_ingestion_protocol import sync_batch_labelled_tables
    from labelled_table_sync import ensure_labelled_tables

    # The mirrors are web-app-created at startup, not by Alembic.
    raw = scratch_engine.raw_connection()
    try:
        ensure_labelled_tables(raw)
        raw.commit()
    finally:
        raw.close()
    # A series-only id list still resolves its patient.
    sync_batch_labelled_tables(
        scratch_engine, logging.getLogger("test"),
        [STUDY_UIDS["11-001"]], [SERIES_UIDS["11-002"]["B"]],
    )
    with scratch_engine.begin() as conn:
        mirrored = conn.execute(text(
            "SELECT patient_key FROM patient_labelled ORDER BY patient_key")).scalars().all()
    assert mirrored == ["audit__11-001", "audit__11-002"]


def test_ingests_without_clinical_table(roots, scratch_engine):
    """A dataset's registered clinical table may be missing (dropped by hand).

    It must not abort the run: the registry skips it (with a warning), the
    clinical match check is skipped, and timepoints fall back to the
    thrombectomy study — the shape a patient with no clinical row already has.
    """
    from sqlalchemy import text

    pid = "11-001"  # the clinically-matched patient — the interesting one
    with scratch_engine.begin() as conn:
        conn.execute(text("ALTER TABLE audit_clinical_data RENAME TO clinical_hidden"))
    try:
        # A full protocol run, not a poke at one method: this is the path that
        # used to abort at `read_sql_table`. The series are already ingested by
        # the tests above, so they skip — the run still exercises clinical
        # loading, validation, and the patient upsert.
        res = _run_case(roots, scratch_engine, pid)
        assert res["skipped_existing_seriesinstanceuids"] == sorted(
            SERIES_UIDS[pid].values())

        with scratch_engine.begin() as conn:
            stroke = conn.execute(
                text("SELECT stroke_date FROM patient WHERE patient_id = :p"),
                {"p": pid},
            ).scalar()
        # Imaging-derived stroke_date, upserted with no clinical join.
        assert stroke.strftime("%Y%m%d") == ACQ_DATE[pid]
    finally:
        with scratch_engine.begin() as conn:
            conn.execute(text("ALTER TABLE clinical_hidden RENAME TO audit_clinical_data"))


def test_study_modalities_initial_append_repeat_and_overwrite(roots, scratch_engine):
    import pydicom
    from sqlalchemy import text
    from test_image_ingestion_grouping import _write_dcm

    pid, study_uid = "11-025", "9.25.100"

    def add_series(suffix, modality):
        path = roots / "src" / pid / suffix / "instance.dcm"
        _write_dcm(path, f"{study_uid}.{suffix}", 1, 1,
                   study_uid=study_uid, series_desc=modality, patient_id=pid)
        ds = pydicom.dcmread(path)
        ds.Modality = modality
        ds.save_as(path)

    def values():
        with scratch_engine.connect() as conn:
            return conn.execute(text(
                "SELECT modalities, import_id, import_label, study_relpath, acquisitiondatetime "
                "FROM image_study WHERE studyinstanceuid = :uid"
            ), {"uid": study_uid}).one()

    add_series("1", "CT")
    add_series("2", "SR")
    _run_case(roots, scratch_engine, pid, import_id=25)
    origin = values()
    assert origin.modalities == ["CT", "SR"]

    add_series("3", "MR")
    appended = _run_case(roots, scratch_engine, pid, import_id=26)
    assert appended["studyinstanceuids"] == [study_uid]
    assert appended["seriesinstanceuids"] == [f"{study_uid}.3"]
    assert values().modalities == ["CT", "MR", "SR"]
    assert tuple(values())[1:] == tuple(origin)[1:]

    repeated = _run_case(roots, scratch_engine, pid, import_id=27)
    assert repeated["seriesinstanceuids"] == []
    assert values().modalities == ["CT", "MR", "SR"]

    for suffix in ("1", "2"):
        shutil.rmtree(roots / "src" / pid / suffix)
    _run_case(roots, scratch_engine, pid, import_id=28, overwrite=True)
    assert values().modalities == ["MR"]


def test_modality_reparent_and_ingestion_rollback(roots, scratch_engine, monkeypatch):
    import pandas as pd
    from sqlalchemy import text

    from image_ingestion_protocol import ImageIngestionProtocol

    old, new, series = "9.25.200", "9.25.201", "9.25.200.1"
    with scratch_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO image_study (patient_id, studyinstanceuid, modalities) "
            "VALUES ('11-025', :uid, '{CT}')"
        ), {"uid": old})
        conn.execute(text(
            "INSERT INTO image_series (patient_id, studyinstanceuid, seriesinstanceuid, modality) "
            "VALUES ('11-025', :study, :series, 'CT')"
        ), {"study": old, "series": series})
    proto = ImageIngestionProtocol(str(roots / "src" / "11-025"), scratch_engine,
                                   import_id=29, import_label="rollup_test",
                                   dataset="audit")
    proto.case_study_table = pd.DataFrame([
        {"patient_id": "11-025", "studyinstanceuid": new, "acquisitiondatetime": None}
    ])
    proto.case_series_table = pd.DataFrame([
        {"patient_id": "11-025", "studyinstanceuid": new,
         "seriesinstanceuid": series, "modality": "SR"}
    ])
    proto.update_postgres_tables()
    assert proto.updated_study_uids == [old, new]
    with scratch_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT modalities FROM image_study WHERE studyinstanceuid = ANY(:uids) "
            "ORDER BY studyinstanceuid"
        ), {"uids": [old, new]}).scalars().all() == [None, ["SR"]]

    def fail_patient_upsert(connection):
        raise RuntimeError("synthetic failure after modality refresh")

    monkeypatch.setattr(proto, "_upsert_patient", fail_patient_upsert)
    proto.case_series_table.loc[0, "studyinstanceuid"] = old
    proto.case_series_table.loc[0, "modality"] = "MR"
    with pytest.raises(RuntimeError, match="synthetic failure"):
        proto.update_postgres_tables()
    with scratch_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT studyinstanceuid, modality FROM image_series WHERE seriesinstanceuid = :uid"
        ), {"uid": series}).one() == (new, "SR")
        assert conn.execute(text(
            "SELECT modalities FROM image_study WHERE studyinstanceuid = ANY(:uids) "
            "ORDER BY studyinstanceuid"
        ), {"uids": [old, new]}).scalars().all() == [None, ["SR"]]


def _write_study(case_dir, patient_id, study_uid, series_uid):
    from test_image_ingestion_grouping import _write_dcm

    _write_dcm(case_dir / "s" / "i1.dcm", series_uid, 1, 1, study_uid=study_uid,
               series_desc="AX", patient_id=patient_id)
    return case_dir


def test_same_id_in_another_dataset_is_another_patient(roots, scratch_engine):
    """The 11-*/12-* collision: a different person with the same PatientID in
    another dataset must become a separate enrollment AND subject, never be
    merged into the existing patient."""
    from sqlalchemy import text

    case = _write_study(roots / "src_other" / "11-001", "11-001", "5.1.1", "5.1.1.1")
    _run_case(roots, scratch_engine, "11-001", dataset="OTHER/DS", case_dir=case)
    with scratch_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT patient_key, subject_id, dataset FROM patient "
            "WHERE patient_id = '11-001' ORDER BY patient_key")).all()
        owner = conn.execute(text(
            "SELECT patient_key, subject_id FROM image_study "
            "WHERE studyinstanceuid = '5.1.1'")).one()
    assert rows == [("audit__11-001", "audit__11-001", "audit"),
                    ("other__11-001", "other__11-001", "OTHER/DS")]
    assert tuple(owner) == ("other__11-001", "other__11-001")
    # audit's 11-001 is anchored on its puncture (audit_procedure strategy);
    # the other dataset's 11-001 is someone else and never sees that row.
    with scratch_engine.connect() as conn:
        anchors = dict(conn.execute(text(
            "SELECT patient_key, timepoint_anchor_source FROM image_study "
            "WHERE patient_id = '11-001'")).all())
    assert anchors["audit__11-001"] == "procedure_time"
    assert anchors["other__11-001"] != "procedure_time"


def test_uid_owned_by_another_person_is_refused_before_any_delete(roots, scratch_engine):
    """A study UID already owned by an unlinked patient: the case is refused
    up front — even with overwrite, nothing of the owner's is deleted."""
    from sqlalchemy import text

    owned = STUDY_UIDS["11-002"]
    archives_before = sorted((roots / "cold_root").rglob("*.tar.zst"))
    case = _write_study(roots / "src_clash" / "X-9", "X-9", owned, SERIES_UIDS["11-002"]["A"])
    with pytest.raises(RuntimeError, match="already belong to a different patient"):
        _run_case(roots, scratch_engine, "X-9", dataset="OTHER/DS", case_dir=case,
                  overwrite=True)
    assert sorted((roots / "cold_root").rglob("*.tar.zst")) == archives_before
    with scratch_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT patient_key FROM image_study WHERE studyinstanceuid = :u"),
            {"u": owned}).scalar() == "audit__11-002"
        assert conn.execute(text(
            "SELECT count(*) FROM patient WHERE patient_id = 'X-9'")).scalar() == 0


def test_linked_enrollment_resending_shared_study_keeps_owner(roots, scratch_engine):
    """Once linked (same subject), a second dataset may carry the same imaging
    under its own id: the study keeps its owner and the owner's tree, and the
    re-sending enrollment becomes a member of it (Alembic 0028) — also when the
    re-send is fully ingested already and filtered out of the tables."""
    from sqlalchemy import text

    with scratch_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO patient (patient_key, subject_id, patient_id, dataset) "
            "VALUES ('other__OL-7', 'audit__11-002', 'OL-7', 'OTHER/DS')"))
    owned, series = STUDY_UIDS["11-002"], SERIES_UIDS["11-002"]["B"]
    case = _write_study(roots / "src_linked" / "OL-7", "OL-7", owned, series)
    _run_case(roots, scratch_engine, "OL-7", dataset="OTHER/DS", case_dir=case,
              overwrite=True)
    with scratch_engine.connect() as conn:
        study = conn.execute(text(
            "SELECT patient_id, patient_key, subject_id, study_relpath FROM image_study "
            "WHERE studyinstanceuid = :u"), {"u": owned}).one()
        series_owner = conn.execute(text(
            "SELECT patient_key FROM image_series WHERE seriesinstanceuid = :u"),
            {"u": series}).scalar()
    assert tuple(study)[:3] == ("11-002", "audit__11-002", "audit__11-002")
    # Filed under the owner's dataset, not the batch's (other/OL-7).
    assert f"audit/11-002/{owned}" in study.study_relpath
    assert series_owner == "audit__11-002"

    def members():
        with scratch_engine.connect() as conn:
            return conn.execute(text(
                "SELECT patient_key FROM study_member WHERE studyinstanceuid = :u"),
                {"u": owned}).scalars().all()

    assert members() == ["other__OL-7"]
    with scratch_engine.connect() as conn:
        # Both see the one (re-written) study, so both dates follow it.
        assert conn.execute(text(
            "SELECT m.stroke_date IS NOT DISTINCT FROM o.stroke_date FROM patient m, patient o "
            "WHERE m.patient_key = 'other__OL-7' AND o.patient_key = 'audit__11-002'"
        )).scalar()
    with scratch_engine.begin() as conn:
        conn.execute(text("DELETE FROM study_member WHERE studyinstanceuid = :u"), {"u": owned})
    _run_case(roots, scratch_engine, "OL-7", dataset="OTHER/DS", case_dir=case)
    assert members() == ["other__OL-7"]


def test_unregistered_or_missing_dataset_is_refused(roots, scratch_engine):
    for dataset in (None, "NOT-REGISTERED"):
        with pytest.raises(RuntimeError, match="dataset|Dataset"):
            _run_case(roots, scratch_engine, "11-001", dataset=dataset)


class _Terminal:
    """A stdin stand-in that is (or is not) an interactive terminal."""

    def __init__(self, answer="", tty=True):
        self._answer, self._tty = answer, tty

    def isatty(self):
        return self._tty

    def readline(self):
        return self._answer + "\n"


def test_dataset_preflight(scratch_engine):
    import io
    import logging

    from sqlalchemy import text

    from execute_image_ingestion_protocol import ensure_dataset_registered

    log = logging.getLogger("test")

    def run(name, answer="", tty=True):
        out = io.StringIO()
        result = ensure_dataset_registered(
            scratch_engine, name, log, stdin=_Terminal(answer, tty), stdout=out)
        return result, out.getvalue()

    # Registered: passes silently.
    assert run("audit", tty=False) == ("audit", "")
    # Unknown in a background run: refused, with a typo hint and the command.
    with pytest.raises(SystemExit, match=r"'OTHER/DZ' is not registered\. Did you mean: 'OTHER/DS'"):
        run("OTHER/DZ", tty=False)
    # At a terminal: declining aborts and creates nothing...
    with pytest.raises(SystemExit, match="not created"):
        run("NEW SET", answer="n")
    # ...confirming registers it under the derived slug.
    slug, prompt = run("NEW SET", answer="y")
    assert slug == "new-set" and "slug 'new-set', permanent" in prompt
    with scratch_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT name FROM dataset WHERE slug = 'new-set'")).scalar() == "NEW SET"
    # A name whose slug is taken by another dataset needs an explicit slug.
    with pytest.raises(SystemExit, match="explicit slug"):
        run("new set", answer="y")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def _annotate(conn, level, label, **ids):
    from sqlalchemy import text

    cols = ["level", "label", "value", "created_by", *ids]
    conn.execute(
        text(f"INSERT INTO annotations ({', '.join(cols)}) VALUES "
             f"({', '.join(':' + c for c in cols)})"),
        {"level": level, "label": label, "value": "v", "created_by": "tester", **ids},
    )


def test_reassign_moves_study_to_corrected_patient(roots, scratch_engine, capsys):
    """A wrong PatientID corrected in the files, UIDs unchanged: with
    on_patient_mismatch=reassign (+ overwrite) the study is re-owned to the
    enrollment named in the files; study/series annotations survive (keyed by
    UID, their patient_id copy follows); the old enrollment keeps its
    patient-level label so it is kept and reported; files move trees."""
    from sqlalchemy import text

    study, series = "7.1.1", "7.1.1.1"
    wrong = _write_study(roots / "src_ra" / "RA-1", "RA-1", study, series)
    _write_study(roots / "src_ra" / "RA-2", "RA-2", "7.2.1", "7.2.1.1")
    _run_case(roots, scratch_engine, "RA-1", case_dir=wrong)
    _run_case(roots, scratch_engine, "RA-2", case_dir=roots / "src_ra" / "RA-2")
    with scratch_engine.begin() as conn:
        _annotate(conn, "study", "lbl", studyinstanceuid=study, patient_id="RA-1")
        _annotate(conn, "series", "lbl", seriesinstanceuid=series,
                  studyinstanceuid=study, patient_id="RA-1")
        _annotate(conn, "patient", "lbl", patient_key="audit__RA-1", patient_id="RA-1")
        # A person linked to RA-1 had been given the study.
        conn.execute(text(
            "INSERT INTO patient (patient_key, subject_id, patient_id, dataset) "
            "VALUES ('other__RA-M', 'audit__RA-1', 'RA-M', 'OTHER/DS')"))
        conn.execute(text(
            "INSERT INTO study_member (studyinstanceuid, patient_key) "
            "VALUES (:s, 'other__RA-M')"), {"s": study})
    assert list((roots / "cold_root" / "audit" / "RA-1" / study).rglob("*.tar.zst"))

    # The corrected export: same UIDs, PatientID RA-2.
    fixed = _write_study(roots / "src_ra_fixed" / "RA-2", "RA-2", study, series)
    with pytest.raises(RuntimeError, match="already belong to a different patient"):
        _run_case(roots, scratch_engine, "RA-2", case_dir=fixed, overwrite=True)

    _run_case(roots, scratch_engine, "RA-2", case_dir=fixed, overwrite=True,
              on_patient_mismatch="reassign")
    out = capsys.readouterr().out
    assert f"Reassigning study {study}: audit__RA-1 -> audit__RA-2" in out
    assert "enrollment audit__RA-1 kept" in out

    with scratch_engine.connect() as conn:
        st = conn.execute(text(
            "SELECT patient_key, subject_id, patient_id FROM image_study "
            "WHERE studyinstanceuid = :s"), {"s": study}).one()
        se = conn.execute(text(
            "SELECT DISTINCT patient_key, patient_id FROM image_series "
            "WHERE studyinstanceuid = :s"), {"s": study}).all()
        anns = conn.execute(text(
            "SELECT level, patient_id FROM annotations "
            "WHERE level IN ('study', 'series') AND label = 'lbl' "
            "AND (studyinstanceuid = :s) ORDER BY level"), {"s": study}).all()
        old_patient = conn.execute(text(
            "SELECT count(*) FROM patient WHERE patient_key = 'audit__RA-1'")).scalar()
        old_label = conn.execute(text(
            "SELECT count(*) FROM annotations "
            "WHERE level = 'patient' AND patient_key = 'audit__RA-1'")).scalar()
        members = conn.execute(text(
            "SELECT count(*) FROM study_member WHERE studyinstanceuid = :s"),
            {"s": study}).scalar()
        old_stroke = conn.execute(text(
            "SELECT stroke_date FROM patient WHERE patient_key = 'audit__RA-1'")).scalar()
    assert tuple(st) == ("audit__RA-2", "audit__RA-2", "RA-2")
    assert se == [("audit__RA-2", "RA-2")]
    assert anns == [("series", "RA-2"), ("study", "RA-2")]
    assert (old_patient, old_label) == (1, 1)   # kept: patient-level label
    assert members == 0                          # cross-subject member dropped
    assert old_stroke is None                    # no imaging left on the old owner
    assert not (roots / "cold_root" / "audit" / "RA-1" / study).exists()
    assert list((roots / "cold_root" / "audit" / "RA-2" / study).rglob("*.tar.zst"))


def test_reassign_removes_old_enrollment_when_empty(roots, scratch_engine, capsys):
    from sqlalchemy import text

    study, series = "7.3.1", "7.3.1.1"
    wrong = _write_study(roots / "src_rb" / "RB-1", "RB-1", study, series)
    _run_case(roots, scratch_engine, "RB-1", case_dir=wrong)
    fixed = _write_study(roots / "src_rb_fixed" / "RB-2", "RB-2", study, series)
    _run_case(roots, scratch_engine, "RB-2", case_dir=fixed, overwrite=True,
              on_patient_mismatch="reassign")
    assert "Removed empty enrollment audit__RB-1" in capsys.readouterr().out
    with scratch_engine.connect() as conn:
        keys = conn.execute(text(
            "SELECT patient_key FROM patient WHERE patient_id LIKE 'RB-%' "
            "ORDER BY patient_key")).scalars().all()
    assert keys == ["audit__RB-2"]


def test_reassign_refuses_across_datasets(roots, scratch_engine):
    """The owner lives in dataset 'audit'; a batch for another dataset never
    re-owns it, even in reassign mode."""
    owned = STUDY_UIDS["11-002"]
    case = _write_study(roots / "src_xds" / "X-8", "X-8", owned, SERIES_UIDS["11-002"]["A"])
    with pytest.raises(RuntimeError, match="already belong to a different patient"):
        _run_case(roots, scratch_engine, "X-8", dataset="OTHER/DS", case_dir=case,
                  overwrite=True, on_patient_mismatch="reassign")


def test_overwrite_keeps_same_person_memberships(roots, scratch_engine):
    """Plain overwrite deletes and re-creates the study row; the memberships
    that cascaded away with it must come back."""
    from sqlalchemy import text

    study, series = "7.4.1", "7.4.1.1"
    case = _write_study(roots / "src_rc" / "RC-1", "RC-1", study, series)
    _run_case(roots, scratch_engine, "RC-1", case_dir=case)
    with scratch_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO patient (patient_key, subject_id, patient_id, dataset) "
            "VALUES ('other__RC-M', 'audit__RC-1', 'RC-M', 'OTHER/DS')"))
        conn.execute(text(
            "INSERT INTO study_member (studyinstanceuid, patient_key) "
            "VALUES (:s, 'other__RC-M')"), {"s": study})
    _run_case(roots, scratch_engine, "RC-1", case_dir=case, overwrite=True)
    with scratch_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT patient_key FROM study_member WHERE studyinstanceuid = :s"),
            {"s": study}).scalars().all() == ["other__RC-M"]


def test_reassign_without_overwrite_is_rejected(roots, scratch_engine):
    case = _write_study(roots / "src_rd" / "RD-1", "RD-1", "7.5.1", "7.5.1.1")
    with pytest.raises(ValueError, match="requires overwrite_if_exists"):
        _run_case(roots, scratch_engine, "RD-1", case_dir=case,
                  on_patient_mismatch="reassign")

def test_concurrent_first_placement(roots, scratch_engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import text

    study = "1.9.88"
    cases = [_write_study(roots / "concurrent" / name, "11-001", study, study + suffix)
             for name, suffix in (("a", ".1"), ("b", ".2"))]
    from volume_helpers import make_volumes
    volumes = make_volumes(roots, "cold_root", "second")
    start = Barrier(2)
    def ingest(case, volume):
        start.wait(timeout=15)
        return _run_case(roots, scratch_engine, "11-001", case_dir=case, archive=volume, volumes=volumes)

    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(ingest, case, volume)
                for case, volume in zip(cases, ("cold_root", "second"), strict=True)]
        for run in runs:
            run.result(timeout=60)
    with scratch_engine.connect() as conn:
        stored = conn.execute(text("SELECT archive_volume, dicom_archive_relpath FROM image_series "
                                   "JOIN image_study USING(studyinstanceuid) WHERE studyinstanceuid=:uid"),
                              {"uid": study}).all()
    assert len(stored) == 2 and len({name for name, tail in stored}) == 1
    for volume, tail in stored:
        assert (roots / volume / tail).is_file()
        other = "second" if volume == "cold_root" else "cold_root"
        assert not (roots / other / tail).exists()
