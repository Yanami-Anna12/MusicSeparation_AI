#!/usr/bin/env python
"""Run the locally imported BS-RoFormer SW six-stem research model."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np
import soundfile as sf
import torch
from scipy.signal import resample_poly
from math import gcd

from bs_roformer_sw import NAMES, separate_waveform
from common import select_compute_device
from model_manager import MODELS, verify_file


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    args = parser.parse_args()

    started = time.perf_counter()
    with sf.SoundFile(args.input) as source:
        source_rate = source.samplerate
        audio = source.read(dtype="float32", always_2d=True)
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)
    elif audio.shape[1] != 2:
        raise ValueError("SW 6stem 支持单声道或立体声输入。")
    if source_rate != 44100:
        divisor = gcd(source_rate, 44100)
        print(f"SW_PROGRESS 1 正在将 {source_rate} Hz 转换为 44100 Hz", flush=True)
        audio = resample_poly(audio, 44100 // divisor, source_rate // divisor, axis=0).astype(np.float32)
    if not np.isfinite(audio).all():
        raise ValueError("输入含 NaN 或 Inf。")

    model = MODELS["six_sw"]
    verify_file(args.model_dir / model.filename, model)
    config_digest = hashlib.sha256((args.model_dir / model.config).read_bytes()).hexdigest()
    if config_digest != model.config_sha256:
        raise ValueError("SW 模型配置 SHA-256 不匹配。")

    device = select_compute_device()
    print(f"SW_DEVICE {device}", flush=True)
    print("SW_PROGRESS 2 正在安全加载六轨模型", flush=True)

    def progress(percent: int) -> None:
        print(f"SW_PROGRESS {3 + percent * 88 // 100} 正在分离六条音轨", flush=True)

    result, performance = separate_waveform(
        audio, device, progress=progress, model_directory=args.model_dir,
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for name, stem in zip(NAMES, result):
        path = args.output_dir / f"{name}.wav"
        sf.write(path, stem, 44100, subtype="FLOAT")
        with sf.SoundFile(path) as check:
            if check.samplerate != 44100 or check.channels != 2 or check.frames != len(audio) or check.subtype != "FLOAT":
                raise ValueError(f"输出规格检查失败：{path.name}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        files.append({
            "stem": name,
            "name": path.name,
            "size": path.stat().st_size,
            "sha256": digest,
        })

    metadata = {
        "status": "PASS",
        "model": "BS-RoFormer SW 6stem",
        "device": device,
        "source_rate": 44100,
        "source_channels": 2,
        "source_frames": len(audio),
        "output_order": list(NAMES),
        "performance": performance,
        "wall_seconds": time.perf_counter() - started,
        "files": files,
    }
    (args.output_dir / "sw_metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print("SW_PROGRESS 94 正在检查六轨输出", flush=True)
    print("SW_RESULT " + json.dumps(metadata, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
