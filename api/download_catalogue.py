"""Resolve owned basket observations from authoritative, operator-configured TAP."""

import re

import numpy as np
from fastapi import HTTPException

from api.config import get_api_settings
from api.tap import Tap, _tap_results_overflowed


def text(value):
    if value is None or np.ma.is_masked(value):
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


def load_files(obs_ids):
    settings = get_api_settings()
    table_name = settings.DEFAULT_OBSCORE_TABLE
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", table_name):
        raise HTTPException(503, "Invalid catalogue configuration")
    tap = Tap(settings.DEFAULT_TAP_URL)
    tap.connect(timeout=30)
    files = []
    ids = list(dict.fromkeys(obs_ids))
    # Batching bounds ADQL length, not the number of files in a download.
    for offset in range(0, len(ids), 100):
        batch = ids[offset : offset + 100]
        literals = ",".join("'" + item.replace("'", "''") + "'" for item in batch)
        error, result = tap.query(f"SELECT * FROM {table_name} WHERE obs_id IN ({literals})")
        if error or result is None or _tap_results_overflowed(result):
            raise HTTPException(503, "Download catalogue unavailable or truncated")
        found = set()
        for row in result.to_table():
            values = {name.lower(): text(row[name]) for name in row.colnames}
            obs_id = values.get("obs_id")
            if obs_id not in batch:
                continue
            found.add(obs_id)
            # ObsCore access_estsize is an estimate in kilobytes, NOT an exact
            # byte length. Only explicit byte metadata may drive integrity checks.
            size = values.get("size_bytes")
            size = int(size) if size and size.isdecimal() else None
            checksum = None
            raw = values.get("checksum") or values.get("access_checksum") or ""
            algorithm, _, digest = raw.partition(":")
            lengths = {"sha256": 64, "sha512": 128, "sha1": 40, "md5": 32, "adler32": 8}
            if algorithm in lengths and re.fullmatch(
                "[a-fA-F0-9]{" + str(lengths[algorithm]) + "}", digest
            ):
                checksum = {"algorithm": algorithm, "value": digest.lower()}
            files.append(
                {
                    "obs_id": obs_id,
                    "lfn": values.get("lfn"),
                    "access_url": values.get("access_url"),
                    "size_bytes": size,
                    "checksum": checksum,
                }
            )
        files.extend({"obs_id": item} for item in batch if item not in found)
    return files
