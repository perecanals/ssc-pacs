import json
import os
import shutil
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pydicom
import requests
import zstandard as zstd
from psycopg2.extras import RealDictCursor
from sqlalchemy import MetaData, Table, func, inspect, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from dicom_tags import extract_series_tags
from series_classification import (
    ASSIGN_RANKS_SQL,
    CLEAR_RANKS_SQL,
    RULES_VERSION,
    classify_series_batch,
    classify_study,
    construct_acquisition_datetime,
)
from subject_timepoints import recompute_subject_timepoints
from utils import (
    anonymize_dicom_slice,
    convert_dicom_to_nifti,
    name_sanity_check,
    should_create_nifti,
)

# Columns of the `series_dicom_tags` row that extract_series_tags() produces,
# plus the key. Used to build an empty frame when a case has no readable series.
SERIES_DICOM_TAGS_COLUMNS = [
    "seriesinstanceuid",
    "tags",
    "same_position_count",
    "n_positions",
    "n_instances_scanned",
    "distinct_kernels",
    "distinct_image_types",
    "source_instance",
    "extractor_version",
]

# Pull canonical paths from repo-root config.toml (same source of truth the
# web app uses). Avoids hardcoding /DATA2/pacs_imaging_data here.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_WEB_APP_DIR = _REPO_ROOT / "web-app"
if str(_WEB_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEB_APP_DIR))
import warnings  # noqa: E402

from archive_volumes import (  # noqa: E402
    configured_volumes,
    require_online,
    volume_for_path,
    volume_of_archives,
)
from imaging_paths import relative_imaging_path, resolve_imaging_path
from storage_layout import slug_of, study_relpath  # noqa: E402
from study_metadata import (  # noqa: E402
    lock_study_rows_sqlalchemy,
    refresh_study_modalities_sqlalchemy,
)

from config import DICOM_DATA_ROOT, STORAGE_MODE  # noqa: E402
from patient_identity import refresh_subjects  # noqa: E402

warnings.filterwarnings(
    "ignore",
    message=r"The value length .* exceeds the maximum length of .* allowed for VR LO\.",
)


# What to do when a re-ingested StudyInstanceUID now carries a different
# PatientID than the enrollment that owns it: ``refuse`` (default) fails the
# case; ``reassign`` trusts the UID and re-owns the study (overwrite only).
PATIENT_MISMATCH_MODES = ("refuse", "reassign")


