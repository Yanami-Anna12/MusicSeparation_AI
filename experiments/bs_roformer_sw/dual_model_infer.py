"""Local sequential ViperX and SW experiment. Run stages in separate processes."""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import yaml
from scipy.signal import correlate, correlation_lags, welch
from audio_separator.separator.uvr_lib_v5.roformer.bs_roformer import BSRoformer
from infer import ConfigLoader, NAMES, SOURCE, peak_working_set

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
OUT = ROOT / "output/experiments/dual_model/galway_girl"
A = ROOT / "output/web/dcf9695400694407af16a4096ff6f8ac/result"
B = ROOT / "output/experiments/bs_roformer_sw/galway_girl"
RATE = 44100


def load_model(config_path, weight_path):
    config = yaml.load(config_path.read_text(encoding="utf-8"), Loader=ConfigLoader)
    args = dict(config["model"])
    for key, default in (("mlp_expansion_factor", 4), ("use_torch_checkpoint", False), ("skip_connection", False)):
        if key in args and args.pop(key) != default:
            raise ValueError(f"Unsupported setting: {key}")
    state = torch.load(weight_path, map_location="cpu", weights_only=True)
    model = BSRoformer(**args)
    model.load_state_dict(state, strict=True)
    return model.cuda().eval()


def read_audio(path):
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    if rate != RATE or audio.shape[1] != 2 or not np.isfinite(audio).all():
        raise ValueError(f"Invalid audio: {path}")
    return audio


def separate(audio, config, weights, chunk, hop, stems, single=False):
    torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    model = load_model(config, weights)
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - start
    result = np.zeros((stems, len(audio), 2), dtype=np.float32)
    counts = np.zeros(len(audio), dtype=np.float32)
    weight = np.maximum(np.hanning(chunk).astype(np.float32), 0.001)
    start = time.perf_counter()
    with torch.inference_mode():
        for pos in range(0, len(audio), hop):
            size = min(chunk, len(audio) - pos)
            segment = np.zeros((2, chunk), dtype=np.float32)
            segment[:, :size] = audio[pos:pos + size].T
            output = model(torch.from_numpy(segment).unsqueeze(0).cuda())[0]
            if single:
                output = output.unsqueeze(0)
            output = output.cpu().numpy()
            if output.shape != (stems, 2, chunk) or not np.isfinite(output).all():
                raise ValueError(f"Invalid model output {output.shape}")
            result[:, pos:pos + size] += output[:, :, :size].transpose(0, 2, 1) * weight[None, :size, None]
            counts[pos:pos + size] += weight[:size]
            if pos + size == len(audio):
                break
    torch.cuda.synchronize()
    elapsed = time.perf_counter() - start
    result /= counts[None, :, None]
    return result, {
        "load_seconds": load_seconds, "inference_seconds": elapsed,
        "rtf": elapsed / (len(audio) / RATE), "chunk_frames": chunk, "hop_frames": hop,
        "cuda_peak_allocated_bytes": torch.cuda.max_memory_allocated(),
        "cuda_peak_reserved_bytes": torch.cuda.max_memory_reserved(),
        "process_peak_working_set_bytes": peak_working_set(),
    }


def write_audio(name, audio):
    sf.write(OUT / (name + ".wav"), audio, RATE, subtype="FLOAT")


def save_json(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2), encoding="utf-8")


def stage_one():
    OUT.mkdir(parents=True, exist_ok=True)
    audio = read_audio(SOURCE)
    model_dir = ROOT / "models"
    result, metrics = separate(
        audio, model_dir / "model_bs_roformer_ep_317_sdr_12.9755.yaml",
        model_dir / "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        352800, 88200, 1, single=True,
    )
    vocals = result[0]
    write_audio("vocals_viperx", vocals)
    write_audio("instrumental_viperx", audio - vocals)
    save_json("stage1_metrics.json", metrics)


def stage_two():
    audio = read_audio(OUT / "instrumental_viperx.wav")
    result, metrics = separate(
        audio, HERE / "models/BS-Rofo-SW-Fixed.yaml", HERE / "models/BS-Rofo-SW-Fixed.ckpt",
        512 * 345, 512 * 260, 6,
    )
    for name, stem in zip(NAMES, result):
        if name == "vocals":
            write_audio("vocals_sw_residual", stem)
        elif name == "other":
            write_audio("other_sw_raw", stem)
            write_audio("other", stem + result[NAMES.index("vocals")])
        else:
            write_audio(name, stem)
    save_json("stage2_metrics.json", metrics)


def rms(audio):
    return float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))


