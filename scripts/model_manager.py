"""Pinned local model store. A source URL is not permission to enable downloads."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import shutil
import ssl
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit, urljoin
from urllib.request import getproxies
import urllib.request

import requests
import urllib3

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
    config_url: str | None = None
    config_size: int = 0
    download_notice: str = ""
    download_block_reason: str = ""


MODELS = {
    "two": Model("BS-RoFormer ViperX 1297", "", MODEL_FILENAME, 639331213, MODEL_SHA256,
                 MODEL_CONFIG_FILENAME, MODEL_CONFIG_SHA256,
                 "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/" + MODEL_FILENAME,
                 "权重未声明许可；下载前请确认有权在本地使用",
                 download_url="https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/" + MODEL_FILENAME,
                 download_notice="BS-RoFormer ViperX 1297 权重未附明确的再分发许可。继续下载仅表示你已确认有权在本地使用该模型，并自行遵守原发布者条款。"),
    "six": Model("HTDemucs 6s", "phase02_demucs", "5c90dfd2-34c22ccb.th", 54996327,
                 "34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd", "htdemucs_6s.yaml",
                 "207405151270af8fd81c2373c25d27950916682ac91dca7884a11ce13dad6f58",
                 "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th",
                 "上游说明仅供科研，公开再分发授权 UNKNOWN",
                 download_url="https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th",
                 download_notice="Demucs 权重仅供科学研究使用。请确认你的用途符合上游条款。"),
    "six_sw": Model("BS-RoFormer SW 6stem", "bs_roformer_sw", "BS-Rofo-SW-Fixed.ckpt", 699412152,
                    "24e7d35ee9c64415673d3fd33e06a67cac2c103c5df6267ba1576459c775916e",
                    "BS-Rofo-SW-Fixed.yaml", "e17a3b4bac1b924bcb521f569dcbf8b0318c23effec026de81eb95351b5fc8af",
                    "https://huggingface.co/Blakus/bs_roformer_sw_6stem（再上传镜像）",
                    "再上传镜像标注 MIT；原始权重授权未确认", config_size=4852,
                    download_url="https://huggingface.co/Blakus/bs_roformer_sw_6stem/resolve/main/BS-Rofo-SW-Fixed.ckpt",
                    config_url="https://huggingface.co/Blakus/bs_roformer_sw_6stem/resolve/main/BS-Rofo-SW-Fixed.yaml",
                    download_notice="BS-RoFormer SW 6stem 来自标注 MIT 的再上传镜像，原始权利来源尚未确认。继续下载仅表示你已确认有权在本地使用该模型，并自行遵守原发布者条款。"),
}


class ModelCancelled(Exception):
    pass


class PublicHTTPS:
    """Connect directly to a checked public IP while verifying the original hostname."""

    def get(self, url, headers, proxies, stream, timeout):
        proxy = urlsplit(proxies["https"]) if proxies else None
        if proxy and (proxy.scheme != "http" or not proxy.hostname or proxy.username or proxy.password):
            raise ValueError("当前仅支持无凭据 HTTP CONNECT 代理。")
        for _ in range(6):
            parsed = urlsplit(url)
            try:
                port = parsed.port or 443
                host = parsed.hostname
                if parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password:
                    raise ValueError("下载地址必须是无凭据的 HTTPS 地址。")
                addresses = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
                if not addresses or any(not ipaddress.ip_address(addr).is_global or ipaddress.ip_address(addr).is_multicast for addr in addresses):
                    raise ValueError("禁止访问本机、内网或保留地址。")
                address = sorted(addresses)[0]
                path = parsed.path or "/"
                if parsed.query:
                    path += "?" + parsed.query
                host_header = f"[{host}]" if ":" in host else host
                if port != 443:
                    host_header += f":{port}"
                if proxy:
                    connection = http.client.HTTPConnection(proxy.hostname, proxy.port or 80, timeout=timeout[0])
                    connection.set_tunnel(address, port)
                    connection.connect()
                    connection.sock = ssl.create_default_context().wrap_socket(connection.sock, server_hostname=host)
                    connection.sock.settimeout(timeout[1])
                    connection.request("GET", path, headers={**headers, "Host": host_header})
                    raw = connection.getresponse()
                    class ProxyResponse:
                        status = raw.status
                        headers = raw.headers
                        def close(self):
                            raw.close()
                        def stream(self, size, decode_content=False):
                            while True:
                                chunk = raw.read(size)
                                if not chunk:
                                    break
                                yield chunk
                    response, pool = ProxyResponse(), connection
                else:
                    pool = urllib3.HTTPSConnectionPool(address, port=port, cert_reqs=ssl.CERT_REQUIRED,
                                                       assert_hostname=host, server_hostname=host,
                                                       timeout=urllib3.Timeout(connect=timeout[0], read=timeout[1]))
                    response = pool.urlopen("GET", path, headers={**headers, "Host": host_header}, redirect=False,
                                            preload_content=False, retries=False)
            except (OSError, urllib3.exceptions.HTTPError, http.client.HTTPException) as exc:
                raise requests.RequestException(f"连接下载地址失败（{type(exc).__name__}）。") from exc
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                response.close()
                pool.close()
                if not location:
                    raise ValueError("重定向缺少目标地址。")
                url = urljoin(url, location)
                continue

            class Response:
                status_code = response.status
                headers = response.headers
                def __enter__(self):
                    return self
                def __exit__(self, *_):
                    response.close()
                    pool.close()
                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise requests.RequestException(f"HTTP {self.status_code}")
                def iter_content(self, size):
                    try:
                        yield from response.stream(size, decode_content=False)
                    except (urllib3.exceptions.HTTPError, OSError, http.client.HTTPException) as exc:
                        raise requests.RequestException("下载中断。") from exc
            return Response()
        raise ValueError("重定向次数过多。")


# Only the pinned SW preset may use proxy-side hostname resolution. Do not
# extend this path to arbitrary user URLs or arbitrary redirect destinations.
SW_DOWNLOAD_HOSTS = frozenset({
    "huggingface.co", "us.aws.cdn.hf.co", "eu.aws.cdn.hf.co",
    "cdn-lfs.huggingface.co", "cdn-lfs-us-1.huggingface.co",
    "cas-bridge.xethub.hf.co",
})
_sw_log_lock = threading.Lock()


def _safe_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}{parsed.path}"
    except ValueError:
        return "[invalid URL]"


def _redact_diagnostic(text):
    # Signed CDN URLs and proxy credentials must never be written to logs.
    text = re.sub(r"""https?://[^\s"'<>]+""", lambda m: _safe_url(m.group()), text,
                  flags=re.IGNORECASE)
    return re.sub(r"""([^\s"'<>?]+)\?[^\s"'<>]+""", r"\1?[redacted]", text)


