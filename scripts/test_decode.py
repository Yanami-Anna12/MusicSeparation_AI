#!/usr/bin/env python
"""Test audio probing and decoding without modifying the original input."""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from common import (
    LOGS_DIR,
    OUTPUT_DIR,
    PipelineError,
    audio_stats,
    configure_logging,
    configure_stdio,
    decode_to_wav,
    newest_input_audio,
    probe_audio,
    run_capture,
    safe_slug,
    sha256_file,
    timestamp_slug,
    utc_now,
    write_json_atomic,
)


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=None, help="Audio file; defaults to newest in input/")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--log", type=Path, default=LOGS_DIR / "05_decode_test.log")
    args = parser.parse_args()

    logger = configure_logging(args.log)
    source = (args.input or newest_input_audio()).resolve()
    if not source.is_file():
        raise PipelineError(f"Input audio not found: {source}")

    output_dir = args.output_dir or (OUTPUT_DIR / "_decode_test" / f"{timestamp_slug()}_{safe_slug(source.name)}")
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    decoded_path = output_dir / "decoded_44100_stereo_float32.wav"
    report_path = output_dir / "decode_test.json"

    logger.info("Input: %s", source)
    logger.info("Output: %s", output_dir)
    source_sha_before = sha256_file(source)
    source_size_before = source.stat().st_size

    started = time.perf_counter()
    source_probe = probe_audio(source)
    logger.info(
        "ffprobe: format=%s codec=%s sample_rate=%s channels=%s duration=%.3fs",
        source_probe["format_name"],
        source_probe["codec_name"],
        source_probe["sample_rate"],
        source_probe["channels"],
        source_probe["duration_seconds"] or 0,
    )
    if source.suffix.lower() == ".ogg" and source_probe["format_name"] != "ogg":
        raise PipelineError(f"Expected an OGG container, got {source_probe['format_name']!r}")

    # Independent decode via soundfile for containers supported by libsndfile.
    # MP4/M4A and other FFmpeg-only containers are verified by FFmpeg below.
    libsndfile = None
    libsndfile_check = None
    try:
        libsndfile_info = sf.info(str(source))
        libsndfile_data, libsndfile_sr = sf.read(str(source), dtype="float32", always_2d=True)
    except sf.LibsndfileError as exc:
        if source.suffix.lower() in {".ogg", ".wav", ".flac"}:
            raise PipelineError(f"libsndfile could not decode {source}: {exc}") from exc
        logger.info("libsndfile unavailable for this format; checking with FFmpeg: %s", exc)
    else:
        libsndfile_check = len(libsndfile_data) > 0 and libsndfile_sr == source_probe["sample_rate"]
        if libsndfile_check:
            libsndfile = {
                "format": libsndfile_info.format,
                "subtype": libsndfile_info.subtype,
                "sample_rate": libsndfile_info.samplerate,
                "channels": libsndfile_info.channels,
                "frames": libsndfile_info.frames,
                "duration_seconds": round(libsndfile_info.frames / libsndfile_info.samplerate, 6),
                "peak": round(float(np.max(np.abs(libsndfile_data))), 8),
                "rms": round(float(np.sqrt(np.mean(np.square(libsndfile_data.astype(np.float64))))), 8),
            }
            logger.info("libsndfile direct decode: %s", libsndfile)
        del libsndfile_data

    # Independent decode #2: FFmpeg to float WAV (no clipping at >0 dBFS peaks).
    decoded_probe = decode_to_wav(source, decoded_path, sample_rate=44100, channels=2, codec="pcm_f32le")
    decoded_stats = audio_stats(decoded_path)
    decoded_stats.pop("waveform", None)
    logger.info(
        "FFmpeg decode: codec=%s sample_rate=%s channels=%s duration=%.3fs peak_dbfs=%.2f rms_dbfs=%.2f",
        decoded_probe["codec_name"],
        decoded_probe["sample_rate"],
        decoded_probe["channels"],
        decoded_probe["duration_seconds"] or 0,
        decoded_stats["peak_dbfs"],
        decoded_stats["rms_dbfs"],
    )

    source_sha_after = sha256_file(source)
    source_size_after = source.stat().st_size
    source_duration = float(source_probe["duration_seconds"] or 0)
    decoded_duration = float(decoded_stats["duration_seconds"])
    duration_delta = abs(decoded_duration - source_duration)
    ffmpeg_probe = run_capture(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name,sample_rate,channels,duration",
            "-of",
            "default=noprint_wrappers=1",
            str(decoded_path),
        ],
        timeout=60,
    )

    checks = {
        "source_probe_ok": bool(source_probe["codec_name"]) and source_probe["sample_rate"] > 0,
        "ffmpeg_decode_ok": decoded_probe["sample_rate"] == 44100
        and decoded_probe["channels"] == 2
        and decoded_stats["frames"] > 0,
        "sample_rate_44100": decoded_stats["sample_rate"] == 44100,
        "stereo": decoded_stats["channels"] == 2,
        "finite_samples": decoded_stats["all_finite"],
        "duration_match_100ms": duration_delta <= 0.1,
        "input_hash_unchanged": source_sha_before == source_sha_after
        and source_size_before == source_size_after,
    }
    if libsndfile_check is not None:
        checks["libsndfile_decode_ok"] = libsndfile_check
    result = {
        "generated_at": utc_now(),
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "source": {
            "path": str(source),
            "size_bytes": source_size_before,
            "sha256_before": source_sha_before,
            "sha256_after": source_sha_after,
            "unchanged": source_sha_before == source_sha_after,
            "probe": {key: value for key, value in source_probe.items() if key not in {"raw", "path"}},
            "libsndfile": libsndfile,
        },
        "decoded": {
            "path": str(decoded_path),
            "size_bytes": decoded_path.stat().st_size,
            "probe": {key: value for key, value in decoded_probe.items() if key not in {"raw", "path"}},
            "stats": decoded_stats,
            "ffprobe_keys": ffmpeg_probe.stdout.strip(),
        },
        "duration_delta_seconds": round(duration_delta, 6),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }
    write_json_atomic(report_path, result)
    logger.info("Decode test: %s", result["status"])
    logger.info("Result JSON: %s", report_path)

    print("=" * 78)
    print("Audio decode test")
    print("=" * 78)
    for name, passed in checks.items():
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
    print(f"Source duration : {source_duration:.3f} s")
    print(f"Decoded duration: {decoded_duration:.3f} s (delta {duration_delta:.6f} s)")
    print(f"Decoded WAV     : {decoded_path}")
    print(f"Result JSON     : {report_path}")
    print(f"RESULT: {result['status']}")
    print("=" * 78)
    if not all(checks.values()):
        raise PipelineError("One or more audio decode checks failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
