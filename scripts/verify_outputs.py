#!/usr/bin/env python
"""Independently verify exported WAV stems, input integrity and GPU evidence."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

import numpy as np

from common import (
    LOGS_DIR,
    OUTPUT_DIR,
    PipelineError,
    audio_stats,
    configure_logging,
    configure_stdio,
    load_wav,
    probe_audio,
    sha256_file,
    utc_now,
    write_json_atomic,
)


def find_latest_run(output_root: Path) -> Path:
    def completed(path: Path) -> bool:
        try:
            metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            metadata.get("status") == "PASS"
            and (path / "vocals.wav").is_file()
            and (path / "instrumental.wav").is_file()
        )

    if not output_root.is_dir():
        raise PipelineError(f"No completed separation run found under {output_root}")
    latest_file = output_root / "LATEST_RUN.txt"
    if latest_file.is_file():
        candidate = Path(latest_file.read_text(encoding="utf-8").strip())
        if candidate.is_dir() and completed(candidate):
            return candidate
    candidates = sorted(
        (
            path
            for path in output_root.iterdir()
            if path.is_dir() and path.name.startswith("run_") and completed(path)
        ),
        key=lambda path: (path / "metadata.json").stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise PipelineError(f"No completed separation run found under {output_root}")
    return candidates[0]


def correlation(a: np.ndarray, b: np.ndarray) -> float:
    a = a.reshape(-1).astype(np.float64)
    b = b.reshape(-1).astype(np.float64)
    length = min(len(a), len(b))
    a = a[:length] - a[:length].mean()
    b = b[:length] - b[:length].mean()
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return 0.0 if denominator <= 1e-12 else float(np.dot(a, b) / denominator)


def verify(run_dir: Path) -> tuple[dict[str, Any], dict[str, bool]]:
    metadata_path = run_dir / "metadata.json"
    if not metadata_path.is_file():
        raise PipelineError(f"metadata.json not found in {run_dir}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    checks: dict[str, bool] = {}
    details: dict[str, Any] = {}

    checks["metadata_status_pass"] = metadata.get("status") == "PASS"
    checks["run_directory_matches"] = Path(metadata.get("run_directory", "")).resolve() == run_dir.resolve()

    input_meta = metadata.get("input", {})
    input_path = Path(input_meta.get("path", ""))
    checks["input_exists"] = input_path.is_file()
    if input_path.is_file():
        input_hash_now = sha256_file(input_path)
        details["input_sha256_now"] = input_hash_now
        checks["input_sha_unchanged_now"] = input_hash_now == input_meta.get("sha256_before")
        checks["input_sha_before_equals_after"] = input_meta.get("sha256_before") == input_meta.get("sha256_after")
        checks["input_marked_unchanged"] = bool(input_meta.get("unchanged"))
    else:
        checks["input_sha_unchanged_now"] = False
        checks["input_sha_before_equals_after"] = False
        checks["input_marked_unchanged"] = False

    gpu = metadata.get("gpu_evidence", {})
    device = gpu.get("selected_device", "cuda")
    checks["model_on_selected_device"] = device in {"cpu", "cuda"} and str(gpu.get("model_parameter_device", "")).startswith(device)
    checks["model_parameter_count_positive"] = int(gpu.get("model_parameter_count") or 0) > 0
    if device == "cuda":
        checks["cuda_reported_available"] = bool(gpu.get("cuda_available"))
        checks["cuda_peak_memory_used"] = float(gpu.get("peak_allocated_mib") or 0) > 100
        checks["torch_cuda_runtime_reported"] = bool(gpu.get("torch_cuda_runtime"))
    sampler = gpu.get("nvidia_smi_sampling", {})
    util = sampler.get("max_gpu_utilization_percent")
    details["nvidia_smi_sampling"] = {
        "max_gpu_utilization_percent": util,
        "max_gpu_memory_used_mib": sampler.get("max_gpu_memory_used_mib"),
        "python_pid_seen_in_compute_apps": sampler.get("python_pid_seen_in_compute_apps"),
        "sample_count": sampler.get("sample_count"),
        "note": "Extra observational evidence; torch device/VRAM checks are authoritative.",
    }

    outputs = metadata.get("outputs", {})
    stem_stats: dict[str, dict] = {}
    stem_data: dict[str, np.ndarray] = {}
    for stem in ("vocals", "instrumental"):
        stem_meta = outputs.get(stem)
        if not isinstance(stem_meta, dict):
            checks[f"{stem}_metadata_present"] = False
            continue
        path = Path(stem_meta.get("path", ""))
        checks[f"{stem}_file_exists"] = path.is_file()
        if not path.is_file():
            continue
        try:
            stats = audio_stats(path)
            probe = probe_audio(path)
            stats.pop("waveform", None)
            current_hash = sha256_file(path)
            data, sample_rate = load_wav(path)
            stem_data[stem] = data
            stem_stats[stem] = {
                "path": str(path),
                "size_bytes": path.stat().st_size,
                "sha256_now": current_hash,
                "probe": {key: value for key, value in probe.items() if key not in {"raw", "path"}},
                "stats": stats,
            }
            checks[f"{stem}_sha_matches_metadata"] = current_hash == stem_meta.get("sha256")
            checks[f"{stem}_wav_container"] = probe["format_name"] == "wav"
            checks[f"{stem}_pcm_codec"] = str(probe["codec_name"]).startswith("pcm_")
            checks[f"{stem}_44100_hz"] = probe["sample_rate"] == 44100
            checks[f"{stem}_stereo"] = probe["channels"] == 2
            checks[f"{stem}_finite"] = bool(stats["all_finite"])
            checks[f"{stem}_no_clipping"] = stats["clipping_samples"] == 0
            checks[f"{stem}_sample_rate_stats_ok"] = sample_rate == 44100
        except Exception as exc:  # noqa: BLE001 - record verification failure
            stem_stats[stem] = {"error": f"{type(exc).__name__}: {exc}"}
            checks[f"{stem}_readable"] = False

    source_meta = metadata.get("decoded_source", {})
    source_path = Path(source_meta.get("path", ""))
    source_duration = source_meta.get("stats", {}).get("duration_seconds")
    if not source_path.is_file():
        decoded_candidates = list(run_dir.glob("source_decoded.wav"))
        source_path = decoded_candidates[0] if decoded_candidates else source_path
    checks["decoded_source_exists"] = source_path.is_file()
    source_stats = None
    if source_path.is_file():
        try:
            source_stats = audio_stats(source_path)
        except (OSError, RuntimeError, ValueError) as exc:
            details["decoded_source_error"] = str(exc)
    checks["decoded_source_readable"] = source_stats is not None
    if source_stats:
        source_duration = source_stats["duration_seconds"]
    if source_duration:
        for stem in ("vocals", "instrumental"):
            stats = stem_stats.get(stem, {}).get("stats")
            equal_length = bool(stats and abs(float(stats["duration_seconds"]) - float(source_duration)) <= 0.05)
            checks[f"{stem}_duration_matches_source"] = equal_length

    if "vocals" in stem_data and "instrumental" in stem_data:
        voc = stem_data["vocals"]
        inst = stem_data["instrumental"]
        length = min(len(voc), len(inst))
        corr = correlation(voc[:length], inst[:length])
        details["vocals_instrumental_correlation"] = round(corr, 6)
        checks["stems_same_length"] = len(voc) == len(inst)
        checks["stems_match_source_frames"] = bool(source_stats and len(voc) == len(inst) == source_stats["frames"] > 0)
        silent = [stem for stem, info in stem_stats.items() if info["stats"]["rms"] <= 1e-5]
        details["near_silent_stems"] = silent
        checks["silence_consistent_with_input"] = bool(source_stats and source_stats["all_finite"] and
                                                       ((source_stats["rms"] <= 1e-5) == (len(silent) == 2)))
        checks["active_stems_not_exact_duplicates"] = bool(silent) or not np.array_equal(voc, inst)

    details["stems"] = stem_stats
    details["metadata_timing"] = metadata.get("timing")
    details["metadata_parameters"] = metadata.get("parameters")
    checks["status_has_no_failed_checks"] = all(bool(value) for value in checks.values()) and bool(checks)
    status = "PASS" if all(bool(value) for value in checks.values()) and bool(checks) else "FAIL"
    report = {
        "generated_at": utc_now(),
        "status": status,
        "run_directory": str(run_dir),
        "checks": checks,
        "details": details,
        "limitations": [
            "Stem correlation and near-silence are diagnostics, not separation quality scores.",
            "These checks verify format, duration, source-relative silence, input integrity and device participation.",
        ],
    }
    return report, checks


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, default=None, help="Run folder; defaults to output/LATEST_RUN.txt")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--log", type=Path, default=LOGS_DIR / "06_verify_outputs.log")
    args = parser.parse_args()

    run_dir = (args.run_dir or find_latest_run(args.output_root)).resolve()
    logger = configure_logging(args.log)
    logger.info("Verifying run: %s", run_dir)
    report, checks = verify(run_dir)
    json_out = args.json_out or (run_dir / "verification.json")
    write_json_atomic(json_out, report)

    print("=" * 78)
    print("Output verification")
    print("=" * 78)
    for name, passed in checks.items():
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
    print("=" * 78)
    if "vocals_instrumental_correlation" in report["details"]:
        print(
            "Vocals/instrumental correlation: "
            f"{report['details']['vocals_instrumental_correlation']}"
        )
    print("Compute device evidence:")
    for key in (
        "model_on_selected_device",
        "cuda_peak_memory_used",
        "model_parameter_count_positive",
    ):
        if key in checks:
            print(f"  [{'PASS' if checks.get(key) else 'FAIL'}] {key}")
    sampling = report["details"]["nvidia_smi_sampling"]
    print(
        "  nvidia-smi max util: "
        f"{sampling.get('max_gpu_utilization_percent')}%, "
        f"PID seen={sampling.get('python_pid_seen_in_compute_apps')}, "
        f"samples={sampling.get('sample_count')}"
    )
    print("Limitation: no ground-truth stems, so this is not an SDR quality score.")
    print(f"Result JSON: {json_out}")
    print(f"RESULT: {report['status']}")
    print("=" * 78)
    logger.info("Verification result: %s", report["status"])
    logger.info("Verification JSON: %s", json_out)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
