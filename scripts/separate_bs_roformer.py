#!/usr/bin/env python
"""Separate one song into Vocals and Instrumental with BS-RoFormer.

Only the two stems requested for phase 1 are produced. The original file in
input/ is only read; its SHA-256 is checked before and after the run.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import torch
import yaml

from common import (
    MODELS_DIR,
    MODEL_CONFIG_FILENAME,
    MODEL_CONFIG_SHA256,
    MODEL_DISPLAY_NAME,
    MODEL_FILENAME,
    MODEL_SHA256,
    OUTPUT_DIR,
    PipelineError,
    audio_stats,
    configure_logging,
    configure_separator_device,
    configure_stdio,
    decode_to_wav,
    ensure_model_files,
    format_duration,
    human_bytes,
    load_wav,
    newest_input_audio,
    nvidia_smi_compute_apps,
    nvidia_smi_gpu,
    package_versions,
    probe_audio,
    publish_wav_atomic,
    safe_slug,
    select_compute_device,
    sha256_file,
    timestamp_slug,
    utc_now,
    verify_sha256,
    write_json_atomic,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class GpuSampler(threading.Thread):
    """Poll nvidia-smi while separation is running (best effort, never fatal)."""

    def __init__(self, pid: int, interval_seconds: float = 3.0) -> None:
        super().__init__(name="gpu-sampler", daemon=True)
        self.pid = pid
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()
        self.samples: list[dict[str, Any]] = []
        self.error: str | None = None

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                gpu = nvidia_smi_gpu()
                apps = nvidia_smi_compute_apps()
                own_process = [app for app in apps if app.get("pid") == self.pid]
                self.samples.append(
                    {
                        "at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                        "gpus": gpu,
                        "python_process": own_process,
                        "all_compute_apps": apps,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - diagnostics only
                self.error = f"{type(exc).__name__}: {exc}"
            self.stop_event.wait(self.interval_seconds)

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=15)


def unique_run_dir(output_root: Path, source: Path) -> Path:
    output_root.mkdir(parents=True, exist_ok=True)
    base = f"run_{timestamp_slug()}_{safe_slug(source.name)}"
    candidate = output_root / base
    counter = 1
    while candidate.exists():
        candidate = output_root / f"{base}_{counter:02d}"
        counter += 1
    candidate.mkdir(parents=False, exist_ok=False)
    return candidate


def find_stem_outputs(output_files: list[str], raw_dir: Path) -> dict[str, Path]:
    resolved: list[Path] = []
    for item in output_files:
        path = Path(item)
        if not path.is_absolute():
            path = raw_dir / path
        if path.is_file():
            resolved.append(path)
    for path in sorted(raw_dir.glob("*.wav")):
        if path not in resolved:
            resolved.append(path)

    mapping: dict[str, Path] = {}
    for path in resolved:
        name = path.name.lower()
        if "vocal" in name and "vocals" not in mapping:
            mapping["vocals"] = path
        elif ("instrumental" in name or "instrument" in name) and "instrumental" not in mapping:
            mapping["instrumental"] = path
    missing = {"vocals", "instrumental"} - set(mapping)
    if missing:
        listing = "\n".join(f"  - {path}" for path in resolved) or "  (none)"
        raise PipelineError(
            f"Could not identify separated stems: {sorted(missing)}\nOutput files:\n{listing}"
        )
    return mapping


def waveform_comparison(decoded_path: Path, vocals_path: Path, instrumental_path: Path) -> dict:
    source, source_sr = load_wav(decoded_path)
    vocals, vocals_sr = load_wav(vocals_path)
    instrumental, instrumental_sr = load_wav(instrumental_path)
    if not (source_sr == vocals_sr == instrumental_sr):
        raise PipelineError("Sample-rate mismatch between source and separated stems")
    length = min(len(source), len(vocals), len(instrumental))
    src = source[:length].astype(np.float64)
    voc = vocals[:length].astype(np.float64)
    inst = instrumental[:length].astype(np.float64)

    def correlation(a: np.ndarray, b: np.ndarray) -> float:
        a = a.reshape(-1)
        b = b.reshape(-1)
        a = a - a.mean()
        b = b - b.mean()
        denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
        return 0.0 if denominator <= 1e-12 else float(np.dot(a, b) / denominator)

    source_rms = float(np.sqrt(np.mean(np.square(src))))
    sum_signal = voc + inst
    residual = sum_signal - src
    relative_residual = float(np.sqrt(np.mean(np.square(residual))) / max(source_rms, 1e-12))
    result = {
        "samples_compared": int(length),
        "correlation_vocals_vs_source": round(correlation(voc, src), 6),
        "correlation_instrumental_vs_source": round(correlation(inst, src), 6),
        "correlation_vocals_vs_instrumental": round(correlation(voc, inst), 6),
        "sum_equals_source_relative_rms_error": round(relative_residual, 6),
        "sum_equals_source_error_db": round(
            20.0 * np.log10(max(relative_residual, 1e-12)), 3
        ),
        "note": (
            "No ground-truth stems are available, so this is a sanity check, not an SDR score. "
            "The separator normalizes the mix and each output, so vocals + instrumental are "
            "not expected to reconstruct the original levels exactly."
        ),
    }
    return result


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=None, help="Input OGG/WAV; defaults to newest in input/")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--model-dir", type=Path, default=MODELS_DIR)
    parser.add_argument(
        "--step-seconds",
        type=float,
        default=4.0,
        help=(
            "Window hop in seconds (the audio-separator 0.30 API calls this 'overlap'). "
            "Model windows are 8 s; 4 s gives 50%% overlap. Default: 4.0."
        ),
    )
    parser.add_argument("--autocast", action="store_true", help="Enable CUDA autocast (optional, lower VRAM)")
    args = parser.parse_args()

    source = (args.input or newest_input_audio()).resolve()
    if not source.is_file():
        raise PipelineError(f"Input audio does not exist: {source}")
    if args.step_seconds <= 0 or args.step_seconds > 8:
        raise PipelineError("--step-seconds must be > 0 and <= 8")

    model_dir = args.model_dir.resolve()
    ensure_model_files(model_dir)
    model_path = model_dir / MODEL_FILENAME
    config_path = model_dir / MODEL_CONFIG_FILENAME
    verify_sha256(model_path, MODEL_SHA256, "BS-RoFormer checkpoint")
    verify_sha256(config_path, MODEL_CONFIG_SHA256, "BS-RoFormer config")

    device = select_compute_device()
    use_cuda = device == "cuda"
    device_name = torch.cuda.get_device_name(0) if use_cuda else "CPU"

    run_dir = unique_run_dir(args.output_root.resolve(), source)
    log_path = run_dir / "separation.log"
    logger = configure_logging(log_path)

    decoded_path = run_dir / "source_decoded.wav"
    vocals_path = run_dir / "vocals.wav"
    instrumental_path = run_dir / "instrumental.wav"

    logger.info("=" * 78)
    logger.info("BS-RoFormer two-stem separation")
    logger.info("=" * 78)
    logger.info("Project      : %s", PROJECT_ROOT)
    logger.info("Input        : %s (%s)", source, human_bytes(source.stat().st_size))
    logger.info("Run directory: %s", run_dir)
    logger.info("Model        : %s", model_path)
    logger.info("Config       : %s", config_path)
    logger.info("PyTorch      : %s, CUDA=%s", torch.__version__, torch.version.cuda)
    logger.info("Device       : %s", device_name)
    logger.info("Step seconds : %.2f (8 s windows, overlap=%s)", args.step_seconds, args.step_seconds)
    logger.info("Autocast     : %s", args.autocast)
    logger.info("Package versions: %s", json.dumps(package_versions(), ensure_ascii=False))

    config_data = yaml.load(config_path.read_text(encoding="utf-8"), Loader=yaml.FullLoader)
    source_hash_before = sha256_file(source)
    source_stat_before = source.stat()
    started_at = time.perf_counter()

    # Step 1: prove that the OGG can be decoded to the 44.1 kHz stereo format the
    # model expects. This intermediate is written only under output/.
    logger.info("Decoding input to float32 WAV...")
    decode_started = time.perf_counter()
    decoded_probe = decode_to_wav(
        source, decoded_path, sample_rate=44100, channels=2, codec="pcm_f32le"
    )
    decoded_stats = audio_stats(decoded_path)
    decoded_stats.pop("waveform", None)
    if not decoded_stats["all_finite"]:
        raise PipelineError("Decoded input contains NaN or Inf samples.")
    silent_input = not np.any(load_wav(decoded_path)[0]) if decoded_stats["peak"] == 0 else False
    model_input = decoded_path
    chunk_frames = config_data["audio"]["hop_length"] * (config_data["inference"]["dim_t"] - 1)
    pad_frames = max(0, chunk_frames - decoded_stats["frames"]) if not silent_input else 0
    if pad_frames:
        data, rate = load_wav(decoded_path)
        model_input = run_dir / "source_padded.wav"
        sf.write(model_input, np.pad(data, ((0, pad_frames), (0, 0))), rate, subtype="FLOAT")
    decode_seconds = time.perf_counter() - decode_started
    logger.info(
        "Decoded: %s Hz, %s ch, %.3f s, %s (%.2f s)",
        decoded_probe["sample_rate"],
        decoded_probe["channels"],
        decoded_probe["duration_seconds"] or 0,
        human_bytes(decoded_path.stat().st_size),
        decode_seconds,
    )

    # Import lazily so environment/decode failures are reported before heavy imports.
    from audio_separator.separator import Separator

    run_params = {
        "normalization_threshold": 0.9,
        "amplification_threshold": 0.0,
        "step_seconds": args.step_seconds,
        "autocast": args.autocast,
    }
    if use_cuda:
        torch.cuda.reset_peak_memory_stats(0)
        torch.cuda.synchronize()
    vram_before_load = torch.cuda.memory_allocated(0) if use_cuda else 0

    raw_dir = run_dir / ".raw_separator"
    raw_dir.mkdir(parents=True, exist_ok=True)
    separator = None
    sampler = None
    load_seconds = 0.0
    separate_seconds = 0.0
    param_device = "unknown"
    parameter_count = 0
    peak_allocated_mib = 0.0
    peak_reserved_mib = 0.0
    output_files: list[str] = []
    try:
        logger.info("Loading BS-RoFormer checkpoint on %s...", device)
        load_started = time.perf_counter()
        separator = Separator(
            model_file_dir=str(model_dir),
            output_dir=str(raw_dir),
            output_format="WAV",
            normalization_threshold=0.9,
            amplification_threshold=0.0,
            use_soundfile=False,  # guarantees output_dir handling in audio-separator 0.30
            use_autocast=args.autocast and use_cuda,
            mdxc_params={
                "segment_size": 256,
                "override_model_segment_size": False,
                "batch_size": 1,
                "overlap": args.step_seconds,
                "pitch_shift": 0,
            },
        )
        configure_separator_device(separator, device)
        separator.load_model(model_filename=MODEL_FILENAME)
        if use_cuda:
            torch.cuda.synchronize()
        load_seconds = time.perf_counter() - load_started

        model_run = getattr(separator.model_instance, "model_run", None)
        if model_run is None:
            raise PipelineError("audio-separator did not expose model_run after loading")
        parameter_count = int(sum(parameter.numel() for parameter in model_run.parameters()))
        param_device = str(next(model_run.parameters()).device)
        allocated_after_load = torch.cuda.memory_allocated(0) if use_cuda else 0
        logger.info(
            "Model loaded in %.2f s: parameters=%s, device=%s, allocated=%.1f MiB, peak=%.1f MiB",
            load_seconds,
            f"{parameter_count:,}",
            param_device,
            allocated_after_load / 1024 / 1024,
            torch.cuda.max_memory_allocated(0) / 1024 / 1024 if use_cuda else 0,
        )
        if not param_device.startswith(device):
            raise PipelineError(f"Model is not on selected device {device} (actual={param_device})")

        if use_cuda and torch.cuda.get_device_properties(0).total_memory < 5 * 1024**3:
            logger.warning("Less than 5 GiB VRAM detected; OOM is possible for this model.")

        logger.info("Starting separation (first run may take several minutes)...")
        if use_cuda:
            sampler = GpuSampler(pid=os.getpid(), interval_seconds=3.0)
            sampler.start()
        separate_started = time.perf_counter()
        if not silent_input:
            output_files = separator.separate(str(model_input))
        else:
            logger.info("Decoded samples are exactly zero; emitting two aligned silent stems without inference.")
        if use_cuda:
            torch.cuda.synchronize()
        separate_seconds = time.perf_counter() - separate_started
        if use_cuda:
            peak_allocated_mib = torch.cuda.max_memory_allocated(0) / 1024 / 1024
            peak_reserved_mib = torch.cuda.max_memory_reserved(0) / 1024 / 1024
            sampler.stop()
        logger.info("Separation completed in %.2f s", separate_seconds)
        logger.info(
            "CUDA peak allocated=%.1f MiB, reserved=%.1f MiB", peak_allocated_mib, peak_reserved_mib
        )
        logger.info("Raw output list: %s", output_files)
    finally:
        if sampler is not None:
            sampler.stop()

    if silent_input:
        for target in (vocals_path, instrumental_path):
            sf.write(target, np.zeros((decoded_stats["frames"], 2), dtype=np.int16), 44100, subtype="PCM_16")
    else:
        stems = find_stem_outputs(output_files, raw_dir)
        logger.info("Detected stems: %s", {name: str(path) for name, path in stems.items()})
        for stem, target in (("vocals", vocals_path), ("instrumental", instrumental_path)):
            if pad_frames:
                raw = stems[stem]
                data, rate = sf.read(raw, dtype="int16", always_2d=True)
                sf.write(target, data[:decoded_stats["frames"]], rate, subtype="PCM_16")
            else:
                publish_wav_atomic(stems[stem], target)

    vocals_stats = audio_stats(vocals_path)
    vocals_stats.pop("waveform", None)
    instrumental_stats = audio_stats(instrumental_path)
    instrumental_stats.pop("waveform", None)
    vocals_probe = probe_audio(vocals_path)
    instrumental_probe = probe_audio(instrumental_path)
    comparison = waveform_comparison(decoded_path, vocals_path, instrumental_path)
    source_hash_after = sha256_file(source)
    source_stat_after = source.stat()
    input_unchanged = (
        source_hash_before == source_hash_after
        and source_stat_before.st_size == source_stat_after.st_size
    )
    if not input_unchanged:
        raise PipelineError(
            f"Input file changed during the run! before={source_hash_before} after={source_hash_after}"
        )

    sampler_summary: dict[str, Any] = {"error": None, "sample_count": 0}
    if sampler is not None:
        samples = sampler.samples
        gpu_utils = [
            gpu["utilization_percent"]
            for sample in samples
            for gpu in sample.get("gpus", [])
            if isinstance(gpu.get("utilization_percent"), int)
        ]
        gpu_mem = [
            gpu["memory_used_mib"]
            for sample in samples
            for gpu in sample.get("gpus", [])
            if isinstance(gpu.get("memory_used_mib"), int)
        ]
        process_seen = any(sample.get("python_process") for sample in samples)
        sampler_summary = {
            "error": sampler.error,
            "sample_count": len(samples),
            "max_gpu_utilization_percent": max(gpu_utils) if gpu_utils else None,
            "max_gpu_memory_used_mib": max(gpu_mem) if gpu_mem else None,
            "python_pid_seen_in_compute_apps": process_seen,
            "samples": samples,
        }

    expected_duration = float(decoded_stats["duration_seconds"])
    durations = {
        "source": expected_duration,
        "vocals": float(vocals_stats["duration_seconds"]),
        "instrumental": float(instrumental_stats["duration_seconds"]),
    }
    duration_checks = {
        "vocals_duration_within_50ms": abs(durations["vocals"] - durations["source"]) <= 0.05,
        "instrumental_duration_within_50ms": abs(durations["instrumental"] - durations["source"]) <= 0.05,
    }
    sanity_checks = {
        "model_on_selected_device": param_device.startswith(device),
        "model_parameter_count_positive": parameter_count > 0,
        **({"cuda_memory_allocated": peak_allocated_mib > 1} if use_cuda else {}),
        "two_stems_exported": vocals_path.is_file() and instrumental_path.is_file(),
        "silence_consistent_with_input": (decoded_stats["rms"] > 1e-5) == (
            max(vocals_stats["rms"], instrumental_stats["rms"]) > 1e-5
        ),
        "audio_finite": bool(vocals_stats["all_finite"] and instrumental_stats["all_finite"]),
        "no_clipping": not (vocals_stats["clipping_samples"] or instrumental_stats["clipping_samples"]),
        "aligned_nonempty_frames": vocals_stats["frames"] == instrumental_stats["frames"] == decoded_stats["frames"] > 0,
        "input_unchanged": input_unchanged,
        **duration_checks,
    }
    status = "PASS" if all(sanity_checks.values()) else "FAIL"
    total_seconds = time.perf_counter() - started_at

    metadata = {
        "generated_at": utc_now(),
        "status": status,
        "run_directory": str(run_dir),
        "model": {
            "name": MODEL_DISPLAY_NAME,
            "filename": MODEL_FILENAME,
            "sha256": MODEL_SHA256,
            "config_filename": MODEL_CONFIG_FILENAME,
            "config_sha256": MODEL_CONFIG_SHA256,
            "architecture": "BS-RoFormer",
            "stems": ["vocals", "instrumental"],
            "target_instrument": config_data.get("training", {}).get("target_instrument"),
            "sample_rate": config_data.get("audio", {}).get("sample_rate"),
            "chunk_size_samples": config_data.get("audio", {}).get("chunk_size"),
            "inference": config_data.get("inference", {}),
        },
        "input": {
            "path": str(source),
            "size_bytes": source_stat_before.st_size,
            "sha256_before": source_hash_before,
            "sha256_after": source_hash_after,
            "unchanged": input_unchanged,
            "codec": decoded_probe.get("codec_name"),
        },
        "decoded_source": {
            "path": str(decoded_path),
            "size_bytes": decoded_path.stat().st_size,
            "probe": {key: value for key, value in decoded_probe.items() if key not in {"raw", "path"}},
            "stats": decoded_stats,
            "decode_seconds": round(decode_seconds, 3),
            "zero_input_no_inference": silent_input,
            "model_padding_frames": pad_frames,
        },
        "outputs": {
            "vocals": {
                "path": str(vocals_path),
                "size_bytes": vocals_path.stat().st_size,
                "sha256": sha256_file(vocals_path),
                "probe": {key: value for key, value in vocals_probe.items() if key not in {"raw", "path"}},
                "stats": vocals_stats,
            },
            "instrumental": {
                "path": str(instrumental_path),
                "size_bytes": instrumental_path.stat().st_size,
                "sha256": sha256_file(instrumental_path),
                "probe": {
                    key: value for key, value in instrumental_probe.items() if key not in {"raw", "path"}
                },
                "stats": instrumental_stats,
            },
        },
        "gpu_evidence": {
            "cuda_available": bool(torch.cuda.is_available()),
            "selected_device": device,
            "gpu_name": device_name if use_cuda else None,
            "compute_capability": list(torch.cuda.get_device_capability(0)) if use_cuda else None,
            "torch_version": torch.__version__,
            "torch_cuda_runtime": torch.version.cuda,
            "cudnn_version": torch.backends.cudnn.version(),
            "model_parameter_device": param_device,
            "model_parameter_count": parameter_count,
            "allocated_before_load_mib": round(vram_before_load / 1024 / 1024, 2),
            "allocated_after_load_mib": round(allocated_after_load / 1024 / 1024, 2),
            "peak_allocated_mib": round(peak_allocated_mib, 2),
            "peak_reserved_mib": round(peak_reserved_mib, 2),
            "nvidia_smi_sampling": sampler_summary,
        },
        "parameters": run_params,
        "timing": {
            "model_load_seconds": round(load_seconds, 3),
            "separation_seconds": round(separate_seconds, 3),
            "total_seconds": round(total_seconds, 3),
            "total_human": format_duration(total_seconds),
            "audio_duration_seconds": expected_duration,
            "realtime_factor": round(separate_seconds / expected_duration, 4)
            if expected_duration
            else None,
        },
        "checks": sanity_checks,
        "comparison": comparison,
        "environment": {
            "python": os.sys.version,
            "executable": os.sys.executable,
            "packages": package_versions(),
        },
    }
    metadata_path = run_dir / "metadata.json"
    write_json_atomic(metadata_path, metadata)

    logger.info("Vocals      : %s (%s, %.2f dBFS RMS)", vocals_path, human_bytes(vocals_path.stat().st_size), vocals_stats["rms_dbfs"])
    logger.info(
        "Instrumental: %s (%s, %.2f dBFS RMS)",
        instrumental_path,
        human_bytes(instrumental_path.stat().st_size),
        instrumental_stats["rms_dbfs"],
    )
    logger.info("Comparison  : %s", json.dumps(comparison, ensure_ascii=False))
    logger.info("Checks      : %s", json.dumps(sanity_checks, ensure_ascii=False))
    logger.info("Status      : %s", status)
    logger.info("Metadata    : %s", metadata_path)

    print("=" * 78)
    print("BS-RoFormer separation")
    print("=" * 78)
    print(f"Input       : {source}")
    print(f"Run folder  : {run_dir}")
    print(f"Vocals      : {vocals_path}")
    print(f"Instrumental: {instrumental_path}")
    print(f"Model       : {MODEL_DISPLAY_NAME}")
    print(f"Device      : {param_device} ({device_name})")
    print(f"Time        : {format_duration(total_seconds)} (separation {separate_seconds:.1f}s)")
    print(f"GPU peak    : {peak_allocated_mib:.1f} MiB allocated / {peak_reserved_mib:.1f} MiB reserved")
    for name, passed in sanity_checks.items():
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
    print(f"RESULT: {status}")
    print("=" * 78)
    if status != "PASS":
        raise PipelineError("Separation completed but one or more verification checks failed")
    (run_dir.parent / "LATEST_RUN.txt").write_text(str(run_dir) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
