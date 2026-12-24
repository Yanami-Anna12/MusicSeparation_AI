#!/usr/bin/env python
"""Independent technical validation for a Phase 02 full-track run.

This validator is invoked automatically by scripts/phase02/run_full.py after
the inference finishes and all six canonical WAV files are copied.  It works
with any selected input audio file and can also be rerun on its own with the
same -E -B flags.

It verifies the actual files and the recorded run metadata; it does not infer
audio or trust file existence alone.  Audio quality is explicitly left as not
accepted pending human listening.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "models" / "phase02_demucs"
DEFAULT_FULL_DIR = ROOT / "output" / "phase02_htdemucs_6s" / "full_run"

STEMS = ("vocals", "drums", "bass", "guitar", "piano", "other")
MODEL_SPECS = {
    "5c90dfd2-34c22ccb.th": {
        "size": 54_996_327,
        "sha256": "34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd",
    },
    "htdemucs_6s.yaml": {
        "size": 21,
        "sha256": "207405151270af8fd81c2373c25d27950916682ac91dca7884a11ce13dad6f58",
    },
}
EXPECTED_MODEL_SOURCES = ["drums", "bass", "other", "vocals", "guitar", "piano"]
EXPECTED_PARAMETERS = {
    "model_filename": "htdemucs_6s.yaml",
    "segment_size": 6,
    "shifts": 1,
    "overlap": 0.25,
    "segments_enabled": True,
    "use_autocast": False,
    "use_soundfile": False,
    "output_format": "WAV",
    "sample_rate": 44100,
}
DURATION_TOLERANCE_SECONDS = 0.25

NEAR_SILENCE_RMS_DBFS = -50.0
SEVERE_SILENCE_RMS_DBFS = -80.0
SEVERE_SILENCE_PEAK_DBFS = -70.0
CLIPPING_ABS = 1.0
NEAR_CLIPPING_ABS = 0.999
DUPLICATE_CORR_THRESHOLD = 0.995


def require_isolated_python() -> None:
    if not sys.flags.ignore_environment or not sys.dont_write_bytecode:
        raise RuntimeError(
            "Run the validator with -E -B. Use: python -E -B "
            "scripts/phase02/validate_full.py --full-dir <dir> [--input <audio>]"
        )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dbfs(value: float) -> float:
    return float(20.0 * np.log10(max(float(value), 1e-12)))


def ffprobe_media(path: Path) -> dict:
    executable = shutil.which("ffprobe")
    if not executable:
        raise RuntimeError("ffprobe not found on PATH")
    result = subprocess.run(
        [
            executable,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "format=duration,size,format_name:stream=codec_name,sample_fmt,sample_rate,channels,duration,bit_rate",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {result.stderr.strip()}")
    payload = json.loads(result.stdout)
    streams = payload.get("streams", [])
    if not streams:
        raise RuntimeError(f"No audio stream found: {path}")
    return {"stream": streams[0], "format": payload.get("format", {})}


def probe_duration_seconds(probe: dict, fallback: float | None = None) -> float | None:
    stream = probe.get("stream", {})
    file_format = probe.get("format", {})
    raw = stream.get("duration") or file_format.get("duration")
    if raw is None:
        return fallback
    try:
        return float(raw)
    except (TypeError, ValueError):
        return fallback


def correlation(a: np.ndarray, b: np.ndarray) -> float:
    length = min(len(a), len(b))
    x = a[:length].astype(np.float64).reshape(-1)
    y = b[:length].astype(np.float64).reshape(-1)
    x -= x.mean()
    y -= y.mean()
    denominator = float(np.linalg.norm(x) * np.linalg.norm(y))
    return 0.0 if denominator <= 1e-30 else float(np.dot(x, y) / denominator)


def rms_windows(data: np.ndarray, sample_rate: int) -> list[float]:
    values = []
    frames = sample_rate
    for start in range(0, len(data) - frames + 1, frames):
        block = data[start : start + frames].astype(np.float64)
        values.append(float(np.sqrt(np.mean(np.square(block)))))
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--full-dir", type=Path, default=DEFAULT_FULL_DIR)
    parser.add_argument(
        "--metadata",
        type=Path,
        default=None,
        help="Defaults to <full-dir>/full_run_metadata.json",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Selected input audio path; defaults to the path recorded in metadata.",
    )
    args = parser.parse_args()
    require_isolated_python()

    full_dir = args.full_dir.resolve()
    metadata_path = (args.metadata or (full_dir / "full_run_metadata.json")).resolve()
    verification_path = full_dir / "full_run_verification.json"

    if not full_dir.is_dir():
        raise SystemExit(f"Full-run directory not found: {full_dir}")
    if not metadata_path.is_file():
        raise SystemExit(f"Full-run metadata not found: {metadata_path}")

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    checks: dict[str, bool] = {}
    warnings: list[str] = []
    details: dict = {}

    input_meta = metadata.get("input_audio") or metadata.get("input_ogg") or {}
    if not isinstance(input_meta, dict) or not input_meta.get("path"):
        raise SystemExit("Metadata does not contain an input audio path")
    metadata_input_path = Path(str(input_meta["path"])).expanduser().resolve()
    input_path = args.input.expanduser().resolve() if args.input else metadata_input_path
    checks["selected_input_matches_metadata"] = input_path == metadata_input_path

    checks["metadata_loaded"] = True
    checks["metadata_inference_status_success"] = metadata.get("inference_status") == "success"
    checks["metadata_full_song_inference_performed"] = (
        metadata.get("full_song_inference_performed") is True
    )
    checks["metadata_quality_acceptance_not_automatic"] = (
        metadata.get("quality_acceptance") == "not_evaluated_pending_human_listening"
    )
    checks["metadata_isolated_python"] = (
        metadata.get("isolated_python", {}).get("ignore_environment") is True
        and metadata.get("isolated_python", {}).get("dont_write_bytecode") is True
    )

    parameters = metadata.get("parameters", {})
    for key, expected_value in EXPECTED_PARAMETERS.items():
        checks[f"parameter_{key}"] = parameters.get(key) == expected_value
    checks["parameter_input_kind_supported"] = parameters.get("input_kind") in {
        "audio_file_full_track",
        "original_ogg_full_track",
    }
    checks["parameter_input_source_is_selected"] = (
        parameters.get("input_source") is not None
        and Path(str(parameters.get("input_source"))).expanduser().resolve() == input_path
    )

    inference = metadata.get("inference") or {}
    checks["metadata_inference_success"] = (
        inference.get("status") == "success" and inference.get("is_cuda_oom") is False
    )
    checks["metadata_no_automatic_fallback"] = inference.get("fallback_used") is False
    model_info = inference.get("model") or {}
    selected_device = parameters.get("selected_device", "cuda")
    checks["model_on_selected_device"] = selected_device in {"cuda", "cpu"} and str(model_info.get("device", "")).startswith(selected_device)
    checks["model_has_six_sources"] = model_info.get("sources") == EXPECTED_MODEL_SOURCES
    checks["submodel_segment_is_6"] = model_info.get("submodel_segments") == [6]
    checks["model_parameter_count_recorded"] = (
        int(model_info.get("parameter_count") or 0) > 0
    )
    checks["metadata_inference_finished"] = model_info.get("inference_finished") is True

    # Input and model integrity are re-checked independently, not just trusted.
    checks["input_exists"] = input_path.is_file()
    input_probe = None
    input_duration = None
    input_hash_now = None
    if input_path.is_file():
        input_hash_now = sha256_file(input_path)
        input_probe = ffprobe_media(input_path)
        input_duration = probe_duration_seconds(input_probe)
        sha_before = input_meta.get("sha256_before")
        sha_after = input_meta.get("sha256_after")
        checks["input_sha_matches_metadata_before"] = sha_before == input_hash_now
        checks["input_sha_matches_metadata_after"] = sha_after == input_hash_now
        checks["input_sha_before_equals_after_metadata"] = bool(
            sha_before is not None and sha_before == sha_after == input_hash_now
        )
        checks["input_unchanged_flag"] = input_meta.get("unchanged") is True
        checks["input_duration_known"] = input_duration is not None
        checks["input_duration_positive"] = bool(input_duration is not None and input_duration > 0)
        checks["input_probe_matches_metadata_duration"] = bool(
            input_meta.get("probe", {}).get("duration_seconds") is not None
            and input_duration is not None
            and abs(
                float(input_meta["probe"]["duration_seconds"]) - input_duration
            )
            <= 0.25
        )
        details["input_probe_now"] = {
            "path": str(input_path),
            "metadata_path": str(metadata_input_path),
            "sha256_now": input_hash_now,
            "sha256_before_metadata": sha_before,
            "sha256_after_metadata": sha_after,
            "probe": input_probe,
            "duration_seconds": input_duration,
        }
    else:
        checks["input_sha_matches_metadata_before"] = False
        checks["input_sha_matches_metadata_after"] = False
        checks["input_sha_before_equals_after_metadata"] = False
        checks["input_unchanged_flag"] = False
        checks["input_duration_known"] = False
        checks["input_duration_positive"] = False
        checks["input_probe_matches_metadata_duration"] = False

    model_integrity = {}
    for filename, spec in MODEL_SPECS.items():
        path = args.model_dir / filename
        if path.is_file():
            actual_size = path.stat().st_size
            actual_hash = sha256_file(path)
            model_integrity[filename] = {
                "size": actual_size,
                "sha256": actual_hash,
                "size_ok": actual_size == spec["size"],
                "sha_ok": actual_hash.lower() == spec["sha256"].lower(),
            }
        else:
            model_integrity[filename] = {"exists": False, "size_ok": False, "sha_ok": False}
    checks["model_files_sha_verified_now"] = all(
        item.get("sha_ok") for item in model_integrity.values()
    )
    checks["model_files_size_verified_now"] = all(
        item.get("size_ok") for item in model_integrity.values()
    )
    checks["only_expected_th_files_in_phase02_model_dir"] = sorted(
        path.name for path in args.model_dir.glob("*.th")
    ) == sorted(name for name in MODEL_SPECS if name.endswith(".th"))
    details["model_integrity_now"] = model_integrity

    # Six canonical output files in the full_run root.
    expected_paths = [full_dir / f"{stem}.wav" for stem in STEMS]
    checks["all_six_expected_wav_files_exist"] = all(path.is_file() for path in expected_paths)
    present_wavs = sorted(path.name for path in full_dir.glob("*.wav"))
    checks["full_run_contains_only_six_canonical_wavs"] = present_wavs == sorted(
        f"{stem}.wav" for stem in STEMS
    )

    per_stem: dict[str, dict] = {}
    arrays: dict[str, np.ndarray] = {}
    for stem, path in zip(STEMS, expected_paths):
        entry: dict = {"path": str(path), "stem": stem}
        if not path.is_file():
            entry["readable"] = False
            per_stem[stem] = entry
            for suffix in (
                "exists_and_readable",
                "wav_container",
                "pcm_codec",
                "44100_hz",
                "stereo",
                "finite",
                "no_clipping",
                "duration_matches_full_input",
            ):
                checks[f"{stem}_{suffix}"] = False
            continue
        try:
            info = sf.info(str(path))
            data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
            arrays[stem] = data
            probe = ffprobe_media(path)
            stream = probe["stream"]
            duration = probe_duration_seconds(probe)
            if duration is None:
                duration = len(data) / sample_rate
            peak = float(np.max(np.abs(data)))
            rms = float(np.sqrt(np.mean(np.square(data.astype(np.float64)))))
            near_clipping = int(np.count_nonzero(np.abs(data) >= NEAR_CLIPPING_ABS))
            clipping = int(np.count_nonzero(np.abs(data) >= CLIPPING_ABS))
            windows = rms_windows(data, sample_rate)
            active_windows = sum(1 for value in windows if value > 1e-3)
            silent_windows = len(windows) - active_windows
            longest_silent = 0
            current = 0
            for value in windows:
                if value <= 1e-3:
                    current += 1
                    longest_silent = max(longest_silent, current)
                else:
                    current = 0
            entry.update(
                {
                    "readable": True,
                    "format": info.format,
                    "subtype": info.subtype,
                    "sample_rate": int(sample_rate),
                    "channels": int(info.channels),
                    "frames": int(len(data)),
                    "duration_seconds": round(float(duration), 6),
                    "file_size_bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                    "ffprobe": stream,
                    "peak": round(peak, 8),
                    "peak_dbfs": round(dbfs(peak), 3),
                    "rms": round(rms, 8),
                    "rms_dbfs": round(dbfs(rms), 3),
                    "finite": bool(np.isfinite(data).all()),
                    "clipping_samples_ge_1_0": clipping,
                    "near_clipping_samples_ge_0_999": near_clipping,
                    "near_silent_warning": bool(dbfs(rms) < NEAR_SILENCE_RMS_DBFS),
                    "severe_silence": bool(
                        dbfs(rms) < SEVERE_SILENCE_RMS_DBFS
                        or dbfs(peak) < SEVERE_SILENCE_PEAK_DBFS
                    ),
                    "rms_windows_above_minus_60dbfs": len(windows) - silent_windows,
                    "rms_windows_total": len(windows),
                    "longest_window_below_minus_60dbfs_seconds": longest_silent,
                }
            )
            if entry["channels"] != 2:
                warnings.append(f"{stem}: channels={entry['channels']} (not stereo)")
            if entry["near_silent_warning"]:
                warnings.append(
                    f"{stem}: low RMS {entry['rms_dbfs']:.3f} dBFS / peak "
                    f"{entry['peak_dbfs']:.3f} dBFS; needs human listening to decide if the "
                    "source contains that instrument"
                )
            if entry["longest_window_below_minus_60dbfs_seconds"] > 0:
                warnings.append(
                    f"{stem}: {entry['longest_window_below_minus_60dbfs_seconds']} consecutive "
                    "1 s window(s) below -60 dBFS"
                )
        except Exception as exc:  # noqa: BLE001
            entry["readable"] = False
            entry["error"] = f"{type(exc).__name__}: {exc}"
        per_stem[stem] = entry
        if entry.get("readable"):
            checks[f"{stem}_exists_and_readable"] = True
            checks[f"{stem}_wav_container"] = entry["format"] == "WAV"
            checks[f"{stem}_pcm_codec"] = str(
                entry["ffprobe"].get("codec_name", "")
            ).startswith("pcm_")
            checks[f"{stem}_44100_hz"] = (
                entry["sample_rate"] == 44100
                and entry["ffprobe"].get("sample_rate") == "44100"
            )
            checks[f"{stem}_stereo"] = entry["channels"] == 2
            checks[f"{stem}_finite"] = entry["finite"]
            checks[f"{stem}_no_clipping"] = entry["clipping_samples_ge_1_0"] == 0
            checks[f"{stem}_duration_matches_full_input"] = (
                input_duration is not None
                and abs(entry["duration_seconds"] - input_duration)
                <= DURATION_TOLERANCE_SECONDS
            )
        else:
            checks[f"{stem}_exists_and_readable"] = False
            checks[f"{stem}_wav_container"] = False
            checks[f"{stem}_pcm_codec"] = False
            checks[f"{stem}_44100_hz"] = False
            checks[f"{stem}_stereo"] = False
            checks[f"{stem}_finite"] = False
            checks[f"{stem}_no_clipping"] = False
            checks[f"{stem}_duration_matches_full_input"] = False

    readable_frames = [entry["frames"] for entry in per_stem.values() if entry.get("readable")]
    checks["all_six_readable"] = all(entry.get("readable") for entry in per_stem.values())
    checks["all_six_same_frame_count"] = len(set(readable_frames)) == 1 and len(readable_frames) == 6
    checks["all_six_duration_match_input"] = (
        input_duration is not None
        and len(readable_frames) == 6
        and all(
            abs((frames / 44100.0) - input_duration) <= DURATION_TOLERANCE_SECONDS
            for frames in readable_frames
        )
    )
    # An arbitrary song may legitimately omit one or more of the six instruments.
    # Quiet stems still need to pass file, sample, and duration checks, but they
    # should not fail validation solely because the instrument is absent.
    active_stems = [
        stem for stem, entry in per_stem.items()
        if entry.get("readable") and not entry.get("severe_silence")
    ]
    details["active_stems"] = active_stems
    hashes = [per_stem[stem]["sha256"] for stem in active_stems]
    checks["at_least_one_stem_has_signal"] = bool(active_stems)
    checks["active_stems_have_unique_audio_hashes"] = len(set(hashes)) == len(hashes)

    if len(arrays) == 6:
        checks["active_stems_have_distinct_audio_signals"] = True
        corr_matrix: dict[str, dict[str, float]] = {stem: {} for stem in STEMS}
        pair_correlations = []
        for a, b in itertools.combinations(STEMS, 2):
            if len(arrays[a]) != len(arrays[b]):
                checks["active_stems_have_distinct_audio_signals"] = False
                continue
            value = correlation(arrays[a].mean(axis=1), arrays[b].mean(axis=1))
            corr_matrix[a][b] = round(value, 6)
            corr_matrix[b][a] = round(value, 6)
            pair_correlations.append((a, b, value))
            if a in active_stems and b in active_stems and abs(value) >= DUPLICATE_CORR_THRESHOLD:
                checks["active_stems_have_distinct_audio_signals"] = False
                warnings.append(
                    f"{a} vs {b}: correlation {value:.6f} at/above duplicate threshold"
                )
        for stem in STEMS:
            corr_matrix[stem][stem] = 1.0
        if pair_correlations:
            max_pair = max(pair_correlations, key=lambda item: abs(item[2]))
            details["pairwise_mono_correlation"] = {
                "matrix": corr_matrix,
                "max_abs_correlation": round(abs(max_pair[2]), 6),
                "max_pair": [max_pair[0], max_pair[1]],
                "duplicate_threshold": DUPLICATE_CORR_THRESHOLD,
            }
        else:
            details["pairwise_mono_correlation"] = {"matrix": corr_matrix}

        # Informational parity check against the original song.  audio-separator
        # only attenuates peaks over 0.9 and does not amplify quiet stems, so
        # this is not a pass/fail criterion.
        try:
            import librosa

            source_mono, source_sr = librosa.load(str(input_path), sr=44100, mono=True)
            length = min(
                len(source_mono),
                *(len(arrays[stem]) for stem in STEMS),
            )
            summed = np.zeros(length, dtype=np.float64)
            for stem in STEMS:
                summed += arrays[stem][:length].mean(axis=1).astype(np.float64)
            source = source_mono[:length].astype(np.float64)
            details["sum_vs_input_informational"] = {
                "mono_correlation": round(correlation(summed, source), 6),
                "relative_rms_error": round(
                    float(
                        np.sqrt(np.mean(np.square(summed - source)))
                        / max(float(np.sqrt(np.mean(np.square(source)))), 1e-12)
                    ),
                    6,
                ),
                "source_decode_sample_rate": int(source_sr),
                "note": (
                    "Informational only. The package attenuates peaks over 0.9 and does not "
                    "amplify quiet stems, so stem sum is not expected to equal the original "
                    "sample-for-sample."
                ),
            }
        except Exception as exc:  # noqa: BLE001
            details["sum_vs_input_informational"] = {
                "available": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
    else:
        checks["active_stems_have_distinct_audio_signals"] = False
        checks["all_six_readable"] = False

    checks["technical_checks_all_pass"] = all(bool(value) for value in checks.values())
    technical_pass = checks["technical_checks_all_pass"]
    status = (
        "TECHNICAL_FAIL"
        if not technical_pass
        else ("TECHNICAL_PASS_WITH_WARNINGS" if warnings else "TECHNICAL_PASS")
    )

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": status,
        "technical_checks_passed": technical_pass,
        "audio_quality_acceptance": "not_evaluated_pending_human_listening",
        "scope": "Phase 02 full-track run independently validated for the selected input audio file",
        "full_dir": str(full_dir),
        "metadata_path": str(metadata_path),
        "input_audio": {
            "selected_path": str(input_path),
            "metadata_path": str(metadata_input_path),
            "sha256_now": input_hash_now,
            "sha256_before_metadata": input_meta.get("sha256_before"),
            "sha256_after_metadata": input_meta.get("sha256_after"),
            "probe_now": input_probe,
            "duration_seconds_now": input_duration,
        },
        "checks": checks,
        "warnings": warnings,
        "thresholds": {
            "near_silence_warning_rms_dbfs": NEAR_SILENCE_RMS_DBFS,
            "severe_silence_rms_dbfs": SEVERE_SILENCE_RMS_DBFS,
            "severe_silence_peak_dbfs": SEVERE_SILENCE_PEAK_DBFS,
            "clipping_abs": CLIPPING_ABS,
            "near_clipping_abs": NEAR_CLIPPING_ABS,
            "duplicate_correlation_threshold": DUPLICATE_CORR_THRESHOLD,
            "duration_tolerance_seconds": DURATION_TOLERANCE_SECONDS,
        },
        "per_stem": per_stem,
        "details": details,
        "limitations": [
            "No ground truth stems exist for this input, so no SDR can be computed.",
            "Subjective listening has not been performed; file-level checks are not an audio quality pass.",
            "Near-silent or low-level stems may be legitimate arrangement choices or model leakage; listen to decide.",
            "This run used the fixed parameters validated by the 45 s pilot; alternative parameters were not compared.",
        ],
    }
    verification_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("=" * 78)
    print("Phase 02 full-track independent validation")
    print("=" * 78)
    for name, passed in checks.items():
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
    print("-" * 78)
    for stem, entry in per_stem.items():
        if entry.get("readable"):
            print(
                f"{stem:6s}  {entry['duration_seconds']:.6f}s  {entry['sample_rate']} Hz  "
                f"{entry['channels']}ch  {entry['ffprobe'].get('codec_name')}  "
                f"RMS {entry['rms_dbfs']:.3f} dBFS  Peak {entry['peak_dbfs']:.3f} dBFS  "
                f"clip={entry['clipping_samples_ge_1_0']}  "
                f"near_silent={entry['near_silent_warning']}"
            )
        else:
            print(f"{stem:6s}  READ_FAILED  {entry.get('error')}")
    if "pairwise_mono_correlation" in details and "max_abs_correlation" in details[
        "pairwise_mono_correlation"
    ]:
        print("-" * 78)
        print(
            "Max pairwise mono correlation:",
            details["pairwise_mono_correlation"]["max_abs_correlation"],
            details["pairwise_mono_correlation"]["max_pair"],
        )
    print("-" * 78)
    if warnings:
        print("WARNINGS:")
        for warning in warnings:
            print("  -", warning)
    else:
        print("WARNINGS: none")
    print(f"TECHNICAL_CHECKS_PASSED={technical_pass}")
    print(f"AUDIO_QUALITY_ACCEPTANCE={report['audio_quality_acceptance']}")
    print(f"RESULT={status}")
    print(f"VERIFICATION_JSON={verification_path}")
    print("=" * 78)
    return 0 if technical_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
