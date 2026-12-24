"""Pinned local model store. A source URL is not permission to enable downloads."""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests

from common import MODEL_FILENAME, MODEL_SHA256, MODEL_CONFIG_FILENAME, MODEL_CONFIG_SHA256

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Model:
    name: str
    folder: str
    filename: str
    size: int
    sha256: str
    config: str
    config_sha256: str
    source: str
    license: str
    download_url: str | None = None


MODELS = {
    "two": Model("BS-RoFormer ViperX 1297", "", MODEL_FILENAME, 639331213, MODEL_SHA256,
                 MODEL_CONFIG_FILENAME, MODEL_CONFIG_SHA256,
                 "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/" + MODEL_FILENAME,
                 "UNKNOWN — 仅导入有权使用的本地权重"),
    "six": Model("HTDemucs 6s", "phase02_demucs", "5c90dfd2-34c22ccb.th", 54996327,
                 "34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd", "htdemucs_6s.yaml",
                 "207405151270af8fd81c2373c25d27950916682ac91dca7884a11ce13dad6f58",
                 "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th",
                 "上游说明仅供科研，公开再分发授权 UNKNOWN"),
}


class ModelCancelled(Exception):
    pass


def verify_file(path, model):
    if path.stat().st_size != model.size:
        raise ValueError("模型大小不匹配。")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != model.sha256:
            raise ValueError("模型 SHA-256 不匹配。")


def download_weight(model, part, proxy, cancel, progress, session=requests):
    """Resume a pinned transfer and verify it before the caller publishes it."""
    if not model.download_url:
        raise ValueError("此模型仅支持手动导入。")
    proxies = {"http": proxy, "https": proxy} if proxy else None
    for attempt in range(1, 4):
        if cancel.is_set():
            raise ModelCancelled
        offset = part.stat().st_size if part.exists() else 0
        if offset > model.size:
            part.unlink()
            offset = 0
        if offset == model.size:
            break
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        started = time.monotonic()
        received = offset
        progress(received, 0, attempt)
        try:
            with session.get(model.download_url, headers=headers, proxies=proxies,
                             stream=True, timeout=(6, 6)) as response:
                response.raise_for_status()
                if response.status_code == 200:
                    received = offset = 0
                elif response.status_code != 206 or not offset or response.headers.get("Content-Range") != (
                    f"bytes {offset}-{model.size - 1}/{model.size}"
                ):
                    raise ValueError("服务器返回了不符合要求的续传区间。")
                with part.open("ab" if offset else "wb") as stream:
                    for chunk in response.iter_content(256 * 1024):
                        if cancel.is_set():
                            raise ModelCancelled
                        if received + len(chunk) > model.size:
                            raise ValueError("服务器返回的数据超出模型大小。")
                        stream.write(chunk)
                        received += len(chunk)
                        progress(received, (received - offset) / max(.01, time.monotonic() - started), attempt)
            if received == model.size:
                break
        except (requests.RequestException, OSError):
            if attempt == 3:
                raise ValueError("连接模型来源失败。请检查网络、代理或离线状态，稍后重试。") from None
        if attempt < 3 and cancel.wait(attempt):
            raise ModelCancelled
    if cancel.is_set():
        raise ModelCancelled
    if not part.exists() or part.stat().st_size != model.size:
        raise ValueError("下载未完成，已保留部分数据供重试。")
    try:
        verify_file(part, model)
    except ValueError:
        part.unlink()
        raise


