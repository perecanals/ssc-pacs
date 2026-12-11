"""Write two synthetic CT studies for the normal staging ingestion workflow."""
import sys
from pathlib import Path

import numpy as np
from pydicom.uid import generate_uid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from check_dicomweb_sequences import fixture

stage = Path(sys.argv[1]).resolve()
source = stage / "synthetic" / "REHEARSAL"
source.mkdir(parents=True, exist_ok=False)
for exam, date in enumerate(["20250101", "20250102"]):
    study = generate_uid()
    series = generate_uid()
    frame = generate_uid()
    folder = source / str(exam)
    folder.mkdir()
    for z in range(24):
        ds, _ = fixture(study, "synthetic comment")
        ds.PatientID = "REHEARSAL"
        ds.StudyDate = ds.SeriesDate = date
        ds.StudyTime = ds.SeriesTime = "120000"
        ds.StudyDescription = ds.SeriesDescription = "Synthetic CT"
        ds.SeriesInstanceUID = series
        ds.FrameOfReferenceUID = frame
        ds.InstanceNumber = z + 1
        ds.ImagePositionPatient = [0, 0, z]
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.PixelSpacing = [1, 1]
        ds.SliceThickness = ds.RescaleSlope = 1
        ds.RescaleIntercept = 0
        ds.Rows = ds.Columns = 64
        grid = np.indices((64, 64))
        ds.PixelData = ((grid[0] + grid[1] + z) % 64 * 16).astype("<u2").tobytes()
        ds.save_as(folder / f"{z}.dcm", enforce_file_format=True)
    print(date, study)
(stage / "ingest.yaml").write_text(
    f"database: stanford-stroke\nsrc_dir: {source.parent}\ndataset: Rehearsal\n"
    "import_label: rehearsal\ncleanup_loose_after_indexing: false\n"
)
