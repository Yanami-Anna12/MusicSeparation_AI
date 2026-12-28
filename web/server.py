"""Local web interface for MusicSeparation_AI. No web framework required."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from collections import deque
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
RELEASE_BUILD = (ROOT / "release-build.marker").is_file()
WEB_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
from audio_formats import ENCRYPTED_EXTENSIONS, encrypted_extension
from model_manager import MODELS, ModelStore
from ffmpeg_manager import FFmpegStore
from stem_audio import export_mix, stem_levels, silence_state
MODES = {
    "two": ("vocals", "instrumental"),
    "six": ("vocals", "drums", "bass", "guitar", "piano", "other"),
    "six_sw": ("vocals", "drums", "bass", "guitar", "piano", "other"),
    "decrypt": (),
}
EXTENSIONS = {".wav", ".ogg", ".mp3", ".flac", ".m4a", ".opus", ".aac", ".aiff", ".aif"}
ACTIVE = {"uploading", "queued", "running"}
MAX_UPLOAD = 2 * 1024**3
JOB_ID = re.compile(r"[0-9a-f]{32}")


class JobStore:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.jobs: dict[str, dict] = {}
        self.logs: dict[str, deque[str]] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self.children: dict[str, subprocess.Popen] = {}
        for path in self.directory.glob("*/job.json"):
            if not JOB_ID.fullmatch(path.parent.name):
                continue
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                if job["id"] != path.parent.name or job["mode"] not in MODES:
                    continue
                self.jobs[job["id"]] = job
                if job["status"] in ACTIVE:
                    self.update(job["id"], status="failed", stage="任务已中断", error="服务关闭前任务尚未完成，请重新提交。")
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def path(self, job_id: str) -> Path:
        if not JOB_ID.fullmatch(job_id):
            raise KeyError(job_id)
        return self.directory / job_id

    def save(self, job: dict) -> None:
        path = self.path(job["id"]) / "job.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def create(self, name: str, mode: str, size: int) -> dict:
        with self.lock:
            if any(job["status"] in ACTIVE for job in self.jobs.values()):
                raise RuntimeError("当前正在处理任务，请等待该任务完成。")
            job_id = uuid.uuid4().hex
            self.path(job_id).mkdir()
            job = {
                "id": job_id, "name": name, "mode": mode, "size": size,
                "created": time.time(), "updated": time.time(), "status": "uploading",
                "stage": "正在接收音频", "progress": 0, "error": None,
                "files": [], "warnings": [], "result_dir": None,
            }
            self.save(job)
            self.jobs[job_id] = job
            self.logs[job_id] = deque(maxlen=100)
            self.cancel_events[job_id] = threading.Event()
            return dict(job)

    def cancel(self, job_id: str) -> None:
        with self.lock:
            event = self.cancel_events.get(job_id)
            if event is None:
                raise KeyError(job_id)
            if job_id in self.jobs and self.jobs[job_id]["status"] in ACTIVE:
                event.set()
                child = self.children.get(job_id)
                if child is not None and child.poll() is None:
                    child.terminate()

    def update(self, job_id: str, **values) -> None:
        with self.lock:
            job = self.jobs[job_id]
            job.update(values, updated=time.time())
            self.save(job)

    def list(self) -> list[dict]:
        with self.lock:
            return [dict(job) for job in sorted(self.jobs.values(), key=lambda j: j["created"], reverse=True)]

    def detail(self, job_id: str) -> dict:
        with self.lock:
            job = dict(self.jobs[job_id])
            if job_id in self.logs:
                job["logs"] = list(self.logs[job_id])
            else:
                path = self.path(job_id) / "console.log"
                if path.is_file():
                    with path.open("rb") as stream:
                        stream.seek(max(0, path.stat().st_size - 32768))
                        job["logs"] = stream.read().decode("utf-8", errors="replace").splitlines()[-100:]
                else:
                    job["logs"] = []
            return job

    def add_log(self, job_id: str, line: str) -> None:
        with self.lock:
            self.logs.setdefault(job_id, deque(maxlen=100)).append(line)

    def result_file(self, job_id: str, filename: str) -> Path:
        job = self.detail(job_id)
        if job["status"] != "completed" or filename not in {f"{stem}.wav" for stem in MODES[job["mode"]]}:
            raise FileNotFoundError(filename)
        directory = self.path(job_id).resolve()
        path = (directory / job["result_dir"] / filename).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise FileNotFoundError(filename)
        return path

    def decoded_file(self, job_id: str) -> tuple[Path, str]:
        job = self.detail(job_id)
        decoded = job.get("decoded_audio") or {}
        if decoded.get("full_decode_passed") is not True:
            raise FileNotFoundError(job_id)
        directory = self.path(job_id).resolve()
        path = (directory / decoded["path"]).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise FileNotFoundError(job_id)
        return path, decoded["name"]


def consume_process(store: JobStore, job_id: str, args: list[str], log, *, verification: bool = False, env=None) -> None:
    if store.cancel_events[job_id].is_set():
        raise RuntimeError("任务已取消。")
    command = [sys.executable, "-E", "-B", "-u", "-X", "faulthandler", *args]
    failure_message = None
    with subprocess.Popen(
        command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    ) as child:
        with store.lock:
            store.children[job_id] = child
        assert child.stdout is not None
        for raw_line in child.stdout:
            line = raw_line.strip()
            if not line:
                continue
            log.write(line + "\n")
            log.flush()
            store.add_log(job_id, line)
            if line.startswith("MFLAC_ERROR: "):
                failure_message = line.removeprefix("MFLAC_ERROR: ")
            if verification:
                continue
            lower = line.lower()
            phase = None
            mflac_progress = re.fullmatch(r"MFLAC_PROGRESS (\d+) (.+)", line)
            if mflac_progress:
                phase = (int(mflac_progress.group(1)), mflac_progress.group(2))
            elif "decoding input" in lower:
                phase = (10, "正在解码音频")
            elif "loading" in lower and ("checkpoint" in lower or "model" in lower):
                phase = (20, "正在加载模型")
            elif (sw_progress := re.fullmatch(r"SW_PROGRESS (\d{1,3}) (.+)", line)):
                phase = (int(sw_progress.group(1)), sw_progress.group(2))
            elif "starting separation" in lower or "starting demucs" in lower:
                phase = (30, "正在分离音轨")
            elif any(term in lower for term in ("running independent validation", "canonical six-stem wav files", "separation completed in")):
                phase = (92, "正在检查输出")
            else:
                match = re.search(r"(\d{1,3})%\|", line)
                if match:
                    phase = (30 + int(match.group(1)) * 60 // 100, "正在分离音轨")
            if phase:
                current = store.detail(job_id)["progress"]
                if phase[0] > current:
                    store.update(job_id, progress=phase[0], stage=phase[1])
        code = child.wait()
    with store.lock:
        store.children.pop(job_id, None)
    if store.cancel_events[job_id].is_set():
        raise RuntimeError("任务已取消。")
    if code:
        detail = f"{Path(args[0]).name} PID={child.pid} exit={code} (0x{code & 0xffffffff:08X})"
        log.write(detail + "\n")
        log.flush()
        store.add_log(job_id, detail)
        hint = " 可用 MusicSplit.exe --cpu 重试；原生崩溃模块请查看 Windows 应用程序事件。" if code & 0xffffffff == 0xC0000409 else ""
        raise RuntimeError(failure_message or f"处理脚本退出：{detail}。{hint}")


def process_job(store: JobStore, job_id: str, source: Path, model_dir: Path | None = None, ffmpeg=None) -> None:
    env = dict(os.environ)
    if ffmpeg:
        env["PATH"] = str(ffmpeg) + os.pathsep + env.get("PATH", "")
    def run(*args, **kwargs):
        return consume_process(*args, env=env, **kwargs)
    job = store.detail(job_id)
    directory = store.path(job_id)
    result_root = directory / "result"
    try:
        store.update(job_id, status="running", progress=5, stage="正在检查音频与模型")
        with (directory / "console.log").open("w", encoding="utf-8") as log:
            input_extension = encrypted_extension(source.name)
            if input_extension:
                report_path = directory / "decryption.json"
                run(store, job_id, [
                    str(ROOT / "scripts" / "decrypt_audio.py"),
                    "--input", str(source), "--output-dir", str(directory),
                    "--report", str(report_path),
                ], log)
                report = json.loads(report_path.read_text(encoding="utf-8"))
                target = (directory / report["path"]).resolve()
                if (report.get("full_decode_passed") is not True
                        or target.parent != directory.resolve() or not target.is_file()):
                    raise RuntimeError("未得到经过完整验证的音频文件。")
                extension = target.suffix.lower()
                original_name = job["name"][:-len(input_extension)]
                decoded = {
                    **report, "path": target.name,
                    "name": original_name + extension,
                }
                store.update(job_id, decoded_audio=decoded)
                source = target
                if job["mode"] == "decrypt":
                    store.update(
                        job_id, status="completed", progress=100,
                        stage=f"{extension[1:].upper()} 解密完成",
                        validation=f"{extension[1:].upper()}_VERIFIED",
                    )
                    return
            if job["mode"] == "two":
                run(store, job_id, [
                    str(ROOT / "scripts" / "separate_bs_roformer.py"),
                    "--input", str(source), "--output-root", str(result_root),
                    "--model-dir", str(model_dir),
                ], log)
                result = Path((result_root / "LATEST_RUN.txt").read_text(encoding="utf-8").strip()).resolve()
                if not result.is_relative_to(result_root.resolve()):
                    raise RuntimeError("输出目录异常。")
                store.update(job_id, progress=94, stage="正在独立验证双轨结果")
                run(store, job_id, [
                    str(ROOT / "scripts" / "verify_outputs.py"),
                    "--run-dir", str(result), "--log", str(directory / "verification.log"),
                ], log, verification=True)
                verification = result / "verification.json"
            elif job["mode"] == "six":
                run(store, job_id, [
                    str(ROOT / "scripts" / "phase02" / "run_full.py"),
                    "--output-dir", str(result_root), str(source),
                    "--model-dir", str(model_dir),
                ], log)
                result = result_root
                verification = result / "full_run_verification.json"
            else:
                run(store, job_id, [
                    str(ROOT / "scripts" / "separate_bs_roformer_sw.py"),
                    "--input", str(source), "--output-dir", str(result_root),
                    "--model-dir", str(model_dir),
                ], log)
                result = result_root
                verification = result / "sw_metadata.json"
        report = json.loads(verification.read_text(encoding="utf-8"))
        files = [
            {"stem": stem, "name": f"{stem}.wav", "size": (result / f"{stem}.wav").stat().st_size}
            for stem in MODES[job["mode"]]
        ]
        try:
            reference = stem_levels(source)["rms"]
        except (OSError, RuntimeError, ValueError):
            reference = None
        for file in files:
            try:
                levels = stem_levels(result / file["name"])
                file["audibility"] = silence_state(levels, reference)
            except (OSError, RuntimeError, ValueError) as exc:
                store.add_log(job_id, f"静音检测不可用 ({file['stem']}): {exc}")
        store.update(
            job_id, status="completed", progress=100, stage="分离完成",
            files=files, result_dir=str(result.relative_to(directory)),
            warnings=report.get("warnings", []), validation=report.get("status"),
        )
    except Exception as exc:
        store.add_log(job_id, str(exc))
        cancelled = store.cancel_events[job_id].is_set()
        store.update(job_id, status="cancelled" if cancelled else "failed",
                     stage="任务已取消" if cancelled else "任务失败",
                     error="任务已取消。" if cancelled else str(exc))


@lru_cache(maxsize=1)
def gpu_info() -> dict:
    try:
        probe = (
            "import sys,json; sys.path.insert(0,sys.argv[1]); "
            "from common import select_compute_device; import torch; d=select_compute_device(); "
            "print(json.dumps({'available': d=='cuda', 'usable': True, 'device': d, "
            "'name': torch.cuda.get_device_name(0) if d=='cuda' else 'CPU', "
            "'memory': torch.cuda.get_device_properties(0).total_memory//1048576 if d=='cuda' else None}))"
        )
        result = subprocess.run(
            [sys.executable, "-E", "-B", "-c", probe, str(ROOT / "scripts")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=True,
        )
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {"available": False, "usable": False, "device": "unavailable", "name": "推理环境不可用", "memory": None}


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows SO_REUSEADDR otherwise allows two listeners on the same endpoint.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address, store: JobStore | Path):
        super().__init__(address, Handler)
        try:
            self.store = store if isinstance(store, JobStore) else JobStore(store)
            self.models = ModelStore(ROOT)
            self.ffmpeg = FFmpegStore(ROOT)
            self.mixes = set()
            self.mix_lock = threading.Lock()
        except Exception:
            self.server_close()
            raise

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server: WebServer

    def log_request(self, code="-", size="-"):
        # Polling and audio-range requests are frequent; individual task logs
        # are recorded separately in each task directory.
        if str(code).startswith("5"):
            super().log_request(code, size)

    def valid_host(self) -> bool:
        host = self.headers.get("Host", "")
        return host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}

    def reply(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def error(self, text, status=HTTPStatus.BAD_REQUEST):
        self.reply({"error": text}, status)

    def serve_file(self, path: Path, *, download: bool = False, filename: str | None = None):
        size = path.stat().st_size
        start, end = 0, size - 1
        status = HTTPStatus.OK
        value = self.headers.get("Range")
        if value:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
            if not match or not any(match.groups()):
                return self.invalid_range(size)
            first, last = match.groups()
            if first:
                start = int(first)
                end = min(int(last), size - 1) if last else size - 1
            else:
                start = max(0, size - int(last))
            if start > end or start >= size:
                return self.invalid_range(size)
            status = HTTPStatus.PARTIAL_CONTENT
        self.send_response(status)
        content_type = {"wav": "audio/wav", "flac": "audio/flac", "ogg": "audio/ogg"}.get(path.suffix.lower()[1:]) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename or path.name)}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    block = stream.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def invalid_range(self, size):
        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.valid_host():
            return self.error("仅支持本地访问。", HTTPStatus.FORBIDDEN)
        parsed = urlsplit(self.path)
        if parsed.path in {"/", "/index.html", "/style.css", "/app.js"}:
            filename = "index.html" if parsed.path == "/" else parsed.path[1:]
            return self.serve_file(WEB_DIR / filename)
        if parsed.path == "/api/models":
            return self.reply(self.server.models.snapshot())
        if parsed.path == "/api/ffmpeg":
            return self.reply(self.server.ffmpeg.status())
        if parsed.path == "/api/info":
            return self.reply({
                "app": "MusicSeparation_AI",
                "encrypted_extensions": sorted(ENCRYPTED_EXTENSIONS),
                "gpu": gpu_info(),
                "models": {
                    **{kind: self.server.models.status(kind)["status"] == "ready" for kind in MODELS},
                    "decrypt": sys.platform == "win32",
                },
            })
        if parsed.path == "/api/jobs":
            return self.reply(self.server.store.list())
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
            try:
                job_id = parts[2]
                if len(parts) == 3:
                    return self.reply(self.server.store.detail(job_id))
                if len(parts) == 4 and parts[3] == "decrypted":
                    path, filename = self.server.store.decoded_file(job_id)
                    return self.serve_file(path, download=parse_qs(parsed.query).get("download") == ["1"], filename=filename)
                if len(parts) == 5 and parts[3] == "audio":
                    path = self.server.store.result_file(job_id, parts[4])
                    return self.serve_file(path, download=parse_qs(parsed.query).get("download") == ["1"])
                if len(parts) == 4 and parts[3] == "mix" and self.command == "GET":
                    query = parse_qs(parsed.query)
                    stems = list(dict.fromkeys(query.get("stem", [])))
                    job = self.server.store.detail(job_id)
                    if not stems or not set(stems).issubset(MODES[job["mode"]]):
                        return self.error("选择至少一条有效音轨。")
                    paths = [self.server.store.result_file(job_id, f"{stem}.wav") for stem in stems]
                    with self.server.mix_lock:
                        if job_id in self.server.mixes:
                            return self.error("此任务已在导出。", HTTPStatus.CONFLICT)
                        self.server.mixes.add(job_id)
                    try:
                        with tempfile.TemporaryDirectory(prefix="musicsep-mix-") as scratch:
                            file = Path(scratch) / ("mix-" + "+".join(stems) + ".wav")
                            try:
                                export_mix(paths, file)
                            except (OSError, RuntimeError, ValueError) as exc:
                                return self.error(f"混音导出失败：{exc}")
                            return self.serve_file(file, download=True)
                    finally:
                        with self.server.mix_lock:
                            self.server.mixes.discard(job_id)
            except (KeyError, FileNotFoundError):
                return self.error("任务或音轨不存在。", HTTPStatus.NOT_FOUND)
        return self.error("页面不存在。", HTTPStatus.NOT_FOUND)

    def do_POST(self):
        if not self.valid_host() or self.headers.get("X-MusicSep-Upload") != "1":
            return self.error("请求来源无效。", HTTPStatus.FORBIDDEN)
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}:
            return self.error("请求来源无效。", HTTPStatus.FORBIDDEN)
        parsed = urlsplit(self.path)
        job_cancel = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/cancel", parsed.path)
        if job_cancel:
            try:
                self.server.store.cancel(job_cancel.group(1))
            except KeyError:
                return self.error("任务不存在。", HTTPStatus.NOT_FOUND)
            return self.reply({"status": "cancelling"})
        if parsed.path in {"/api/ffmpeg/download", "/api/ffmpeg/import"}:
            try:
                if parsed.path.endswith("/download"):
                    self.server.ffmpeg.start(self.server.models.proxy)
                else:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 16384:
                        return self.error("目录设置无效。")
                    self.server.ffmpeg.configure(self.rfile.read(length).decode("utf-8"))
            except (OSError, ValueError) as exc:
                return self.error(str(exc))
            return self.reply(self.server.ffmpeg.status())
        if parsed.path.startswith("/api/models/"):
            return self.post_model(parsed.path)
        if parsed.path != "/api/jobs":
            return self.error("接口不存在。", HTTPStatus.NOT_FOUND)
        query = parse_qs(parsed.query)
        mode = query.get("mode", [""])[0]
        name = query.get("name", [""])[0]
        encrypted = encrypted_extension(name)
        extension = encrypted or Path(name).suffix.lower()
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.error("音频大小无效。")
        if mode not in MODES or not name or (not encrypted and extension not in EXTENSIONS):
            return self.error("请选择支持的音频格式和分离模式。")
        if mode == "decrypt" and not encrypted:
            return self.error("仅解密模式需要选择受支持的加密音乐文件。")
        if not 0 < size <= MAX_UPLOAD:
            return self.error("音频需小于 2 GB 且不能为空。")
        ffmpeg, _ = self.server.ffmpeg.discover()
        if ffmpeg is None:
            return self.error("请先下载 FFmpeg 或指定已安装的 FFmpeg 目录。", HTTPStatus.CONFLICT)
        with self.server.models.lock:
            model_dir = None
            if mode in MODELS:
                if self.server.models.status(mode)["status"] != "ready":
                    return self.error("所选模型缺失或校验失败，请先在模型管理中导入。", HTTPStatus.CONFLICT)
                model_dir = self.server.models.model_dir(mode)
            try:
                job = self.server.store.create(name[:255], mode, size)
            except RuntimeError as exc:
                return self.error(str(exc), HTTPStatus.CONFLICT)
        source = self.server.store.path(job["id"]) / f"source{extension}"
        try:
            with source.open("xb") as stream:
                remaining = size
                while remaining:
                    block = self.rfile.read(min(1024 * 1024, remaining))
                    if not block:
                        raise ConnectionError("音频上传中断。")
                    stream.write(block)
                    remaining -= len(block)
        except (OSError, ConnectionError) as exc:
            self.server.store.update(job["id"], status="failed", stage="上传失败", error=str(exc))
            return self.error("音频上传失败，请重试。")
        self.server.store.update(job["id"], status="queued", stage="已上传，等待启动", progress=2)
        threading.Thread(target=process_job, args=(self.server.store, job["id"], source, model_dir, ffmpeg), daemon=True).start()
        self.reply({"id": job["id"]}, HTTPStatus.ACCEPTED)

    def post_model(self, path):
        models = self.server.models
        parts = path.strip("/").split("/")
        try:
            if parts == ["api", "models", "settings"]:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    return self.error("模型设置大小无效。")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in ("directory", "proxy")):
                    return self.error("模型设置无效。")
                with models.lock:
                    if any(job["status"] in ACTIVE for job in self.server.store.list()):
                        return self.error("请等待分离任务完成后再修改模型设置。", HTTPStatus.CONFLICT)
                    models.configure(data["directory"], data["proxy"])
            elif len(parts) == 4 and parts[2] in MODELS:
                kind, action = parts[2:]
                if action == "import":
                    self.connection.settimeout(30)
                    models.import_weight(kind, self.rfile, int(self.headers.get("Content-Length", "0")))
                elif action == "import-config" and kind == "six_sw":
                    models.import_sw_config(self.rfile, int(self.headers.get("Content-Length", "0")))
                elif action in {"download", "download-url", "resume"}:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= 16384:
                        raise ValueError("下载地址大小无效。")
                    data = json.loads(self.rfile.read(length)) if length else {}
                    if not isinstance(data, dict) or not isinstance(data.get("force", False), bool) or not isinstance(data.get("acknowledged", False), bool):
                        raise ValueError("下载参数无效。")
                    with models.lock, self.server.store.lock:
                        if any(job["status"] in ACTIVE for job in self.server.store.list()):
                            raise ValueError("请等待分离任务完成。")
                        if action == "download":
                            models.download(kind, data.get("network", "direct"), data.get("proxy_url", ""), data.get("acknowledged", False), data.get("force", False))
                        elif action == "resume":
                            models.resume(kind, data.get("network"), data.get("proxy_url"))
                        else:
                            models.download_custom(kind, data.get("weight_url"), data.get("config_url"), data.get("force", False),
                                                   data.get("network", "direct"), data.get("proxy_url", ""))
                elif action == "delete":
                    with models.lock, self.server.store.lock:
                        if any(job["status"] in ACTIVE for job in self.server.store.list()):
                            raise ValueError("请等待分离任务完成。")
                        models.delete(kind)
                elif action in {"cancel", "pause"}:
                    models.cancel(kind, pause=action == "pause")
                else:
                    return self.error("模型操作不存在。", HTTPStatus.NOT_FOUND)
            else:
                return self.error("模型接口不存在。", HTTPStatus.NOT_FOUND)
        except (ValueError, OSError) as exc:
            return self.error(str(exc))
        self.reply(models.snapshot())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--output-root", type=Path, default=ROOT / "output" / "web")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        server = WebServer(("127.0.0.1", args.port), args.output_root)
    except OSError:
        url = f"http://127.0.0.1:{args.port}/"
        try:
            with urlopen(url + "api/info", timeout=5) as response:
                existing = json.loads(response.read(65536))
        except (OSError, ValueError):
            existing = {}
        if existing.get("app") != "MusicSeparation_AI":
            raise
        print(f"MusicSeparation_AI is already running: {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"MusicSeparation_AI: {url}", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
