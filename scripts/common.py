"""Shared helpers for the MusicSeparation_AI BS-RoFormer pipeline."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = PROJECT_ROOT / "input"
OUTPUT_DIR = PROJECT_ROOT / "output"
MODELS_DIR = PROJECT_ROOT / "models"
LOGS_DIR = PROJECT_ROOT / "logs"
DOCS_DIR = PROJECT_ROOT / "docs"

MODEL_FILENAME = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
MODEL_CONFIG_FILENAME = "model_bs_roformer_ep_317_sdr_12.9755.yaml"
MODEL_SHA256 = "5b84f37e8d444c8cb30c79d77f613a41c05868ff9c9ac6c7049c00aefae115aa"
MODEL_CONFIG_SHA256 = "2bfdd16c656bd9519aba757cc4f8834b7ede675eb1e00ec4772d74ae1c41af7f"
MODEL_DISPLAY_NAME = "BS-RoFormer-ViperX-1297"

AUDIO_EXTENSIONS = {".ogg", ".wav", ".flac", ".mp3", ".m4a"}


def select_compute_device() -> str:
    """Use working CUDA hardware when available, otherwise PyTorch CPU."""
    import torch

    requested = os.environ.get("MUSICSEP_DEVICE", "auto").lower()
    if requested not in {"auto", "cpu", "cuda"}:
        raise PipelineError("MUSICSEP_DEVICE must be auto, cpu or cuda")
    if requested != "cpu" and torch.cuda.is_available():
        try:
            probe = torch.ones(1, device="cuda") + 1
            torch.cuda.synchronize()
            del probe
            return "cuda"
        except RuntimeError:
            if requested == "cuda":
                raise
    if requested == "cuda":
        raise PipelineError("A working CUDA GPU was explicitly requested but is unavailable.")
    torch.set_num_threads(min(8, os.cpu_count() or 1))
    return "cpu"


def configure_separator_device(separator, device: str) -> None:
    """Use the selected device and keep library model acquisition local."""
    def require_local_asset(_url, output_path):
        if not Path(output_path).is_file():
            raise PipelineError(f"Local model asset is missing: {Path(output_path).name}. Reinstall or import the model.")

    # audio-separator 0.30.2 otherwise downloads missing assets inside load_model.
    separator.download_file_if_not_exists = require_local_asset
    if device == "cpu":
        import torch
        separator.torch_device = torch.device("cpu")
        separator.onnx_execution_provider = ["CPUExecutionProvider"]


def publish_wav_atomic(source: Path, destination: Path) -> None:
    """Publish a complete canonical WAV while retaining the raw output."""
    temporary = destination.with_name(destination.name + ".part")
    shutil.copyfile(source, temporary)
    os.replace(temporary, destination)


class PipelineError(RuntimeError):
    """A user-facing pipeline failure."""


def configure_stdio() -> None:
    """Make redirected Windows console output safe for UTF-8 paths/text."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def configure_logging(log_path: Path, level: int = logging.INFO) -> logging.Logger:
    """Configure a UTF-8 file log plus console output."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler(stream=sys.stdout)
    console_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    # audio-separator installs its own stream handler; do not duplicate it in files.
    logging.getLogger("audio_separator").propagate = True
    logger = logging.getLogger("musicsep")
    logger.info("Log file: %s", log_path)
    return logger


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def timestamp_slug() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def safe_slug(name: str, max_length: int = 60) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", stem, flags=re.UNICODE)
    stem = re.sub(r"_+", "_", stem).strip("._-")
    return (stem or "audio")[:max_length]


def sha256_file(path: Path, chunk_size: int = 4 * 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{size} B"


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def find_executable(*candidates: str) -> str:
    for candidate in candidates:
        if not candidate:
            continue
        found = shutil.which(candidate)
        if found:
            return found
        path = Path(candidate)
        if path.is_file():
            return str(path)
    raise PipelineError(
        "Required executable not found. Install ffmpeg/ffprobe or add them to PATH."
    )


def ffmpeg_path() -> str:
    return find_executable("ffmpeg")


def ffprobe_path() -> str:
    return find_executable("ffprobe")


def run_capture(command: Sequence[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise PipelineError(f"Executable not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PipelineError(f"Command timed out after {timeout}s: {' '.join(command)}") from exc


def probe_audio(path: Path) -> dict[str, Any]:
    """Return ffprobe JSON plus a few flattened convenience fields."""
    result = run_capture(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-print_format",
            "json",
            str(path),
        ],
        timeout=120,
    )
    if result.returncode != 0:
        raise PipelineError(f"ffprobe failed for {path}:\n{result.stderr}")
    data = json.loads(result.stdout)
    audio_streams = [
        stream for stream in data.get("streams", []) if stream.get("codec_type") == "audio"
    ]
    if not audio_streams:
        raise PipelineError(f"No audio stream found in {path}")
    stream = audio_streams[0]
    duration = data.get("format", {}).get("duration") or stream.get("duration")
    return {
        "raw": data,
        "path": str(path),
        "codec_name": stream.get("codec_name"),
        "sample_rate": int(stream.get("sample_rate", 0) or 0),
        "channels": int(stream.get("channels", 0) or 0),
        "sample_fmt": stream.get("sample_fmt"),
        "duration_seconds": round(float(duration), 6) if duration is not None else None,
        "size_bytes": int(data.get("format", {}).get("size", 0) or 0),
        "bit_rate": int(data.get("format", {}).get("bit_rate", 0) or 0),
        "format_name": data.get("format", {}).get("format_name"),
    }


def decode_to_wav(
    source: Path,
    destination: Path,
    sample_rate: int = 44100,
    channels: int = 2,
    codec: str = "pcm_f32le",
) -> dict[str, Any]:
    """Decode the first audio stream to a float32 WAV without touching the source."""
    if not source.is_file():
        raise PipelineError(f"Input audio does not exist: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.stem + ".part.wav")
    command = [
        ffmpeg_path(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        str(channels),
        "-ar",
        str(sample_rate),
        "-c:a",
        codec,
        str(temporary),
    ]
    result = run_capture(command, timeout=1800)
    if result.returncode != 0 or not temporary.is_file():
        temporary.unlink(missing_ok=True)
        raise PipelineError(
            f"ffmpeg decode failed (exit {result.returncode}) for {source}:\n{result.stderr}"
        )
    os.replace(temporary, destination)
    return probe_audio(destination)


def audio_stats(path: Path, with_waveform: bool = False) -> dict[str, Any]:
    """Read a WAV with soundfile and return objective quality/sanity metrics."""
    import numpy as np
    import soundfile as sf

    info = sf.info(str(path))
    data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
    if data.size == 0:
        raise PipelineError(f"Decoded audio is empty: {path}")
    absolute = np.abs(data)
    rms_per_channel = np.sqrt(np.mean(np.square(data.astype(np.float64)), axis=0))
    result: dict[str, Any] = {
        "path": str(path),
        "format": info.format,
        "subtype": info.subtype,
        "sample_rate": int(info.samplerate),
        "channels": int(info.channels),
        "frames": int(info.frames),
        "duration_seconds": round(float(info.frames) / float(info.samplerate), 6),
        "peak": round(float(absolute.max()), 8),
        "rms": round(float(np.sqrt(np.mean(np.square(data.astype(np.float64))))), 8),
        "rms_dbfs": round(
            float(20.0 * np.log10(max(float(np.sqrt(np.mean(np.square(data.astype(np.float64))))), 1e-12))),
            3,
        ),
        "peak_dbfs": round(float(20.0 * np.log10(max(float(absolute.max()), 1e-12))), 3),
        "dc_offset": round(float(np.mean(data.astype(np.float64))), 8),
        "all_finite": bool(np.isfinite(data).all()),
        "rms_per_channel": [round(float(value), 8) for value in rms_per_channel],
        "clipping_samples": int(np.count_nonzero(absolute > 1.0)),
    }
    if with_waveform:
        result["waveform"] = data
    return result


def load_wav(path: Path) -> tuple[Any, int]:
    import soundfile as sf

    data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
    return data, int(sample_rate)


def nvidia_smi_gpu() -> list[dict[str, Any]]:
    """Best-effort nvidia-smi GPU snapshot; never raises for reporting code."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return []
    command = [
        smi,
        "--query-gpu=index,name,driver_version,memory.total,memory.used,utilization.gpu",
        "--format=csv,noheader,nounits",
    ]
    result = subprocess.run(
        command, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        return []
    gpus: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 6:
            continue
        try:
            gpus.append(
                {
                    "index": int(parts[0]),
                    "name": parts[1],
                    "driver_version": parts[2],
                    "memory_total_mib": int(float(parts[3])),
                    "memory_used_mib": int(float(parts[4])),
                    "utilization_percent": int(float(parts[5])),
                }
            )
        except ValueError:
            continue
    return gpus


def nvidia_smi_compute_apps() -> list[dict[str, Any]]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return []
    result = subprocess.run(
        [
            smi,
            "--query-compute-apps=pid,process_name,used_gpu_memory",
            "--format=csv,noheader,nounits",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        return []
    apps: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            apps.append(
                {
                    "pid": int(parts[0]),
                    "process_name": parts[1],
                    "used_gpu_memory_mib": int(float(parts[2])),
                }
            )
        except ValueError:
            continue
    return apps


def newest_input_audio() -> Path:
    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    candidates = sorted(
        (
            path
            for path in INPUT_DIR.iterdir()
            if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise PipelineError(
            f"No audio found in {INPUT_DIR}. Put an OGG/WAV/FLAC file there (input is read-only)."
        )
    return candidates[0]


def ensure_model_files(model_dir: Path = MODELS_DIR) -> tuple[Path, Path]:
    model_path = model_dir / MODEL_FILENAME
    config_path = model_dir / MODEL_CONFIG_FILENAME
    missing = [str(path) for path in (model_path, config_path) if not path.is_file()]
    if missing:
        raise PipelineError(
            "BS-RoFormer model files are missing:\n  "
            + "\n  ".join(missing)
            + "\nRun: python scripts/download_model.py"
        )
    return model_path, config_path


def verify_sha256(path: Path, expected: str, label: str) -> None:
    actual = sha256_file(path)
    if actual.lower() != expected.lower():
        raise PipelineError(
            f"{label} SHA-256 mismatch:\n  file    : {path}\n"
            f"  expected: {expected}\n  actual  : {actual}"
        )


def package_versions() -> dict[str, str]:
    from importlib import metadata

    names = [
        "audio-separator",
        "beartype",
        "einops",
        "librosa",
        "numpy",
        "onnx",
        "onnxruntime",
        "onnx2torch",
        "rotary-embedding-torch",
        "scipy",
        "soundfile",
        "torch",
        "torchaudio",
        "torchvision",
    ]
    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "NOT INSTALLED"
    return versions


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:d}h {minutes:02d}m {secs:02d}s"
    return f"{minutes:02d}m {secs:02d}s"


def join_command(parts: Iterable[str]) -> str:
    return " ".join(f'"{part}"' if " " in part else part for part in parts)
