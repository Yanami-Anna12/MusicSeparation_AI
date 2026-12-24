#!/usr/bin/env python
"""Phase 02 full-track htdemucs_6s separation for any audio file.

This script reuses the parameters validated by the Phase 02.2 45-second pilot:

    model          htdemucs_6s.yaml
    segment_size   6
    shifts         1
    overlap        0.25
    segments       enabled
    autocast       disabled

Pass any single audio file that the installed FFmpeg/librosa stack can read.
The file can be OGG, MP3, WAV, FLAC, M4A/AAC, OPUS, and similar formats.  The
model's six-stem output is written to a fresh, independent directory:

    output/phase02_htdemucs_6s/full_run/<YYYYMMDD_HHMMSS>_<input name>/

Alternatively pass --output-dir to choose the new run directory yourself.

Each run keeps GPU metrics, a run log, metadata, input before/after SHA-256
values, and automatically invokes the independent technical validator
scripts/phase02/validate_full.py afterwards.  Existing input files and existing
run directories are never overwritten.  There is no automatic fallback to
segment_size=5 or to the CPU: a CUDA OOM or any other failure stops that run.

Run with:

    python -E -B scripts/phase02/run_full.py "path\\to\\audio.ext"
    python -E -B scripts/phase02/run_full.py --output-dir "path\\to\\new_dir" "path\\to\\audio.ext"

No Phase 01 code, Phase 01 model, existing Phase 02 output, requirement file,
or dependency is modified by this script.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.metadata
import json
import logging
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from common import configure_separator_device, publish_wav_atomic, select_compute_device

MODEL_DIR = ROOT / "models" / "phase02_demucs"
FULL_RUN_ROOT = ROOT / "output" / "phase02_htdemucs_6s" / "full_run"
VALIDATOR_PATH = ROOT / "scripts" / "phase02" / "validate_full.py"

LOG_FILENAME = "full_run.log"
METADATA_FILENAME = "full_run_metadata.json"
VERIFICATION_FILENAME = "full_run_verification.json"
VALIDATION_LOG_FILENAME = "full_run_validation.log"
RAW_DIRNAME = "_raw"

MODEL_FILENAME = "htdemucs_6s.yaml"
SEGMENT_SIZE = 6
SHIFTS = 1
OVERLAP = 0.25
SEGMENTS_ENABLED = True
USE_AUTOCAST = False
USE_SOUNDFILE = False
OUTPUT_FORMAT = "WAV"
SAMPLE_RATE = 44100
SEED = 0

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
STEM_ORDER = ("vocals", "drums", "bass", "guitar", "piano", "other")
STEM_LABELS = {
    "vocals": "Vocals",
    "drums": "Drums",
    "bass": "Bass",
    "guitar": "Guitar",
    "piano": "Piano",
    "other": "Other",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path: Path, payload: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def configure_logging(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.INFO)
    file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    logging.getLogger("audio_separator").propagate = True
    return logging.getLogger("phase02_full")


def require_isolated_python() -> None:
    if not sys.flags.ignore_environment or not sys.dont_write_bytecode:
        raise RuntimeError(
            "This script must be started with -E -B for environment isolation. "
            "Use: python -E -B scripts/phase02/run_full.py"
        )


def nvidia_smi_snapshot() -> list[dict]:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return []
    result = subprocess.run(
        [
            executable,
            "--query-gpu=index,name,driver_version,memory.total,memory.used,memory.free,utilization.gpu",
            "--format=csv,noheader,nounits",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if result.returncode != 0:
        return []
    gpus = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            continue
        try:
            gpus.append(
                {
                    "index": int(parts[0]),
                    "name": parts[1],
                    "driver_version": parts[2],
                    "memory_total_mib": int(float(parts[3])),
                    "memory_used_mib": int(float(parts[4])),
                    "memory_free_mib": int(float(parts[5])),
                    "utilization_percent": int(float(parts[6])),
                }
            )
        except ValueError:
            continue
    return gpus


class GpuSampler(threading.Thread):
    """Best-effort nvidia-smi sampling during the neural inference call."""

    def __init__(self, interval_seconds: float = 0.5) -> None:
        super().__init__(name="phase02-full-gpu-sampler", daemon=True)
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()
        self.samples: list[dict] = []
        self.error: str | None = None
        self.started_at = time.monotonic()

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.samples.append(
                    {
                        "elapsed_seconds": round(time.monotonic() - self.started_at, 3),
                        "gpus": nvidia_smi_snapshot(),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - diagnostics only
                self.error = f"{type(exc).__name__}: {exc}"
            self.stop_event.wait(self.interval_seconds)

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=15)


def is_oom(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}".replace(" ", "").lower()
    return (
        "outofmemory" in text
        or "cudaerror:outofmemory" in text
        or "out of memory" in str(exc).lower()
    )


def nvidia_util_stats(samples: list[dict]) -> dict:
    values: list[int] = []
    mem_used: list[int] = []
    mem_free: list[int] = []
    for sample in samples:
        for gpu in sample.get("gpus", []):
            if isinstance(gpu.get("utilization_percent"), int):
                values.append(gpu["utilization_percent"])
            if isinstance(gpu.get("memory_used_mib"), int):
                mem_used.append(gpu["memory_used_mib"])
            if isinstance(gpu.get("memory_free_mib"), int):
                mem_free.append(gpu["memory_free_mib"])
    return {
        "sample_count": len(samples),
        "utilization_min_percent": min(values) if values else None,
        "utilization_avg_percent": round(float(np.mean(values)), 2) if values else None,
        "utilization_max_percent": max(values) if values else None,
        "memory_used_max_mib": max(mem_used) if mem_used else None,
        "memory_free_min_mib": min(mem_free) if mem_free else None,
    }


def safe_slug(text: str, max_length: int = 80) -> str:
    """Return a safe, readable directory-name component for an input name."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if not cleaned:
        cleaned = "audio"
    cleaned = cleaned[:max_length].rstrip(" ._")
    return cleaned or "audio"


