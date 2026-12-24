#!/usr/bin/env python
"""Verify the isolated Python environment, NVIDIA GPU, CUDA and audio tools."""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import shutil
import sys
import time
from pathlib import Path

from common import (
    AUDIO_EXTENSIONS,
    LOGS_DIR,
    MODEL_CONFIG_FILENAME,
    MODEL_CONFIG_SHA256,
    MODEL_FILENAME,
    MODEL_SHA256,
    MODELS_DIR,
    PipelineError,
    configure_logging,
    configure_stdio,
    ffmpeg_path,
    ffprobe_path,
    human_bytes,
    nvidia_smi_gpu,
    package_versions,
    probe_audio,
    run_capture,
    sha256_file,
    timestamp_slug,
    utc_now,
    write_json_atomic,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_PYTHON = (3, 11)


def _command_version(executable: str, args: list[str]) -> dict[str, str | int | None]:
    result = run_capture([executable, *args], timeout=30)
    first_line = (result.stdout or result.stderr).splitlines()[0] if (result.stdout or result.stderr) else ""
    return {
        "path": executable,
        "exit_code": result.returncode,
        "version": first_line.strip(),
    }


def collect_model_status() -> dict:
    status: dict = {"directory": str(MODELS_DIR), "files": {}}
    expected = {
        MODEL_FILENAME: MODEL_SHA256,
        MODEL_CONFIG_FILENAME: MODEL_CONFIG_SHA256,
    }
    for filename, expected_hash in expected.items():
        path = MODELS_DIR / filename
        item = {
            "path": str(path),
            "exists": path.is_file(),
            "expected_sha256": expected_hash,
        }
        if path.is_file():
            item["size_bytes"] = path.stat().st_size
            item["size_human"] = human_bytes(path.stat().st_size)
            actual = sha256_file(path)
            item["sha256"] = actual
            item["hash_ok"] = actual.lower() == expected_hash.lower()
        status["files"][filename] = item
    status["ready"] = all(item.get("hash_ok", False) for item in status["files"].values())
    return status


def collect_environment(check_model: bool = True, source: Path | None = None) -> tuple[dict, list[str], list[str]]:
    warnings: list[str] = []
    errors: list[str] = []
    running_python = Path(sys.executable).resolve()
    env_prefix = Path(sys.prefix).resolve()
    env_name = env_prefix.name
    isolated = (env_prefix / "conda-meta").is_dir() or (env_prefix / "pyvenv.cfg").is_file()

    if sys.version_info < (3, 10):
        errors.append(f"Python >=3.10 required; found {platform.python_version()}")
    if not isolated:
        errors.append(f"Interpreter does not look like a Conda env interpreter: {running_python}")
    if sys.version_info[:2] != EXPECTED_PYTHON:
        warnings.append(
            f"Project was verified on Python {EXPECTED_PYTHON[0]}.{EXPECTED_PYTHON[1]}; "
            f"current interpreter is {platform.python_version()}"
        )

    try:
        ffmpeg = _command_version(ffmpeg_path(), ["-version"])
    except PipelineError as exc:
        ffmpeg = {"error": str(exc)}
        errors.append(str(exc))
    try:
        ffprobe = _command_version(ffprobe_path(), ["-version"])
    except PipelineError as exc:
        ffprobe = {"error": str(exc)}
        errors.append(str(exc))

    torch_info: dict = {}
    gpu_test: dict = {}
    try:
        import torch

        properties = None
        if torch.cuda.is_available():
            properties = torch.cuda.get_device_properties(0)
        torch_info = {
            "version": torch.__version__,
            "cuda_available": bool(torch.cuda.is_available()),
            "cuda_version": torch.version.cuda,
            "cudnn_version": torch.backends.cudnn.version(),
            "device_count": torch.cuda.device_count(),
            "device_name": torch.cuda.get_device_name(0) if properties else None,
            "capability": list(torch.cuda.get_device_capability(0)) if properties else None,
            "total_memory_bytes": int(properties.total_memory) if properties else None,
            "total_memory_human": human_bytes(int(properties.total_memory)) if properties else None,
            "multi_processor_count": int(properties.multi_processor_count) if properties else None,
        }
        if not torch.cuda.is_available():
            warnings.append("CUDA unavailable; separation will run on CPU")
            gpu_test = {"passed": bool(torch.isfinite(torch.ones(2, 2) @ torch.ones(2, 2)).all().item()), "device": "cpu"}
        else:
            torch.cuda.init()
            start = time.perf_counter()
            left = torch.randn((1024, 1024), device="cuda", dtype=torch.float32)
            right = torch.randn((1024, 1024), device="cuda", dtype=torch.float32)
            product = left @ right
            torch.cuda.synchronize()
            elapsed = time.perf_counter() - start
            gpu_test = {
                "passed": bool(torch.isfinite(product).all().item()),
                "matrix_shape": [1024, 1024],
                "elapsed_seconds": round(elapsed, 4),
                "allocated_memory_mib": round(torch.cuda.memory_allocated(0) / 1024 / 1024, 2),
                "max_allocated_memory_mib": round(torch.cuda.max_memory_allocated(0) / 1024 / 1024, 2),
            }
            if not gpu_test["passed"]:
                errors.append("CUDA matrix multiplication returned non-finite values")
            del left, right, product
            torch.cuda.empty_cache()
    except Exception as exc:  # noqa: BLE001 - environment report must not crash
        errors.append(f"PyTorch/CUDA verification failed: {type(exc).__name__}: {exc}")
        torch_info = {"error": f"{type(exc).__name__}: {exc}"}

    model_status = collect_model_status() if check_model else {"checked": False}
    if check_model and not model_status.get("ready"):
        warnings.append("BS-RoFormer model files are not present or not yet verified; run download_model.py")

    input_files = []
    input_dir = PROJECT_ROOT / "input"
    if source is not None:
        source = source.expanduser().resolve()
        candidates = [source]
        if not source.is_file():
            errors.append(f"Input audio not found: {source}")
    else:
        candidates = sorted(input_dir.iterdir()) if input_dir.is_dir() else []
    for path in candidates:
        if path.is_file() and (source is not None or path.suffix.lower() in AUDIO_EXTENSIONS):
            entry = {"path": str(path), "size_bytes": path.stat().st_size}
            if source is not None or path.suffix.lower() == ".ogg":
                try:
                    entry["probe"] = {
                        key: value
                        for key, value in probe_audio(path).items()
                        if key not in {"raw", "path"}
                    }
                except Exception as exc:  # noqa: BLE001
                    entry["probe_error"] = f"{type(exc).__name__}: {exc}"
                    errors.append(f"Could not probe input audio: {exc}")
            input_files.append(entry)
    if source is None and not input_files:
        warnings.append(f"No supported input audio found in {input_dir}")

    nvidia = nvidia_smi_gpu()
    if not nvidia:
        warnings.append("nvidia-smi did not return GPU information")

    report = {
        "generated_at": utc_now(),
        "status": "PASS" if not errors else "FAIL",
        "errors": errors,
        "warnings": warnings,
        "project": {
            "root": str(PROJECT_ROOT),
            "requested_path": "D:\\MusicSeparation_AI",
            "requested_path_exists": Path("D:/MusicSeparation_AI").exists(),
            "working_directory": str(Path.cwd()),
        },
        "os": {
            "platform": platform.platform(),
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
        },
        "python": {
            "version": platform.python_version(),
            "executable": str(running_python),
            "prefix": str(env_prefix),
            "env_name": env_name,
            "isolated_conda_env": isolated,
            "base_prefix": str(Path(sys.base_prefix).resolve()),
            "site_packages": [path for path in sys.path if "site-packages" in path.lower()],
            "conda_prefix_env": os.environ.get("CONDA_PREFIX"),
        },
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "torch": torch_info,
        "gpu_test": gpu_test,
        "nvidia_smi": nvidia,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "packages": package_versions(),
        "model": model_status,
        "input_files": input_files,
    }
    return report, warnings, errors


def print_summary(report: dict) -> None:
    print("=" * 78)
    print("MusicSeparation_AI - environment check")
    print("=" * 78)
    print(f"Time          : {report['generated_at']}")
    print(f"Project       : {report['project']['root']}")
    print(
        "D: path       : "
        f"{report['project']['requested_path']} exists={report['project']['requested_path_exists']}"
    )
    print(f"OS            : {report['os']['platform']}")
    py = report["python"]
    print(f"Python        : {py['version']}  ({py['executable']})")
    print(f"Conda env     : {py['env_name']}  isolated={py['isolated_conda_env']}")
    torch_info = report.get("torch", {})
    print(f"PyTorch       : {torch_info.get('version', 'ERROR')}")
    print(f"CUDA runtime  : {torch_info.get('cuda_version', 'ERROR')}")
    print(f"cuDNN         : {torch_info.get('cudnn_version', 'ERROR')}")
    print(f"CUDA available: {torch_info.get('cuda_available', 'ERROR')}")
    print(f"GPU           : {torch_info.get('device_name', 'ERROR')}")
    print(f"VRAM          : {torch_info.get('total_memory_human', 'ERROR')}")
    print(f"Compute cap.  : {torch_info.get('capability', 'ERROR')}")
    gpu_test = report.get("gpu_test", {})
    print(f"CUDA matmul   : {gpu_test.get('passed', 'NOT RUN')}")
    print(f"ffmpeg        : {report.get('ffmpeg', {}).get('version', 'NOT FOUND')}")
    print(f"ffprobe       : {report.get('ffprobe', {}).get('version', 'NOT FOUND')}")
    model = report.get("model", {})
    print(f"Model ready   : {model.get('ready', 'NOT CHECKED')}")
    print(f"Input files   : {len(report.get('input_files', []))}")
    for warning in report.get("warnings", []):
        print(f"[WARN] {warning}")
    for error in report.get("errors", []):
        print(f"[ERROR] {error}")
    print(f"RESULT: {report['status']}")
    print("=" * 78)


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", type=Path, default=LOGS_DIR / "00_environment_check.json")
    parser.add_argument("--log", type=Path, default=LOGS_DIR / "00_environment_check.log")
    parser.add_argument("--skip-model-check", action="store_true")
    parser.add_argument("--require-model", action="store_true")
    parser.add_argument("--input", type=Path, default=None, help="Optional selected input audio file")
    args = parser.parse_args()

    logger = configure_logging(args.log)
    report, _, errors = collect_environment(check_model=not args.skip_model_check, source=args.input)
    if args.require_model and not report.get("model", {}).get("ready"):
        errors.append("--require-model was set but the verified BS-RoFormer model is not ready")
        report["errors"] = errors
        report["status"] = "FAIL"

    write_json_atomic(args.json_out, report)
    print_summary(report)
    logger.info("Environment report written to %s", args.json_out)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