def _sw_log(root, network, message, exc=None):
    detail = f"{datetime.now(timezone.utc).isoformat()} network={network} {message}"
    if exc is not None:
        detail += "\n" + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        with _sw_log_lock:
            folder = Path(root) / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "sw6-download.log"
            if path.exists() and path.stat().st_size > 5 * 1024 * 1024:
                path.replace(folder / "sw6-download.log.1")
            with path.open("a", encoding="utf-8") as log:
                log.write(_redact_diagnostic(detail) + "\n")
    except OSError:
        # A read-only installation must not turn a download error into a crash.
        pass


def _sw_system_proxy():
    # On Windows prefer the configured WinINET proxy even when a launcher
    # inherited unrelated HTTP(S)_PROXY variables. PAC/WPAD is not evaluated.
    registry = getattr(urllib.request, "getproxies_registry", None)
    configured = registry() if registry else {}
    proxy = configured.get("https") or configured.get("http")
    if proxy:
        return proxy, "windows-static"
    proxy = getproxies().get("https", "")
    return proxy, "python-environment" if proxy else "none"


class SWPresetHTTPS:
    """Use hostname CONNECT for the pinned HF preset, with strict redirects.

    The general-purpose PublicHTTPS transport still pins resolved public IPs
    for arbitrary URLs. A configured proxy must see the hostname for its
    domain routing rules to work. TLS remains verified end to end.
    """

    def __init__(self, diagnostic, windows_proxy=False):
        self.diagnostic = diagnostic
        self.windows_proxy = windows_proxy

    @contextmanager
    def get(self, url, headers, proxies, stream, timeout):
        if not proxies:
            with PublicHTTPS().get(url, headers=headers, proxies=proxies, stream=stream, timeout=timeout) as response:
                yield response
            return
        proxy = urlsplit(proxies["https"])
        if proxy.scheme != "http" or not proxy.hostname or proxy.username or proxy.password:
            raise ValueError("当前仅支持无凭据 HTTP CONNECT 代理。")
        with requests.Session() as client:
            client.trust_env = False
            for _ in range(6):
                parsed = urlsplit(url)
                if (parsed.scheme.lower() != "https" or parsed.hostname not in SW_DOWNLOAD_HOSTS
                        or parsed.username or parsed.password or parsed.port not in (None, 443)):
                    raise ValueError("SW 来源重定向到未允许的 HTTPS 主机。")
                self.diagnostic("request " + _safe_url(url))
                bypass = getattr(urllib.request, "proxy_bypass_registry", None)
                active_proxies = {} if self.windows_proxy and bypass and bypass(parsed.hostname) else proxies
                response = client.get(url, headers={**headers, "Cache-Control": "no-cache"},
                                      proxies=active_proxies, stream=True, timeout=timeout,
                                      allow_redirects=False, verify=True)
                self.diagnostic(f"HTTP {response.status_code} {_safe_url(url)} "
                                f"tls=verified dns={'proxy' if active_proxies else 'local'} "
                                f"length={response.headers.get('Content-Length')} "
                                f"range={response.headers.get('Content-Range')}")
                if response.is_redirect:
                    location = response.headers.get("Location")
                    response.close()
                    if not location:
                        raise ValueError("重定向缺少目标地址。")
                    url = urljoin(url, location)
                    continue
                try:
                    yield response
                finally:
                    response.close()
                return
            raise ValueError("SW 下载重定向次数过多。")


