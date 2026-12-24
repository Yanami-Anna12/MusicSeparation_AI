#!/usr/bin/env python
"""Download and verify the BS-RoFormer checkpoint used by this project.

The model is fetched directly from the public sources, written to a temporary
file first, and only moved into place after its SHA-256 digest has been checked.
The original audio in ``input/`` is never touched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL_DIR = PROJECT_ROOT / "models"
MODEL_FILENAME = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
CONFIG_FILENAME = "model_bs_roformer_ep_317_sdr_12.9755.yaml"

FILES = [
    {
        "filename": MODEL_FILENAME,
        "url": (
            "https://github.com/TRvlvr/model_repo/releases/download/"
            "all_public_uvr_models/model_bs_roformer_ep_317_sdr_12.9755.ckpt"
        ),
        "sha256": "5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa",
        "size_bytes": 639331213,
        "description": "BS-RoFormer-ViperX-1297 checkpoint",
    },
    {
        "filename": CONFIG_FILENAME,
        "url": (
            "https://github.com/nomadkaraoke/python-audio-separator/releases/"
            "download/model-configs/model_bs_roformer_ep_317_sdr_12.9755.yaml"
        ),
        "sha256": "2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f",
        "size_bytes": 2273,
        "description": "BS-RoFormer inference configuration",
    },
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_with_retries(
    url: str, target: Path, expected_size: int, attempts: int = 12
) -> None:
    """Download to a .part file with HTTP Range resume and bounded retries."""
    part = target.with_suffix(target.suffix + ".part")
    headers = {"User-Agent": "MusicSeparation_AI/1.0 (BS-RoFormer setup)"}
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        existing = part.stat().st_size if part.exists() else 0
        if existing > expected_size:
            part.unlink()
            existing = 0
        if existing == expected_size:
            os.replace(part, target)
            return

        request_headers = dict(headers)
        if existing:
            request_headers["Range"] = f"bytes={existing}-"
            print(
                f"Downloading (attempt {attempt}/{attempts}, resuming at "
                f"{existing / 1024 / 1024:,.1f} MiB): {url}",
                flush=True,
            )
        else:
            print(f"Downloading (attempt {attempt}/{attempts}): {url}", flush=True)
        try:
            with requests.get(
                url,
                stream=True,
                timeout=(30, 60),
                headers=request_headers,
                allow_redirects=True,
            ) as response:
                if response.status_code == 416 and existing == expected_size:
                    os.replace(part, target)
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
                last_bucket = -1
                with part.open(mode) as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        received += len(chunk)
                        pct = min(100, int(received * 100 / expected_size))
                        elapsed = max(time.monotonic() - started, 1e-6)
                        speed_mib = (received - existing) / elapsed / (1024 * 1024)
                        bucket = pct // 5
                        if bucket != last_bucket:
                            print(
                                f"  {pct:3d}%  {received / 1024 / 1024:,.1f} MiB"
                                f" / {expected_size / 1024 / 1024:,.1f} MiB"
                                f"  ({speed_mib:.1f} MiB/s)",
                                flush=True,
                            )
                            last_bucket = bucket

            actual_size = part.stat().st_size if part.exists() else 0
            if actual_size == expected_size:
                os.replace(part, target)
                return
            raise RuntimeError(
                f"Connection ended at {actual_size:,} of {expected_size:,} bytes; resuming."
            )
        except Exception as exc:  # noqa: BLE001 - report the real network error
            last_error = exc
            kept = part.stat().st_size if part.exists() else 0
            print(
                f"  download attempt failed ({type(exc).__name__}: {exc}); "
                f"{kept:,} bytes kept for resume",
                flush=True,
            )
            if attempt < attempts:
                time.sleep(min(3 * attempt, 15))

    raise RuntimeError(
        f"Could not download {url} after {attempts} attempts (last error: {last_error})"
    ) from last_error


def main() -> int:
    parser = argparse.ArgumentParser(description="Download/verify the BS-RoFormer model")
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR)
    args = parser.parse_args()
    model_dir = args.model_dir.resolve()
    model_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 72)
    print("BS-RoFormer model download / verification")
    print(f"Project : {PROJECT_ROOT}")
    print(f"Models  : {model_dir}")
    print(f"Started : {datetime.now().astimezone().isoformat(timespec='seconds')}")
    print("=" * 72)

    records: list[dict] = []
    for spec in FILES:
        target = model_dir / spec["filename"]
        if target.exists():
            size = target.stat().st_size
            actual = sha256_file(target)
            if size != spec["size_bytes"] or actual.lower() != spec["sha256"].lower():
                raise RuntimeError(
                    f"Existing file has an unexpected size/SHA-256 and will not be overwritten: {target}\n"
                    f"  expected size: {spec['size_bytes']:,}\n  actual size  : {size:,}\n"
                    f"  expected hash: {spec['sha256']}\n  actual hash  : {actual}\n"
                    "Move the file aside manually, then rerun this script."
                )
            status = "already present, hash verified"
            print(f"[SKIP] {spec['filename']} ({size:,} bytes) - {status}", flush=True)
        else:
            download_with_retries(spec["url"], target, spec["size_bytes"])
            size = target.stat().st_size
            actual = sha256_file(target)
            if size != spec["size_bytes"]:
                raise RuntimeError(
                    f"Unexpected size after download for {target.name}: "
                    f"{size:,} (expected {spec['size_bytes']:,})"
                )
            if actual.lower() != spec["sha256"].lower():
                raise RuntimeError(
                    f"SHA-256 mismatch after download for {target.name}\n"
                    f"  expected: {spec['sha256']}\n  actual  : {actual}"
                )
            status = "downloaded, hash verified"
            print(f"[OK]   {spec['filename']} ({size:,} bytes) - {status}", flush=True)

        records.append(
            {
                "filename": spec["filename"],
                "description": spec["description"],
                "source_url": spec["url"],
                "size_bytes": size,
                "expected_size_bytes": spec["size_bytes"],
                "sha256": spec["sha256"],
                "status": status,
            }
        )

    # Parse the configuration so that an unusable YAML is caught immediately.
    config_path = model_dir / CONFIG_FILENAME
    with config_path.open("r", encoding="utf-8") as config_handle:
        config = yaml.load(config_handle, Loader=yaml.FullLoader)
    required = {"audio", "model", "inference"}
    missing = sorted(required - set(config))
    if missing:
        raise RuntimeError(f"Model YAML is missing required sections: {missing}")
    print(
        "Config parsed: "
        f"dim={config.get('model', {}).get('dim')}, "
        f"depth={config.get('model', {}).get('depth')}, "
        f"sample_rate={config.get('audio', {}).get('sample_rate')}, "
        f"target={config.get('training', {}).get('target_instrument')!r}"
    )

    manifest = {
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_name": "BS-RoFormer-ViperX-1297",
        "model_filename": MODEL_FILENAME,
        "config_filename": CONFIG_FILENAME,
        "attribution": (
            "Model by ViperX, distributed through the UVR public model repository; "
            "inference configuration distributed by the audio-separator project."
        ),
        "license_note": (
            "No explicit license was included with the checkpoint. Use is subject to "
            "the original publisher's terms; this project is for personal/research use."
        ),
        "files": records,
    }
    manifest_path = model_dir / "model_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Manifest: {manifest_path}")
    print("MODEL_READY=1")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted by user", file=sys.stderr)
        raise SystemExit(130)
