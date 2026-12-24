#!/usr/bin/env python
"""Download and fully verify the two Phase 02 htdemucs_6s model files.

Only the two model files are downloaded from the network.  The existing
audio-separator catalog is copied from Phase 01 so the package does not fetch
an additional catalog while loading the model.  Existing Phase 01 files are
never modified.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "models" / "phase02_demucs"
PHASE01_CATALOG = ROOT / "models" / "download_checks.json"
MODEL_KEY = "Demucs v4: htdemucs_6s"

FILES = [
    {
        "filename": "5c90dfd2-34c22ccb.th",
        "url": "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th",
        "size": 54_996_327,
        "sha256": "34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd",
    },
    {
        "filename": "htdemucs_6s.yaml",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/htdemucs_6s.yaml",
        "size": 21,
        "sha256": "207405151270af8fd81c2373c25d27950916682ac91dca7884a11ce13dad6f58",
    },
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_with_resume(url: str, part: Path, expected_size: int, attempts: int = 12) -> None:
    headers = {"User-Agent": "MusicSeparation_AI-Phase02.2/1.0"}
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        existing = part.stat().st_size if part.exists() else 0
        if existing > expected_size:
            part.unlink()
            existing = 0
        if existing == expected_size:
            return
        request_headers = dict(headers)
        if existing:
            request_headers["Range"] = f"bytes={existing}-"
            print(f"Downloading (attempt {attempt}/{attempts}, resume at {existing:,} bytes): {url}", flush=True)
        else:
            print(f"Downloading (attempt {attempt}/{attempts}): {url}", flush=True)
        try:
            with requests.get(url, stream=True, timeout=(30, 60), headers=request_headers) as response:
                if response.status_code == 416 and existing == expected_size:
                    return
                if response.status_code == 206 and existing:
                    mode = "ab"
                elif response.status_code == 200:
                    mode = "wb"
                    existing = 0
                else:
                    response.raise_for_status()
                    raise RuntimeError(f"Unexpected HTTP status {response.status_code}")
                received = existing
                started = time.monotonic()
                next_report = 0
                with part.open(mode) as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        received += len(chunk)
                        pct = min(100, int(received * 100 / expected_size))
                        if pct >= next_report:
                            elapsed = max(time.monotonic() - started, 1e-6)
                            speed = (received - existing) / elapsed / (1024 * 1024)
                            print(f"  {pct:3d}%  {received:,}/{expected_size:,} bytes  ({speed:.2f} MiB/s)", flush=True)
                            next_report = pct + 10
            if part.exists() and part.stat().st_size == expected_size:
                return
            actual = part.stat().st_size if part.exists() else 0
            raise RuntimeError(f"Connection ended at {actual:,} of {expected_size:,} bytes; will resume")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            kept = part.stat().st_size if part.exists() else 0
            print(f"  attempt failed: {type(exc).__name__}: {exc}; {kept:,} bytes kept", flush=True)
            if attempt < attempts:
                time.sleep(min(2 * attempt, 10))
    raise RuntimeError(f"Could not download {url}: {last_error}")


def prepare_catalog() -> dict:
    if not PHASE01_CATALOG.is_file():
        raise RuntimeError(f"Phase 01 download catalog not found: {PHASE01_CATALOG}")
    source_data = json.loads(PHASE01_CATALOG.read_text(encoding="utf-8"))
    entry = source_data.get("demucs_download_list", {}).get(MODEL_KEY)
    if not entry:
        raise RuntimeError(f"Catalog does not contain {MODEL_KEY!r}")
    if set(entry) != {"5c90dfd2-34c22ccb.th", "htdemucs_6s.yaml"}:
        raise RuntimeError(f"Unexpected model file set for {MODEL_KEY!r}: {sorted(entry)}")
    target = MODEL_DIR / "download_checks.json"
    copied = False
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PHASE01_CATALOG, target)
        copied = True
    target_data = json.loads(target.read_text(encoding="utf-8"))
    if not target_data.get("demucs_download_list", {}).get(MODEL_KEY):
        raise RuntimeError("Phase 02 catalog copy is missing the htdemucs_6s entry")
    return {
        "source": str(PHASE01_CATALOG),
        "target": str(target),
        "copied_from_phase01": copied,
        "sha256": sha256_file(target),
        "catalog_version": target_data.get("current_version"),
        "note": "Catalog metadata was copied locally, not downloaded.",
    }


def main() -> int:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 78)
    print("Phase 02.2 model preparation: htdemucs_6s")
    print(f"Model directory: {MODEL_DIR}")
    print(f"Started: {datetime.now().astimezone().isoformat(timespec='seconds')}")
    print("=" * 78)

    catalog = prepare_catalog()
    print(f"[OK] audio-separator catalog ready (copied={catalog['copied_from_phase01']}; not downloaded)")

    records = []
    for spec in FILES:
        target = MODEL_DIR / spec["filename"]
        part = target.with_name(target.name + ".part")
        status: str
        if target.exists():
            actual_size = target.stat().st_size
            actual_hash = sha256_file(target)
            if actual_size != spec["size"] or actual_hash.lower() != spec["sha256"].lower():
                raise RuntimeError(
                    f"Existing file failed verification and will not be overwritten: {target}\n"
                    f"  expected size {spec['size']:,}, sha256 {spec['sha256']}\n"
                    f"  actual size   {actual_size:,}, sha256 {actual_hash}"
                )
            status = "already present; verified"
            print(f"[SKIP] {target.name}: {actual_size:,} bytes, SHA-256 OK", flush=True)
        else:
            # If a complete .part exists from an interrupted run, verify it before use.
            if part.exists() and part.stat().st_size == spec["size"]:
                if sha256_file(part).lower() == spec["sha256"].lower():
                    os.replace(part, target)
                else:
                    part.unlink()
            if not target.exists():
                download_with_resume(spec["url"], part, spec["size"])
                actual_size = part.stat().st_size
                actual_hash = sha256_file(part)
                if actual_size != spec["size"] or actual_hash.lower() != spec["sha256"].lower():
                    part.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"SHA-256/size verification failed for {spec['filename']}:\n"
                        f"  expected size {spec['size']:,}, sha256 {spec['sha256']}\n"
                        f"  actual size   {actual_size:,}, sha256 {actual_hash}\n"
                        "The file was not moved into place and the model must not be loaded."
                    )
                os.replace(part, target)
            actual_size = target.stat().st_size
            actual_hash = sha256_file(target)
            if actual_size != spec["size"] or actual_hash.lower() != spec["sha256"].lower():
                raise RuntimeError(f"Post-move verification failed for {target}")
            status = "downloaded; fully verified"
            print(f"[OK] {target.name}: {actual_size:,} bytes, SHA-256 OK", flush=True)

        records.append(
            {
                "filename": spec["filename"],
                "url": spec["url"],
                "expected_size": spec["size"],
                "actual_size": actual_size,
                "expected_sha256": spec["sha256"],
                "actual_sha256": actual_hash,
                "status": status,
            }
        )

    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_key": MODEL_KEY,
        "model_dir": str(MODEL_DIR),
        "catalog": catalog,
        "files": records,
        "total_bytes": sum(record["actual_size"] for record in records),
        "network_downloads": [record["filename"] for record in records if not record["status"].startswith("already")],
        "notes": [
            "Only the two htdemucs_6s files are downloaded from the network.",
            "download_checks.json is copied from the existing Phase 01 model directory as required catalog metadata.",
            "No Phase 01 model, script, output, input audio, or requirements file is modified.",
        ],
    }
    manifest_path = MODEL_DIR / "download_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=" * 78)
    print(f"MANIFEST={manifest_path}")
    print("MODEL_FILES_VERIFIED=1")
    print(f"TOTAL_BYTES={manifest['total_bytes']}")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"DOWNLOAD_OR_VERIFICATION_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
