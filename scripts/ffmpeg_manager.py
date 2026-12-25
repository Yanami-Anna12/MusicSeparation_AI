"""Discover or install the pinned upstream FFmpeg toolset on demand."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile

from model_manager import download_weight

ARCHIVE = "ffmpeg-n8.1.4-43-gfc652537fd-win64-lgpl-shared-8.1.zip"
RELEASE = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-21-12-44"
URL = RELEASE.replace("/tag/", "/download/") + "/" + ARCHIVE


@dataclass(frozen=True)
class Archive:
    download_url: str = URL
    size: int = 81716933
    sha256: str = "0098a4e9d21d84b2fe73c335292f239e980f696ec9c8c481f1a9e6eada57cea2"


def version(directory):
    versions = []
    for name in ("ffmpeg", "ffprobe"):
        exe = directory / (name + ".exe")
        if not exe.is_file():
            return None
        try:
            run = subprocess.run([str(exe), "-version"], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=4,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            return None
        match = re.match(rf"{name} version (\S+)", run.stdout)
        if run.returncode or not match:
            return None
        token = match[1]
        major = re.match(r"n?(\d+)\.", token)
        if not major or not 6 <= int(major[1]) <= 8:
            return None
        versions.append(token)
    return versions[0] if versions[0] == versions[1] else None


class FFmpegStore:
    def __init__(self, root):
        self.root = root
        self.cache = root / "tools" / "ffmpeg-cache"
        self.settings = root / "ffmpeg-settings.json"
        self.lock = threading.RLock()
        self.transfer = {}
        self.probes = {}
        self.imported = None
        try:
            self.imported = Path(json.loads(self.settings.read_text(encoding="utf-8"))["directory"])
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def discover(self):
        installed = None
        try:
            slot = (self.cache / "installed.txt").read_text(encoding="ascii").strip()
            if re.fullmatch(r"install-[a-z0-9_]+", slot):
                installed = self.cache / slot / ARCHIVE.removesuffix(".zip") / "bin"
        except (OSError, UnicodeError):
            pass
        paths = [self.imported, installed, self.cache / ARCHIVE.removesuffix(".zip") / "bin",
                 self.root / "tools" / "ffmpeg", self.root / "tools" / "ffmpeg" / "bin", self.root]
        paths.extend(Path(path.strip('"')) for path in os.get_exec_path() if path and Path(path.strip('"')).is_absolute())
        for path in paths:
            if not path:
                continue
            try:
                signature = tuple((p.stat().st_size, p.stat().st_mtime_ns) for p in
                                  (path / "ffmpeg.exe", path / "ffprobe.exe"))
            except OSError:
                continue
            cached = self.probes.get(path)
            if not cached or cached[0] != signature:
                cached = self.probes[path] = (signature, version(path))
            if cached[1]:
                return path, cached[1]
        return None, None

    def status(self):
        with self.lock:
            path, token = self.discover()
            return {"ready": path is not None, "directory": str(path) if path else "", "version": token,
                    "source": RELEASE, "license": "LGPL v3 或更高版本（固定共享构建）",
                    "size": Archive.size, "transfer": dict(self.transfer)}

    def configure(self, directory):
        path = Path(directory).expanduser().resolve()
        if not version(path):
            raise ValueError("请选择含相同版本 FFmpeg 和 FFprobe（6–8 系列）的目录，例如解压后的 bin。")
        with self.lock:
            temporary = self.settings.with_suffix(".tmp")
            temporary.write_text(json.dumps({"directory": str(path)}), encoding="utf-8")
            temporary.replace(self.settings)
            self.imported = path
            self.probes.clear()

    def start(self, proxy):
        with self.lock:
            if self.transfer.get("status") == "running" or self.discover()[0]:
                return
            self.transfer = {"status": "running", "received": 0, "speed": 0}
            threading.Thread(target=self.install, args=(proxy,), daemon=True).start()

    def install(self, proxy):
        def update(received, speed, attempt):
            with self.lock:
                self.transfer.update(received=received, speed=speed, attempt=attempt)

        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            part = self.cache / (ARCHIVE + ".part")
            download_weight(Archive(), part, proxy, threading.Event(), update)
            folder = ARCHIVE.removesuffix(".zip")
            root = Path(tempfile.mkdtemp(prefix="install-", dir=self.cache))
            try:
                with zipfile.ZipFile(part) as bundle:
                    for member in bundle.infolist():
                        path = Path(member.filename)
                        if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != folder:
                            raise ValueError("FFmpeg 压缩包路径无效。")
                    bundle.extractall(root)
                if not version(root / folder / "bin"):
                    raise ValueError("FFmpeg 启动校验失败。")
                with self.lock:
                    marker = self.cache / "installed.tmp"
                    marker.write_text(root.name, encoding="ascii")
                    marker.replace(self.cache / "installed.txt")
                    self.transfer["status"] = "completed"
            except Exception:
                shutil.rmtree(root, ignore_errors=True)
                raise
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass  # The verified installation remains usable if the archive is locked.
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            with self.lock:
                self.transfer.update(status="failed", error=str(exc))
