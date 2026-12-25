"""Read-only analysis and sample-aligned WAV export for finished stems."""
from contextlib import ExitStack
import os

import numpy as np
import soundfile as sf


def stem_levels(path):
    peak = frame_peak = energy = active_seconds = 0.0
    samples = 0
    with sf.SoundFile(path) as wav:
        window = max(1, round(wav.samplerate * .02))
        for block in wav.blocks(blocksize=window * 100, dtype="float64", always_2d=True):
            peak = max(peak, float(np.max(np.abs(block))))
            energy += float(np.square(block).sum())
            samples += block.size
            edges = np.arange(0, len(block), window)
            counts = np.minimum(window, len(block) - edges)
            rms = np.sqrt(np.add.reduceat(np.square(block).mean(axis=1), edges) / counts)
            frame_peak = max(frame_peak, float(rms.max()))
            active_seconds += float(counts[rms >= .001].sum()) / wav.samplerate
        duration = len(wav) / wav.samplerate
    return {"peak": peak, "rms": (energy / max(1, samples)) ** .5, "frame_peak": frame_peak,
            "active_seconds": active_seconds, "duration": duration}


def silence_state(levels, reference_rms=None, *, quiet_db=None):
    if quiet_db is None:
        try:
            quiet_db = float(os.environ.get("MUSICSEP_QUIET_DB", "-60"))
        except ValueError:
            quiet_db = -60
    if not -100 <= quiet_db <= -35:
        quiet_db = -60
    threshold = 10 ** (quiet_db / 20)
    if levels["peak"] == 0:
        return "silent"
    relative = levels["rms"] / reference_rms if reference_rms and reference_rms >= .005 else None
    quiet = (levels["peak"] < 3 * threshold and levels["frame_peak"] < threshold and
             levels["active_seconds"] < min(.04, levels["duration"] / 4) and
             (relative is None or relative < .03))
    return "quiet" if quiet else "normal"


def export_mix(paths, target):
    with ExitStack() as stack:
        sources = [stack.enter_context(sf.SoundFile(path)) for path in paths]
        if not sources:
            raise ValueError("请选择至少一条音轨。")
        rate, channels, frames = sources[0].samplerate, sources[0].channels, len(sources[0])
        if not frames or any((s.samplerate, s.channels, len(s)) != (rate, channels, frames) for s in sources):
            raise ValueError("音轨采样率、声道数或帧数不一致。")

        def blocks():
            for offset in range(0, frames, 65536):
                count = min(frames - offset, 65536)
                mix = np.zeros((count, channels), dtype=np.float64)
                for source in sources:
                    mix += source.read(count, dtype="float64", always_2d=True)
                if not np.isfinite(mix).all():
                    raise ValueError("音轨包含非有限样本。")
                yield mix

        peak = max(float(np.max(np.abs(block))) for block in blocks())
        gain = 0.999 / peak if peak > 1.0 else 1.0
        for source in sources:
            source.seek(0)
        with sf.SoundFile(target, "w", rate, channels, subtype="FLOAT", format="WAV") as output:
            for block in blocks():
                output.write(block * gain)
        return gain
