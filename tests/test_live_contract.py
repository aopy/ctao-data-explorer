import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests.live_config import load_settings


@pytest.fixture
def live_environment(monkeypatch, tmp_path):
    fixture = {
        "obscore_table": "ctao_sdc.obscore",
        "target_name": "NGC 1275",
        "obs_id": "known-id",
        "lfn": "lfn:/data/file.fits",
        "storage_url": "https://storage.example/data/file.fits",
        "filename": "file.fits",
        "size_bytes": 42,
        "sha256": "a" * 64,
    }
    path = tmp_path / "download.json"
    path.write_text(json.dumps(fixture))
    for name, value in {
        "FRONTEND_URL": "https://portal.example",
        "TEST_USER": "test-user",
        "TEST_PASSWORD": "test-password",
        "LIVE_DOWNLOAD_FIXTURE": str(path),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("LIVE_IAM_ISSUER", raising=False)
    return fixture, path


def test_valid_settings(live_environment):
    settings = load_settings()
    assert settings["obscore_table"] == "ctao_sdc.obscore"
    assert settings["iam_issuer"] == "https://majestix-vm15.zeuthen.desy.de/"
    assert "TEST_PASSWORD" not in settings


def test_numeric_obs_id_becomes_string(live_environment):
    fixture, path = live_environment
    fixture["obs_id"] = 5000000001
    path.write_text(json.dumps(fixture))
    assert load_settings()["obs_id"] == "5000000001"


def test_iam_issuer_override(live_environment, monkeypatch):
    monkeypatch.setenv("LIVE_IAM_ISSUER", "https://iam.production.example/")
    assert load_settings()["iam_issuer"] == "https://iam.production.example/"


def test_ci_and_live_selections(live_environment):
    command = [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_playwright.py",
        "--collect-only",
        "-o",
        "addopts=",
        "-q",
    ]
    collected = []
    for flags in (["-m", "prod"], ["--live", "-m", "prod or external"]):
        result = subprocess.run(command + flags, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        collected.append({line for line in result.stdout.splitlines() if line.startswith("tests/")})
    expected = {
        f"tests/test_playwright.py::{name}[chromium]"
        for name in (
            "test_login",
            "test_logout",
            "test_download_file",
            "test_download_file_without_login",
        )
    }
    live_expected = expected | {
        f"tests/test_playwright.py::{name}[chromium-live]"
        for name in (
            "test_query_by_object_name",
            "test_resolve_coordinates_by_ned",
            "test_aladin_external_services",
        )
    }
    assert collected == [expected, live_expected]


@pytest.mark.parametrize(
    "name", ["FRONTEND_URL", "TEST_USER", "TEST_PASSWORD", "LIVE_DOWNLOAD_FIXTURE"]
)
def test_required_environment(live_environment, monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(ValueError, match=f"{name} is required"):
        load_settings()


@pytest.mark.parametrize(
    "name,value",
    [
        ("storage_url", "https://localhost:9999/test-file.txt"),
        ("storage_url", "http://storage.example/file"),
        ("storage_url", "https://secret@storage.example/file"),
        ("sha256", "unknown"),
        ("size_bytes", 0),
        ("size_bytes", True),
        ("filename", "../file"),
        ("lfn", "https://storage.example/file"),
    ],
)
def test_invalid_fixture(live_environment, name, value):
    fixture, path = live_environment
    fixture[name] = value
    path.write_text(json.dumps(fixture))
    with pytest.raises(ValueError):
        load_settings()


def run_suite(*args):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_playwright.py",
            "--live",
            "-o",
            "addopts=",
            *args,
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )


def test_missing_credentials_fail_before_browser_start(live_environment, monkeypatch):
    monkeypatch.delenv("TEST_PASSWORD")
    result = run_suite()
    assert result.returncode != 0
    assert "TEST_PASSWORD is required" in result.stderr


def test_deselecting_required_scenario_fails(live_environment):
    result = run_suite("-k", "without_login")
    assert result.returncode != 0
    assert "all live scenarios" in result.stderr


def test_recording_tokens_is_rejected(live_environment):
    result = run_suite("--tracing=retain-on-failure")
    assert result.returncode != 0
    assert "--tracing must be off" in result.stderr


def test_skips_fail_and_preserve_junit(live_environment, monkeypatch, tmp_path):
    plugin = tmp_path / "skip_live_test.py"
    plugin.write_text(
        "import pytest\n"
        "def pytest_runtest_setup(item):\n"
        "    pytest.skip('injected skip to verify the live contract')\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    report = tmp_path / "report.xml"
    result = run_suite("-p", "skip_live_test", f"--junitxml={report}")
    assert result.returncode == 1
    assert "Required live scenario was skipped" in result.stdout
    assert report.exists()
    suite = ET.parse(report).find("testsuite")
    assert int(suite.get("failures")) + int(suite.get("errors")) == 7
    assert suite.get("skipped") == "0"
