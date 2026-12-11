"""Create a private rehearsal workspace from tracked sources, with fresh credentials."""
import json
import secrets
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
repo = here.parents[1]
for port in (15432, 18042, 18043):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))
stage = Path(tempfile.mkdtemp(prefix="ssc-rehearsal-"))
stack = stage / "stanford-stroke-pacs"
with tempfile.TemporaryFile() as archive:
    subprocess.run(["git", "archive", "HEAD", "stanford-stroke-pacs"],
                   cwd=repo, stdout=archive, check=True)
    archive.seek(0)
    subprocess.run(["tar", "-xf", "-", "-C", stage], stdin=archive, check=True)
shutil.copyfile(here / "compose.yaml", stage / "compose.yaml")
shutil.copytree(repo / "stanford-stroke-pacs/web-app/dist", stack / "web-app/dist",
                dirs_exist_ok=True)
(stage / "init.sql").write_text("CREATE DATABASE orthanc_db;\n")
(stage / "loose").mkdir()
cold = stage / "archive"
cold.mkdir()
(cold / ".ssc-volume").write_text(json.dumps({"name": "stage"}))
(stack / "config.toml").write_text(f"""[storage]
mode = "cold_path_cache"
dicom_data_root = "{stage}/loose"
default_archive_volume = "stage"
warming_disk_min_free_bytes = 104857600
[storage.archive_volumes.stage]
root = "{cold}"
[web-app]
port = 18043
cookie_secure = false
login_rate_limit_per_5min = 120
""")
db_password = secrets.token_hex(32)
orthanc_password = secrets.token_hex(32)
(stack / "orthanc_users.json").write_text(json.dumps({
    "RegisteredUsers": {"rehearsal": orthanc_password}
}))
(stack / ".env").write_text(f"""DB_NAME=stanford-stroke
DB_USER=postgres
DB_PASSWORD={db_password}
DB_HOST=127.0.0.1
DB_PORT=15432
PG_ORTHANC_DB=orthanc_db
PG_ORTHANC_USER=postgres
PG_ORTHANC_PASSWORD={db_password}
ORTHANC_URL=http://127.0.0.1:18042
ORTHANC_ADMIN_USER=rehearsal
ORTHANC_ADMIN_PASSWORD={orthanc_password}
JWT_SECRET={secrets.token_hex(48)}
""")
(stack / ".env").chmod(0o600)
print(stage)
