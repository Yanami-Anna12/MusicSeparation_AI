"""Build a Windows x64 ZIP from a clean, tested Conda environment.

Install conda-pack in an independent packaging environment, then run this script.
Use --reuse-runtime only with a freshly packed, never initialized runtime.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FFMPEG_ARCHIVE = "ffmpeg-n8.1.4-43-gfc652537fd-win64-lgpl-shared-8.1.zip"
FFMPEG_URL = (
    "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/"
    "autobuild-2026-12-21-12-44/" + FFMPEG_ARCHIVE
)
FFMPEG_SHA256 = "0098a4e9d21d84b2fe73c335292f239e980f696ec9c8c481f1a9e6eada57cea2"

# Exclude development files before conda-pack generates its relocation script.
# Retain Python source, package metadata, model files and all runtime DLLs.
SLIM_EXCLUDES = (
    "*.lib", "*.pdb", "*.a", "*.obj", "*.exp", "*.ilk",
    "*/__pycache__/*",
    "include/*", "libs/*", "Library/include/*", "Library/lib/cmake/*",
    "Library/lib/pkgconfig/*", "Library/share/man/*", "share/man/*",
    "Lib/test/*", "Lib/idlelib/idle_test/*", "Lib/tkinter/test/*",
    "Lib/site-packages/torch/include/*", "Lib/site-packages/torch/share/cmake/*",
    "Lib/site-packages/*/tests/*", "Lib/site-packages/*/test/*",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_ffmpeg(directory: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy2(directory / "bin" / name, target / name)
    for dll in (directory / "bin").glob("*.dll"):
        shutil.copy2(dll, target / dll.name)
    for name in ("LICENSE", "LICENSE.txt", "README.txt"):
        if (directory / name).is_file():
            shutil.copy2(directory / name, target / name)


def install_shared_ffmpeg(archive: Path | None, target: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="musicsep-ffmpeg-") as temporary:
        scratch = Path(temporary)
        if archive is None:
            archive = scratch / FFMPEG_ARCHIVE
            print("Downloading pinned shared FFmpeg build...", flush=True)
            with urllib.request.urlopen(FFMPEG_URL, timeout=120) as response, archive.open("wb") as file:
                shutil.copyfileobj(response, file)
        if sha256_file(archive) != FFMPEG_SHA256:
            raise RuntimeError(f"FFmpeg archive SHA-256 mismatch: {archive}")
        with zipfile.ZipFile(archive) as source:
            source.extractall(scratch)
        copy_ffmpeg(scratch / Path(FFMPEG_ARCHIVE).stem, target)
    (target / "SOURCE.txt").write_text(
        f"FFmpeg shared LGPL build\n{FFMPEG_URL}\nSHA-256: {FFMPEG_SHA256}\n",
        encoding="ascii",
    )


def compile_launcher(destination: Path) -> None:
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not compiler.is_file():
        raise RuntimeError("The Windows .NET Framework C# compiler is required to build MusicSplit.exe.")
    webview = ROOT / "tools" / "webview2"
    if not (webview / "Microsoft.Web.WebView2.WinForms.dll").is_file():
        raise RuntimeError("The bundled WebView2 SDK files are missing from tools/webview2.")
    subprocess.run([
        str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
        f"/win32icon:{ROOT / 'launcher' / 'MusicSplit.ico'}",
        "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
        f"/reference:{webview / 'Microsoft.Web.WebView2.Core.dll'}",
        f"/reference:{webview / 'Microsoft.Web.WebView2.WinForms.dll'}",
        f"/out:{destination}", str(ROOT / "launcher" / "MusicSplit.cs"),
    ], check=True)
    shutil.copy2(ROOT / "launcher" / "MusicSplit.exe.config", destination.with_suffix(".exe.config"))
    if destination.parent.resolve() != ROOT:
        shutil.copytree(webview, destination.parent / "tools" / "webview2", dirs_exist_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", type=Path, default=Path(sys.prefix))
    ffmpeg = parser.add_mutually_exclusive_group()
    ffmpeg.add_argument("--ffmpeg", type=Path, help="Directory containing FFmpeg's bin and LICENSE")
    ffmpeg.add_argument("--ffmpeg-archive", type=Path, help="Local copy of the pinned shared FFmpeg ZIP")
    parser.add_argument("--profile", choices=("slim", "full"), default="slim")
    parser.add_argument("--compresslevel", type=int, choices=range(1, 10), default=6)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--reuse-runtime", action="store_true")
    parser.add_argument("--launcher-only", action="store_true", help="Compile MusicSplit.exe in the project directory")
    args = parser.parse_args()
    if args.launcher_only:
        compile_launcher(ROOT / "MusicSplit.exe")
        return
    output = args.output.resolve()
    name = "MusicSplit-win64-slim" if args.profile == "slim" else "MusicSplit-win64"
    stage = output / name
    runtime = stage / "runtime"
    archive = output / (name + ".zip")
    if archive.exists():
        raise RuntimeError(f"Archive already exists: {archive}; choose a fresh output directory.")
    output.mkdir(parents=True, exist_ok=True)
    stage.mkdir(exist_ok=True)
    for folder in ("input", "output", "logs"):
        (stage / folder).mkdir(exist_ok=True)
        if any((stage / folder).iterdir()):
            raise RuntimeError(f"Release staging contains user data in {folder}; use a clean output directory.")
    if args.reuse_runtime:
        if (not (runtime / "Scripts" / "conda-unpack-script.py").is_file()
                or (runtime / ".unpacked").exists() or (runtime / ".musicsep-prefix.json").exists()):
            raise RuntimeError("Expected an uninitialized conda-pack runtime")
    else:
        if runtime.exists():
            raise RuntimeError("Choose a fresh output directory to pack a new runtime.")
        import conda_pack
        filters = [("exclude", pattern) for pattern in SLIM_EXCLUDES] if args.profile == "slim" else []
        print(f"Packing {args.profile} Python runtime...", flush=True)
        conda_pack.pack(prefix=str(args.environment.resolve()), output=str(runtime),
                        format="no-archive", filters=filters)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.part", "*.tmp")
    for folder in ("scripts", "web", "models"):
        shutil.copytree(ROOT / folder, stage / folder, ignore=ignore, dirs_exist_ok=True)
    compile_launcher(stage / "MusicSplit.exe")
    for name in ("requirements.txt", "requirements.lock.txt"):
        shutil.copy2(ROOT / name, stage / name)
    (stage / "docs").mkdir(exist_ok=True)
    for name in ("PROJECT_ARCHITECTURE.md", "MODEL.md", "PORTABLE.md"):
        shutil.copy2(ROOT / "docs" / name, stage / "docs" / name)
    shutil.copy2(ROOT / "docs" / "PORTABLE.md", stage / "README.md")
    target = stage / "tools" / "ffmpeg"
    if args.ffmpeg:
        copy_ffmpeg(args.ffmpeg, target)
    elif args.profile == "slim" or args.ffmpeg_archive:
        install_shared_ffmpeg(args.ffmpeg_archive, target)
    else:
        installed_ffmpeg = shutil.which("ffmpeg")
        if not installed_ffmpeg:
            raise RuntimeError("FFmpeg not found; specify --ffmpeg or --ffmpeg-archive.")
        copy_ffmpeg(Path(installed_ffmpeg).parent.parent, target)
    partial = archive.with_suffix(".zip.part")
    print("Creating ZIP64 archive...", flush=True)
    entries = list(stage.rglob("*"))
    with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=args.compresslevel, allowZip64=True) as z:
        for index, path in enumerate(entries, 1):
            z.write(path, Path(stage.name) / path.relative_to(stage))
            if index % 2000 == 0:
                print(f"Archived {index}/{len(entries)} entries", flush=True)
    partial.replace(archive)
    archive.with_suffix(".zip.sha256").write_text(f"{sha256_file(archive)}  {archive.name}\n", encoding="ascii")
    print(f"Release: {archive} ({archive.stat().st_size / 1024**3:.2f} GiB)", flush=True)


if __name__ == "__main__":
    main()