class ImageIngestionProtocol:
    OWNERSHIP_COLUMNS = frozenset({"patient_key", "subject_id"})

    def __init__(
        self,
        case_dir,
        postgres_engine,
        anonymize_files=False,
        delete_originals_after_verification=False,
        import_id=None,
        import_label=None,
        dataset=None,
        cold_archive_root=None,
        compress_workers=4,
        skip_dir_names=None,
        on_patient_mismatch="refuse",
    ):
        if on_patient_mismatch not in PATIENT_MISMATCH_MODES:
            raise ValueError(
                f"on_patient_mismatch must be one of {PATIENT_MISMATCH_MODES}, "
                f"got {on_patient_mismatch!r}"
            )
        self.on_patient_mismatch = on_patient_mismatch
        self.case_dir = case_dir
        self.postgres_engine = postgres_engine
        self.anonymize_files = anonymize_files
        # Directory names pruned from the source walk (e.g. NIFTI siblings in a
        # tree that also carries derived volumes). Matched on the basename only.
        self.skip_dir_names = frozenset(skip_dir_names or ())
        self.delete_originals_after_verification = delete_originals_after_verification
        self.import_id = import_id
        self.import_label = import_label
        # The registered dataset this batch is ingested into (its display name,
        # e.g. 'CRISP2/LVO'). Required: every patient is an *enrollment* — one
        # (dataset, patient_id) pair keyed by patient_key = <slug>__<patient_id>
        # (Alembic 0026) — so the same id in two datasets stays two patients.
        self.dataset = dataset
        self.dataset_slug = None
        # Root of the archive volume NEW studies of this batch go to. A study
        # that already exists keeps its own volume (one study, one volume):
        # see _study_archive_roots / _archive_root_for_study.
        self.cold_archive_root = cold_archive_root
        # Series archives are compressed concurrently (zstd releases the GIL);
        # 1 = serial. Shared-state writes stay in the calling thread.
        self.compress_workers = max(1, int(compress_workers or 1))

        self.case_series_table = None
        self.case_study_table = None
        self.case_series_verification_table = None
        # Rows for `series_dicom_tags`, captured in create_series_table() while
        # the instance headers are still in scope (they are discarded when that
        # method returns). Kept off case_series_table on purpose:
        # format_column_names() hard-reprojects that frame onto a fixed column
        # list and would silently drop anything extra.
        self.case_series_tags_table = None

        self.image_study = None
        self.image_series = None
        self.clinical_data = None
        self.clinical_source = None
        self.clinical_loaded = False

        # Canonical destination for loose DICOMs.
        self.base_dir = str(DICOM_DATA_ROOT)

    # Defaults for bare (object.__new__) test instances too.
    archive_volumes = None  # None = config.toml's volumes (tests inject their own)
    _study_archive_roots = None  # StudyInstanceUID -> archive root it is pinned to

    def execute_image_ingestion_protocol(self, overwrite_if_exists=False):
        if self.on_patient_mismatch == "reassign" and not overwrite_if_exists:
            raise ValueError(
                "on_patient_mismatch='reassign' requires overwrite_if_exists=True: "
                "re-owning a study replaces its files and rows"
            )
        case_name = os.path.basename(os.path.normpath(self.case_dir))
        protocol_start = time.perf_counter()
        print(f"Starting image ingestion for case {case_name}")

        step_started = time.perf_counter()
        self.create_series_table()
        print(
            f"Scanned case {case_name}: discovered {len(self.case_series_table)} readable series "
            f"in {time.perf_counter() - step_started:.2f}s"
        )
        if self.case_series_table is None or self.case_series_table.empty:
            # A directory holding files we could not read is a failure, not an
            # empty case. Reporting success there silently drops the whole case
            # from the batch: the summary counts it as processed and nothing
            # lands in the DB. That is exactly what a flaky source mount looks
            # like (src_dir is frequently a network mount — sshfs/SMB), where a
            # transient error makes a full case read as empty for one run and
            # fine the next.
            candidates = getattr(self, "scan_candidate_files", 0)
            if candidates:
                unreadable = getattr(self, "scan_unreadable_files", 0)
                raise RuntimeError(
                    f"Found {candidates} file(s) under case_dir ({self.case_dir}) "
                    f"but built 0 series ({unreadable} unreadable). Refusing to "
                    "report this case as successfully ingested — check that the "
                    "source mount is healthy and re-run."
                )
            print(f"No readable DICOM series found under case_dir ({self.case_dir})")
            return {"studyinstanceuids": [], "seriesinstanceuids": [],
                    "skipped_existing_seriesinstanceuids": []}

        step_started = time.perf_counter()
        self.create_study_table()
        print(
            f"Grouped case {case_name} into {len(self.case_study_table)} study rows "
            f"in {time.perf_counter() - step_started:.2f}s"
        )
        if self.case_study_table is None or self.case_study_table.empty:
            print(f"No valid studies could be created from case_dir ({self.case_dir})")
            return {"studyinstanceuids": [], "seriesinstanceuids": [],
                    "skipped_existing_seriesinstanceuids": []}

        # Hold the placement locks across the filesystem work and the separate
        # database commit, including overwrite and retry.
        with self.postgres_engine.begin() as placement:
            for uid in sorted(set(self.case_study_table["studyinstanceuid"].astype(str))):
                placement.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:uid, 33))"), {"uid": uid})
            self._pin_existing_study_archive_roots(self.case_study_table["studyinstanceuid"])
            if self.cold_archive_root:
                for root in set((self._study_archive_roots or {}).values()):
                    self._require_archive_root_online(root)
            return self._ingest_locked_case(case_name, protocol_start, overwrite_if_exists)

    def _ingest_locked_case(self, case_name, protocol_start, overwrite_if_exists):
        # Before filter_existing_studies: in overwrite mode that deletes the
        # existing study's files, which must not happen when the incoming study
        # belongs to someone else.
        self._resolve_dataset()
        self.resolve_ownership()

        initial_study_count = len(self.case_study_table)
        step_started = time.perf_counter()
        self.filter_existing_studies(overwrite_if_exists=overwrite_if_exists)
        print(
            f"Checked existing studies for case {case_name} in "
            f"{time.perf_counter() - step_started:.2f}s"
        )
        if self.case_series_table.empty:
            if initial_study_count == 0:
                print(f"No valid studies could be created from case_dir ({self.case_dir})")
            else:
                print(
                    f"All series for case_dir ({self.case_dir}) are already in the database"
                )
            return {"studyinstanceuids": [], "seriesinstanceuids": [],
                    "skipped_existing_seriesinstanceuids":
                        list(self.skipped_existing_series_uids)}

        step_started = time.perf_counter()
        self.load_clinical_data_table()
        print(f"Loaded clinical data in {time.perf_counter() - step_started:.2f}s")

        step_started = time.perf_counter()
        self.validate_studies_against_clinical_data()
        print(f"Validated clinical matches in {time.perf_counter() - step_started:.2f}s")

        # Timepoints/episodes are assigned per owning enrollment in
        # update_postgres_tables, once this case's studies are in the DB next to
        # the enrollment's others.

        step_started = time.perf_counter()
        self.assign_import_id()
        # case_study_table is empty in pure append-only runs (only new series
        # under existing studies); fall back to case_series_table.
        assigned_import_id = (
            self.case_study_table["import_id"].iloc[0]
            if not self.case_study_table.empty
            else self.case_series_table["import_id"].iloc[0]
        )
        print(
            f"Assigned import_id={assigned_import_id} "
            f"in {time.perf_counter() - step_started:.2f}s"
        )
        self.assign_import_label()

        step_started = time.perf_counter()
        self.add_paths_and_copy_dicom_files()
        print(f"Copied DICOM files in {time.perf_counter() - step_started:.2f}s")

        if self.cold_archive_root:
            step_started = time.perf_counter()
            self.compress_cold_archives()
            print(f"Compressed cold archives in {time.perf_counter() - step_started:.2f}s")

        step_started = time.perf_counter()
        self.compute_storage_sizes()
        print(f"Computed storage sizes in {time.perf_counter() - step_started:.2f}s")

        if STORAGE_MODE == "cold_path_cache":
            print(
                "Skipping NIFTI generation in cold_path_cache mode "
                "(use scripts/dicom/dicom_to_nifti.py to generate on demand)."
            )
            # Initialize an empty nifti_path column so downstream upserts have it.
            if "nifti_path" not in self.case_series_table.columns:
                self.case_series_table["nifti_path"] = ""
        else:
            step_started = time.perf_counter()
            self.create_nifti_files()
            print(f"Generated NIFTI files in {time.perf_counter() - step_started:.2f}s")

        self.case_series_verification_table = self.case_series_table[
            ["copied_pairs", "dicom_dir_path"]
        ].copy()
        self.format_column_names()

        step_started = time.perf_counter()
        self._require_import_id_columns()
        self._require_import_label_columns()
        self._require_number_of_slices_column()
        self._require_storage_size_columns()
        self.update_postgres_tables()
        print(f"Updated PostgreSQL tables in {time.perf_counter() - step_started:.2f}s")

        if self.delete_originals_after_verification:
            step_started = time.perf_counter()
            self.verify_ingested_case()
            self.delete_original_case_dir()
            print(
                f"Verified ingested files and deleted originals in "
                f"{time.perf_counter() - step_started:.2f}s"
            )
        print(
            f"Completed image ingestion for case {case_name} in "
            f"{time.perf_counter() - protocol_start:.2f}s"
        )
        # Derive both lists from case_series_table so labelled-table re-sync
        # also covers existing studies that received new series in this run
        # (those study rows were dropped from case_study_table to avoid
        # overwriting their persisted image_study fields).
        return {
            "studyinstanceuids": sorted(
                set(self.case_series_table["studyinstanceuid"].dropna().astype(str))
                | set(getattr(self, "updated_study_uids", []))
            ),
            "seriesinstanceuids": sorted(
                self.case_series_table["seriesinstanceuid"].dropna().astype(str).unique().tolist()
            ),
            "skipped_existing_seriesinstanceuids":
                list(getattr(self, "skipped_existing_series_uids", [])),
        }

    def _load_case_rows_from_db(self, study_uids, include_series=False):
        study_uids = [str(study_uid).strip() for study_uid in study_uids if str(study_uid).strip()]
        if not study_uids:
            self.image_study = pd.DataFrame()
            self.image_series = pd.DataFrame()
            return

        volumes = self.archive_volumes if self.archive_volumes is not None else configured_volumes()
        with self.postgres_engine.connect() as connection:
            studies = connection.execute(text(
                "SELECT studyinstanceuid, patient_id, study_relpath, archive_volume FROM image_study "
                "WHERE studyinstanceuid=ANY(:uids)"
            ), {"uids": study_uids}).mappings().all()
            series = connection.execute(text(
                "SELECT studyinstanceuid, seriesinstanceuid, dicom_dir_relpath, dicom_archive_relpath, "
                "number_of_slices FROM image_series WHERE studyinstanceuid=ANY(:uids)"
            ), {"uids": study_uids}).mappings().all() if include_series else []

        loose = Path(self.base_dir)
        def location(root, tail):
            return str(resolve_imaging_path(root, tail)) if tail else None

        assigned = {row["studyinstanceuid"]: row["archive_volume"] for row in studies}
        self.image_study = pd.DataFrame([
            (row["studyinstanceuid"], row["patient_id"], location(loose, row["study_relpath"]))
            for row in studies
        ], columns=["studyinstanceuid", "patient_id", "study_path"])
        records = []
        for row in series:
            uid = row["studyinstanceuid"]
            tail = row["dicom_archive_relpath"]
            archive = location(volumes[assigned[uid]].root, tail) if tail else None
            records.append((uid, row["seriesinstanceuid"], location(loose, row["dicom_dir_relpath"]),
                            archive, row["number_of_slices"]))
        self.image_series = pd.DataFrame(records, columns=[
            "studyinstanceuid", "seriesinstanceuid", "dicom_dir_path", "dicom_archive_path", "number_of_slices",
        ])

    def load_clinical_data_table(self):
        """Load this batch dataset's clinical table, if one is registered.

        Clinical data is per dataset (Alembic 0027): only the clinical table
        registered on the batch's own dataset row is consulted, so a same-id
        patient of another dataset is never matched to it. Normalised to two
        columns, ``patient_id`` and ``episode_date``. With no registered table
        the clinical match check is skipped; timepoints are unaffected (they are
        computed per owning enrollment after the upsert, see subject_timepoints).
        """
        from clinical_sources import clinical_source_for  # web-app; on sys.path by now

        raw = self.postgres_engine.raw_connection()
        try:
            with raw.cursor() as cur:
                source = clinical_source_for(cur, self.dataset)
        finally:
            raw.close()
        self.clinical_loaded = True
        self.clinical_source = source
        if source is None:
            print(
                f"Note: dataset {self.dataset!r} has no clinical table registered — "
                "clinical match check skipped."
            )
            self.clinical_data = None
            return
        table = pd.read_sql_table(source.table, self.postgres_engine)
        self.clinical_data = pd.DataFrame({
            "patient_id": table[source.id_column].apply(
                lambda value: str(value).strip() if pd.notna(value) else None
            ),
            "episode_date": pd.to_datetime(
                table[source.date_column], errors="coerce"
            ).dt.normalize(),
        })

    @staticmethod
    def _empty_series_table():
        return pd.DataFrame(
            columns=[
                "patient_id",
                "acquisitiondatetime",
                "acquisitiondatetime_source",
                "studydescription",
                "seriesdescription",
                "studyinstanceuid",
                "seriesinstanceuid",
                "number_of_slices",
                "src_file_paths",
                "protocolname",
                "seriesnumber",
                "instancenumber",
                "manufacturer",
                "pixelspacing",
                "slicethickness",
                "imageshape",
                "scanaxialcoverage_mm",
                "seriesdescription_",
                "series_type",
                "series_type_rule",
                "series_type_version",
                "modality",
                "import_id",
                "import_label",
            ]
        )

    @staticmethod
    def _empty_study_table():
        return pd.DataFrame(
            columns=[
                "patient_id",
                "acquisitiondatetime",
                "acquisitiondatetime_source",
                "study_type",
                "study_type_version",
                "episode",
                "timepoint",
                "timepoint_anchor_source",
                "hours_to_event",
                "timepoint_version",
                "studydescription",
                "studyinstanceuid",
                "study_path",
                "protocolname",
                "manufacturer",
                "stroke_date",
                "clinical_match_found",
                "import_id",
                "import_label",
            ]
        )

    @staticmethod
    def _safe_text(value):
        if value is None:
            return None
        if isinstance(value, float) and pd.isna(value):
            return None
        cleaned = str(value).strip()
        return cleaned if cleaned else None

    @staticmethod
    def _safe_int(value):
        if value is None:
            return None
        if isinstance(value, float) and pd.isna(value):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _safe_float(value):
        if value is None:
            return None
        if isinstance(value, float) and pd.isna(value):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _safe_float_array(cls, value):
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return None
        if not isinstance(value, (list, tuple)):
            value = [value]
        result = [cls._safe_float(item) for item in value]
        return result if any(item is not None for item in result) else None

    @staticmethod
    def _dicom_value(dataset, tag_name):
        if tag_name not in dataset:
            return None
        value = dataset[tag_name].value
        if isinstance(value, bytes):
            value = value.decode(errors="ignore")
        return value

    # DICOM keywords the acquisition-datetime constructor reads, in one place so
    # the extraction here stays in step with series_classification's precedence.
    _ACQ_DATETIME_KEYWORDS = (
        "AcquisitionDateTime", "AcquisitionDate", "AcquisitionTime",
        "StudyDate", "StudyTime",
    )

    @classmethod
    def _parse_datetime(cls, dataset):
        """Return `(pd.Timestamp | pd.NaT, source_token | None)` for a series.

        Construction order (Acquisition -> Content -> Series -> Study) lives in
        `series_classification.construct_acquisition_datetime` so ingestion and the
        recompute backfill can never diverge."""
        tags = {
            keyword: cls._safe_text(cls._dicom_value(dataset, keyword))
            for keyword in cls._ACQ_DATETIME_KEYWORDS
        }
        parsed, source = construct_acquisition_datetime(tags)
        return (pd.Timestamp(parsed) if parsed is not None else pd.NaT), source

    @classmethod
    def _series_geometry(cls, headers):
        if not headers:
            return None, None, None

        first = headers[0]
        rows = cls._safe_int(cls._dicom_value(first, "Rows"))
        cols = cls._safe_int(cls._dicom_value(first, "Columns"))
        image_shape = [rows, cols, len(headers)] if rows and cols else None

        slice_thickness = cls._safe_float(cls._dicom_value(first, "SliceThickness"))
        spacing_between_slices = cls._safe_float(
            cls._dicom_value(first, "SpacingBetweenSlices")
        )

        z_positions = []
        for dcm in headers:
            position = cls._dicom_value(dcm, "ImagePositionPatient")
            # pydicom returns ImagePositionPatient as a MultiValue, which is NOT
            # a list/tuple — an isinstance((list, tuple)) guard silently rejects
            # it and leaves z_positions empty. Accept any non-string sequence of
            # length >= 3 so the true z-extent is used (not just the fallbacks).
            if (
                position is not None
                and not isinstance(position, (str, bytes))
                and hasattr(position, "__len__")
                and len(position) >= 3
            ):
                z_value = cls._safe_float(position[2])
                if z_value is not None:
                    z_positions.append(z_value)

        scan_axial_coverage_mm = None
        if len(z_positions) > 1 and slice_thickness is not None:
            scan_axial_coverage_mm = (
                max(z_positions) - min(z_positions) + slice_thickness
            )
        elif spacing_between_slices is not None and len(headers) > 1:
            scan_axial_coverage_mm = spacing_between_slices * (len(headers) - 1)
            if slice_thickness is not None:
                scan_axial_coverage_mm += slice_thickness
        elif slice_thickness is not None:
            scan_axial_coverage_mm = slice_thickness * len(headers)

        return image_shape, slice_thickness, scan_axial_coverage_mm

    def create_series_table(self):
        # Group every readable file by its embedded SeriesInstanceUID, not by
        # directory: mixed folders split into their true series, a series
        # scattered across folders merges into one row. One row per UID also
        # keeps the upsert conflict key unique within the batch, so the
        # multi-row ON CONFLICT cannot raise a CardinalityViolation
        # (see _upsert_dataframe).
        buckets = {}  # series_uid -> dict(paths, headers, study_uids, series_numbers, dirs)
        # Counted so the caller can tell "this case really is empty" apart from
        # "we saw files and could not read one of them" — the latter is a
        # transport/permission failure, not an empty case, and must never be
        # reported as a successful ingestion. See the guard in
        # execute_image_ingestion_protocol.
        self.scan_candidate_files = 0
        self.scan_unreadable_files = 0
        self.scan_skipped_dirs = 0
        for root, dirs, files in os.walk(self.case_dir):
            if self.skip_dir_names:
                kept = [d for d in dirs if d not in self.skip_dir_names]
                self.scan_skipped_dirs += len(dirs) - len(kept)
                dirs[:] = sorted(kept)
            for filename in sorted(files):
                if filename.startswith("."):
                    continue
                filepath = os.path.join(root, filename)
                if not os.path.isfile(filepath):
                    continue
                self.scan_candidate_files += 1
                try:
                    dcm = pydicom.dcmread(filepath, stop_before_pixels=True)
                except Exception as exc:
                    self.scan_unreadable_files += 1
                    print(f"Skipping unreadable file {filepath}: {exc}")
                    continue

                patient_id = self._safe_text(self._dicom_value(dcm, "PatientID"))
                study_instance_uid = self._safe_text(
                    self._dicom_value(dcm, "StudyInstanceUID")
                )
                series_instance_uid = self._safe_text(
                    self._dicom_value(dcm, "SeriesInstanceUID")
                )
                if patient_id is None:
                    print(
                        f"Skipping file without PatientID {filepath}. "
                        "Stanford ingestion requires PatientID to contain study_id."
                    )
                    continue
                if study_instance_uid is None or series_instance_uid is None:
                    print(f"Skipping file without UIDs {filepath}")
                    continue

                bucket = buckets.get(series_instance_uid)
                if bucket is None:
                    bucket = {
                        "paths": [],
                        "headers": [],
                        "study_uids": set(),
                        "series_numbers": set(),
                        "dirs": set(),
                    }
                    buckets[series_instance_uid] = bucket
                bucket["paths"].append(filepath)
                bucket["headers"].append(dcm)
                bucket["study_uids"].add(study_instance_uid)
                series_number = self._safe_int(self._dicom_value(dcm, "SeriesNumber"))
                if series_number is not None:
                    bucket["series_numbers"].add(series_number)
                bucket["dirs"].add(root)

        data_series_list = []
        series_tag_rows = []
        for series_instance_uid, bucket in buckets.items():
            # Order instances deterministically (InstanceNumber, then path) so the
            # representative header and the computed geometry are stable run-to-run.
            order = sorted(
                range(len(bucket["paths"])),
                key=lambda i: (
                    self._safe_int(
                        self._dicom_value(bucket["headers"][i], "InstanceNumber")
                    )
                    or 0,
                    bucket["paths"][i],
                ),
            )
            paths = [bucket["paths"][i] for i in order]
            headers = [bucket["headers"][i] for i in order]
            dcm = headers[0]
            patient_id = self._safe_text(self._dicom_value(dcm, "PatientID"))
            if self.anonymize_files:
                # Everything read from the headers below (series_dicom_tags,
                # protocolname, ...) must describe what the copied files will
                # contain, so anonymise the in-memory headers first. PatientID
                # is rewritten to its own value, so identity is unchanged.
                for header in headers:
                    anonymize_dicom_slice(header, study_id=patient_id)
            study_instance_uid = self._safe_text(
                self._dicom_value(dcm, "StudyInstanceUID")
            )

            # A real series belongs to exactly one study and carries one
            # SeriesNumber. Divergence means the source mis-stamped UIDs (a DICOM
            # standard violation). Per project decision we do NOT split or re-mint
            # UIDs — we keep the files merged as one series and warn loudly so the
            # source can be inspected.
            sorted_dirs = sorted(
                os.path.relpath(d, self.case_dir) for d in bucket["dirs"]
            )
            if len(bucket["study_uids"]) > 1:
                print(
                    f"WARNING: SeriesInstanceUID {series_instance_uid} spans "
                    f"{len(bucket['study_uids'])} StudyInstanceUIDs "
                    f"{sorted(bucket['study_uids'])} across folders {sorted_dirs}; "
                    f"keeping as one series under {study_instance_uid}."
                )
            if len(bucket["series_numbers"]) > 1:
                print(
                    f"WARNING: suspected true SeriesInstanceUID collision for "
                    f"{series_instance_uid}: {len(paths)} files carry differing "
                    f"SeriesNumbers {sorted(bucket['series_numbers'])} across "
                    f"folders {sorted_dirs}. Keeping them merged as one series "
                    f"(no split, no UID re-mint); inspect the source."
                )

            image_shape, slice_thickness, scan_axial_coverage_mm = self._series_geometry(
                headers
            )
            modality = self._safe_text(self._dicom_value(dcm, "Modality"))
            series_description = self._safe_text(
                self._dicom_value(dcm, "SeriesDescription")
            )
            # Free: every header here was already read with stop_before_pixels,
            # and they go out of scope when this method returns. Persisting the
            # tags is what lets a reclassify run off series_dicom_tags instead of
            # re-reading 130k cold archives.
            tag_row = extract_series_tags(headers, source_instance=paths[0])
            series_tag_rows.append({"seriesinstanceuid": series_instance_uid, **tag_row})

            acquisition_datetime, acquisition_datetime_source = self._parse_datetime(dcm)

            data_series_list.append(
                pd.DataFrame(
                    [
                        {
                            "patient_id": patient_id,
                            "acquisitiondatetime": acquisition_datetime,
                            "acquisitiondatetime_source": acquisition_datetime_source,
                            "studydescription": self._safe_text(
                                self._dicom_value(dcm, "StudyDescription")
                            ),
                            "seriesdescription": series_description,
                            "studyinstanceuid": study_instance_uid,
                            "seriesinstanceuid": series_instance_uid,
                            "number_of_slices": len(paths),
                            "src_file_paths": paths,
                            "protocolname": self._safe_text(
                                self._dicom_value(dcm, "ProtocolName")
                            ),
                            "seriesnumber": self._safe_int(
                                self._dicom_value(dcm, "SeriesNumber")
                            ),
                            "instancenumber": self._safe_int(
                                self._dicom_value(dcm, "InstanceNumber")
                            ),
                            "manufacturer": self._safe_text(
                                self._dicom_value(dcm, "Manufacturer")
                            ),
                            "pixelspacing": self._safe_float_array(
                                self._dicom_value(dcm, "PixelSpacing")
                            ),
                            "slicethickness": slice_thickness,
                            "imageshape": image_shape,
                            "scanaxialcoverage_mm": scan_axial_coverage_mm,
                            "seriesdescription_": name_sanity_check(
                                series_description or "UNNAMED_SERIES"
                            ),
                            "series_type": None,  # assigned with study context below
                            "series_type_rule": None,
                            "series_type_version": RULES_VERSION,
                            "modality": modality,
                        }
                    ]
                )
            )

        if not data_series_list:
            self.case_series_table = self._empty_series_table()
            self.case_study_table = self._empty_study_table()
            self.case_series_tags_table = pd.DataFrame(columns=SERIES_DICOM_TAGS_COLUMNS)
            return

        self.case_series_tags_table = pd.DataFrame(series_tag_rows)
        self.case_series_table = pd.concat(data_series_list, ignore_index=True)
        studies = self.case_series_table.set_index("seriesinstanceuid")["studyinstanceuid"].to_dict()
        predictions = classify_series_batch([
            {**row, "studyinstanceuid": studies[row["seriesinstanceuid"]]}
            for row in series_tag_rows
        ])
        uids = self.case_series_table["seriesinstanceuid"]
        self.case_series_table["series_type"] = [predictions[uid][0] for uid in uids]
        self.case_series_table["series_type_rule"] = [predictions[uid][1] for uid in uids]
        self.case_series_table = self.case_series_table.sort_values(
            by=["patient_id", "acquisitiondatetime", "studyinstanceuid", "seriesinstanceuid"],
            na_position="last",
        ).reset_index(drop=True)

    def create_study_table(self):
        if self.case_series_table is None or self.case_series_table.empty:
            self.case_study_table = self._empty_study_table()
            return

        study_rows = []
        for study_instance_uid, study_series in self.case_series_table.groupby("studyinstanceuid"):
            study_series = study_series.sort_values(
                by=["acquisitiondatetime", "seriesnumber", "instancenumber"],
                na_position="last",
            ).reset_index(drop=True)
            first_row = study_series.iloc[0]
            stroke_date = self._lookup_stroke_date(first_row["patient_id"])
            study_description = first_row["studydescription"]

            # Machine-owned study type, derived from StudyDescription alone. This
            # is independent of the human annotation label of the same name
            # (mirrored as `label_study_type_*`) — neither may be derived from
            # the other, in either direction.
            study_type, _study_rule = classify_study(study_description)

            study_rows.append(
                {
                    "patient_id": first_row["patient_id"],
                    "acquisitiondatetime": first_row["acquisitiondatetime"],
                    "acquisitiondatetime_source": first_row.get("acquisitiondatetime_source"),
                    "study_type": study_type,
                    "study_type_version": RULES_VERSION,
                    "studydescription": study_description,
                    "studyinstanceuid": study_instance_uid,
                    "study_path": "",
                    "protocolname": first_row["protocolname"],
                    "manufacturer": first_row["manufacturer"],
                    "stroke_date": stroke_date,
                    "clinical_match_found": False,
                }
            )

        self.case_study_table = pd.DataFrame(study_rows)

    def _lookup_stroke_date(self, patient_id):
        if self.clinical_data is None or self.clinical_data.empty:
            return pd.NaT
        matches = self.clinical_data[self.clinical_data["patient_id"] == str(patient_id)]
        if matches.empty:
            return pd.NaT
        dates = matches["episode_date"].dropna()
        return dates.iloc[0] if not dates.empty else pd.NaT

    def _resolve_dataset(self):
        """Require a registered dataset; remember its slug (the key prefix)."""
        if not self.dataset or not str(self.dataset).strip():
            raise RuntimeError(
                "No dataset configured: every ingested patient is enrolled in a "
                "dataset. Set `dataset:` in the YAML to a registered dataset name "
                "(list them with scripts/admin/manage_datasets.py list)."
            )
        self.dataset = str(self.dataset).strip()
        with self.postgres_engine.begin() as connection:
            slug = connection.execute(
                text("SELECT slug FROM dataset WHERE name = :name"), {"name": self.dataset}
            ).scalar()
        if slug is None:
            raise RuntimeError(
                f"Dataset {self.dataset!r} is not registered. Register it first: "
                f"scripts/admin/manage_datasets.py add --slug <slug> --name {self.dataset!r}"
            )
        self.dataset_slug = slug

    def resolve_ownership(self):
        """Stamp every study/series row with its owning enrollment and subject.

        The incoming enrollment is (this batch's dataset, the file's PatientID).
        A study already in the DB keeps its owner: when that owner is the same
        person (same subject — e.g. a linked dataset re-sending shared imaging)
        the rows take the owner's patient_key / patient_id, so files land in the
        owner's tree, and the incoming enrollment becomes a *member* of the study
        (``study_member``, Alembic 0028 — it sees the study from then on; written
        here because filter_existing_studies drops a fully ingested re-send from
        the tables); when it is a *different* person the case is refused, since
        one StudyInstanceUID cannot belong to two people — either the two
        enrollments must be linked first (scripts/admin/link_patients.py) or the
        source data is wrong. Raised before filter_existing_studies, so an
        overwrite never deletes another person's files.
        """
        if self.case_study_table is None or self.case_study_table.empty:
            return
        patient_ids = sorted({str(p) for p in self.case_series_table["patient_id"].dropna()})
        study_uids = sorted({str(u) for u in self.case_study_table["studyinstanceuid"].dropna()})
        with self.postgres_engine.begin() as connection:
            enrolled = {
                row.patient_id: (row.patient_key, row.subject_id)
                for row in connection.execute(
                    text(
                        "SELECT patient_id, patient_key, subject_id FROM patient "
                        "WHERE dataset = :ds AND patient_id = ANY(:pids)"
                    ),
                    {"ds": self.dataset, "pids": patient_ids},
                )
            }
            existing = {
                row.studyinstanceuid: row
                for row in connection.execute(
                    text(
                        "SELECT s.studyinstanceuid, s.patient_id, s.patient_key, "
                        "       s.subject_id, p.dataset AS owner_dataset "
                        "FROM image_study s "
                        "LEFT JOIN patient p ON p.patient_key = s.patient_key "
                        "WHERE s.studyinstanceuid = ANY(:uids)"
                    ),
                    {"uids": study_uids},
                )
            }

        self.incoming_patient_keys = {}
        self.reassigned = {}
        reassign = self.on_patient_mismatch == "reassign"
        owners, conflicts, members = {}, [], set()
        for _, row in self.case_study_table.iterrows():
            pid, uid = str(row["patient_id"]), str(row["studyinstanceuid"])
            key = f"{self.dataset_slug}__{pid}"
            key, subject = enrolled.get(pid, (key, key))
            self.incoming_patient_keys[pid] = key
            owner = existing.get(uid)
            if owner is None:
                owners[uid] = (pid, key, subject)
            elif owner.subject_id is not None and owner.subject_id == subject:
                owners[uid] = (owner.patient_id, owner.patient_key, owner.subject_id)
                if owner.patient_key != key:
                    members.add((uid, key))
            elif (
                reassign
                and owner.patient_key != key
                and owner.owner_dataset == self.dataset
            ):
                # The UID is trusted over the PatientID: the study moves to the
                # enrollment named in the files (overwrite replaces its rows
                # and files; see _finish_reassignment for the old owner).
                owners[uid] = (pid, key, subject)
                self.reassigned[uid] = (
                    owner.patient_key, owner.subject_id, owner.patient_id)
                print(f"Reassigning study {uid}: {owner.patient_key} -> {key}")
            else:
                conflicts.append((uid, owner.patient_key, key))
        if conflicts:
            details = "; ".join(
                f"study {uid} is owned by {owner} (incoming {incoming})"
                for uid, owner, incoming in conflicts
            )
            raise RuntimeError(
                "Refusing case: StudyInstanceUID(s) already belong to a different "
                f"patient — {details}. If they are the same person, link the "
                "enrollments first (YAML patient_links, or "
                "scripts/admin/link_patients.py); if the PatientID in the files "
                "is the correct one, use on_patient_mismatch: reassign (with "
                "overwrite_if_exists, same dataset only); otherwise the source "
                "data carries a UID clash."
            )
        self.study_members = sorted(members)
        if self.study_members:
            with self.postgres_engine.begin() as connection:
                self._insert_study_members(connection)
            print(f"Linked re-send: {len(self.study_members)} study membership(s) "
                  "recorded (the studies stay with their owner)")
        for table in (self.case_study_table, self.case_series_table):
            uids = table["studyinstanceuid"].astype(str)
            table["patient_id"] = uids.map(lambda u: owners[u][0])
            table["patient_key"] = uids.map(lambda u: owners[u][1])
            table["subject_id"] = uids.map(lambda u: owners[u][2])

    def _insert_study_members(self, connection):
        """Write the memberships resolve_ownership found. Also re-run after the
        study upsert: an overwrite deletes and re-creates the study, and its
        memberships go with it (ON DELETE CASCADE). A same-subject owner implies
        the incoming enrollment exists (it was linked), so the FK holds."""
        members = getattr(self, "study_members", None) or []
        if not members:
            return
        connection.execute(
            text(
                "INSERT INTO study_member (studyinstanceuid, patient_key) "
                "SELECT * FROM unnest(CAST(:uids AS text[]), CAST(:keys AS text[])) "
                "ON CONFLICT DO NOTHING"
            ),
            {"uids": [u for u, _ in members], "keys": [k for _, k in members]},
        )

    def filter_existing_studies(self, overwrite_if_exists=False):
        # Series found on disk but skipped because they are already in
        # image_series. Exposed so the executor can re-index the resume-boundary
        # case (ingested but possibly not indexed before an interruption).
        self.skipped_existing_series_uids = []
        study_uids = self.case_study_table["studyinstanceuid"].dropna().astype(str).unique().tolist()
        print(
            f"Checking {len(study_uids)} study UID(s) against image_study and image_series"
        )
        # Always load image_series so append mode (overwrite_if_exists=False)
        # can filter at the series level, not just the study level — otherwise
        # new series arriving under a previously-ingested study get dropped.
        self._load_case_rows_from_db(study_uids, include_series=True)

        existing_study_uids = (
            set(self.image_study["studyinstanceuid"].astype(str))
            if self.image_study is not None and not self.image_study.empty
            else set()
        )
        existing_series_uids = (
            set(self.image_series["seriesinstanceuid"].astype(str))
            if self.image_series is not None and not self.image_series.empty
            else set()
        )
        print(
            f"Found {len(existing_study_uids)} existing study UID(s) and "
            f"{len(existing_series_uids)} existing series UID(s) for current case"
        )

        appended_study_uids = []
        for idx, row in self.case_study_table.iterrows():
            study_uid = str(row["studyinstanceuid"])
            if study_uid not in existing_study_uids:
                continue

            if overwrite_if_exists:
                print(
                    f"Study row {idx} already in database — overwriting "
                    f"(StudyInstanceUID: {study_uid})"
                )
                self.overwrite_existing_study(study_uid)
            else:
                print(
                    f"Study row {idx} already in database — appending only new "
                    f"series, leaving existing study row untouched "
                    f"(StudyInstanceUID: {study_uid})"
                )
                appended_study_uids.append(study_uid)

        if appended_study_uids:
            # Drop these study rows from case_study_table so update_postgres_tables
            # does not overwrite the persisted import_id / import_label /
            # study_path / acquisitiondatetime on the existing image_study row.
            self.case_study_table = self.case_study_table[
                ~self.case_study_table["studyinstanceuid"].isin(appended_study_uids)
            ].reset_index(drop=True)

            # Build per-UID lookup of DB state for drift comparison.
            db_info_by_uid = {}
            if self.image_series is not None and not self.image_series.empty:
                for _, db_row in self.image_series.iterrows():
                    uid = str(db_row.get("seriesinstanceuid", "") or "")
                    if uid:
                        db_info_by_uid[uid] = {
                            "number_of_slices": db_row.get("number_of_slices"),
                            "dicom_dir_path": db_row.get("dicom_dir_path"),
                            "dicom_archive_path": db_row.get("dicom_archive_path"),
                        }

            appended_study_uid_set = set(appended_study_uids)
            drop_match_uids = set()
            drop_unverifiable_uids = set()
            drift_records = []  # list of (uid, db_n, disk_n, old_dir, old_archive)
            new_under_existing_count = 0

            for _, row in self.case_series_table.iterrows():
                if str(row["studyinstanceuid"]) not in appended_study_uid_set:
                    continue
                series_uid = str(row["seriesinstanceuid"])
                if series_uid not in existing_series_uids:
                    new_under_existing_count += 1
                    continue
                disk_n = row.get("number_of_slices")
                info = db_info_by_uid.get(series_uid, {})
                db_n = info.get("number_of_slices")
                if db_n is None or (isinstance(db_n, float) and pd.isna(db_n)):
                    drop_unverifiable_uids.add(series_uid)
                    continue
                try:
                    db_n_int = int(db_n)
                    disk_n_int = int(disk_n)
                except (TypeError, ValueError):
                    drop_unverifiable_uids.add(series_uid)
                    continue
                if db_n_int == disk_n_int:
                    drop_match_uids.add(series_uid)
                else:
                    drift_records.append(
                        (
                            series_uid,
                            db_n_int,
                            disk_n_int,
                            info.get("dicom_dir_path"),
                            info.get("dicom_archive_path"),
                        )
                    )

            drop_uids = drop_match_uids | drop_unverifiable_uids
            self.skipped_existing_series_uids = sorted(drop_uids)
            if drop_uids:
                self.case_series_table = self.case_series_table[
                    ~self.case_series_table["seriesinstanceuid"].astype(str).isin(drop_uids)
                ].reset_index(drop=True)

            for series_uid, db_n, disk_n, old_dir, old_archive in drift_records:
                print(
                    f"Slice-count drift for SeriesInstanceUID {series_uid}: "
                    f"image_series has {db_n} slices, disk has {disk_n}. "
                    f"Wiping old files and re-ingesting."
                )
                # Path safety: only delete under base_dir / an archive volume.
                if self._remove_dir_under(self.base_dir, old_dir):
                    print(f"  removed old DICOM dir {os.path.abspath(old_dir)}")
                archive_root = self._archive_volume_root(old_archive)
                if self.cold_archive_root and archive_root and self._remove_file_under(
                    archive_root, old_archive
                ):
                    print(f"  removed stale archive {os.path.abspath(old_archive)}")

            if drop_unverifiable_uids:
                print(
                    f"WARNING: {len(drop_unverifiable_uids)} already-ingested "
                    f"series have NULL/non-integer number_of_slices in image_series; "
                    f"cannot verify drift. Skipping. To force re-ingest, set "
                    f"overwrite_if_exists: true for these studies."
                )

            print(
                f"Append-only filter: skipped {len(drop_match_uids)} matching + "
                f"{len(drop_unverifiable_uids)} unverifiable series already in "
                f"image_series; re-ingesting {len(drift_records)} drift series; "
                f"appending {new_under_existing_count} brand-new series; "
                f"under {len(appended_study_uids)} existing study row(s)."
            )

        print(
            f"Retained {len(self.case_study_table)} new study row(s) and "
            f"{len(self.case_series_table)} series row(s) after filtering"
        )

    @staticmethod
    def _reset_orthanc_study_for_overwrite(study_instance_uid):
        """Remove the old index/cache before changing any local files or rows.

        Fail closed when Orthanc is unavailable: treating a failed lookup as
        absent would preserve stale paths and silently defeat overwrite.
        Ownership has already been checked by resolve_ownership.
        """
        if STORAGE_MODE != "cold_path_cache":
            return
        from orthanc_client import ORTHANC_PASS, ORTHANC_URL, ORTHANC_USER

        with requests.Session() as session:
            session.auth = (ORTHANC_USER, ORTHANC_PASS)
            response = session.post(
                f"{ORTHANC_URL}/tools/lookup", data=str(study_instance_uid), timeout=30,
            )
            response.raise_for_status()
            entries = response.json()
            if not isinstance(entries, list):
                raise RuntimeError("Invalid Orthanc lookup response; overwrite aborted")
            for entry in entries:
                if entry.get("Type") != "Study":
                    continue
                deleted = session.delete(
                    f"{ORTHANC_URL}/studies/{entry['ID']}", timeout=60,
                )
                if deleted.status_code != 404:
                    deleted.raise_for_status()
                print(f"Removed old Orthanc registration for study {study_instance_uid}")

    def overwrite_existing_study(self, study_instance_uid):
        if self.image_study is None or self.image_series is None:
            self._load_case_rows_from_db([study_instance_uid], include_series=True)

        study_rows = self.image_study[
            self.image_study["studyinstanceuid"].astype(str) == str(study_instance_uid)
        ]
        series_rows = self.image_series[
            self.image_series["studyinstanceuid"].astype(str) == str(study_instance_uid)
        ]

        paths_to_remove = []
        if "study_path" in study_rows.columns:
            paths_to_remove.extend(
                path for path in study_rows["study_path"].dropna().unique() if path
            )
        if "dicom_dir_path" in series_rows.columns:
            paths_to_remove.extend(
                path for path in series_rows["dicom_dir_path"].dropna().unique() if path
            )

        archives_to_remove = []
        if "dicom_archive_path" in series_rows.columns:
            archives_to_remove.extend(
                archive
                for archive in series_rows["dicom_archive_path"].dropna().unique()
                if archive
            )

        old_series_uids = [
            str(uid)
            for uid in series_rows["seriesinstanceuid"].dropna().astype(str).unique()
            if str(uid)
        ]

        # Clear Orthanc's old paths and DICOMweb metadata before deleting the
        # canonical files. Registration later uses Force to clear orphaned
        # indexer rows as well (Orthanc deletion alone can leave those behind).
        self._reset_orthanc_study_for_overwrite(study_instance_uid)

        for path in sorted(set(paths_to_remove), key=len, reverse=True):
            # Path safety: these paths come from the DB — never rmtree
            # anything outside the ingestion base_dir.
            if not self._is_strictly_inside_base_dir(path):
                print(
                    f"WARNING: refusing to remove path outside base_dir "
                    f"({self.base_dir}): {path}"
                )
                continue
            if os.path.isdir(path):
                print(f"Removing directory: {path}")
                shutil.rmtree(path, ignore_errors=True)

        if self.cold_archive_root:
            # Pin the study to its current volume before its archives (the only
            # evidence of where it lives) are removed: the re-ingested copy
            # goes back to the same volume.
            self._pin_study_archive_root(study_instance_uid, archives_to_remove)
            for archive in sorted(set(archives_to_remove)):
                root = self._archive_volume_root(archive)
                if root is None:
                    print(f"WARNING: refusing to remove archive outside every archive volume: {archive}")
                    continue
                if self._remove_file_under(root, archive):
                    print(f"Removing stale archive: {os.path.abspath(archive)}")
                    # Leave no empty skeleton behind (matters when the study
                    # moves to another patient's tree).
                    self._remove_empty_parent_dirs(os.path.abspath(archive), root=root)

        if not study_rows.empty:
            # Prune from where the study was stored (its patient dir, and the
            # dataset dir above it, if now empty).
            stored = self._safe_text(study_rows.iloc[0].get("study_path"))
            patient_id = self._safe_text(study_rows.iloc[0].get("patient_id"))
            if stored:
                self._remove_empty_parent_dirs(stored)
            elif patient_id is not None:
                self._remove_empty_parent_dirs(
                    os.path.join(self.base_dir, patient_id, str(study_instance_uid))
                )

        # Delete the DB rows so a subsequent series that was previously
        # ingested but is no longer on disk does not survive as an orphan.
        # The new scan's series get re-upserted below; only series still on
        # disk will exist in image_series after the protocol completes.
        db_inspector = inspect(self.postgres_engine)
        with self.postgres_engine.begin() as connection:
            lock_study_rows_sqlalchemy(connection, [str(study_instance_uid)])
            connection.execute(
                text("DELETE FROM image_series WHERE studyinstanceuid = :uid"),
                {"uid": str(study_instance_uid)},
            )
            # Keep the study's placement and memberships durable until its
            # replacement row commits, including when a case is interrupted.
            if not hasattr(self, "_overwritten_studies"):
                self._overwritten_studies = set()
            self._overwritten_studies.add(str(study_instance_uid))
            # Labelled-table rows are not refreshed for entity IDs missing
            # from the post-batch sync call, so explicitly clean them up here.
            if old_series_uids and db_inspector.has_table("image_series_labelled"):
                connection.execute(
                    text(
                        "DELETE FROM image_series_labelled "
                        "WHERE seriesinstanceuid = ANY(:uids)"
                    ),
                    {"uids": old_series_uids},
                )
            if db_inspector.has_table("image_study_labelled"):
                connection.execute(
                    text(
                        "DELETE FROM image_study_labelled "
                        "WHERE studyinstanceuid = :uid"
                    ),
                    {"uid": str(study_instance_uid)},
                )

        self.image_study = self.image_study[
            self.image_study["studyinstanceuid"].astype(str) != str(study_instance_uid)
        ].reset_index(drop=True)
        self.image_series = self.image_series[
            self.image_series["studyinstanceuid"].astype(str) != str(study_instance_uid)
        ].reset_index(drop=True)

    @staticmethod
    def _strictly_inside(root, path) -> bool:
        """True iff ``path`` is strictly inside ``root``.

        Uses commonpath, not a string prefix — a bare ``startswith`` would let
        e.g. ``/DATA2/pacs_imaging_data_loose_backup`` pass for root
        ``/DATA2/pacs_imaging_data``.
        """
        if not isinstance(path, str) or not path or not root:
            return False
        root_abs = os.path.abspath(str(root))
        path_abs = os.path.abspath(path)
        try:
            return path_abs != root_abs and os.path.commonpath([root_abs, path_abs]) == root_abs
        except ValueError:
            # Different drives / mixed absolute-relative — not inside.
            return False

    def _is_strictly_inside_base_dir(self, path) -> bool:
        return self._strictly_inside(self.base_dir, path)

    # DB-supplied paths are only ever deleted through these two helpers, which
    # refuse anything outside the given root.

    @classmethod
    def _remove_dir_under(cls, root, path) -> bool:
        """rmtree ``path`` iff strictly inside ``root``; True if removed."""
        if cls._strictly_inside(root, path) and os.path.isdir(os.path.abspath(path)):
            shutil.rmtree(os.path.abspath(path), ignore_errors=True)
            return True
        return False

    @classmethod
    def _remove_file_under(cls, root, path) -> bool:
        """Remove file ``path`` iff strictly inside ``root``; True if removed."""
        if cls._strictly_inside(root, path) and os.path.isfile(os.path.abspath(path)):
            os.remove(os.path.abspath(path))
            return True
        return False

    def _archive_volume_root(self, path) -> str | None:
        """Root of the archive volume holding ``path`` (None = outside all)."""
        if not isinstance(path, str) or not path:
            return None
        vol = volume_for_path(path, self.archive_volumes)
        return str(vol.root) if vol else None

    def _pin_study_archive_root(self, study_uid, archive_paths) -> None:
        """Remember the volume a study's existing archives are on.

        Raises ArchiveVolumeError if they are outside every volume or span
        volumes — the study must not be re-filed on a guess.
        """
        vol = volume_of_archives(
            [a for a in archive_paths if isinstance(a, str)], self.archive_volumes)
        if vol is not None:
            if self._study_archive_roots is None:
                self._study_archive_roots = {}
            self._study_archive_roots.setdefault(str(study_uid), str(vol.root))

    def _pin_existing_study_archive_roots(self, study_uids) -> None:
        """Pin already-archived studies (append / resume) from the DB."""
        pinned = self._study_archive_roots or {}
        missing = sorted({str(u) for u in study_uids if u and str(u) not in pinned})
        if not missing or getattr(self, "postgres_engine", None) is None:
            return
        with self.postgres_engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT studyinstanceuid, archive_volume FROM image_study "
                    "WHERE studyinstanceuid = ANY(:uids) AND archive_volume IS NOT NULL"
                ),
                {"uids": missing},
            ).fetchall()
        volumes = self.archive_volumes if self.archive_volumes is not None else configured_volumes()
        if self._study_archive_roots is None:
            self._study_archive_roots = {}
        for uid, name in rows:
            self._study_archive_roots[str(uid)] = str(volumes[name].root)

    def _archive_root_for_study(self, study_uid) -> str:
        return (self._study_archive_roots or {}).get(str(study_uid), self.cold_archive_root)

    def _require_archive_root_online(self, root) -> None:
        """Refuse to write onto an offline volume (unmounted disk)."""
        volumes = self.archive_volumes if self.archive_volumes is not None else configured_volumes()
        for vol in volumes.values():
            if str(vol.root) == os.path.realpath(str(root)):
                require_online(vol)
                return
        raise ValueError(f"archive root {root} is not a configured archive volume")

    def _remove_empty_parent_dirs(self, path, root=None):
        root = self.base_dir if root is None else root
        current_path = os.path.dirname(path)
        while self._strictly_inside(root, current_path):
            if not os.path.isdir(current_path):
                current_path = os.path.dirname(current_path)
                continue
            if os.listdir(current_path):
                break
            print(f"Removing empty directory: {current_path}")
            os.rmdir(current_path)
            current_path = os.path.dirname(current_path)

    def validate_studies_against_clinical_data(self):
        if not self.clinical_loaded:
            self.load_clinical_data_table()

        if self.case_study_table.empty:
            return

        # Still None => this dataset registers no clinical table. There is
        # nothing to validate against; skip rather than warn once per patient.
        if self.clinical_data is None:
            return

        clinical_ids = set(self.clinical_data["patient_id"].dropna().astype(str))
        self.case_study_table["clinical_match_found"] = self.case_study_table["patient_id"].astype(str).isin(
            clinical_ids
        )

        for idx, row in self.case_study_table.iterrows():
            patient_id = str(row["patient_id"])
            if row["clinical_match_found"]:
                episode_date = self._lookup_stroke_date(patient_id)
                if pd.notna(episode_date):
                    self.case_study_table.loc[idx, "stroke_date"] = episode_date
                continue

            print(
                f"Warning: patient {patient_id} has no row in {self.clinical_source.table}. "
                "The study will still be ingested, but remains clinically unmatched."
            )

    @staticmethod
    def _visible_files(directory):
        if not os.path.isdir(directory):
            return []
        return sorted(
            filename
            for filename in os.listdir(directory)
            if not filename.startswith(".") and os.path.isfile(os.path.join(directory, filename))
        )

    @staticmethod
    def _table_max_import_id(dataframe):
        if dataframe is None or dataframe.empty or "import_id" not in dataframe.columns:
            return None
        values = pd.to_numeric(dataframe["import_id"], errors="coerce").dropna()
        if values.empty:
            return None
        return int(values.max())

    @staticmethod
    def _require_columns(postgres_engine, column, tables, hint):
        """Raise unless ``column`` exists in every table in ``tables``."""
        db_inspector = inspect(postgres_engine)
        missing_tables = [
            table
            for table in tables
            if column not in {c["name"] for c in db_inspector.get_columns(table)}
        ]
        if missing_tables:
            raise ValueError(
                f"Missing required {column} column in "
                f"{', '.join(missing_tables)}. {hint}"
            )

    _IMPORT_ID_HINT = "Run the import_id rename migration before executing the protocol."

    def _require_import_id_columns(self):
        self._require_columns(
            self.postgres_engine, "import_id",
            ("image_series", "image_study"), self._IMPORT_ID_HINT)

    def _require_import_label_columns(self):
        self._require_columns(
            self.postgres_engine, "import_label",
            ("image_series", "image_study"),
            "Run the import_label migration before executing the protocol.")

    def _require_number_of_slices_column(self):
        self._require_columns(
            self.postgres_engine, "number_of_slices", ("image_series",),
            "Run: ALTER TABLE image_series ADD COLUMN IF NOT EXISTS number_of_slices INTEGER;")

    @staticmethod
    def get_next_import_id(postgres_engine):
        ImageIngestionProtocol._require_columns(
            postgres_engine, "import_id", ("image_series", "image_study"),
            ImageIngestionProtocol._IMPORT_ID_HINT)

        metadata = MetaData()
        image_series_table = Table("image_series", metadata, autoload_with=postgres_engine)
        image_study_table = Table("image_study", metadata, autoload_with=postgres_engine)
        with postgres_engine.begin() as connection:
            series_max = connection.execute(
                select(func.max(image_series_table.c.import_id))
            ).scalar()
            study_max = connection.execute(
                select(func.max(image_study_table.c.import_id))
            ).scalar()

        max_import_id = max(
            value for value in [series_max, study_max, -1] if value is not None
        )
        return int(max_import_id) + 1

    def assign_import_id(self):
        self._require_import_id_columns()
        next_import_id = (
            int(self.import_id)
            if self.import_id is not None
            else self.get_next_import_id(self.postgres_engine)
        )
        self.case_series_table["import_id"] = next_import_id
        self.case_study_table["import_id"] = next_import_id

    def assign_import_label(self):
        self._require_import_label_columns()
        self.case_series_table["import_label"] = self.import_label
        self.case_study_table["import_label"] = self.import_label

    def _copy_dicom_file(self, source_path, destination_path, patient_id):
        if self.anonymize_files:
            dcm = pydicom.dcmread(source_path)
            dcm = anonymize_dicom_slice(dcm, study_id=patient_id)
            dcm.save_as(destination_path)
            return
        shutil.copy2(source_path, destination_path)

    def add_paths_and_copy_dicom_files(self):
        self.case_series_table["dicom_dir_path"] = ""
        if "copied_pairs" not in self.case_series_table.columns:
            self.case_series_table["copied_pairs"] = None
        self.case_study_table["study_path"] = ""
        # New series under an already stored study join their siblings, even
        # when the study's owner changed after it was filed.
        stored_study_paths = {}
        if self.image_study is not None and "study_path" in getattr(self.image_study, "columns", ()):
            stored_study_paths = {
                str(uid): path
                for uid, path in zip(self.image_study["studyinstanceuid"],
                                     self.image_study["study_path"], strict=True)
                if isinstance(path, str) and path
            }

        for idx, row in self.case_series_table.iterrows():
            action = "Copying and anonymizing" if self.anonymize_files else "Copying"
            print(
                f"{action} DICOM {row['seriesdescription']} for study_id "
                f"{row['patient_id']} (series {idx + 1} of {len(self.case_series_table)})"
            )

            study_path = stored_study_paths.get(str(row["studyinstanceuid"]))
            if study_path is None:
                # <base>/<owner's dataset slug>/<patient_id>/<StudyUID>: the
                # owner, which resolve_ownership stamped, not the batch dataset.
                key = row.get("patient_key")
                slug = slug_of(key) if isinstance(key, str) and key else self.dataset_slug
                if not slug:
                    raise RuntimeError("no dataset slug for the study path (dataset not resolved)")
                study_path = os.path.join(
                    self.base_dir,
                    str(study_relpath(slug, str(row["patient_id"]), row["studyinstanceuid"])),
                )
            dicom_dir_path = os.path.join(
                study_path,
                row["seriesdescription_"],
                row["seriesinstanceuid"],
                "DICOM",
            )
            os.makedirs(dicom_dir_path, exist_ok=True)

            copied_pairs = []
            used_names = set()
            for source_path in row["src_file_paths"]:
                base_name = os.path.basename(source_path)
                dest_name = base_name
                # A series' files may come from several source folders; guard
                # against basename collisions so no instance is overwritten.
                if dest_name in used_names:
                    stem, ext = os.path.splitext(base_name)
                    suffix = 1
                    while dest_name in used_names:
                        dest_name = f"{stem}__dup{suffix}{ext}"
                        suffix += 1
                used_names.add(dest_name)
                destination_path = os.path.join(dicom_dir_path, dest_name)
                self._copy_dicom_file(source_path, destination_path, row["patient_id"])
                copied_pairs.append((source_path, destination_path))

            self.case_series_table.loc[idx, "dicom_dir_path"] = dicom_dir_path
            self.case_series_table.at[idx, "copied_pairs"] = copied_pairs
            self.case_study_table.loc[
                self.case_study_table["studyinstanceuid"] == row["studyinstanceuid"],
                "study_path",
            ] = study_path

    def verify_ingested_case(self):
        verification_table = self.case_series_verification_table
        if verification_table is None:
            verification_table = self.case_series_table

        if verification_table is None or verification_table.empty:
            return

        for _, row in verification_table.iterrows():
            copied_pairs = row.get("copied_pairs") or []
            dicom_dir_path = row["dicom_dir_path"]
            destination_files = self._visible_files(dicom_dir_path)

            if len(copied_pairs) != len(destination_files):
                raise ValueError(
                    f"Verification failed for {dicom_dir_path}: expected "
                    f"{len(copied_pairs)} files, destination has "
                    f"{len(destination_files)}."
                )

            for source_path, destination_path in copied_pairs:
                filename = os.path.basename(destination_path)
                if not os.path.exists(destination_path):
                    raise ValueError(
                        f"Verification failed for {dicom_dir_path}: missing file {filename}."
                    )

                if not self.anonymize_files:
                    source_size = os.path.getsize(source_path)
                    destination_size = os.path.getsize(destination_path)
                    if source_size != destination_size:
                        raise ValueError(
                            f"Verification failed for {dicom_dir_path}: "
                            f"size mismatch for {filename} ({source_size} != {destination_size})."
                        )

                try:
                    pydicom.dcmread(destination_path, stop_before_pixels=True)
                except Exception as exc:
                    raise ValueError(
                        f"Verification failed for {destination_path}: unreadable DICOM ({exc})."
                    ) from exc

    def delete_original_case_dir(self):
        case_dir_abs = os.path.abspath(self.case_dir)
        base_dir_abs = os.path.abspath(self.base_dir)
        if not os.path.isdir(case_dir_abs):
            return
        if case_dir_abs == base_dir_abs or case_dir_abs.startswith(f"{base_dir_abs}{os.sep}"):
            raise ValueError(
                f"Refusing to delete source directory inside ingestion base_dir: {case_dir_abs}"
            )
        print(f"Deleting original case directory after verification: {case_dir_abs}")
        shutil.rmtree(case_dir_abs)

    def create_nifti_files(self):
        # Dormant by design (legacy mode only): should_create_nifti wants
        # CTA/NCCT but identify_series_type never returns them, so no series
        # converts today. Kept for future activation; on-demand conversion
        # lives in scripts/dicom/dicom_to_nifti.py.
        self.case_series_table["nifti_path"] = ""

        for idx, row in self.case_series_table.iterrows():
            dicom_dir_path = row["dicom_dir_path"]
            nifti_path = os.path.join(
                os.path.dirname(dicom_dir_path), "NIFTI", "image.nii.gz"
            )

            if os.path.exists(dicom_dir_path) and should_create_nifti(row["series_type"]):
                os.makedirs(os.path.dirname(nifti_path), exist_ok=True)
                print(f"Converting {dicom_dir_path} to {nifti_path}")
                try:
                    convert_dicom_to_nifti(dicom_dir_path, nifti_path)
                except Exception as exc:
                    print(f"Error converting {dicom_dir_path} to {nifti_path}: {exc}")

            if os.path.exists(nifti_path):
                self.case_series_table.loc[idx, "nifti_path"] = nifti_path

        return self.case_series_table

    def format_column_names(self):
        if self.case_series_table is None:
            self.case_series_table = self._empty_series_table()
        if self.case_study_table is None:
            self.case_study_table = self._empty_study_table()

        if "dicom_archive_path" not in self.case_series_table.columns:
            self.case_series_table["dicom_archive_path"] = None
        for size_column in ("compressed_size_mb", "decompressed_size_mb"):
            if size_column not in self.case_series_table.columns:
                self.case_series_table[size_column] = None

        if "acquisitiondatetime_source" not in self.case_series_table.columns:
            self.case_series_table["acquisitiondatetime_source"] = None

        self.case_series_table = self.case_series_table[
            [
                "patient_id",
                "patient_key",
                "subject_id",
                "acquisitiondatetime",
                "acquisitiondatetime_source",
                "studydescription",
                "seriesdescription",
                "series_type",
                "series_type_rule",
                "series_type_version",
                "modality",
                "studyinstanceuid",
                "seriesinstanceuid",
                "number_of_slices",
                "dicom_dir_path",
                "dicom_archive_path",
                "compressed_size_mb",
                "decompressed_size_mb",
                "nifti_path",
                "import_id",
                "import_label",
                "protocolname",
                "seriesnumber",
                "instancenumber",
                "manufacturer",
                "pixelspacing",
                "slicethickness",
                "imageshape",
                "scanaxialcoverage_mm",
            ]
        ].copy()

        # NOTE: this projection is authoritative — any column not listed here is
        # silently dropped before the upsert, however carefully it was computed
        # upstream. Add new study columns HERE as well as at their source.
        for column in (
            "acquisitiondatetime_source", "episode", "timepoint",
            "timepoint_anchor_source", "hours_to_event", "timepoint_version",
        ):
            if column not in self.case_study_table.columns:
                self.case_study_table[column] = None

        self.case_study_table = self.case_study_table[
            [
                "patient_id",
                "patient_key",
                "subject_id",
                "acquisitiondatetime",
                "acquisitiondatetime_source",
                "study_type",
                "study_type_version",
                "episode",
                "timepoint",
                "timepoint_anchor_source",
                "hours_to_event",
                "timepoint_version",
                "studydescription",
                "studyinstanceuid",
                "study_path",
                "import_id",
                "import_label",
                "protocolname",
                "manufacturer",
            ]
        ].copy()

    @staticmethod
    def _normalize_for_sql(value):
        """Coerce one pandas/numpy cell into something psycopg2 can bind.

        Every null-ish sentinel must collapse to None *before* any isinstance
        dispatch. pd.NaT is why: it is a NaTType, not a pd.Timestamp, so an
        `isinstance(value, pd.Timestamp)` check misses it entirely — and since
        NaTType subclasses datetime, psycopg2 cheerfully adapts it to the
        literal 'NaT', which Postgres rejects with InvalidDatetimeFormat and
        which rolls back the whole case. `_parse_datetime` returns pd.NaT by
        design for a series with no usable date tags (Horos/OsiriX annotation
        SR objects carry none), so this is normal input, not bad input.

        np.datetime64('NaT'), pd.NA and NaN reach SQL the same way and are
        handled by the same guard.
        """
        # Sequences first: pd.isna() on one returns an elementwise array, whose
        # truth value is ambiguous.
        if isinstance(value, list):
            return [ImageIngestionProtocol._normalize_for_sql(item) for item in value]
        if isinstance(value, np.ndarray):
            return [
                ImageIngestionProtocol._normalize_for_sql(item)
                for item in value.tolist()
            ]
        if value is None:
            return None

        # Scalar null sentinels: NaN, pd.NaT, np.datetime64('NaT'), pd.NA.
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            pass  # exotic/non-scalar type — fall through to the dispatch below

        if isinstance(value, pd.Timestamp):
            return value.to_pydatetime()
        if isinstance(value, np.datetime64):
            return pd.Timestamp(value).to_pydatetime()
        if isinstance(value, np.generic):
            return value.item()
        return value

    def _upsert_dataframe(self, table_name, key_column, dataframe, connection):
        if dataframe.empty:
            return

        # Belt-and-suspenders: a single multi-row INSERT ... ON CONFLICT cannot
        # touch the same conflict target twice (Postgres CardinalityViolation),
        # which would roll back the whole case. Grouping series by UID upstream
        # already keeps keys unique, but guard here so a stray duplicate can
        # never again silently drop an entire case — keep the last occurrence.
        duplicate_mask = dataframe.duplicated(subset=[key_column], keep="last")
        if duplicate_mask.any():
            dropped = int(duplicate_mask.sum())
            print(
                f"WARNING: {table_name} upsert had {dropped} row(s) with a "
                f"duplicate {key_column}; keeping the last occurrence of each to "
                f"avoid a CardinalityViolation. Inspect the source data."
            )
            dataframe = dataframe[~duplicate_mask]

        metadata = MetaData()
        table = Table(table_name, metadata, autoload_with=self.postgres_engine)
        records = [
            {column: self._normalize_for_sql(value) for column, value in row.items()}
            for row in dataframe.to_dict(orient="records")
        ]

        insert_stmt = pg_insert(table).values(records)

        # Update only the columns this dataframe actually carries. Two reasons,
        # both load-bearing:
        #
        #  1. GENERATED columns (series_dicom_tags projects modality, kernel, ...
        #     out of the tags jsonb — Alembic 0017) cannot be assigned. Feeding
        #     one into SET raises "column can only be updated to DEFAULT" and
        #     fails the whole case.
        #  2. A column absent from the dataframe would otherwise be SET to
        #     EXCLUDED.<col> — i.e. reset to its INSERT default — silently wiping
        #     an existing value on a partial upsert.
        #  3. Ownership (patient_key / subject_id, Alembic 0026) is set when a
        #     row is first inserted and changed only by link_patients.py — a
        #     re-ingest never moves it.
        dataframe_columns = set(dataframe.columns)
        update_columns = {
            column.name: insert_stmt.excluded[column.name]
            for column in table.columns
            if column.name != key_column
            and column.name in dataframe_columns
            and column.name not in self.OWNERSHIP_COLUMNS
            and column.computed is None
        }
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[key_column],
            set_=update_columns,
        )
        connection.execute(upsert_stmt)

    def _upsert_patient(self, connection):
        """Register this batch's enrollments; refresh their subjects' stroke_date.

        One `patient` row per (dataset, patient_id) — this batch's dataset and
        the incoming PatientIDs (resolve_ownership collected their keys; a
        linked enrollment that re-sends shared imaging is one of them even
        though the studies stay with their owner). A new enrollment starts as
        its own subject. import_id/import_label keep ORIGIN (first-seen)
        semantics — preserved on conflict; updated_at advances on every touch.

        stroke_date is imaging-derived: MIN(acquisitiondatetime) over the studies
        an enrollment sees (owned or member; Alembic 0028), refreshed for the
        incoming enrollments and every enrollment that sees a study this case
        wrote (an owner whose study a linked re-send overwrote). Must run AFTER
        the image_study upsert so the new studies count.
        """
        keys = getattr(self, "incoming_patient_keys", None) or {}
        if not keys:
            return
        pids = sorted(keys)
        # Imaging-derived only — no clinical join. Clinical variables belong in
        # annotations (see scripts/admin/bulk_set_label_values.py), not in
        # columns on this upstream-owned table: a column per variable does not
        # generalize and makes clinical_data a hard dependency.
        connection.execute(
            text(
                "INSERT INTO patient "
                "(patient_key, subject_id, patient_id, dataset, import_id, "
                " import_label, created_at, updated_at) "
                "SELECT k.key, k.key, k.pid, :dataset, :import_id, :import_label, "
                "       now(), now() "
                "FROM unnest(CAST(:keys AS text[]), CAST(:pids AS text[])) AS k(key, pid) "
                "ON CONFLICT (patient_key) DO UPDATE SET updated_at = now()"
            ),
            {
                "dataset": self.dataset,
                "import_id": self.import_id,
                "import_label": self.import_label,
                "keys": [keys[p] for p in pids],
                "pids": pids,
            },
        )
        connection.execute(
            text(
                "UPDATE patient p SET stroke_date = sub.first_study "
                "FROM (SELECT v.patient_key, MIN(st.acquisitiondatetime) AS first_study "
                "      FROM study_visibility v "
                "      JOIN image_study st USING (studyinstanceuid) "
                "      WHERE v.patient_key = ANY(:keys) "
                "         OR v.patient_key IN (SELECT patient_key FROM study_visibility "
                "                              WHERE studyinstanceuid = ANY(:uids)) "
                "      GROUP BY v.patient_key) sub "
                "WHERE p.patient_key = sub.patient_key"
            ),
            {"keys": [keys[p] for p in pids],
             "uids": list(getattr(self, "updated_study_uids", None) or [])},
        )

    def _recompute_timepoints(self, connection):
        """Episodes/timepoints of every study of the subjects this case touched.

        Over all studies of those people (not just this case's), grouped per
        owning enrollment: a new study can open a new episode or move an
        existing study's anchor.
        """
        subject_ids = connection.execute(
            text("SELECT DISTINCT subject_id FROM image_study "
                 "WHERE studyinstanceuid = ANY(:uids)"),
            {"uids": self.updated_study_uids},
        ).scalars().all()
        dbapi = connection.connection
        cur = dbapi.cursor(cursor_factory=RealDictCursor)
        try:
            recompute_subject_timepoints(cur, subject_ids)
        finally:
            cur.close()

    def _restore_saved_members(self, connection):
        """Re-add the memberships an overwrite cascaded away.

        Only those still valid: the member must be an enrollment of the study's
        (possibly new) owner's subject and not the owner itself — memberships
        exist only between enrollments of one person (patient_identity.unlink).
        Dropped ones are reported.
        """
        saved = getattr(self, "_saved_members", None) or {}
        for uid, keys in saved.items():
            if not keys:
                continue
            kept = set(
                connection.execute(
                    text(
                        "INSERT INTO study_member (studyinstanceuid, patient_key) "
                        "SELECT st.studyinstanceuid, p.patient_key "
                        "FROM image_study st "
                        "JOIN patient p ON p.subject_id = st.subject_id "
                        "                AND p.patient_key <> st.patient_key "
                        "WHERE st.studyinstanceuid = :uid "
                        "  AND p.patient_key = ANY(:keys) "
                        "ON CONFLICT DO NOTHING RETURNING patient_key"
                    ),
                    {"uid": uid, "keys": list(keys)},
                ).scalars()
            )
            dropped = sorted(set(keys) - kept)
            if dropped:
                print(f"WARNING: study {uid} no longer shared with {dropped} "
                      "(not the same person as its new owner)")
        self._saved_members = {}

    def _finish_reassignment(self, connection):
        """After a study was re-owned (on_patient_mismatch='reassign'): bring
        the old owner and everything denormalised from the old PatientID up to
        date, inside the upsert transaction.

        Study/series annotations are keyed by UID and survive; only their
        copy of ``patient_id`` is rewritten. The old enrollment is deleted when
        nothing at all is left on it (no studies, memberships, annotations, or
        linked enrollments); otherwise it is kept and reported — patient-level
        labels are never moved (which person they describe is ambiguous).
        """
        reassigned = getattr(self, "reassigned", None) or {}
        if not reassigned:
            return
        uids = sorted(reassigned)
        connection.execute(text("SELECT set_config('app.audit_user', "
                                "'ingestion:reassign', true)"))
        for table, level, uid_col in (
            ("image_study", "study", "studyinstanceuid"),
            ("image_series", "series", "seriesinstanceuid"),
        ):
            connection.execute(
                text(
                    f"UPDATE annotations a SET patient_id = t.patient_id "
                    f"FROM {table} t "
                    f"WHERE a.level = '{level}' AND a.{uid_col} = t.{uid_col} "
                    f"  AND t.studyinstanceuid = ANY(:uids) "
                    f"  AND a.patient_id IS DISTINCT FROM t.patient_id"
                ),
                {"uids": uids},
            )
        old_keys = sorted({old[0] for old in reassigned.values()})
        subjects = {old[1] for old in reassigned.values() if old[1]}
        subjects.update(
            connection.execute(
                text("SELECT DISTINCT subject_id FROM image_study "
                     "WHERE studyinstanceuid = ANY(:uids)"),
                {"uids": uids},
            ).scalars()
        )
        dbapi = connection.connection
        cur = dbapi.cursor(cursor_factory=RealDictCursor)
        try:
            refresh_subjects(cur, dbapi, subjects)
        finally:
            cur.close()
        deleted = set(
            connection.execute(
                text(
                    "DELETE FROM patient p WHERE p.patient_key = ANY(:keys) "
                    "AND NOT EXISTS (SELECT 1 FROM image_study WHERE patient_key = p.patient_key) "
                    "AND NOT EXISTS (SELECT 1 FROM study_member WHERE patient_key = p.patient_key) "
                    "AND NOT EXISTS (SELECT 1 FROM annotations "
                    "                WHERE level = 'patient' AND patient_key = p.patient_key) "
                    "AND NOT EXISTS (SELECT 1 FROM patient o "
                    "                WHERE o.subject_id = p.subject_id "
                    "                  AND o.patient_key <> p.patient_key) "
                    "RETURNING p.patient_key"
                ),
                {"keys": old_keys},
            ).scalars()
        )
        for key in old_keys:
            if key in deleted:
                print(f"Removed empty enrollment {key} (its study moved)")
                continue
            studies, annotations = connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM image_study WHERE patient_key = :k), "
                    "       (SELECT count(*) FROM annotations "
                    "        WHERE level = 'patient' AND patient_key = :k)"
                ),
                {"k": key},
            ).one()
            print(f"WARNING: enrollment {key} kept after reassignment "
                  f"({studies} study(ies) still owned, {annotations} patient-level "
                  "annotation(s), or linked enrollments) — review manually")

    def update_postgres_tables(self):
        # One transaction for all three tables: image_study must be committed
        # together with the patient registry, else a crash between them leaves
        # studies with no patient row (the bug this table fixes).
        with self.postgres_engine.begin() as connection:
            study_uids = set(self.case_series_table["studyinstanceuid"].dropna().astype(str))
            # A partial upsert can move a series to another study. Refresh both
            # parents and include the old parent in the executor's mirror sync.
            series_uids = self.case_series_table["seriesinstanceuid"].dropna().astype(str).tolist()
            old_parents = connection.execute(
                text("SELECT DISTINCT studyinstanceuid FROM image_series "
                     "WHERE seriesinstanceuid = ANY(:uids)"),
                {"uids": series_uids},
            ).scalars()
            study_uids.update(str(uid) for uid in old_parents if uid is not None)
            self.updated_study_uids = sorted(study_uids)
            lock_study_rows_sqlalchemy(connection, self.updated_study_uids)
            series_records = self.case_series_table.copy()
            study_records = self.case_study_table.copy()
            for frame, columns in ((series_records, ("dicom_dir_path", "nifti_path")),
                                   (study_records, ("study_path",))):
                for col in columns:
                    if col in frame:
                        frame[col.replace("_path", "_relpath")] = [
                            relative_imaging_path(Path(self.base_dir), self._normalize_for_sql(v))
                            for v in frame.pop(col)
                        ]
            if "dicom_archive_path" in series_records:
                series_records["dicom_archive_relpath"] = [
                    relative_imaging_path(Path(self._archive_root_for_study(uid)), value)
                    if (value := self._normalize_for_sql(raw)) else None
                    for uid, raw in zip(series_records["studyinstanceuid"],
                                        series_records.pop("dicom_archive_path"), strict=True)
                ]
            self._upsert_dataframe("image_series", "seriesinstanceuid", series_records, connection)
            # Same transaction as image_series: a series row and its tag row must
            # never diverge. Written after, so a future FK (if the upstream-table
            # policy ever changes) would still be satisfied.
            if self.case_series_tags_table is not None:
                self._upsert_dataframe(
                    "series_dicom_tags",
                    "seriesinstanceuid",
                    self.case_series_tags_table,
                    connection,
                )
            for uid in sorted(getattr(self, "_overwritten_studies", ())):
                members = connection.execute(text(
                    "SELECT patient_key FROM study_member WHERE studyinstanceuid=:uid"
                ), {"uid": uid})
                if not hasattr(self, "_saved_members"):
                    self._saved_members = {}
                self._saved_members[uid] = list(members.scalars())
                connection.execute(text("DELETE FROM image_study WHERE studyinstanceuid=:uid"), {"uid": uid})
            self._upsert_dataframe(
                "image_study", "studyinstanceuid", study_records, connection
            )
            if self.cold_archive_root:
                volumes = self.archive_volumes if self.archive_volumes is not None else configured_volumes()
                names = {str(v.root): v.name for v in volumes.values()}
                for uid in sorted(set(series_records["studyinstanceuid"])):
                    volume = names[self._archive_root_for_study(uid)]
                    pinned = connection.execute(text(
                        "UPDATE image_study SET archive_volume=:vol WHERE studyinstanceuid=:uid "
                        "AND (archive_volume IS NULL OR archive_volume=:vol) RETURNING archive_volume"
                    ), {"uid": uid, "vol": volume}).scalar_one_or_none()
                    if pinned is None:
                        raise RuntimeError("Study archive placement changed during ingestion")
            refresh_study_modalities_sqlalchemy(connection, self.updated_study_uids)
            self._insert_study_members(connection)
            self._restore_saved_members(connection)
            self._upsert_patient(connection)
            self._rollup_study_storage_sizes(connection)

            # Ranks are a window over each owner's series, so this must run
            # after the image_series upsert — the new rows have to be visible.
            connection.execute(text(ASSIGN_RANKS_SQL))
            connection.execute(text(CLEAR_RANKS_SQL))
            self._recompute_timepoints(connection)
            self._finish_reassignment(connection)

    # GUARDS ONLY, not schema management: Alembic is the canonical home of
    # these columns (rev 0001 baseline has dicom_archive_path, rev 0012 the
    # size columns) and of any new column. The IF NOT EXISTS ALTERs are kept as a safety net for
    # DBs that predate the migrations. Note the lock interplay: even a no-op
    # ALTER takes a momentary ACCESS EXCLUSIVE lock on the table, which queues
    # behind a long-running reader (reconciliation.py deliberately ends its
    # image_series transaction early for exactly this reason).

    def _require_storage_size_columns(self):
        """Guard: add per-series/per-study storage size columns (decimal MB) if absent."""
        with self.postgres_engine.begin() as conn:
            for table in ("image_series", "image_study"):
                for col in ("compressed_size_mb", "decompressed_size_mb"):
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} DOUBLE PRECISION"
                    ))

    def compute_storage_sizes(self):
        """Record each series' storage footprint in decimal MB (bytes / 1e6).

        decompressed_size_mb = sum of DICOM file content bytes under
        dicom_dir_path (just copied, so the walk is cheap); compressed_size_mb
        = tar.zst size when cold archiving ran (NULL otherwise, e.g. a failed
        compression — the archive retry tools re-stamp it). Study-level totals
        are rolled up in SQL at upsert time (_rollup_study_storage_sizes) so
        studies extended by later runs stay correct.
        """
        self.case_series_table["decompressed_size_mb"] = None
        self.case_series_table["compressed_size_mb"] = None
        for idx, row in self.case_series_table.iterrows():
            dicom_dir_path = row.get("dicom_dir_path")
            if dicom_dir_path and os.path.isdir(dicom_dir_path):
                total = 0
                for root, _dirs, files in os.walk(dicom_dir_path):
                    for f in files:
                        try:
                            total += os.path.getsize(os.path.join(root, f))
                        except OSError:
                            pass
                if total:
                    self.case_series_table.loc[idx, "decompressed_size_mb"] = round(
                        total / 1e6, 3
                    )
            archive = row.get("dicom_archive_path")
            if archive and os.path.isfile(archive):
                self.case_series_table.loc[idx, "compressed_size_mb"] = round(
                    os.path.getsize(archive) / 1e6, 3
                )

    def _rollup_study_storage_sizes(self, connection):
        """Stamp study-level size totals for this run's studies.

        Each column is stamped only when EVERY child series has that size,
        so a partial ingest or failed compression never publishes an
        undercount (the column stays NULL until the gap is repaired, e.g.
        by scripts/cold_storage/backfill_storage_sizes.py).
        """
        study_uids = sorted(
            str(u)
            for u in self.case_series_table["studyinstanceuid"].dropna().unique()
        ) if "studyinstanceuid" in self.case_series_table.columns else []
        if not study_uids:
            return
        connection.execute(
            text("""
                UPDATE image_study st
                SET compressed_size_mb = agg.c, decompressed_size_mb = agg.d
                FROM (
                    SELECT studyinstanceuid,
                           CASE WHEN COUNT(*) = COUNT(compressed_size_mb)
                                THEN ROUND(SUM(compressed_size_mb)::numeric, 3)::double precision
                           END AS c,
                           CASE WHEN COUNT(*) = COUNT(decompressed_size_mb)
                                THEN ROUND(SUM(decompressed_size_mb)::numeric, 3)::double precision
                           END AS d
                    FROM image_series
                    WHERE studyinstanceuid = ANY(:uids)
                    GROUP BY studyinstanceuid
                ) agg
                WHERE st.studyinstanceuid = agg.studyinstanceuid
            """),
            {"uids": study_uids},
        )

    def _compress_series_dir(self, dicom_dir_path: str, archive_root: str | None = None):
        """Compress a series DICOM directory to a tar.zst archive.

        Returns the archive path (str). Idempotent: skips compression if a
        valid archive already exists, but always re-verifies the archive
        before returning. Raises on any failure (missing source dir,
        empty source, write failure, count mismatch after compression).
        """
        dicom_dir = os.path.realpath(dicom_dir_path)
        base_dir = os.path.realpath(self.base_dir)
        cold_root = os.path.realpath(archive_root or self.cold_archive_root)

        if not os.path.isdir(dicom_dir):
            raise FileNotFoundError(f"dicom_dir_path does not exist: {dicom_dir_path}")

        # Compute relative path from base_dir.
        rel = os.path.relpath(dicom_dir, base_dir)
        if rel.startswith(".."):
            raise ValueError(
                f"dicom_dir_path {dicom_dir_path!r} is not under base_dir {self.base_dir!r}"
            )

        rel_parent = os.path.dirname(rel)
        series_name = os.path.basename(rel)
        archive = os.path.join(cold_root, rel_parent, f"{series_name}.tar.zst")

        # Verify names and bytes as well as counts: a stale archive can have
        # the same count but restore filenames that Orthanc no longer indexes.
        src_files = sorted(p for p in Path(dicom_dir).rglob("*") if p.is_file())
        source_files = {str(p.relative_to(dicom_dir)): p for p in src_files}
        expected_count = len(src_files)
        if expected_count == 0:
            raise ValueError(f"dicom_dir_path is empty: {dicom_dir_path}")

        # Keep the previous archive until a verified replacement is ready.
        if os.path.isfile(archive) and os.path.getsize(archive) > 0:
            try:
                self._verify_archive(archive, expected_count, source_files=source_files)
                return archive
            except Exception as exc:
                print(
                    f"Existing archive {archive} failed verification "
                    f"({exc}); rebuilding."
                )

        os.makedirs(os.path.dirname(archive), exist_ok=True)

        # Flat format: files stored at archive root (relative to dicom_dir),
        # matching the layout produced by scripts/cold_storage/archive_all_series.py.
        tmp_archive = archive + ".tmp"
        try:
            cctx = zstd.ZstdCompressor(level=3)
            with open(tmp_archive, "wb") as f_out:
                with cctx.stream_writer(f_out) as z_out:
                    with tarfile.open(fileobj=z_out, mode="w|") as tf:
                        for f in src_files:
                            tf.add(str(f), arcname=str(f.relative_to(dicom_dir)))

            # Verify before publishing the final filename.
            self._verify_archive(tmp_archive, expected_count, source_files=source_files)
            os.replace(tmp_archive, archive)
        except Exception:
            # Don't leave a partial .tmp file behind.
            if os.path.exists(tmp_archive):
                try:
                    os.remove(tmp_archive)
                except OSError:
                    pass
            raise

        return archive

    @staticmethod
    def _verify_archive(
        archive_path: str, expected_count: int, *, source_files: dict[str, Path] | None = None,
    ) -> None:
        """Open the tar.zst archive and confirm it contains exactly
        `expected_count` unique regular files. When sources are supplied,
        compare their names and complete contents too. Raises on mismatch.
        """
        if not os.path.isfile(archive_path):
            raise FileNotFoundError(f"archive missing: {archive_path}")
        if os.path.getsize(archive_path) == 0:
            raise ValueError(f"archive is empty: {archive_path}")

        dctx = zstd.ZstdDecompressor()
        actual = 0
        seen = set()
        with open(archive_path, "rb") as f_in:
            with dctx.stream_reader(f_in) as z_in:
                with tarfile.open(fileobj=z_in, mode="r|") as tf:
                    for member in tf:
                        if member.isfile():
                            if member.name in seen:
                                raise ValueError(f"duplicate archive member: {member.name}")
                            seen.add(member.name)
                            actual += 1
                            if source_files is not None:
                                source = source_files.get(member.name)
                                if source is None:
                                    raise ValueError(f"archive filename differs from source: {member.name}")
                                with source.open("rb") as original, tf.extractfile(member) as archived:
                                    while True:
                                        expected = original.read(1024 * 1024)
                                        content = archived.read(1024 * 1024)
                                        if content != expected:
                                            raise ValueError(f"archive content differs from source: {member.name}")
                                        if not content:
                                            break
                # tar can finish before the compressed stream's trailer.
                while z_in.read(1024 * 1024):
                    pass
        if actual != expected_count:
            raise ValueError(
                f"archive {archive_path} has {actual} files; expected {expected_count}"
            )
        if source_files is not None and seen != source_files.keys():
            raise ValueError(f"archive {archive_path} filenames differ from source")

    def compress_cold_archives(self):
        """Compress each series DICOM directory to a cold tar.zst archive.

        Called after add_paths_and_copy_dicom_files() when cold_archive_root
        is set. Per-series failures are non-fatal: the loop continues, the
        failed row keeps `dicom_archive_path = None`, and a JSON failure
        report is written to `image_ingestion_protocols/logs/`. Each
        successful archive is verified (filenames and byte contents) before being
        published, courtesy of `_compress_series_dir`.

        Loose DICOM files are NOT deleted here — cleanup happens after
        Orthanc indexing (executor / scripts/cold_storage/cleanup_loose_dicoms.py),
        which skips archive-less series.
        """
        if not self.cold_archive_root:
            return

        if "dicom_archive_path" not in self.case_series_table.columns:
            self.case_series_table["dicom_archive_path"] = None

        failures = []  # list[dict]
        successes = 0

        # Snapshot the work list first; all case_series_table / failures
        # mutations happen in this (calling) thread as futures complete.
        # _compress_series_dir itself is thread-safe: it reads only immutable
        # self state and publishes via tmp-file + atomic os.replace.
        tasks = []  # (idx, seriesinstanceuid, studyinstanceuid, dicom_dir_path)
        for idx, row in self.case_series_table.iterrows():
            dicom_dir_path = row.get("dicom_dir_path")
            if not dicom_dir_path:
                failures.append(
                    {
                        "row_index": int(idx),
                        "seriesinstanceuid": row.get("seriesinstanceuid"),
                        "studyinstanceuid": row.get("studyinstanceuid"),
                        "dicom_dir_path": None,
                        "error": "missing dicom_dir_path",
                    }
                )
                continue
            tasks.append((idx, row.get("seriesinstanceuid"),
                          row.get("studyinstanceuid"), dicom_dir_path))

        # Existing studies stay on their volume; new ones go to the batch's.
        # Every target volume must be online — an unmounted disk fails its
        # series loudly instead of filling the empty mount point.
        self._pin_existing_study_archive_roots(t[2] for t in tasks)
        offline: dict[str, str] = {}
        for root in {self._archive_root_for_study(t[2]) for t in tasks}:
            try:
                self._require_archive_root_online(root)
            except Exception as exc:
                offline[root] = f"{type(exc).__name__}: {exc}"
        runnable = []
        for task in tasks:
            idx, series_uid, study_uid, dicom_dir_path = task
            root = self._archive_root_for_study(study_uid)
            if root in offline:
                failures.append({
                    "row_index": int(idx), "seriesinstanceuid": series_uid,
                    "studyinstanceuid": study_uid, "dicom_dir_path": dicom_dir_path,
                    "error": offline[root],
                })
                print(f"WARNING: not compressing {dicom_dir_path}: {offline[root]}")
            else:
                runnable.append(task)
        tasks = runnable

        if tasks:
            n_workers = min(self.compress_workers, len(tasks))
            with ThreadPoolExecutor(max_workers=n_workers) as pool:
                future_to_task = {
                    pool.submit(self._compress_series_dir, dicom_dir_path,
                                self._archive_root_for_study(study_uid)):
                        (idx, series_uid, study_uid, dicom_dir_path)
                    for idx, series_uid, study_uid, dicom_dir_path in tasks
                }
                for future in as_completed(future_to_task):
                    idx, series_uid, study_uid, dicom_dir_path = future_to_task[future]
                    try:
                        archive = future.result()
                        self.case_series_table.loc[idx, "dicom_archive_path"] = str(archive)
                        successes += 1
                        print(f"Compressed {dicom_dir_path} -> {archive}")
                    except Exception as exc:
                        failures.append(
                            {
                                "row_index": int(idx),
                                "seriesinstanceuid": series_uid,
                                "studyinstanceuid": study_uid,
                                "dicom_dir_path": dicom_dir_path,
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                        )
                        print(f"WARNING: compression failed for {dicom_dir_path}: {exc}")

        if failures:
            log_path = self._write_compression_failure_log(failures)
            total = successes + len(failures)
            print(
                f"WARNING: {len(failures)}/{total} series failed to compress for "
                f"case {os.path.basename(os.path.normpath(self.case_dir))}. "
                f"Failed rows kept dicom_archive_path = NULL. "
                f"See {log_path}. Retry with: "
                f"`python scripts/cold_storage/archive_all_series.py --patient <patient_id>`"
            )

    def _write_compression_failure_log(self, failures: list[dict]) -> str:
        """Write a JSON failure report and return its path."""
        logs_dir = Path(__file__).resolve().parent / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = logs_dir / f"compression_failures_{ts}.json"
        payload = {
            "case_dir": str(self.case_dir),
            "case_name": os.path.basename(os.path.normpath(self.case_dir)),
            "import_id": self.import_id,
            "import_label": self.import_label,
            "cold_archive_root": str(self.cold_archive_root) if self.cold_archive_root else None,
            "pinned_study_archive_roots": dict(self._study_archive_roots or {}),
            "timestamp": datetime.now().isoformat(),
            "failures": failures,
        }
        with log_path.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, default=str)
        return str(log_path)
