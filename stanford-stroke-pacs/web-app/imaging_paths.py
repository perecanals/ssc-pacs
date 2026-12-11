"""Convert between configured storage roots and portable database paths."""

import json
from pathlib import Path


def resolve_imaging_path(root: Path, relpath: str | None) -> Path | None:
    """Resolve a stored POSIX path, including paths to currently cold files."""
    if relpath is None:
        return None
    if not root.is_absolute():
        raise ValueError("Imaging root must be absolute")
    if "\x00" in relpath or any(part in ("", ".", "..") for part in relpath.split("/")):
        raise ValueError("Invalid relative imaging path")
    target = root / relpath
    resolved_root = root.resolve()
    resolved = target.resolve()
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ValueError("Resolved imaging path escapes its root")
    return target


def relative_imaging_path(root: Path, path: str | None) -> str | None:
    """Strip exactly the leading root and verify the round trip."""
    if path in (None, ""):
        return None
    prefix = str(root).rstrip("/") + "/"
    if not path.startswith(prefix):
        raise ValueError("Imaging path outside configured root")
    tail = path[len(prefix):]
    if str(resolve_imaging_path(root, tail)) != path:
        raise ValueError("Imaging path does not round trip")
    return tail


def path_options(loose_root, volumes) -> str:
    """Host-specific bindings for operational SQL views, scoped to this connection."""
    roots = json.dumps({k: str(v.root) for k, v in volumes.items()}, separators=(",", ":"))

    def escape(value):
        # libpq splits options on whitespace and uses backslash for quoting.
        return "".join("\\" + c if c.isspace() or c == "\\" else c for c in value)

    return f"-c ssc.loose_root={escape(str(loose_root))} -c ssc.archive_roots={escape(roots)}"


def resolved_series(row, loose_root):
    """Project a query row into the operational path fields used by filesystem callers."""
    from archive_volumes import get_volume

    row = dict(row)
    for col, root in (("dicom_dir", loose_root), ("dicom_archive", None)):
        key = col + "_relpath"
        if key in row:
            tail = row.pop(key)
            if tail and root is None:
                root = get_volume(row["archive_volume"]).root
            row[col + "_path"] = str(resolve_imaging_path(root, tail)) if tail else None
    return row


def database_path_options():
    from config import ARCHIVE_VOLUMES, DICOM_DATA_ROOT

    return path_options(DICOM_DATA_ROOT, ARCHIVE_VOLUMES)
