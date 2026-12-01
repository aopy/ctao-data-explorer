"""Cross-repository contract test: real service manifest -> installed CLI -> HTTPS."""

import json
import os
import subprocess
import sys

import pytest
from tests.manifest_download_fixture import manifest_download_fixture  # noqa: F401


def test_package_consumes_service_manifest(manifest_download_fixture, tmp_path):  # noqa: F811
    pytest.importorskip("sdc_download", reason="Install the sibling sdc-download package")
    fixture = manifest_download_fixture
    created = fixture.client.post("/v1/downloads", json={"basket_id": 42})
    assert created.status_code == 200
    download_id = created.json()["download_id"]
    manifest = tmp_path / "manifest.ndjson"
    manifest.write_text(fixture.client.get(f"/v1/downloads/{download_id}/manifest").text)
    assert "fixture-storage" not in manifest.read_text()
    output = tmp_path / "out"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "sdc_download.cli.main",
            str(manifest),
            "--output-dir",
            str(output),
            "--gateway",
            fixture.base,
            "--non-interactive",
            "--ca-file",
            str(fixture.cert),
        ],
        env={**os.environ, "SDC_TOKEN": "fixture-user"},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    for name, content in fixture.contents.items():
        assert (output / name).read_bytes() == content
    report = json.loads(next(output.glob("download-report-*.json")).read_text())
    assert all(row["status"] == "downloaded" for row in report["results"])
    assert all(valid for _, valid in fixture.requests)