class ModelStore:
    def __init__(self, root=ROOT):
        self.assets = root / "models"
        self.settings = root / "model-settings.json"
        self.directory = self.assets
        self.proxy = ""
        self.lock = threading.RLock()
        self.transfers = {}
        self.events = {}
        self.cache = {}
        try:
            settings = json.loads(self.settings.read_text(encoding="utf-8"))
            self.directory = Path(settings["directory"]).resolve()
            self.proxy = settings.get("proxy", "")
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def model_dir(self, kind):
        return self.directory / MODELS[kind].folder

    def configure(self, directory, proxy):
        with self.lock:
            if self.events:
                raise ValueError("请先完成或取消模型传输。")
            address = urlsplit(proxy)
            if proxy and (address.scheme not in {"http", "https"} or not address.hostname or address.username or address.password):
                raise ValueError("请输入不含凭据的 HTTP(S) 代理地址；认证代理请使用环境变量。")
            folder = Path(directory).expanduser().resolve() if directory.strip() else self.assets
            folder.mkdir(parents=True, exist_ok=True)
            temporary = self.settings.with_suffix(".tmp")
            temporary.write_text(json.dumps({"directory": str(folder), "proxy": proxy}, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.settings)
            self.directory, self.proxy = folder, proxy
            self.cache.clear()
            self.transfers.clear()

    def _prepare_config(self, kind):
        model = MODELS[kind]
        folder = self.model_dir(kind)
        origin = self.assets / model.folder
        folder.mkdir(parents=True, exist_ok=True)
        if folder.resolve() != origin.resolve():
            for name in (model.config, "download_checks.json"):
                source = origin / name
                if source.is_file():
                    shutil.copyfile(source, folder / name)

    def status(self, kind):
        with self.lock:
            model = MODELS[kind]
            folder = self.model_dir(kind)
            weight = folder / model.filename
            try:
                stat = weight.stat()
                fingerprint = (weight, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                cached = self.cache.get(kind)
                if cached is not None and cached[0] == fingerprint:
                    phase = cached[1]
                else:
                    try:
                        verify_file(weight, model)
                        phase = "ready"
                    except (OSError, ValueError):
                        phase = "invalid"
                    self.cache[kind] = (fingerprint, phase)
                if phase == "ready" and not all((folder / name).is_file()
                                                for name in (model.config, "download_checks.json")):
                    self._prepare_config(kind)
                    if not all((folder / name).is_file() for name in (model.config, "download_checks.json")):
                        phase = "invalid"
                if phase == "ready" and hashlib.sha256((folder / model.config).read_bytes()).hexdigest() != model.config_sha256:
                    phase = "invalid"
            except FileNotFoundError:
                phase = "missing"
            except OSError:
                phase = "invalid"
            return {"name": model.name, "filename": model.filename, "size": model.size, "status": phase,
                    "source": model.source, "license": model.license, "can_download": bool(model.download_url),
                    "transfer": dict(self.transfers.get(kind, {}))}

    def snapshot(self):
        with self.lock:
            return {"directory": str(self.directory), "proxy": self.proxy,
                    "models": {kind: self.status(kind) for kind in MODELS}}

    def _begin(self, kind):
        with self.lock:
            if kind in self.events:
                raise ValueError("该模型已有传输任务。")
            if self.status(kind)["status"] == "ready":
                return None
            self._prepare_config(kind)
            event = self.events[kind] = threading.Event()
            self.transfers[kind] = {"status": "running", "received": 0, "speed": 0, "attempt": 1}
            return event

    def _progress(self, kind, received, speed, attempt):
        with self.lock:
            self.transfers[kind].update(received=received, speed=speed, attempt=attempt)

    def _finish(self, kind, part, event, work):
        try:
            work()
            with self.lock:
                if event.is_set():
                    raise ModelCancelled
                part.replace(self.model_dir(kind) / MODELS[kind].filename)
                self.cache.pop(kind, None)
                self.transfers[kind]["status"] = "completed"
        except ModelCancelled:
            with self.lock:
                self.transfers[kind]["status"] = "cancelled"
        except (OSError, ValueError) as exc:
            with self.lock:
                self.transfers[kind].update(status="failed", error=str(exc))
        finally:
            with self.lock:
                self.events.pop(kind, None)

    def download(self, kind):
        model = MODELS[kind]
        if not model.download_url:
            raise ValueError("当前权重授权尚未确认，请手动导入有权使用的文件。")
        event = self._begin(kind)
        if event is not None:
            part = self.model_dir(kind) / (model.filename + ".download.part")
            work = lambda: download_weight(model, part, self.proxy, event,
                                           lambda *args: self._progress(kind, *args))
            threading.Thread(target=self._finish, args=(kind, part, event, work), daemon=True).start()

    def cancel(self, kind):
        with self.lock:
            if kind in self.events:
                self.events[kind].set()

    def import_weight(self, kind, stream, size):
        model = MODELS[kind]
        if size != model.size:
            raise ValueError(f"需要 {model.filename}（{model.size} 字节）。")
        event = self._begin(kind)
        if event is None:
            return
        part = self.model_dir(kind) / (model.filename + ".import.part")

        def copy():
            total = 0
            started = time.monotonic()
            with part.open("wb") as dest:
                while total < size:
                    if event.is_set():
                        raise ModelCancelled
                    chunk = stream.read1(min(1024 * 1024, size - total))
                    if not chunk:
                        raise ValueError("模型导入连接已中断。")
                    dest.write(chunk)
                    total += len(chunk)
                    self._progress(kind, total, total / max(.01, time.monotonic() - started), 1)
            verify_file(part, model)

        def import_and_clean():
            try:
                copy()
            except BaseException:
                part.unlink(missing_ok=True)
                raise

        self._finish(kind, part, event, import_and_clean)
        with self.lock:
            transfer = self.transfers[kind]
            if transfer["status"] == "failed":
                raise ValueError(transfer["error"])