def verify_file(path, model):
    if path.stat().st_size != model.size:
        raise ValueError("模型大小不匹配。")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != model.sha256:
            raise ValueError("模型 SHA-256 不匹配。")


def validate_model_payload(kind, path):
    """Isolate checkpoint inspection from the HTTP server process."""
    checker = Path(__file__).with_name("check_model_assets.py")
    try:
        result = subprocess.run([sys.executable, "-E", "-B", str(checker), kind, str(path)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"模型结构校验无法完成（{type(exc).__name__}）。") from None
    if result.returncode:
        raise ValueError("模型结构或安全加载校验失败，请检查运行环境和模型文件。")


def download_weight(model, part, proxy, cancel, progress, session=requests, notice=lambda *_: None,
                    diagnostic=None):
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
            progress(offset, 0, attempt)
            break
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        last_sample = time.monotonic()
        sample_bytes = offset
        speed = 0
        received = offset
        notice("connecting", "正在连接下载来源。")
        progress(received, 0, attempt)
        if diagnostic:
            diagnostic(f"attempt={attempt} offset={offset} request={_safe_url(model.download_url)}")
        try:
            with session.get(model.download_url, headers=headers, proxies=proxies,
                             stream=True, timeout=(15, 45) if diagnostic else (6, 6)) as response:
                response.raise_for_status()
                restarted = False
                if response.status_code == 200:
                    if offset:
                        restarted = True
                    received = offset = 0
                    sample_bytes = 0
                elif response.status_code != 206 or not offset or response.headers.get("Content-Range") != (
                    f"bytes {offset}-{model.size - 1}/{model.size}"
                ):
                    raise ValueError("服务器返回了不符合要求的续传区间。")
                with part.open("ab" if offset else "wb") as stream:
                    notice("downloading", "服务器不支持续传，正在从头下载。" if restarted else "正在下载。")
                    for chunk in response.iter_content(256 * 1024):
                        if cancel.is_set():
                            raise ModelCancelled
                        if received + len(chunk) > model.size:
                            raise ValueError("服务器返回的数据超出模型大小。")
                        stream.write(chunk)
                        received += len(chunk)
                        now = time.monotonic()
                        if now - last_sample >= .25:
                            speed = (received - sample_bytes) / (now - last_sample)
                            last_sample, sample_bytes = now, received
                        progress(received, speed, attempt)
            if received == model.size:
                break
        except (requests.RequestException, OSError) as exc:
            if diagnostic:
                diagnostic(f"attempt={attempt} failed", exc)
            if attempt == 3:
                if diagnostic:
                    detail = _redact_diagnostic(str(exc))[:300]
                    raise ValueError(f"连接模型来源失败（{type(exc).__name__}）：{detail}。"
                                     "请重试，详细记录见 logs/sw6-download.log。") from exc
                raise ValueError(f"连接模型来源失败（{type(exc).__name__}）。请检查网络或代理后重试。") from None
            notice("connecting", f"连接中断，正在重试（{attempt}/3）。")
        if attempt < 3 and cancel.wait(attempt):
            raise ModelCancelled
    if cancel.is_set():
        raise ModelCancelled
    if not part.exists() or part.stat().st_size != model.size:
        raise ValueError("下载未完成，已保留部分数据供重试。")
    notice("validating", "正在校验 SHA-256。")
    try:
        verify_file(part, model)
    except ValueError:
        part.unlink()
        raise


class ModelStore:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.assets = self.root / "models"
        self.settings = self.root / "model-settings.json"
        self.directory = self.assets
        self.proxy = ""
        self.lock = threading.RLock()
        self.transfers = {}
        self.events = {}
        self.stop_reasons = {}
        self.cache = {}
        try:
            settings = json.loads(self.settings.read_text(encoding="utf-8"))
            self.directory = Path(settings["directory"]).resolve()
            self.proxy = settings.get("proxy", "")
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def model_dir(self, kind):
        if kind == "six_sw":
            target = self.directory / MODELS[kind].folder
            existing = self.root / "experiments" / "bs_roformer_sw" / "models"
            if not (self.root / "release-build.marker").exists() and not target.exists() and existing.is_dir():
                return existing
            return target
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
        if kind == "six_sw":
            return
        if folder.resolve() != origin.resolve():
            for name in (model.config, "download_checks.json"):
                source = origin / name
                if source.is_file():
                    shutil.copyfile(source, folder / name)
        config = folder / model.config
        if not config.is_file() or hashlib.sha256(config.read_bytes()).hexdigest() != model.config_sha256:
            raise ValueError("随附模型配置缺失或校验失败，请检查应用文件。")
        if not (folder / "download_checks.json").is_file():
            raise ValueError("随附模型清单缺失，请检查应用文件。")

    def status(self, kind):
        with self.lock:
            model = MODELS[kind]
            folder = self.model_dir(kind)
            weight = folder / model.filename
            files = {}
            weight_status = "missing"
            try:
                stat = weight.stat()
                fingerprint = (weight, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                cached = self.cache.get(kind)
                if cached is not None and cached[0] == fingerprint:
                    weight_status = cached[1]
                else:
                    try:
                        verify_file(weight, model)
                        weight_status = "ready"
                    except (OSError, ValueError):
                        weight_status = "invalid"
                    self.cache[kind] = (fingerprint, weight_status)
            except FileNotFoundError:
                weight_status = "missing"
            except (OSError, ValueError):
                weight_status = "invalid"
            files[model.filename] = weight_status
            try:
                if kind == "six_sw":
                    config = folder / model.config
                    if not config.is_file():
                        config_status = "missing"
                    else:
                        try:
                            config_status = ("ready" if hashlib.sha256(config.read_bytes()).hexdigest()
                                             == model.config_sha256 else "invalid")
                        except OSError:
                            config_status = "invalid"
                    files[model.config] = config_status
                    if "invalid" in files.values():
                        phase = "invalid"
                    elif "missing" in files.values():
                        phase = "missing"
                    else:
                        phase = "ready"
                else:
                    phase = weight_status
                    if phase == "ready" and not all((folder / name).is_file()
                                                    for name in (model.config, "download_checks.json")):
                        self._prepare_config(kind)
                        if not all((folder / name).is_file() for name in (model.config, "download_checks.json")):
                            phase = "invalid"
                    if phase == "ready" and hashlib.sha256((folder / model.config).read_bytes()).hexdigest() != model.config_sha256:
                        phase = "invalid"
            except (OSError, ValueError):
                phase = "invalid"
            transfer = dict(self.transfers.get(kind, {}))
            journal = self._journal(kind)
            resumable = journal.is_file()
            if not transfer and journal.is_file():
                partials = {}
                for name in (model.filename, model.config) if kind == "six_sw" else (model.filename,):
                    partial = folder / (name + ".download.part")
                    if partial.is_file():
                        partials[name] = partial.stat().st_size
                try:
                    saved = json.loads(journal.read_text(encoding="utf-8"))
                    if not isinstance(saved, dict) or not isinstance(saved.get("weight_url"), str):
                        raise ValueError
                    transfer = {"status": "paused", "message": "发现未完成的下载，可继续下载。",
                                "files": partials, "received": sum(partials.values()),
                                "network": saved.get("network", "direct"), "proxy_url": saved.get("proxy_url", "")}
                except (OSError, ValueError, AttributeError):
                    resumable = False
                    transfer = {"status": "failed", "error": "下载记录损坏，请重新开始安装。"}
            default_download = bool(model.download_url and (kind != "six_sw" or model.config_url))
            return {"name": model.name, "filename": model.filename, "size": model.size, "status": phase,
                    "source": model.source, "license": model.license, "can_download": default_download,
                    "download_block_reason": "" if default_download else (
                        model.download_block_reason or "未提供已核实的默认下载来源"),
                    "download_notice": model.download_notice, "config": model.config,
                    "config_size": model.config_size, "files": files, "resumable": resumable,
                    "transfer": transfer}

    def _journal(self, kind):
        return self.model_dir(kind) / (MODELS[kind].filename + ".transfer.json")

    def _save_journal(self, kind, data):
        path = self._journal(kind)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    def _notice(self, kind, status, message=""):
        with self.lock:
            self.transfers[kind].update(status=status, message=message)

    def _file_progress(self, kind, filename, received, speed, attempt):
        with self.lock:
            transfer = self.transfers[kind]
            transfer.update(current_file=filename, speed=speed, attempt=attempt)
            transfer.setdefault("files", {})[filename] = received
            transfer["received"] = sum(transfer["files"].values())

    def _discard_download(self, kind):
        model = MODELS[kind]
        folder = self.model_dir(kind)
        for name in (model.filename, model.config):
            (folder / (name + ".download.part")).unlink(missing_ok=True)
        self._journal(kind).unlink(missing_ok=True)

    def snapshot(self):
        with self.lock:
            return {"directory": str(self.directory), "proxy": self.proxy,
                    "models": {kind: self.status(kind) for kind in MODELS}}

    def _begin(self, kind, force=False):
        with self.lock:
            if kind in self.events:
                raise ValueError("该模型已有传输任务。")
            if not force and self.status(kind)["status"] == "ready":
                return None
            self._prepare_config(kind)
            event = self.events[kind] = threading.Event()
            self.transfers[kind] = {"status": "running", "received": 0, "speed": 0, "attempt": 1}
            return event

    def _progress(self, kind, received, speed, attempt):
        with self.lock:
            self.transfers[kind].update(received=received, speed=speed, attempt=attempt)

    def _finish(self, kind, part, event, work):
        importing = part.name.endswith(".import.part")
        try:
            work()
            self._notice(kind, "validating", "正在检查模型结构。")
            folder = self.model_dir(kind)
            candidate = part if part.exists() else folder / MODELS[kind].filename
            validate_model_payload(kind, candidate)
            with self.lock:
                if event.is_set():
                    raise ModelCancelled
                config_part = None
                config_ready = True
                if kind == "six_sw":
                    model = MODELS[kind]
                    config_model = replace(model, filename=model.config, size=model.config_size or 4852,
                                           sha256=model.config_sha256)
                    config_part = folder / (model.config + ".download.part")
                    final_config = folder / model.config
                    config_ready = False
                    if config_part.exists():
                        try:
                            verify_file(config_part, config_model)
                            config_ready = True
                        except (OSError, ValueError):
                            config_part.unlink(missing_ok=True)
                    if not config_ready and final_config.is_file():
                        try:
                            verify_file(final_config, config_model)
                            config_ready = True
                        except (OSError, ValueError):
                            pass
                    if not config_ready and not importing:
                        raise ValueError("缺少有效的 YAML 配置，无法完成安装。")
                self._notice(kind, "installing", "正在安装已校验文件。")
                if kind == "six_sw" and config_ready and config_part is not None and config_part.exists():
                    config_part.replace(folder / MODELS[kind].config)
                if part.exists():
                    part.replace(folder / MODELS[kind].filename)
                else:
                    verify_file(folder / MODELS[kind].filename, MODELS[kind])
                installed = folder / MODELS[kind].filename
                stat = installed.stat()
                self.cache[kind] = ((installed, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns), "ready")
                if kind == "six_sw" and not config_ready:
                    self.transfers[kind].update(
                        status="incomplete",
                        message="权重已校验并保存，请继续导入兼容的 YAML 配置。")
                else:
                    self.transfers[kind].update(status="completed", message="安装完成。")
                    self._journal(kind).unlink(missing_ok=True)
        except ModelCancelled:
            with self.lock:
                reason = self.stop_reasons.pop(kind, "paused")
                self.transfers[kind]["status"] = reason
                if reason == "cancelled":
                    self._discard_download(kind)
        except (OSError, ValueError) as exc:
            if kind == "six_sw":
                _sw_log(self.root, self.transfers.get(kind, {}).get("network", "unknown"),
                        "SW installation failed", exc)
            with self.lock:
                self.transfers[kind].update(status="failed", error=str(exc))
                if importing:
                    part.unlink(missing_ok=True)
        except Exception as exc:
            if kind != "six_sw":
                raise
            _sw_log(self.root, self.transfers.get(kind, {}).get("network", "unknown"),
                    "Unexpected SW installation error", exc)
            with self.lock:
                self.transfers[kind].update(status="failed", error=(
                    f"{type(exc).__name__}: {_redact_diagnostic(str(exc))[:300]}。"
                    "详情见 logs/sw6-download.log。"))
                if importing:
                    part.unlink(missing_ok=True)
        finally:
            with self.lock:
                self.events.pop(kind, None)

    def download(self, kind, network="direct", proxy_url="", acknowledged=False, force=False):
        model = MODELS[kind]
        if not model.download_url or (kind == "six_sw" and not model.config_url):
            reason = model.download_block_reason or "未提供已核实的默认来源"
            raise ValueError(f"默认下载未启用：{reason}。请手动导入有权使用的文件，或使用自定义 HTTPS 地址。")
        if model.download_notice and not acknowledged:
            raise ValueError(model.download_notice)
        self.download_custom(kind, model.download_url, model.config_url, force=force, network=network,
                             proxy_url=proxy_url, preset=True, acknowledged=acknowledged)

    def resume(self, kind, network=None, proxy_url=None):
        path = self._journal(kind)
        if not path.is_file():
            raise ValueError("没有可继续的下载任务。")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("weight_url"), str):
                raise ValueError
        except (OSError, ValueError):
            raise ValueError("下载记录损坏，请重新开始安装。") from None
        self.download_custom(kind, data["weight_url"], data.get("config_url"),
                             network=network or data.get("network", "direct"),
                             proxy_url=proxy_url if proxy_url is not None else data.get("proxy_url", ""), preset=data.get("preset", False),
                             acknowledged=data.get("acknowledged", False))

    def download_custom(self, kind, weight_url, config_url=None, force=False, network="direct", proxy_url="",
                        preset=False, acknowledged=False):
        model = MODELS[kind]
        if preset and (not model.download_url or weight_url != model.download_url or config_url != model.config_url
                       or (model.download_notice and not acknowledged)):
            raise ValueError("默认下载来源或使用条件未确认。")
        if not isinstance(network, str) or not isinstance(proxy_url, str):
            raise ValueError("网络设置无效。")
        proxy_source = network
        if network == "system":
            if kind == "six_sw":
                proxy_url, proxy_source = _sw_system_proxy()
            else:
                proxy_url = getproxies().get("https", "")
        elif network == "direct":
            proxy_url = ""
        elif network != "proxy":
            raise ValueError("无效的网络模式。")
        if network == "proxy" and not proxy_url:
            raise ValueError("请输入 HTTP 代理地址。")
        if proxy_url:
            proxy = urlsplit(proxy_url)
            if proxy.scheme != "http" or not proxy.hostname or proxy.username or proxy.password:
                raise ValueError("仅支持无凭据的 HTTP CONNECT 代理；SOCKS5 和 HTTPS 代理尚不可用。")
        for url in (weight_url, config_url) if kind == "six_sw" else (weight_url,):
            if not isinstance(url, str) or len(url) > 4096:
                raise ValueError("请输入有效 HTTPS 地址。")
            parsed = urlsplit(url)
            if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("下载地址必须是无凭据的 HTTPS 地址。")
            _ = parsed.port
        event = self._begin(kind, force=force)
        if event is None:
            return
        if kind == "six_sw":
            with self.lock:
                self.transfers[kind]["network"] = network
            proxy_host = urlsplit(proxy_url).hostname if proxy_url else "none"
            _sw_log(self.root, network, f"SW transfer started proxy_source={proxy_source} proxy_host={proxy_host} "
                    "connect_timeout=15 read_timeout=45 "
                    f"proxy_env_present={any(k.lower().endswith('_proxy') for k in os.environ)}")
        folder = self.model_dir(kind)
        part = folder / (model.filename + ".download.part")
        config_part = folder / (model.config + ".download.part")
        try:
            self._save_journal(kind, {"weight_url": weight_url, "config_url": config_url,
                                      "preset": preset, "acknowledged": acknowledged,
                                      "network": network, "proxy_url": proxy_url})
        except OSError:
            with self.lock:
                self.events.pop(kind, None)
                self.transfers.pop(kind, None)
            raise

        def work():
            if part.is_symlink() or config_part.is_symlink():
                raise ValueError("下载缓存不能是符号链接。")
            diagnostic = (lambda message, exc=None: _sw_log(self.root, network, message, exc)) if kind == "six_sw" else None
            session = (SWPresetHTTPS(diagnostic, windows_proxy=proxy_source == "windows-static")
                       if kind == "six_sw" and preset else PublicHTTPS())
            if kind == "six_sw":
                config = replace(model, filename=model.config, size=model.config_size or 4852,
                                 sha256=model.config_sha256, download_url=config_url)
                final_config = folder / model.config
                reuse_config = False
                if not force and final_config.is_file():
                    try:
                        verify_file(final_config, config)
                        reuse_config = True
                    except (OSError, ValueError):
                        pass
                if reuse_config:
                    config_part.unlink(missing_ok=True)
                    self._file_progress(kind, model.config, config.size, 0, 1)
                else:
                    download_weight(config, config_part, proxy_url, event,
                                    lambda *args: self._file_progress(kind, model.config, *args), session=session,
                                    notice=lambda *args: self._notice(kind, *args), diagnostic=diagnostic)
            existing = folder / model.filename
            reuse = False
            if not force and not part.exists() and existing.is_file():
                try:
                    verify_file(existing, model)
                    reuse = True
                except (OSError, ValueError):
                    pass
            if not reuse:
                requested = replace(model, download_url=weight_url)
                download_weight(requested, part, proxy_url, event,
                                lambda *args: self._file_progress(kind, model.filename, *args), session=session,
                                notice=lambda *args: self._notice(kind, *args), diagnostic=diagnostic)
            else:
                self._file_progress(kind, model.filename, model.size, 0, 1)

        threading.Thread(target=self._finish, args=(kind, part, event, work), daemon=True).start()

    def delete(self, kind):
        with self.lock:
            if kind in self.events:
                raise ValueError("请先取消正在进行的模型传输。")
            model = MODELS[kind]
            folder = self.model_dir(kind)
            (folder / model.filename).unlink(missing_ok=True)
            if kind == "six_sw":
                (folder / model.config).unlink(missing_ok=True)
            self.cache.pop(kind, None)
            self.transfers.pop(kind, None)

    def cancel(self, kind, pause=False):
        with self.lock:
            if kind in self.events:
                self.stop_reasons[kind] = "paused" if pause else "cancelled"
                self.events[kind].set()
            elif not pause and self._journal(kind).is_file():
                self._discard_download(kind)
                self.transfers[kind] = {"status": "cancelled"}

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

    def import_sw_config(self, stream, size):
        if not 0 < size <= 65536:
            raise ValueError("SW 配置文件大小无效。")
        data = stream.read(size)
        model = MODELS["six_sw"]
        if len(data) != size or hashlib.sha256(data).hexdigest() != model.config_sha256:
            raise ValueError("SW 配置 SHA-256 不匹配，请导入兼容的 YAML。")
        with self.lock:
            folder = self.model_dir("six_sw")
            folder.mkdir(parents=True, exist_ok=True)
            temporary = folder / (model.config + ".import.part")
            temporary.write_bytes(data)
            temporary.replace(folder / model.config)
            if self.transfers.get("six_sw", {}).get("status") == "incomplete":
                self.transfers["six_sw"].update(status="completed", message="安装完成。")
