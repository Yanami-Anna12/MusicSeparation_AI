"""Check the launcher runtime without modifying or loading any model."""
import argparse
import importlib.metadata
import struct
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cuda", action="store_true")
    parser.add_argument("--legacy-portable", action="store_true")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 11) or struct.calcsize("P") != 8:
        raise RuntimeError("Python 3.11 x64 is required")
    # Historical conda-pack releases intentionally removed wheel development files.
    for name in (() if args.legacy_portable else ("torch", "torchvision", "torchaudio")):
        package = importlib.metadata.distribution(name)
        if not package.files:
            raise RuntimeError(f"{name} installation manifest is missing")
        for file in package.files:
            if file.suffix != ".pyc" and not file.locate().is_file():
                raise RuntimeError(f"{name} installation is incomplete: {file}")
    import torch
    import torchaudio
    import torchvision
    from audio_separator.separator import Separator
    import numpy, onnxruntime, requests, soundfile, yaml

    if torch.__version__.split("+")[0] != "2.5.1" or (args.cuda and torch.version.cuda != "12.1"):
        raise RuntimeError("Incompatible PyTorch build")


if __name__ == "__main__":
    main()
