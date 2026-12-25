"""Local BS-RoFormer SW experiment. No network access during inference."""
import argparse
import sys
import json
import ctypes
from ctypes import wintypes
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from bs_roformer_sw import ConfigLoader, NAMES, separate_waveform

ROOT = Path(__file__).resolve().parent
NAMES = ("bass", "drums", "other", "vocals", "guitar", "piano")
SOURCE = ROOT.parents[1] / "output/web/dcf9695400694407af16a4096ff6f8ac/decoded.flac"
OUT = ROOT.parents[1] / "output/experiments/bs_roformer_sw/galway_girl"


def peak_working_set():
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in
            ("peak_working_set", "working_set", "peak_paged", "paged",
             "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")
        ]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    ctypes.windll.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    handle = ctypes.windll.kernel32.GetCurrentProcess()
    ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return counters.peak_working_set


def run(full):
    with sf.SoundFile(SOURCE) as source:
        if source.samplerate != 44100 or source.channels != 2:
            raise ValueError("Expected 44.1 kHz stereo input")
        if not full:
            source.seek(35 * source.samplerate)
        audio = source.read(-1 if full else 30 * source.samplerate, dtype="float32", always_2d=True)
    result, performance = separate_waveform(audio, "cuda", model_directory=ROOT / "models")
    OUT.mkdir(parents=True, exist_ok=True)
    if full:
        for name, stem in zip(NAMES, result):
            sf.write(OUT / f"{name}.wav", stem, 44100, subtype="FLOAT")
    print(json.dumps(performance), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    run(parser.parse_args().full)
