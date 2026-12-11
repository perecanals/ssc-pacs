"""Apply the selected cohort to every physical research table in a query."""

from pglast import ast, parse_sql
from pglast.stream import RawStream

from data_exports.policy import TABLES, VISIBILITY_VIEW

# Existing saved reports and exported manifests use host paths. Project those
# names at query time while direct SQL clients use the portable mirror columns.
HOST_PATHS = {
    "image_study_labelled": ("study_path",),
    "image_series_labelled": ("dicom_dir_path", "nifti_path", "dicom_archive_path"),
}


def needs_host_paths(source):
    return any(table in source for table in HOST_PATHS) and (
        "*" in source or any(name in source for names in HOST_PATHS.values() for name in names)
    )


def scoped_table(table, dataset_literal=None, allowed_literal=None, host_paths=False):
    """dataset_literal must be produced by the reader cursor's mogrify."""
    if table not in TABLES:
        raise ValueError("Choose an available research table")
    checks = []
    if dataset_literal is not None:
        checks.append(f"data_exports_patient.dataset = {dataset_literal}")
    if allowed_literal is not None:
        checks.append(f"data_exports_patient.dataset = ANY({allowed_literal}::text[])")
    condition = " AND ".join(checks) or "TRUE"
    # A patient row is its own enrollment; a study (and its series) is in the
    # cohort when an enrollment that sees it — owner or member, Alembic 0028 —
    # is.
    visible = (
        "public.study_visibility AS data_exports_visible "
        "JOIN ONLY public.patient AS data_exports_patient "
        "ON data_exports_patient.patient_key = data_exports_visible.patient_key"
    )
    if table == "patient_labelled":
        source = "ONLY public.patient AS data_exports_patient"
        link = "data_exports_patient.patient_key = data_exports_row.patient_key"
    elif table in ("image_study_labelled", "image_series_labelled"):
        source = visible
        link = "data_exports_visible.studyinstanceuid = data_exports_row.studyinstanceuid"
    else:
        source = (
            f"ONLY public.image_series_labelled AS data_exports_series JOIN {visible} "
            "ON data_exports_visible.studyinstanceuid = data_exports_series.studyinstanceuid"
        )
        link = "data_exports_series.seriesinstanceuid = data_exports_row.seriesinstanceuid"
    predicate = f"EXISTS (SELECT 1 FROM {source} WHERE {link} AND {condition})"
    fields = ["data_exports_row.*"]
    join = ""
    for name in (HOST_PATHS.get(table, ()) if host_paths else ()):
        root = "current_setting('ssc.loose_root')"
        if name == "dicom_archive_path":
            join = (" LEFT JOIN ONLY public.image_study_labelled AS path_study "
                    "ON path_study.studyinstanceuid=data_exports_row.studyinstanceuid")
            root = "(current_setting('ssc.archive_roots')::jsonb ->> path_study.archive_volume)"
        relpath = name.replace("_path", "_relpath")
        fields.append(f"{root} || '/' || data_exports_row.{relpath} AS {name}")
    where = f" WHERE {predicate}" if checks else ""
    return f"SELECT {', '.join(fields)} FROM ONLY public.{table} AS data_exports_row{join}{where}"



def apply_dataset_scope(source, dataset_literal=None, allowed_literal=None):
    """Rewrite already validated SQL, including joins, CTE bodies and subqueries.

    Validated physical references are public-qualified; CTE references are not.
    Do not revisit generated subqueries, whose joins are fixed module-owned SQL.
    """

    host_paths = needs_host_paths(source)

    def rewrite(node):
        if isinstance(node, tuple):
            return tuple(rewrite(child) for child in node)
        if not isinstance(node, ast.Node):
            return node
        if (
            isinstance(node, ast.RangeVar)
            and node.schemaname == "public"
            and node.relname != VISIBILITY_VIEW  # builder join SQL; validate_sql rejects it
        ):
            return ast.RangeSubselect(
                subquery=parse_sql(scoped_table(node.relname, dataset_literal, allowed_literal, host_paths))[0].stmt,
                alias=node.alias or ast.Alias(aliasname=node.relname),
            )
        if isinstance(node, ast.ColumnRef) and len(node.fields) >= 3:
            first, second = node.fields[:2]
            if (
                isinstance(first, ast.String)
                and first.sval == "public"
                and isinstance(second, ast.String)
                and second.sval in TABLES
            ):
                node.fields = node.fields[1:]
        for field in node:
            setattr(node, field, rewrite(getattr(node, field)))
        return node

    return RawStream()(rewrite(parse_sql(source)))
