"""Start the local application from its bundled Windows runtime."""
from __future__ import annotations

import argparse
import json
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def prepare_runtime() -> None:
    runtime = ROOT / "runtime"
    if Path(sys.prefix).resolve() != runtime:
        raise RuntimeError("请使用 MusicSplit.exe 中的便携 Python 运行环境。")
    marker = runtime / ".musicsep-prefix.json"
    prefix = str(runtime)
    state = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {"prefixes": [], "ready": False}
    previous = state["prefixes"]
    if state["ready"] and previous == [prefix]:
        return

    def save(prefixes: list[str], ready: bool) -> None:
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(json.dumps({"prefixes": prefixes, "ready": ready}), encoding="utf-8")
        temporary.replace(marker)

    print("正在初始化便携运行环境……", flush=True)
    save(list(dict.fromkeys([*previous, prefix])), False)
    unpack = runpy.run_path(str(runtime / "Scripts" / "conda-unpack-script.py"))
    update_prefix = unpack["update_prefix"]
    for relative, placeholder, mode in unpack["_prefix_records"]:
        path = runtime / relative
        update_prefix(path, prefix, placeholder, mode=mode)
        # Conda-pack uses slash-separated paths in text files and lower-case
        # Windows paths in executable entry points. Relocate either on a move.
        for old in previous:
            if old != prefix:
                old = old.replace("\\", "/") if mode == "text" else old.lower()
                update_prefix(path, prefix, old, mode=mode)
    save([prefix], True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--external-runtime", action="store_true", help="Use a separately validated Python runtime")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if not args.external_runtime:
        prepare_runtime()
    if args.prepare_only:
        return
    sys.argv = [str(ROOT / "web" / "server.py"), "--port", str(args.port), "--no-browser"]
    runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    main()
