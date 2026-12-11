"""Run with Playwright and Chrome against a workspace created by prepare.py."""
import secrets
import sys
from pathlib import Path

import bcrypt
import psycopg2
from dotenv import dotenv_values
from playwright.sync_api import sync_playwright

stage = Path(sys.argv[1]).resolve()
if stage.parent != Path("/tmp") or not stage.name.startswith("ssc-rehearsal-"):
    raise ValueError("Expected a private /tmp/ssc-rehearsal-* workspace")
settings = dotenv_values(stage / "stanford-stroke-pacs/.env")
secret = secrets.token_hex(24)
hashed = bcrypt.hashpw(secret.encode(), bcrypt.gensalt()).decode()
with psycopg2.connect(host="127.0.0.1", port=15432, dbname="stanford-stroke",
                      user="postgres", password=settings["DB_PASSWORD"]) as conn, conn.cursor() as cur:
    cur.execute("SELECT studyinstanceuid FROM image_study WHERE patient_id = 'REHEARSAL' "
                "ORDER BY studyinstanceuid LIMIT 1")
    study = cur.fetchone()[0]
    for username, grants in [("smoke-denied", []), ("smoke-reviewer", ["Rehearsal"])]:
        cur.execute("INSERT INTO users (username, password_hash, allowed_datasets) VALUES (%s,%s,%s) "
                    "ON CONFLICT (username) DO UPDATE SET password_hash=EXCLUDED.password_hash, "
                    "allowed_datasets=EXCLUDED.allowed_datasets", (username, hashed, grants))

base = "http://127.0.0.1:18043"
with sync_playwright() as driver:
    ctx = driver.chromium.launch_persistent_context(
        str(stage / "chrome-smoke"), channel="chrome", headless=True,
        args=["--enable-unsafe-swiftshader", "--use-angle=swiftshader"],
    )
    for username, status in [("smoke-denied", 403), ("smoke-reviewer", 200)]:
        login = ctx.request.post(base + "/api/login", data={"username": username, "password": secret})
        assert login.ok, login.status
        assert ctx.request.get(f"{base}/dicom-web/studies/{study}/series").status == status

    page = ctx.new_page()
    page.goto(f"{base}/ohif/viewer?StudyInstanceUIDs={study}", wait_until="domcontentloaded")
    panes = "window.cornerstone?.getRenderingEngines()?.[0]?.getViewports()"
    page.wait_for_function(panes + "?.[0]?.getImageData()?.imageData")
    index = panes + "[0].getCurrentImageIdIndex()"
    before = page.evaluate(index)
    page.locator(".viewport-element canvas").first.click()
    for key in ("ArrowUp", "ArrowDown"):
        page.keyboard.press(key)
        page.wait_for_timeout(800)
        if page.evaluate(index) != before:
            break
    assert abs(page.evaluate(index) - before) == 1, "Expected a single slice step"
    page.keyboard.press("d")
    page.wait_for_function(panes + ".length >= 3")
    page.keyboard.press("m")
    page.wait_for_function(panes + ".some(v => v.getSlabThickness?.() >= 1.25)")
    ctx.close()
    print("Passed dataset grants, CT rendering, slice navigation, MPR and MIP")
