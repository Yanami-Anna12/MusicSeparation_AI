"""Check pinned checkpoint structure without executing checkpoint pickle code."""
import argparse
from collections.abc import Mapping
from pathlib import Path
import pickletools
import zipfile


def check(kind, path):
    if kind == "six":
        # The upstream Demucs archive contains custom Python globals. Inspect
        # its structure without unpickling them.
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            metadata = [name for name in names if name.endswith("/data.pkl")]
            if len(metadata) != 1 or archive.getinfo(metadata[0]).file_size > 2 * 1024**2:
                raise ValueError("Demucs checkpoint metadata is invalid")
            globals_ = {arg for op, arg, _ in pickletools.genops(archive.read(metadata[0])) if op.name == "GLOBAL"}
            if "demucs.htdemucs HTDemucs" not in globals_ or not any("/data/" in name for name in names):
                raise ValueError("Demucs checkpoint structure is invalid")
        return
    import torch
    state = torch.load(path, map_location="cpu", weights_only=True, mmap=True)
    if not isinstance(state, Mapping) or not state or not any(
        isinstance(key, str) and isinstance(value, torch.Tensor) for key, value in state.items()
    ):
        raise ValueError("RoFormer checkpoint does not contain tensor weights")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("two", "six", "six_sw"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    check(args.kind, args.path)
