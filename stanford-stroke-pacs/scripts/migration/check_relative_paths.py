#!/usr/bin/env python3
"""Read-only preflight for converting the research database to relative paths."""

import sys
from pathlib import Path

from psycopg2 import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "web-app"))


from config import ARCHIVE_VOLUMES, DICOM_DATA_ROOT

PATH_COLUMNS = {
    "image_study": ("study_path",),
    "image_series": ("dicom_dir_path", "dicom_archive_path", "nifti_path"),
    "image_study_labelled": ("study_path",),
    "image_series_labelled": ("dicom_dir_path", "dicom_archive_path", "nifti_path"),
    "series_cache_state": ("cache_path",),
}


def check(cur, loose_root, volumes):
    """Return aggregate counts only. A nonzero count requires investigation."""
    counts = {}
    archives = [str(volume.root).rstrip("/") + "/" for volume in volumes.values()]
    loose = [str(loose_root).rstrip("/") + "/"]
    for table, columns in PATH_COLUMNS.items():
        for column in columns:
            roots = archives if column == "dicom_archive_path" else loose
            cur.execute(sql.SQL("""
                SELECT count(*) FROM {table}
                WHERE nullif({column}, '') IS NOT NULL AND NOT EXISTS (
                    SELECT FROM unnest(%s::text[]) prefix
                    WHERE starts_with({column}, prefix)
                      AND substring({column} FROM length(prefix)+1) !~ '(^|/)([.]{{1,2}}|)(/|$)'
                )
            """).format(table=sql.Identifier(table), column=sql.Identifier(column)), (roots,))
            counts[f"{table}.{column} invalid prefix or suffix"] = cur.fetchone()[0]
    cur.execute("""
        SELECT count(*) FROM (
            SELECT studyinstanceuid FROM image_series
            JOIN unnest(%s::text[]) prefix ON starts_with(dicom_archive_path,prefix)
            GROUP BY studyinstanceuid HAVING count(DISTINCT prefix)>1
        ) split
    """, (archives,))
    counts["studies spanning volumes"] = cur.fetchone()[0]
    cur.execute("""
        SELECT count(*) FROM series_cache_state c LEFT JOIN image_series s USING(seriesinstanceuid)
        WHERE nullif(c.cache_path,'') IS NOT NULL AND c.cache_path IS DISTINCT FROM s.dicom_dir_path
    """)
    counts["cache locations different from series directory"] = cur.fetchone()[0]
    for table, key in (("image_series", "seriesinstanceuid"), ("image_study", "studyinstanceuid")):
        fields = PATH_COLUMNS[table]
        diffs = sql.SQL(" OR ").join(
            sql.SQL("nullif(m.{c}, '') IS DISTINCT FROM nullif(b.{c}, '')").format(c=sql.Identifier(c))
            for c in fields
        )
        cur.execute(sql.SQL("SELECT count(*) FROM {mirror} m LEFT JOIN {base} b USING ({key}) WHERE {diffs}")
                    .format(mirror=sql.Identifier(table + "_labelled"), base=sql.Identifier(table),
                            key=sql.Identifier(key), diffs=diffs))
        counts[f"{table} mirror path differences"] = cur.fetchone()[0]
        new_columns = [c.replace("_path", "_relpath") for c in fields]
        if table == "image_study":
            new_columns.append("archive_volume")
        cur.execute("""
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema='public' AND table_name=ANY(%s) AND column_name=ANY(%s)
        """, ([table, table + "_labelled"], new_columns))
        counts[f"{table} new column collisions"] = cur.fetchone()[0]
    cur.execute("""
        SELECT count(*) FROM image_series s LEFT JOIN image_study st USING (studyinstanceuid)
        WHERE nullif(s.dicom_archive_path,'') IS NOT NULL AND st.studyinstanceuid IS NULL
    """)
    counts["archived series without study"] = cur.fetchone()[0]
    return counts


def main():
    from db import get_conn

    conn = get_conn()
    try:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cur:
            counts = check(cur, DICOM_DATA_ROOT, ARCHIVE_VOLUMES)
        for name, count in counts.items():
            print(f"{name}: {count}")
        return int(any(counts.values()))
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
