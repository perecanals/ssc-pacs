"""Portable imaging paths and per-study archive placement."""
import os
import sys
from pathlib import Path

from alembic import op
from psycopg2 import sql

revision = "0033_relative_imaging_paths"
down_revision = "0032_local_anchor_strategies"
branch_labels = None
depends_on = None

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/migration"))
from check_relative_paths import PATH_COLUMNS, check

from config import ARCHIVE_VOLUMES, DICOM_DATA_ROOT


def upgrade():
    with op.get_bind().connection.cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT FROM image_study) OR EXISTS (SELECT FROM image_series)")
        if cur.fetchone()[0] and os.environ.get("SSC_RELATIVE_PATH_CUTOVER") != "1":
            raise RuntimeError("Schedule the storage maintenance window and run SSC_RELATIVE_PATH_CUTOVER=1 alembic upgrade head")
        cur.execute("LOCK TABLE image_study, image_series, image_study_labelled, image_series_labelled, series_cache_state IN ACCESS EXCLUSIVE MODE")
        failures = {k: v for k, v in check(cur, DICOM_DATA_ROOT, ARCHIVE_VOLUMES).items() if v}
        if failures:
            raise RuntimeError(f"Relative path preflight failed: {failures}")

        cur.execute("ALTER TABLE image_study ADD COLUMN archive_volume text")
        cur.execute("ALTER TABLE image_study_labelled ADD COLUMN archive_volume text")
        for volume in ARCHIVE_VOLUMES.values():
            prefix = str(volume.root).rstrip("/") + "/"
            cur.execute("""
                UPDATE image_study st SET archive_volume=%s
                WHERE EXISTS (SELECT FROM image_series s WHERE s.studyinstanceuid=st.studyinstanceuid
                              AND starts_with(s.dicom_archive_path,%s))
            """, (volume.name, prefix))
        cur.execute("""
            UPDATE image_study_labelled m SET archive_volume=st.archive_volume
            FROM image_study st WHERE st.studyinstanceuid=m.studyinstanceuid
        """)
        cur.execute("ALTER TABLE series_cache_state DROP COLUMN cache_path")
        for table, columns in PATH_COLUMNS.items():
            if table == "series_cache_state":
                continue
            t = sql.Identifier(table)
            for old_name in columns:
                old = sql.Identifier(old_name)
                col = sql.Identifier(old_name.replace("_path", "_relpath"))
                cur.execute(sql.SQL("ALTER TABLE {} RENAME COLUMN {} TO {}").format(t, old, col))
                prefixes = ([v.root for v in ARCHIVE_VOLUMES.values()]
                            if old_name == "dicom_archive_path" else [DICOM_DATA_ROOT])
                cur.execute(sql.SQL("""
                    UPDATE {t} SET {c}=(
                        SELECT substring({c} FROM length(prefix)+1) FROM unnest(%s::text[]) prefix
                        WHERE starts_with({c},prefix)
                    ) WHERE {c} IS NOT NULL
                """).format(t=t, c=col), ([str(p).rstrip("/") + "/" for p in prefixes],))
                cur.execute(sql.SQL("""
                    ALTER TABLE {t} ADD CHECK ({c} !~ '(^|/)([.]{{1,2}}|)(/|$)')
                """).format(t=t, c=col))
        cur.execute("""
            CREATE VIEW resolved_image_series AS SELECT s.*, st.archive_volume,
                current_setting('ssc.loose_root') || '/' || s.dicom_dir_relpath AS dicom_dir_path,
                current_setting('ssc.loose_root') || '/' || s.nifti_relpath AS nifti_path,
                (current_setting('ssc.archive_roots')::jsonb ->> st.archive_volume)
                    || '/' || s.dicom_archive_relpath AS dicom_archive_path
            FROM image_series s LEFT JOIN image_study st USING (studyinstanceuid)
        """)
        cur.execute("""
            CREATE VIEW resolved_image_study AS SELECT st.studyinstanceuid, st.patient_id, st.patient_key,
                        current_setting('ssc.loose_root') || '/' || st.study_relpath AS study_path
            FROM image_study st
        """)


def downgrade():
    raise RuntimeError("Restore the pre-cutover database backup with the previous application release.")