def resolve_input_audio(raw_path: str) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_file():
        raise RuntimeError(f"Input audio file not found: {path}")
    return path


def ensure_run_directory_available(run_dir: Path) -> None:
    if run_dir.exists():
        if not run_dir.is_dir():
            raise RuntimeError(f"Output path exists but is not a directory: {run_dir}")
        existing = sorted(run_dir.iterdir())
        if existing:
            raise RuntimeError(
                "Refusing to reuse a non-empty output directory; no existing file "
                f"will be overwritten: {run_dir}\n"
                f"Existing entries: {[path.name for path in existing]}"
            )


def resolve_run_directory(input_path: Path, requested_output_dir: str | None) -> Path:
    if requested_output_dir:
        candidate = Path(requested_output_dir).expanduser()
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        candidate = candidate.resolve()
        ensure_run_directory_available(candidate)
        return candidate

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = FULL_RUN_ROOT / f"{timestamp}_{safe_slug(input_path.stem)}"
    candidate = base
    suffix = 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}_{suffix}")
        suffix += 1
    return candidate


def probe_audio_file(path: Path) -> dict:
    executable = shutil.which("ffprobe")
    if not executable:
        raise RuntimeError("ffprobe not found on PATH")
    command = [
        executable,
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "format=duration,size,format_name:stream=codec_name,sample_rate,channels,duration,bit_rate",
        "-of",
        "json",
        str(path),
    ]
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed on the selected input: {result.stderr.strip()}")
    payload = json.loads(result.stdout)
    streams = payload.get("streams", [])
    if not streams:
        raise RuntimeError("No audio stream found in the selected input file")
    stream = streams[0]
    file_format = payload.get("format", {})
    duration_raw = stream.get("duration") or file_format.get("duration")
    if duration_raw is None:
        raise RuntimeError("Could not determine the selected input duration")
    return {
        "command": command,
        "format_name": file_format.get("format_name"),
        "size_bytes": int(file_format.get("size")) if file_format.get("size") else path.stat().st_size,
        "duration_seconds": round(float(duration_raw), 6),
        "codec_name": stream.get("codec_name"),
        "sample_rate": int(stream["sample_rate"]) if stream.get("sample_rate") else None,
        "channels": int(stream["channels"]) if stream.get("channels") else None,
        "stream_duration_seconds": (
            round(float(stream["duration"]), 6) if stream.get("duration") else None
        ),
    }


def model_preflight() -> dict:
    """Verify both model files by size and full SHA-256 before any load."""
    catalog_path = MODEL_DIR / "download_checks.json"
    if not catalog_path.is_file():
        raise RuntimeError(f"Required model catalog is missing: {catalog_path}")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    entry = catalog.get("demucs_download_list", {}).get("Demucs v4: htdemucs_6s")
    if not entry:
        raise RuntimeError("Catalog does not contain htdemucs_6s")
    if set(entry) != set(MODEL_SPECS):
        raise RuntimeError(f"Unexpected htdemucs_6s file set in catalog: {sorted(entry)}")

    unexpected_th = sorted(
        path.name for path in MODEL_DIR.glob("*.th") if path.name not in MODEL_SPECS
    )
    if unexpected_th:
        raise RuntimeError(f"Unexpected .th files in Phase 02 model directory: {unexpected_th}")

    records = {}
    for filename, spec in MODEL_SPECS.items():
        path = MODEL_DIR / filename
        if not path.is_file():
            raise RuntimeError(f"Missing model file: {path}")
        actual_size = path.stat().st_size
        actual_hash = sha256_file(path)
        if actual_size != spec["size"]:
            raise RuntimeError(
                f"Model size mismatch for {filename}: expected {spec['size']}, got {actual_size}"
            )
        if actual_hash.lower() != spec["sha256"].lower():
            raise RuntimeError(
                f"Model SHA-256 mismatch for {filename}: expected {spec['sha256']}, got {actual_hash}"
            )
        records[filename] = {
            "path": str(path),
            "size": actual_size,
            "sha256": actual_hash,
            "verified": True,
        }
    return {
        "catalog": {
            "path": str(catalog_path),
            "sha256": sha256_file(catalog_path),
            "model_key": "Demucs v4: htdemucs_6s",
        },
        "files": records,
    }


