"""Build a Windows x64 ZIP from a clean, tested Conda environment.

Install conda-pack in an independent packaging environment, then run this script.
Use --reuse-runtime only with a freshly packed, never initialized runtime.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE_VERSION = "0.1.4"
GITHUB_ASSET_LIMIT = 2 * 1024**3
CUDA_OVERLAY_FILES = frozenset(
    "runtime/Lib/site-packages/torch/lib/" + name for name in (
        "torch_cuda.dll", "cublasLt64_12.dll", "cudnn_engines_precompiled64_9.dll",
    )
)
MODEL_ASSETS = ("download_checks.json", "model_bs_roformer_ep_317_sdr_12.9755.yaml",
                "phase02_demucs/download_checks.json", "phase02_demucs/htdemucs_6s.yaml")
RELEASE_SAMPLE_FILES = frozenset((
    "runtime/Lib/site-packages/audio_separator/separator/uvr_lib_v5/mixer.ckpt",
    "runtime/Lib/site-packages/onnxruntime/datasets/logreg_iris.onnx",
    "runtime/Lib/site-packages/onnxruntime/datasets/mul_1.onnx",
    "runtime/Lib/site-packages/onnxruntime/datasets/sigmoid.onnx",
))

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
    binary_dir = directory / "bin" if (directory / "bin").is_dir() else directory
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy2(binary_dir / name, target / name)
    for dll in binary_dir.glob("*.dll"):
        shutil.copy2(dll, target / dll.name)
    for name in ("LICENSE", "LICENSE.txt", "README.txt", "SOURCE.txt"):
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


def compile_launcher(destination: Path, *, lightweight: bool = False) -> None:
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
        target = destination.parent / "tools" / "webview2"
        if lightweight:
            target.mkdir(parents=True)
            for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
                         "WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt", "SOURCE.txt"):
                shutil.copy2(webview / name, target / name)
        else:
            shutil.copytree(webview, target, dirs_exist_ok=True)


def build_launcher_zip(output):
    name = f"MusicSeparation_AI-v{RELEASE_VERSION}-win-x64-launcher"
    output.mkdir(parents=True, exist_ok=True)
    archive = output / (name + ".zip")
    checksum = archive.with_suffix(".zip.sha256")
    partial = archive.with_suffix(".zip.part")
    if any(path.exists() for path in (archive, checksum, partial)):
        raise FileExistsError(archive)
    with tempfile.TemporaryDirectory(prefix="musicsep-launcher-", dir=output) as scratch:
        stage = Path(scratch)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.part", "*.tmp", "download_model.py", "run_pipeline.ps1")
        for folder in ("scripts", "web"):
            shutil.copytree(ROOT / folder, stage / folder, ignore=ignore)
        (stage / "release-build.marker").write_text("release\n", encoding="ascii")
        for asset in MODEL_ASSETS:
            target = stage / "models" / asset
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "models" / asset, target)
        for name_source in ("LICENSE", "README.md", "CHANGELOG.md", "requirements.lock.txt",
                            "docs/THIRD_PARTY_LICENSES.md", f"docs/RELEASE_NOTES_V{RELEASE_VERSION}.md"):
            target = stage / name_source
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name_source, target)
        compile_launcher(stage / "MusicSplit.exe", lightweight=True)
        validate_launcher_stage(stage)
        write_archive(partial, [(path, path.relative_to(stage)) for path in stage.rglob("*")], name, 6, GITHUB_ASSET_LIMIT)
    digest = sha256_file(partial)
    partial.rename(archive)
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(archive)


def validate_launcher_stage(stage):
    required = ("MusicSplit.exe", "release-build.marker", "scripts/bs_roformer_sw.py",
                "scripts/separate_bs_roformer_sw.py", "web/server.py", "web/index.html",
                "web/app.js", "docs/THIRD_PARTY_LICENSES.md", "LICENSE",
                "tools/webview2/LICENSE.txt", "tools/webview2/NOTICE.txt", "tools/webview2/SOURCE.txt")
    missing = [name for name in required if not (stage / name).is_file()]
    if missing:
        raise RuntimeError(f"Missing release files: {missing}")
    forbidden_dirs = {"runtime", "runtime-managed", "experiments", "output", "input", "tests"}
    forbidden_extensions = {".ckpt", ".pth", ".pt", ".th", ".onnx", ".safetensors", ".wav", ".flac", ".mp3"}
    sensitive = re.compile(r"(?i)(?:[a-z]:\\users\\|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|ghp_[a-z0-9]{20,}|sk-[a-z0-9]{20,})")
    for path in stage.rglob("*"):
        relative = path.relative_to(stage)
        if relative.parts[0].lower() in forbidden_dirs or (path.is_file() and path.suffix.lower() in forbidden_extensions):
            raise RuntimeError(f"Forbidden release content: {relative}")
        if path.is_file() and path.suffix.lower() in {".py", ".js", ".html", ".css", ".md", ".txt", ".json", ".yaml"}:
            if sensitive.search(path.read_text(encoding="utf-8", errors="replace")):
                raise RuntimeError(f"Potential sensitive content: {relative}")


def write_archive(partial, entries, name, level, limit=None):
    forbidden = {"model_bs_roformer_ep_317_sdr_12.9755.ckpt", "5c90dfd2-34c22ccb.th", "bs-rofo-sw-fixed.ckpt"}
    for path, relative in entries:
        if path.is_file() and (path.name.lower() in forbidden or
                (relative.parts and relative.parts[0] == "models" and path.suffix.lower() in
                 {".ckpt", ".pth", ".pt", ".th", ".onnx", ".safetensors", ".bin"})):
            raise RuntimeError(f"Model weights are not permitted in the release archive: {relative}")
    with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=level, allowZip64=True) as archive:
        for index, (path, relative) in enumerate(entries, 1):
            archive.write(path, Path(name) / relative)
            if index % 2000 == 0:
                print(f"Archived {index} entries in {partial.name}", flush=True)
    if limit is not None and partial.stat().st_size >= limit:
        raise RuntimeError(f"Asset exceeds GitHub's strict 2 GiB limit: {partial.name}")


def prune_relocation_records(source, destination):
    code = source.read_text(encoding="utf-8")
    records = next(node.value for node in ast.parse(code).body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "_prefix_records" for target in node.targets))
    omitted = set()
    for entry in records.elts:
        path, _, _ = ast.literal_eval(entry)
        if "runtime/" + path.replace("\\", "/") in RELEASE_SAMPLE_FILES:
            omitted.update(range(entry.lineno, entry.end_lineno + 1))
    destination.write_text("".join(line for number, line in enumerate(code.splitlines(keepends=True), 1)
                                   if number not in omitted), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", type=Path, default=Path(sys.prefix))
    ffmpeg = parser.add_mutually_exclusive_group()
    ffmpeg.add_argument("--ffmpeg", type=Path, help="Directory containing FFmpeg binaries and LICENSE")
    ffmpeg.add_argument("--ffmpeg-archive", type=Path, help="Local copy of the pinned shared FFmpeg ZIP")
    parser.add_argument("--profile", choices=("slim", "full"), default="slim")
    parser.add_argument("--compresslevel", type=int, choices=range(1, 10), default=6)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--release-name", help="Portable folder and ZIP filename stem")
    reuse = parser.add_mutually_exclusive_group()
    reuse.add_argument("--reuse-runtime", action="store_true")
    reuse.add_argument("--runtime-source", type=Path, help="Read an existing uninitialized packed runtime")
    parser.add_argument("--release-split", action="store_true", help="Build a weight-free ZIP and required CUDA overlay")
    parser.add_argument("--launcher-only", action="store_true", help="Compile MusicSplit.exe in the project directory")
    parser.add_argument("--launcher-zip", action="store_true", help="Build the lightweight v0.1.3 Windows launcher ZIP")
    args = parser.parse_args()
    if args.launcher_only:
        compile_launcher(ROOT / "MusicSplit.exe")
        return
    if args.launcher_zip:
        build_launcher_zip(args.output.resolve())
        return
    output = args.output.resolve()
    name = args.release_name or ("MusicSplit-win64-slim" if args.profile == "slim" else "MusicSplit-win64")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or name.endswith("."):
        parser.error("--release-name must be a simple filename stem")
    stage = output / name
    runtime = args.runtime_source.resolve() if args.runtime_source else stage / "runtime"
    archive = output / (name + ".zip")
    overlay = output / (name + "-runtime-cuda.zip")
    targets = (archive, overlay) if args.release_split else (archive,)
    for target in targets:
        if any(path.exists() for path in (target, target.with_suffix(".zip.part"), target.with_suffix(".zip.sha256"))):
            raise RuntimeError(f"Build output already exists for {target}; choose a fresh output directory.")
    output.mkdir(parents=True, exist_ok=True)
    if args.release_split and stage.exists():
        raise RuntimeError("Split release requires a clean staging directory.")
    stage.mkdir(exist_ok=True)
    for folder in ("input", "output", "logs"):
        (stage / folder).mkdir(exist_ok=True)
        if any((stage / folder).iterdir()):
            raise RuntimeError(f"Release staging contains user data in {folder}; use a clean output directory.")
    if args.reuse_runtime or args.runtime_source:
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
    extra_excludes = ("download_model.py", "run_pipeline.ps1") if args.release_split else ()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.part", "*.tmp", *extra_excludes)
    for folder in ("scripts", "web"):
        shutil.copytree(ROOT / folder, stage / folder, ignore=ignore, dirs_exist_ok=True)
    (stage / "release-build.marker").write_text("release\n", encoding="ascii")
    if args.release_split:
        for asset in MODEL_ASSETS:
            destination = stage / "models" / asset
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "models" / asset, destination)
        (stage / "runtime-overlay.txt").write_text("\n".join(sorted(CUDA_OVERLAY_FILES)) + "\n", encoding="ascii")
    else:
        model_ignore = shutil.ignore_patterns("*.ckpt", "*.pth", "*.pt", "*.th", "*.onnx", "*.safetensors", "*.bin", "*.part", "__pycache__")
        shutil.copytree(ROOT / "models", stage / "models", ignore=model_ignore, dirs_exist_ok=True)
    manifest = stage / "models" / "phase02_demucs" / "download_manifest.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["model_dir"] = "models/phase02_demucs"
        data["catalog"]["source"] = "models/download_checks.json"
        data["catalog"]["target"] = "models/phase02_demucs/download_checks.json"
        manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    compile_launcher(stage / "MusicSplit.exe")
    for requirement in ("requirements.txt", "requirements.lock.txt"):
        shutil.copy2(ROOT / requirement, stage / requirement)
    (stage / "docs").mkdir(exist_ok=True)
    for name in ("PROJECT_ARCHITECTURE.md", "MODEL.md", "PORTABLE.md", "ENCRYPTED_AUDIO.md"):
        shutil.copy2(ROOT / "docs" / name, stage / "docs" / name)
    notices = ("THIRD_PARTY_LICENSES.md", "RELEASE_NOTES_V0.1.0.md") if args.release_split else ("RELEASE_V0.1.0_NOTICE.md",)
    for name_notice in notices:
        shutil.copy2(ROOT / "docs" / name_notice, stage / "docs" / name_notice)
    (stage / "README.md").write_text("# MusicSplit\n\n[Windows 便携包使用指南](docs/PORTABLE.md)\n", encoding="utf-8")
    if not args.release_split:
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
    unlock_music = ROOT / "tools" / "unlock_music"
    if not (unlock_music / "um.exe").is_file():
        raise RuntimeError("The local Unlock Music CLI component is missing; see docs/ENCRYPTED_AUDIO.md.")
    shutil.copytree(unlock_music, stage / "tools" / "unlock_music", dirs_exist_ok=True)
    entries = [(path, path.relative_to(stage)) for path in stage.rglob("*")]
    if args.runtime_source:
        entries.extend((path, Path("runtime") / path.relative_to(runtime)) for path in runtime.rglob("*"))
    if args.release_split:
        entries = [(path, relative) for path, relative in entries if relative.as_posix() not in RELEASE_SAMPLE_FILES]
    extra = [(path, relative) for path, relative in entries if relative.as_posix() in CUDA_OVERLAY_FILES] if args.release_split else []
    if args.release_split and set(relative.as_posix() for _, relative in extra) != CUDA_OVERLAY_FILES:
        raise RuntimeError("The selected PyTorch runtime does not match the split release layout.")
    extra_paths = {relative for _, relative in extra}
    main_entries = [(path, relative) for path, relative in entries if relative not in extra_paths]
    print("Creating release ZIP archives...", flush=True)
    limit = GITHUB_ASSET_LIMIT if args.release_split else None
    with tempfile.TemporaryDirectory(prefix="musicsep-release-") as scratch:
        if args.release_split:
            script_name = Path("runtime/Scripts/conda-unpack-script.py")
            script = Path(scratch) / script_name.name
            prune_relocation_records(runtime / "Scripts" / script_name.name, script)
            main_entries = [(script if relative == script_name else path, relative) for path, relative in main_entries]
        groups = ((archive, main_entries), (overlay, extra)) if args.release_split else ((archive, main_entries),)
        for target, members in groups:
            write_archive(target.with_suffix(".zip.part"), members, stage.name, args.compresslevel, limit)
    for target in targets:
        partial = target.with_suffix(".zip.part")
        checksum = sha256_file(partial)
        partial.rename(target)
        target.with_suffix(".zip.sha256").write_text(f"{checksum}  {target.name}\n", encoding="ascii")
        print(f"Release: {target} ({target.stat().st_size / 1024**3:.2f} GiB)", flush=True)


if __name__ == "__main__":
    main()
