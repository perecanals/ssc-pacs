import pytest

from imaging_paths import relative_imaging_path, resolve_imaging_path


@pytest.mark.parametrize("tail", ["", ".", "..", "/absolute", "a//b", "a/../b", "a/./b", "a/"])
def test_unsafe_tail(tmp_path, tail):
    with pytest.raises(ValueError):
        resolve_imaging_path(tmp_path, tail)


def test_roundtrip_and_containment(tmp_path):
    root = tmp_path / "images"
    root.mkdir()
    tail = "old owner/SCÁN_100%/1.2.3/DICOM.tar.zst"
    assert relative_imaging_path(root, str(root / tail)) == tail
    assert resolve_imaging_path(root, tail) == root / tail
    (root / "outside").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        resolve_imaging_path(root, "outside/file")
    assert relative_imaging_path(root, "") is None