def stats(audio):
    frame = 882
    count = len(audio) // frame
    levels = np.sqrt(np.mean(audio[:count * frame].reshape(count, frame, 2).astype(np.float64) ** 2, axis=(1, 2)))
    return {"peak": float(np.max(np.abs(audio))), "rms": rms(audio),
            "active_seconds": float(np.sum(levels > 0.001) * 0.02)}


def piano_spectrum(audio):
    mono = audio.mean(axis=1)
    freq, power = welch(mono, fs=RATE, nperseg=2048)
    total = float(power.sum())
    bands = [(0, 300), (300, 1000), (1000, 4000), (4000, 22051)]
    return {f"{lo}-{hi} Hz": float(power[(freq >= lo) & (freq < hi)].sum() / total)
            if total else 0.0 for lo, hi in bands}


def analyze():
    source = read_audio(SOURCE)
    groups = {}
    for label, folder in (("A_HTDemucs", A), ("B_SW", B), ("C_dual", OUT)):
        summed = np.zeros_like(source)
        group = {}
        for name in NAMES:
            filename = "vocals_viperx" if label == "C_dual" and name == "vocals" else name
            audio = read_audio(folder / (filename + ".wav"))
            if audio.shape != source.shape:
                raise ValueError(f"Length mismatch: {label} {name}")
            summed += audio
            group[name] = stats(audio)
            if name == "piano":
                group[name]["spectral_energy_fraction"] = piano_spectrum(audio)
        error = summed - source
        groups[label] = {"stems": group, "remix_error_rms": rms(error),
                         "remix_relative_rms": rms(error) / rms(source)}
    residual = read_audio(OUT / "vocals_sw_residual.wav")
    vocal = read_audio(OUT / "vocals_viperx.wav")
    instrumental = read_audio(OUT / "instrumental_viperx.wav")
    other_raw = read_audio(OUT / "other_sw_raw.wav")
    folded = np.zeros_like(source)
    for name in NAMES:
        filename = "vocals_viperx" if name == "vocals" else name
        folded += read_audio(OUT / (filename + ".wav"))
    raw_six = folded - residual
    def cosine(a, b):
        return float(np.sum(a.astype(np.float64) * b) /
                     max(np.sqrt(np.sum(a.astype(np.float64) ** 2) *
                                 np.sum(b.astype(np.float64) ** 2)), 1e-20))
    def best_lag(a, b, seconds=35):
        # Evaluate a 10-second interior segment at integer sample resolution.
        x = a[seconds * RATE:(seconds + 10) * RATE].mean(axis=1)
        y = b[seconds * RATE:(seconds + 10) * RATE].mean(axis=1)
        correlation = correlate(x, y, mode="full", method="fft")
        lags = correlation_lags(len(x), len(y), mode="full")
        mask = np.abs(lags) <= 2048
        return int(lags[mask][np.argmax(correlation[mask])])
    groups["residual_analysis"] = {
        "residual": stats(residual),
        "residual_spectral_energy_fraction": piano_spectrum(residual),
        "cosine_with_viperx_vocals": cosine(residual, vocal),
        "cosine_with_instrumental": cosine(residual, instrumental),
        "residual_rms_relative_to_input": rms(residual) / rms(source),
        "stage1_sum_error_rms": rms(vocal + instrumental - source),
        "raw_six_error_rms": rms(raw_six - source),
        "folded_six_error_rms": rms(folded - source),
        "folded_six_best_lag_samples_within_2048": {str(t): best_lag(folded, source, t) for t in (15, 75, 145)},
        "sw_sum_vs_instrumental_best_lag_samples_within_2048": {str(t): best_lag(folded - vocal, instrumental, t) for t in (15, 75, 145)},
        "other_fold_identity_error_rms": rms(read_audio(OUT / "other.wav") - other_raw - residual),
    }
    save_json("comparison.json", groups)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("one", "two", "analyze"))
    args = parser.parse_args()
    if args.stage == "one":
        stage_one()
    elif args.stage == "two":
        stage_two()
    elif args.stage == "analyze":
        analyze()
    else:
        start = time.perf_counter()
        for stage in ("one", "two"):
            subprocess.run([sys.executable, "-B", __file__, "--stage", stage], check=True)
        metrics = {name: json.loads((OUT / f"stage{index}_metrics.json").read_text())
                   for index, name in enumerate(("viperx", "sw"), 1)}
        metrics["pipeline_wall_seconds"] = time.perf_counter() - start
        save_json("pipeline_metrics.json", metrics)


if __name__ == "__main__":
    main()