def refresh_input_hash(metadata: dict, input_path: Path) -> bool:
    current_hash = sha256_file(input_path) if input_path.is_file() else None
    expected_before = metadata.get("input_audio", {}).get("sha256_before")
    metadata["input_audio"]["sha256_after"] = current_hash
    metadata["input_audio"]["unchanged"] = bool(
        current_hash is not None
        and expected_before is not None
        and current_hash == expected_before
    )
    return bool(metadata["input_audio"]["unchanged"])


def run_inference(input_path: Path, raw_dir: Path, device: str) -> dict:
    """Run the full-track Python API call with instrumentation and no fallback."""
    from audio_separator.separator import Separator

    import audio_separator.separator.architectures.demucs_separator as demucs_module

    raw_dir.mkdir(parents=True, exist_ok=False)

    random.seed(SEED)
    np.random.seed(SEED)
    torch.manual_seed(SEED)
    use_cuda = device == "cuda"
    if use_cuda:
        torch.cuda.manual_seed_all(SEED)

    def synchronize():
        if use_cuda:
            torch.cuda.synchronize()

    def reset_peak():
        if use_cuda:
            torch.cuda.reset_peak_memory_stats(0)

    def memory_allocated():
        return torch.cuda.memory_allocated(0) if use_cuda else None

    def memory_reserved():
        return torch.cuda.memory_reserved(0) if use_cuda else None

    def peak_allocated():
        return torch.cuda.max_memory_allocated(0) if use_cuda else None

    def peak_reserved():
        return torch.cuda.max_memory_reserved(0) if use_cuda else None

    separator = None
    state: dict = {}
    setup_seconds = 0.0
    load_model_call_seconds = 0.0
    api_separate_seconds = 0.0
    output_files: list[str] = []
    status = "error"
    error: str | None = None
    error_trace: str | None = None
    free_before: int | None = None
    gpu_before: list[dict] = []

    original_get = demucs_module.get_demucs_model
    original_demix = demucs_module.DemucsSeparator.demix_demucs

    def wrapped_get_demucs_model(*args, **kwargs):
        if "load_start" not in state:
            synchronize()
            state["load_start"] = time.perf_counter()
            state["load_start_allocated_bytes"] = memory_allocated()
        return original_get(*args, **kwargs)

    def wrapped_demix(self, mix):
        # The model has now been loaded, moved to the selected device and put
        # into eval() mode.  Capture the real end of weight loading here.
        synchronize()
        state["demix_entry"] = time.perf_counter()
        state["after_load_allocated_bytes"] = memory_allocated()
        state["after_load_reserved_bytes"] = memory_reserved()
        state["after_load_free_bytes"] = torch.cuda.mem_get_info(0)[0] if use_cuda else None
        state["load_peak_allocated_bytes"] = peak_allocated()
        state["load_peak_reserved_bytes"] = peak_reserved()
        model = self.demucs_model_instance
        state["model_class"] = type(model).__name__
        state["model_sources"] = list(getattr(model, "sources", []))
        state["model_device"] = str(next(model.parameters()).device)
        state["model_parameter_count"] = int(
            sum(parameter.numel() for parameter in model.parameters())
        )
        inner_models = getattr(model, "models", None)
        if inner_models is not None:
            state["submodel_count"] = len(inner_models)
            state["submodel_segments"] = [
                getattr(submodel, "segment", None) for submodel in inner_models
            ]
        else:
            state["submodel_count"] = 1
            state["submodel_segments"] = [getattr(model, "segment", None)]
        state["inference_finished"] = False
        state["inference_error"] = None
        if not state["model_device"].startswith(device):
            state["inference_error"] = (
                f"Model is not on selected device {device} (actual={state['model_device']})"
            )
            raise RuntimeError(state["inference_error"])

        reset_peak()
        sampler = GpuSampler(interval_seconds=0.5) if use_cuda else None
        if sampler is not None:
            state["gpu_sampler"] = sampler
            sampler.start()
        state["inference_start"] = time.perf_counter()
        try:
            result = original_demix(self, mix)
            state["inference_finished"] = True
            return result
        except BaseException as exc:  # noqa: BLE001
            state["inference_error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            try:
                synchronize()
            except Exception as exc:  # noqa: BLE001
                state["inference_final_sync_error"] = f"{type(exc).__name__}: {exc}"
            state["inference_end"] = time.perf_counter()
            state["inference_seconds"] = (
                state["inference_end"] - state["inference_start"]
            )
            state["inference_peak_allocated_bytes"] = peak_allocated()
            state["inference_peak_reserved_bytes"] = peak_reserved()
            if sampler is not None:
                sampler.stop()
                state["gpu_samples"] = sampler.samples
                state["gpu_sampler_error"] = sampler.error
            state.pop("gpu_sampler", None)

    t_total_start = time.perf_counter()
    try:
        if use_cuda:
            torch.cuda.empty_cache()
            synchronize()
            free_before, _ = torch.cuda.mem_get_info(0)
            gpu_before = nvidia_smi_snapshot()

        setup_start = time.perf_counter()
        separator = Separator(
            model_file_dir=str(MODEL_DIR),
            output_dir=str(raw_dir),
            output_format=OUTPUT_FORMAT,
            sample_rate=SAMPLE_RATE,
            use_soundfile=USE_SOUNDFILE,
            use_autocast=USE_AUTOCAST,
            demucs_params={
                "segment_size": str(SEGMENT_SIZE),
                "shifts": SHIFTS,
                "overlap": OVERLAP,
                "segments_enabled": SEGMENTS_ENABLED,
            },
        )
        setup_seconds = time.perf_counter() - setup_start

        configure_separator_device(separator, device)
        synchronize()
        reset_peak()
        load_call_start = time.perf_counter()
        separator.load_model(model_filename=MODEL_FILENAME)
        load_model_call_seconds = time.perf_counter() - load_call_start
        synchronize()
        state["after_model_class_load_allocated_bytes"] = memory_allocated()
        state["after_model_class_load_reserved_bytes"] = memory_reserved()

        demucs_module.get_demucs_model = wrapped_get_demucs_model
        demucs_module.DemucsSeparator.demix_demucs = wrapped_demix
        try:
            reset_peak()
            separate_start = time.perf_counter()
            output_files = separator.separate(str(input_path))
            api_separate_seconds = time.perf_counter() - separate_start
            status = "success"
        finally:
            demucs_module.get_demucs_model = original_get
            demucs_module.DemucsSeparator.demix_demucs = original_demix
    except BaseException as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        error_trace = traceback.format_exc()
        status = "oom" if is_oom(exc) else "error"
        api_separate_seconds = time.perf_counter() - t_total_start
    finally:
        if separator is not None:
            try:
                del separator
            except Exception:
                pass
        gc.collect()
        try:
            if use_cuda:
                torch.cuda.empty_cache()
        except Exception:
            pass

    state.pop("gpu_sampler", None)
    gpu_samples = state.pop("gpu_samples", [])
    gpu_stats = nvidia_util_stats(gpu_samples)
    return {
        "attempted_segment_size": SEGMENT_SIZE,
        "fallback_used": False,
        "status": status,
        "is_cuda_oom": status == "oom",
        "error": error,
        "error_trace": error_trace,
        "input_path": str(input_path),
        "raw_dir": str(raw_dir),
        "api_output_files": [str(item) for item in output_files],
        "timing": {
            "separator_setup_seconds": round(setup_seconds, 6),
            "separator_load_model_call_seconds": round(load_model_call_seconds, 6),
            "demucs_weight_load_seconds": (
                round(state["demix_entry"] - state["load_start"], 6)
                if "demix_entry" in state and "load_start" in state
                else None
            ),
            "inference_seconds": (
                round(state["inference_seconds"], 6)
                if "inference_seconds" in state
                else None
            ),
            "api_separate_seconds": round(api_separate_seconds, 6),
            "attempt_wall_seconds": round(time.perf_counter() - t_total_start, 6),
        },
        "gpu": {
            "attempt_free_before_bytes": free_before,
            "attempt_nvidia_smi_before": gpu_before,
            "load_start_allocated_bytes": state.get("load_start_allocated_bytes"),
            "after_model_class_load_allocated_bytes": state.get(
                "after_model_class_load_allocated_bytes"
            ),
            "after_model_class_load_reserved_bytes": state.get(
                "after_model_class_load_reserved_bytes"
            ),
            "after_load_allocated_bytes": state.get("after_load_allocated_bytes"),
            "after_load_reserved_bytes": state.get("after_load_reserved_bytes"),
            "after_load_free_bytes": state.get("after_load_free_bytes"),
            "load_peak_allocated_bytes": state.get("load_peak_allocated_bytes"),
            "load_peak_reserved_bytes": state.get("load_peak_reserved_bytes"),
            "inference_peak_allocated_bytes": state.get("inference_peak_allocated_bytes"),
            "inference_peak_reserved_bytes": state.get("inference_peak_reserved_bytes"),
            "gpu_sampler": gpu_stats,
            "gpu_sampler_error": state.get("gpu_sampler_error"),
            "final_sync_error": state.get("inference_final_sync_error"),
        },
        "model": {
            "class": state.get("model_class"),
            "sources": state.get("model_sources"),
            "device": state.get("model_device"),
            "parameter_count": state.get("model_parameter_count"),
            "submodel_count": state.get("submodel_count"),
            "submodel_segments": state.get("submodel_segments"),
            "inference_finished": state.get("inference_finished"),
            "inference_error": state.get("inference_error"),
        },
        "gpu_samples": gpu_samples,
    }


def raw_output_candidates(output_files: list[str], raw_dir: Path) -> list[Path]:
    candidates: list[Path] = []
    for item in output_files:
        path = Path(item)
        if not path.is_absolute():
            path = raw_dir / path
        if path.is_file() and path not in candidates:
            candidates.append(path)
    for path in sorted(raw_dir.glob("*.wav")):
        if path not in candidates:
            candidates.append(path)
    return candidates


def identify_stems(output_files: list[str], raw_dir: Path) -> dict[str, Path]:
    mapping: dict[str, Path] = {}
    candidates = raw_output_candidates(output_files, raw_dir)
    for path in candidates:
        lower_name = path.name.lower()
        for stem, label in STEM_LABELS.items():
            if f"({label.lower()})" in lower_name or f"_{stem}_" in lower_name:
                mapping.setdefault(stem, path)
    missing = set(STEM_ORDER) - set(mapping)
    if missing:
        listing = "\n".join(f"  {path}" for path in candidates) or "  (none)"
        raise RuntimeError(
            f"Could not identify all six stems; missing={sorted(missing)}\n{listing}"
        )
    return mapping


def copy_canonical_stems(mapping: dict[str, Path], run_dir: Path) -> dict[str, Path]:
    final_paths: dict[str, Path] = {}
    for stem in STEM_ORDER:
        destination = run_dir / f"{stem}.wav"
        if destination.exists():
            raise RuntimeError(f"Refusing to overwrite an existing output: {destination}")
        publish_wav_atomic(mapping[stem], destination)
        final_paths[stem] = destination
    return final_paths


def run_validation(
    run_dir: Path, metadata_path: Path, input_path: Path
) -> tuple[subprocess.CompletedProcess, dict | None, str]:
    if not VALIDATOR_PATH.is_file():
        raise RuntimeError(f"Automatic validator not found: {VALIDATOR_PATH}")
    verification_path = run_dir / VERIFICATION_FILENAME
    validation_log_path = run_dir / VALIDATION_LOG_FILENAME
    command = [
        sys.executable,
        "-E",
        "-B",
        str(VALIDATOR_PATH),
        "--full-dir",
        str(run_dir),
        "--metadata",
        str(metadata_path),
        "--input",
        str(input_path),
        "--model-dir",
        str(MODEL_DIR),
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3600,
        )
        validation_log = completed.stdout + (
            "\n--- STDERR ---\n" + completed.stderr if completed.stderr else ""
        )
    except subprocess.TimeoutExpired as exc:
        validation_log = (
            f"Automatic validation timed out after {exc.timeout} seconds.\n"
            f"stdout={exc.stdout!r}\nstderr={exc.stderr!r}\n"
        )
        completed = subprocess.CompletedProcess(command, 124, "", "automatic validation timeout")
    validation_log_path.write_text(validation_log, encoding="utf-8")
    verification = None
    if verification_path.is_file():
        try:
            verification = json.loads(verification_path.read_text(encoding="utf-8"))
        except Exception:
            verification = None
    return completed, verification, validation_log


def main() -> int:
    global MODEL_DIR
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument(
        "audio_file",
        help="Any single audio file readable by the installed FFmpeg/librosa stack.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help=(
            "Optional new output directory. If omitted, a unique directory "
            "under output/phase02_htdemucs_6s/full_run/ is created."
        ),
    )
    args = parser.parse_args()
    MODEL_DIR = args.model_dir.resolve()

    overall_start = time.perf_counter()
    started_at = utc_now()

    # Keep failures before output-directory creation visible and side-effect free.
    try:
        require_isolated_python()
        input_path = resolve_input_audio(args.audio_file)
        run_dir = resolve_run_directory(input_path, args.output_dir)
        ensure_run_directory_available(run_dir)
        input_hash_before = sha256_file(input_path)
        input_probe = probe_audio_file(input_path)
        model_info = model_preflight()
        if not VALIDATOR_PATH.is_file():
            raise RuntimeError(f"Automatic validator not found: {VALIDATOR_PATH}")
        device = select_compute_device()
        use_cuda = device == "cuda"
    except BaseException as exc:  # noqa: BLE001
        print("=" * 78, file=sys.stderr)
        print("FULL_RUN_PREFLIGHT_FAILED", file=sys.stderr)
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        print("=" * 78, file=sys.stderr)
        return 2

    run_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = run_dir / RAW_DIRNAME
    metadata_path = run_dir / METADATA_FILENAME
    verification_path = run_dir / VERIFICATION_FILENAME
    validation_log_path = run_dir / VALIDATION_LOG_FILENAME
    logger = configure_logging(run_dir / LOG_FILENAME)

    metadata: dict = {
        "phase": "02.2_full",
        "script": str(Path(__file__).resolve()),
        "started_at_utc": started_at,
        "finished_at_utc": None,
        "status": "running",
        "inference_status": "pending",
        "validation_status": "pending",
        "full_song_inference_performed": False,
        "quality_acceptance": "not_evaluated_pending_human_listening",
        "project_root": str(ROOT),
        "command": [sys.executable, *sys.argv],
        "isolated_python": {
            "ignore_environment": bool(sys.flags.ignore_environment),
            "dont_write_bytecode": bool(sys.dont_write_bytecode),
        },
        "input_audio": {
            "path": str(input_path),
            "name": input_path.name,
            "size_bytes": input_path.stat().st_size,
            "sha256_before": input_hash_before,
            "sha256_after": None,
            "unchanged": None,
            "probe": input_probe,
        },
        "run_output_dir": str(run_dir),
        "models": model_info,
        "parameters": {
            "model_filename": MODEL_FILENAME,
            "segment_size": SEGMENT_SIZE,
            "shifts": SHIFTS,
            "overlap": OVERLAP,
            "segments_enabled": SEGMENTS_ENABLED,
            "use_autocast": USE_AUTOCAST,
            "use_soundfile": USE_SOUNDFILE,
            "output_format": OUTPUT_FORMAT,
            "sample_rate": SAMPLE_RATE,
            "seed": SEED,
            "input_source": str(input_path),
            "input_kind": "audio_file_full_track",
            "selected_device": device,
            "oom_retry_policy": "none; stop on CUDA OOM",
        },
        "environment": None,
        "gpu_before_run": None,
        "inference": None,
        "outputs": None,
        "validation": {"status": "not_run"},
        "errors": [],
        "notes": [
            "Full-track separation for the audio file selected on the command line.",
            "The selected audio file is passed to the audio-separator Python API without conversion.",
            "Input SHA-256 is recorded before and after the run; any input file is accepted.",
            "The selected compute device is used for the entire run; CUDA OOM stops the run.",
            "Audio quality is not accepted automatically; listening is still required.",
        ],
    }

    inference_success = False
    final_status = "failed"
    validation_summary: dict | None = None

    try:
        gpu_props = None
        if use_cuda:
            torch.cuda.init()
            torch.cuda.empty_cache()
            torch.cuda.synchronize()
            free_before, total_before = torch.cuda.mem_get_info(0)
            gpu_props = torch.cuda.get_device_properties(0)
            metadata["gpu_before_run"] = {
                "torch_free_bytes": int(free_before),
                "torch_total_bytes": int(total_before),
                "torch_free_gib": round(free_before / 1024**3, 3),
                "nvidia_smi": nvidia_smi_snapshot(),
            }
        metadata["environment"] = {
            "platform": platform.platform(),
            "python": sys.version,
            "python_executable": sys.executable,
            "torch": torch.__version__,
            "torch_cuda": torch.version.cuda,
            "cudnn": torch.backends.cudnn.version(),
            "cuda_available": bool(torch.cuda.is_available()),
            "selected_device": device,
            "gpu_name": gpu_props.name if gpu_props else None,
            "compute_capability": list(torch.cuda.get_device_capability(0)) if use_cuda else None,
            "gpu_total_memory_bytes": int(gpu_props.total_memory) if gpu_props else None,
            "gpu_total_memory_gib": round(gpu_props.total_memory / 1024**3, 3) if gpu_props else None,
            "audio_separator": importlib.metadata.version("audio-separator"),
            "python_flags": list(sys.flags),
            "isolated_python": True,
        }

        logger.info("=" * 78)
        logger.info("Phase 02 full-track htdemucs_6s separation (arbitrary input)")
        logger.info("=" * 78)
        logger.info("Input audio: %s", input_path)
        logger.info("Input SHA-256 before: %s", input_hash_before)
        logger.info("Input probe: %s", json.dumps(input_probe, ensure_ascii=False))
        logger.info(
            "Parameters: model=%s; segment_size=%s; shifts=%s; overlap=%s; segments_enabled=%s; "
            "use_autocast=%s; use_soundfile=%s; format=%s; sr=%s; seed=%s",
            MODEL_FILENAME,
            SEGMENT_SIZE,
            SHIFTS,
            OVERLAP,
            SEGMENTS_ENABLED,
            USE_AUTOCAST,
            USE_SOUNDFILE,
            OUTPUT_FORMAT,
            SAMPLE_RATE,
            SEED,
        )
        logger.info("Output directory: %s", run_dir)
        logger.info("Automatic validator: %s", VALIDATOR_PATH)
        for filename, record in model_info["files"].items():
            logger.info("Model file %s: %s bytes, SHA-256 %s", filename, record["size"], record["sha256"])
        logger.info("Selected device: %s (%s)", device, gpu_props.name if gpu_props else "CPU")
        logger.info(
            "PyTorch=%s; CUDA=%s; audio-separator=%s",
            torch.__version__,
            torch.version.cuda,
            importlib.metadata.version("audio-separator"),
        )

        inference_result = run_inference(input_path, raw_dir, device)
        metadata["inference"] = inference_result
        metadata["inference_status"] = inference_result["status"]

        timing = inference_result["timing"]
        gpu = inference_result["gpu"]
        logger.info(
            "Inference result: %s; segment_size=%s; fallback_used=%s; is_cuda_oom=%s",
            inference_result["status"],
            SEGMENT_SIZE,
            inference_result["fallback_used"],
            inference_result["is_cuda_oom"],
        )
        logger.info(
            "Timing: setup=%.3fs; load_model_call=%.3fs; weight_load=%s; inference=%s; "
            "api_separate=%.3fs; attempt_wall=%.3fs",
            timing.get("separator_setup_seconds") or 0.0,
            timing.get("separator_load_model_call_seconds") or 0.0,
            timing.get("demucs_weight_load_seconds"),
            timing.get("inference_seconds"),
            timing.get("api_separate_seconds") or 0.0,
            timing.get("attempt_wall_seconds") or 0.0,
        )
        if gpu.get("after_load_allocated_bytes") is not None:
            logger.info(
                "After model load: allocated=%.2f MiB, reserved=%.2f MiB, free=%.2f MiB",
                gpu["after_load_allocated_bytes"] / 1024 / 1024,
                gpu["after_load_reserved_bytes"] / 1024 / 1024,
                gpu["after_load_free_bytes"] / 1024 / 1024,
            )
        if gpu.get("inference_peak_allocated_bytes") is not None:
            logger.info(
                "Inference peak: allocated=%.2f MiB, reserved=%.2f MiB; "
                "nvidia-smi util max=%s%% (%s samples)",
                gpu["inference_peak_allocated_bytes"] / 1024 / 1024,
                gpu["inference_peak_reserved_bytes"] / 1024 / 1024,
                gpu.get("gpu_sampler", {}).get("utilization_max_percent"),
                gpu.get("gpu_sampler", {}).get("sample_count"),
            )
        if inference_result["status"] != "success":
            if inference_result["status"] == "oom":
                logger.error("CUDA OOM during full-track inference; no retry and no CPU fallback")
            else:
                logger.error("Full-track inference failed: %s", inference_result["error"])
            raise RuntimeError(
                f"Full-track inference failed with status={inference_result['status']}"
            )

        inference_success = True
        metadata["full_song_inference_performed"] = True

        raw_mapping = identify_stems(inference_result["api_output_files"], raw_dir)
        logger.info("Identified raw stems: %s", {stem: path.name for stem, path in raw_mapping.items()})
        final_paths = copy_canonical_stems(raw_mapping, run_dir)
        metadata["outputs"] = {
            "canonical_dir": str(run_dir),
            "canonical": {
                stem: {"path": str(path), "size_bytes": path.stat().st_size}
                for stem, path in final_paths.items()
            },
            "raw_dir": str(raw_dir),
            "raw_files": {
                stem: {"path": str(raw_mapping[stem]), "name": raw_mapping[stem].name}
                for stem in STEM_ORDER
            },
        }
        logger.info("Canonical six-stem WAV files copied to %s", run_dir)

        if not refresh_input_hash(metadata, input_path):
            raise RuntimeError("Input audio SHA-256 changed during inference")

        # Write metadata before invoking the independent validator.
        metadata["status"] = "inference_complete_pending_validation"
        metadata["validation_status"] = "pending"
        write_json(metadata_path, metadata)
        logger.info("Pre-validation metadata written: %s", metadata_path)

        validation_command = [
            sys.executable,
            "-E",
            "-B",
            str(VALIDATOR_PATH),
            "--full-dir",
            str(run_dir),
            "--metadata",
            str(metadata_path),
            "--input",
            str(input_path),
        ]
        logger.info("Running independent validation: %s", validation_command)
        completed, verification, validation_log = run_validation(run_dir, metadata_path, input_path)

        validation_summary = {
            "invoked": True,
            "script": str(VALIDATOR_PATH),
            "command": validation_command,
            "returncode": completed.returncode,
            "stdout_stderr_log": str(validation_log_path),
            "verification_json": str(verification_path),
            "verification_present": verification is not None,
        }
        if verification is not None:
            validation_summary.update(
                {
                    "status": verification.get("status"),
                    "technical_checks_passed": verification.get("technical_checks_passed"),
                    "audio_quality_acceptance": verification.get("audio_quality_acceptance"),
                    "warnings": verification.get("warnings", []),
                    "check_count": len(verification.get("checks", {})),
                    "failed_checks": [
                        name
                        for name, passed in verification.get("checks", {}).items()
                        if not passed
                    ],
                }
            )
        metadata["validation"] = validation_summary
        metadata["validation_status"] = validation_summary.get("status")

        technical_pass = (
            completed.returncode == 0
            and verification is not None
            and verification.get("technical_checks_passed") is True
        )
        if technical_pass:
            final_status = "success"
            metadata["status"] = "success"
            logger.info(
                "Automatic validation passed: status=%s; checks=%s; warnings=%s",
                verification.get("status"),
                len(verification.get("checks", {})),
                len(verification.get("warnings", [])),
            )
        else:
            final_status = "validation_failed"
            metadata["status"] = "validation_failed"
            metadata["errors"].append(
                "Automatic validation failed; inspect "
                f"{verification_path} and {validation_log_path}"
            )
            logger.error(
                "Automatic validation failed: returncode=%s; verification_present=%s",
                completed.returncode,
                verification is not None,
            )
        if verification is not None and verification.get("warnings"):
            for warning in verification.get("warnings", []):
                logger.warning("Audio quality warning: %s", warning)

    except BaseException as exc:  # noqa: BLE001
        if metadata.get("status") != "validation_failed":
            metadata["status"] = "failed"
        final_status = (
            "validation_failed" if metadata.get("status") == "validation_failed" else "failed"
        )
        metadata["errors"].append(f"{type(exc).__name__}: {exc}")
        metadata["failure_traceback"] = traceback.format_exc()
        logger.exception("Phase 02 full-track run failed")
    finally:
        try:
            input_unchanged = refresh_input_hash(metadata, input_path)
            if not input_unchanged:
                metadata["errors"].append(
                    "Input audio SHA-256 changed or could not be verified after the run"
                )
                metadata["status"] = "failed"
                final_status = "failed"
            elif metadata.get("status") == "success":
                final_status = "success"
        except Exception as exc:  # noqa: BLE001
            metadata["errors"].append(
                f"Could not verify input audio hash after run: {type(exc).__name__}: {exc}"
            )
            metadata["status"] = "failed"
            final_status = "failed"

        metadata["finished_at_utc"] = utc_now()
        metadata["total_wall_seconds"] = round(time.perf_counter() - overall_start, 6)
        metadata["full_song_inference_performed"] = bool(inference_success)
        metadata["gpu_after_run"] = {
            "torch_allocated_bytes": (
                int(torch.cuda.memory_allocated(0)) if use_cuda else None
            ),
            "torch_reserved_bytes": (
                int(torch.cuda.memory_reserved(0)) if use_cuda else None
            ),
            "nvidia_smi": nvidia_smi_snapshot() if use_cuda else [],
        }
        try:
            write_json(metadata_path, metadata)
            logger.info("Metadata written: %s", metadata_path)
            logger.info("Final status: %s", metadata["status"])
            logger.info("Inference status: %s", metadata["inference_status"])
            logger.info("Validation status: %s", metadata["validation_status"])
            logger.info("Full-track inference performed: %s", metadata["full_song_inference_performed"])
            logger.info("Audio quality acceptance: %s", metadata["quality_acceptance"])
        except Exception as exc:  # noqa: BLE001
            print(f"Could not write final metadata: {type(exc).__name__}: {exc}", file=sys.stderr)
            final_status = "failed"

    if final_status == "success":
        result_label = (
            "TECHNICAL_PASS_WITH_WARNINGS"
            if validation_summary and validation_summary.get("warnings")
            else "TECHNICAL_PASS"
        )
        print("=" * 78)
        print(f"FULL_RUN_RESULT={result_label}")
        print(f"INPUT_AUDIO={input_path}")
        print(f"RUN_OUTPUT_DIR={run_dir}")
        print(f"METADATA={metadata_path}")
        print(f"VERIFICATION={verification_path}")
        if validation_summary and validation_summary.get("status"):
            print(f"VALIDATION_STATUS={validation_summary['status']}")
        if validation_summary and validation_summary.get("warnings"):
            print(f"QUALITY_WARNINGS={len(validation_summary['warnings'])}")
            for warning in validation_summary["warnings"]:
                print(f"  - {warning}")
        print("AUDIO_QUALITY_ACCEPTANCE=not_evaluated_pending_human_listening")
        print("=" * 78)
        return 0
    print("=" * 78)
    print(f"FULL_RUN_RESULT=FAILED ({metadata.get('status')})")
    print(f"INPUT_AUDIO={input_path}")
    print(f"RUN_OUTPUT_DIR={run_dir}")
    print(f"METADATA={metadata_path}")
    print("=" * 78)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
