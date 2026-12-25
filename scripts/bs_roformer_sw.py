"""Production BS-RoFormer SW six-stem inference."""
from pathlib import Path
import time
import numpy as np
import torch
import yaml
from audio_separator.separator.uvr_lib_v5.roformer.bs_roformer import BSRoformer

NAMES = ("bass", "drums", "other", "vocals", "guitar", "piano")

class ConfigLoader(yaml.SafeLoader):
    pass


ConfigLoader.add_constructor(
    "tag:yaml.org,2002:python/tuple",
    lambda loader, node: tuple(loader.construct_sequence(node)),
)


def separate_waveform(audio, device, progress=None, cancel=None, model_directory=None):
    """Separate float32 [frames, 2] audio using the Phase 1 SW settings."""
    model_directory = Path(model_directory) if model_directory else Path(__file__).resolve().parents[1] / "models" / "bs_roformer_sw"
    config = yaml.load((model_directory / "BS-Rofo-SW-Fixed.yaml").read_text(encoding="utf-8"), Loader=ConfigLoader)
    args = dict(config["model"])
    for key, expected in (("mlp_expansion_factor", 4), ("use_torch_checkpoint", False), ("skip_connection", False)):
        if key in args and args.pop(key) != expected:
            raise ValueError(f"Unsupported model option {key}")
    start = time.perf_counter()
    state = torch.load(model_directory / "BS-Rofo-SW-Fixed.ckpt", map_location="cpu", weights_only=True)
    if not isinstance(state, dict) or not all(isinstance(value, torch.Tensor) for value in state.values()):
        raise ValueError("Checkpoint is not a plain tensor state dictionary")
    model = BSRoformer(**args)
    model.load_state_dict(state, strict=True)
    del state
    model = model.to(device).eval()
    if device == "cuda":
        torch.cuda.synchronize()
    load_seconds = time.perf_counter() - start
    chunk = 512 * 345
    hop = 512 * 260
    weight = np.maximum(np.hanning(chunk).astype(np.float32), 0.001)
    result = np.zeros((6, len(audio), 2), dtype=np.float32)
    counts = np.zeros(len(audio), dtype=np.float32)
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    windows = max(1, (len(audio) + hop - 1) // hop)
    with torch.inference_mode():
        for index, pos in enumerate(range(0, len(audio), hop)):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("分离任务已取消。")
            size = min(chunk, len(audio) - pos)
            segment = np.zeros((2, chunk), dtype=np.float32)
            segment[:, :size] = audio[pos:pos + size].T
            output = model(torch.from_numpy(segment).unsqueeze(0).to(device))[0].cpu().numpy()
            if output.shape != (6, 2, chunk) or not np.isfinite(output).all():
                raise ValueError(f"Invalid SW output {output.shape}")
            result[:, pos:pos + size] += output[:, :, :size].transpose(0, 2, 1) * weight[None, :size, None]
            counts[pos:pos + size] += weight[:size]
            if progress:
                progress((index + 1) * 100 // windows)
            if pos + size == len(audio):
                break
    if device == "cuda":
        torch.cuda.synchronize()
    inference_seconds = time.perf_counter() - start
    result /= counts[None, :, None]
    del model
    if device == "cuda":
        torch.cuda.empty_cache()
    return result, {
        "load_seconds": load_seconds,
        "inference_seconds": inference_seconds,
        "rtf": inference_seconds / (len(audio) / 44100),
        "cuda_peak_allocated_bytes": torch.cuda.max_memory_allocated() if device == "cuda" else 0,
        "cuda_peak_reserved_bytes": torch.cuda.max_memory_reserved() if device == "cuda" else 0,
    }


