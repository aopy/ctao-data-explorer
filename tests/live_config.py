"""Public, independently provisioned expectations for the live download."""

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def load_settings():
    for name in ("FRONTEND_URL", "TEST_USER", "TEST_PASSWORD", "LIVE_DOWNLOAD_FIXTURE"):
        if not os.environ.get(name):
            raise ValueError(f"{name} is required")
    settings = json.loads(Path(os.environ["LIVE_DOWNLOAD_FIXTURE"]).read_text())
    required = (
        "obscore_table",
        "obs_id",
        "target_name",
        "lfn",
        "storage_url",
        "filename",
        "size_bytes",
        "sha256",
    )
    for name in required:
        if name not in settings or settings[name] in (None, ""):
            raise ValueError(f"Download fixture requires {name}")
    settings["obs_id"] = str(settings["obs_id"])
    settings["frontend_url"] = os.environ["FRONTEND_URL"].rstrip("/")
    settings["iam_issuer"] = os.getenv("LIVE_IAM_ISSUER", "https://majestix-vm15.zeuthen.desy.de/")
    for name in ("frontend_url", "iam_issuer", "storage_url"):
        parsed = urlsplit(settings[name])
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.hostname in ("localhost", "127.0.0.1", "::1")
        ):
            raise ValueError(f"{name} must be a remote URL without credentials/query/fragment")
    if type(settings["size_bytes"]) is not int or settings["size_bytes"] <= 0:
        raise ValueError("size_bytes must be a positive integer")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", settings["sha256"]):
        raise ValueError("sha256 must contain 64 hexadecimal characters")
    if not settings["lfn"].startswith("lfn:/"):
        raise ValueError("lfn must start with lfn:/")
    if Path(settings["filename"]).name != settings["filename"]:
        raise ValueError("filename must be a basename")
    return settings
