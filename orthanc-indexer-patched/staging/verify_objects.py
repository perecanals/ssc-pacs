"""Compare synthetic instance bytes before and after a staged migration or rollback."""
import hashlib
import json
import sys
from pathlib import Path

import requests
from dotenv import dotenv_values

stage = Path(sys.argv[1]).resolve()
if stage.parent != Path("/tmp") or not stage.name.startswith("ssc-rehearsal-"):
    raise ValueError("Expected a private rehearsal workspace")
settings = dotenv_values(stage / "stanford-stroke-pacs/.env")
session = requests.Session()
session.trust_env = False
session.auth = ("rehearsal", settings["ORTHANC_ADMIN_PASSWORD"])


def get(path):
    response = session.get("http://127.0.0.1:18042" + path, timeout=15)
    response.raise_for_status()
    return response


hashes = {}
counts = {}
for series in get("/series").json():
    details = get("/series/" + series).json()
    instances = details["Instances"]
    modality = details["MainDicomTags"]["Modality"]
    counts[modality] = counts.get(modality, 0) + len(instances)
    for instance in instances:
        hashes[instance] = hashlib.sha256(get(f"/instances/{instance}/file").content).hexdigest()

assert len(get("/studies").json()) == 2
assert counts.get("CT") == 48 and counts.get("SR", 0) and counts.get("SEG", 0), counts
manifest = stage / "synthetic-digests.json"
if sys.argv[2:] == ["--record"]:
    with manifest.open("x") as output:
        json.dump(hashes, output, sort_keys=True)
elif len(sys.argv) == 2:
    assert hashes == json.loads(manifest.read_text()), "Instance inventory or contents changed"
else:
    raise SystemExit("usage: verify_objects.py STAGE [--record]")
print(get("/system").json()["Version"], counts)
