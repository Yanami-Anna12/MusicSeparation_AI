"""MusicEx V1 footer and Windows QQ Music integration.

Adapted from QM Unlock v2.2.2 (MIT), desktop/src-tauri/src/core/.
Only the active QQ Music session and the requested resource are used.
Credentials are never printed, persisted, or returned to the web frontend.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path


class MusicExError(RuntimeError):
    pass


@dataclass(frozen=True)
class MusicExFooter:
    audio_length: int
    song_mid: str
    filename: str


def parse_musicex(path: Path) -> MusicExFooter:
    size = path.stat().st_size
    if size <= 192:
        raise MusicExError("QQ 音乐文件过短，无法解析 MusicEx 格式。")
    with path.open("rb") as stream:
        stream.seek(-16, os.SEEK_END)
        trailer = stream.read(16)
        if trailer[8:] != b"musicex\0":
            raise MusicExError("不支持该 QQ 音乐加密版本；当前支持带 MusicEx V1 尾部的文件。")
        footer_size = int.from_bytes(trailer[:4], "little")
        version = int.from_bytes(trailer[4:8], "little")
        if version != 1 or not 192 <= footer_size <= min(65536, size - 1):
            raise MusicExError("MusicEx 尾部版本或长度无效。")
        stream.seek(size - footer_size)
        footer = stream.read(footer_size)

    def field_at(start: int, length: int) -> str:
        if start + length > len(footer):
            raise MusicExError("MusicEx 文件信息不完整。")
        try:
            return footer[start:start + length].decode("utf-16-le").split("\0", 1)[0]
        except UnicodeDecodeError as exc:
            raise MusicExError("MusicEx 文件信息无法解析。") from exc

    mid, filename = field_at(0x0C, 60), field_at(0x48, 68)
    if not re.fullmatch(r"[A-Za-z0-9]+", mid) or not re.fullmatch(r"[A-Za-z0-9._-]+\.(?:mflac[012ahlm]?|mgg[012ahlm]?)", filename, re.IGNORECASE):
        raise MusicExError("MusicEx 文件中缺少有效的歌曲标识或支持的资源名称。")
    return MusicExFooter(size - footer_size, mid, filename)


@dataclass(frozen=True)
class _Credentials:
    uin: str = field(repr=False)
    authst: str = field(repr=False)
    login_type: str = "3"


_AUTHST_PATTERN = re.compile(rb'(?:\\"authst\\"|"authst"|authst=)[:= \t\\"]*([A-Za-z0-9_\-=]{21,2048})(?=[^A-Za-z0-9_\-=])')
_UTF16_AUTHST = "authst".encode("utf-16-le")
_QQ_PROCESSES = frozenset({
    "qqmusic.exe", "qqmusicdesktop.exe", "qqmusicservice.exe",
    "qqmusiccloud.exe", "qqmusichelper.exe",
})


def _extract_authst(data: bytes) -> str | None:
    match = _AUTHST_PATTERN.search(data)
    if match:
        return match.group(1).decode("ascii")
    start = data.find(_UTF16_AUTHST)
    while start != -1:
        first = max(0, start - 4)
        section = data[first:first + 4096]
        decoded = section[:len(section) & ~1].decode("utf-16-le", errors="replace").encode("utf-8")
        match = _AUTHST_PATTERN.search(decoded)
        if match:
            return match.group(1).decode("ascii")
        start = data.find(_UTF16_AUTHST, start + len(_UTF16_AUTHST))
    return None


def _read_uin() -> str:
    path = Path(os.environ.get("APPDATA", "")) / "Tencent" / "QQMusic" / "QQMusicServiceConfig.ini"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise MusicExError("未找到 QQ 音乐登录配置，请先登录桌面版 QQ 音乐。") from exc
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip().lower() == "uin" and value.strip().isdigit():
            return value.strip()
    raise MusicExError("QQ 音乐未登录或当前登录配置不可用。")


def _read_windows_credentials() -> _Credentials:
    """Use read-only process access to the installed QQ Music application."""
    if sys.platform != "win32":
        raise MusicExError("当前仅支持 Windows 上的 QQ 音乐自动解密。")
    uin = _read_uin()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    class MemoryRegion(ctypes.Structure):
        _fields_ = [
            ("base", ctypes.c_void_p), ("allocation_base", ctypes.c_void_p),
            ("allocation_protect", wintypes.DWORD), ("partition_id", wintypes.WORD),
            ("size", ctypes.c_size_t), ("state", wintypes.DWORD),
            ("protect", wintypes.DWORD), ("kind", wintypes.DWORD),
        ]

    def bind(name, arguments, result):
        function = getattr(kernel, name)
        function.argtypes, function.restype = arguments, result
        return function

    snapshot = bind("CreateToolhelp32Snapshot", [wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE)
    first = bind("Process32FirstW", [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)], wintypes.BOOL)
    next_process = bind("Process32NextW", [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)], wintypes.BOOL)
    close = bind("CloseHandle", [wintypes.HANDLE], wintypes.BOOL)
    open_process = bind("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE)
    image_name = bind("QueryFullProcessImageNameW", [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL)
    query = bind("VirtualQueryEx", [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MemoryRegion), ctypes.c_size_t], ctypes.c_size_t)
    read = bind("ReadProcessMemory", [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)], wintypes.BOOL)

    handle = snapshot(0x00000002, 0)
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise MusicExError("无法枚举 QQ 音乐进程。")
    candidates = []
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        found = first(handle, ctypes.byref(entry))
        while found:
            if entry.name.lower() in _QQ_PROCESSES:
                candidates.append((entry.name.lower() != "qqmusic.exe", entry.pid))
            found = next_process(handle, ctypes.byref(entry))
    finally:
        close(handle)
    if not candidates:
        raise MusicExError("没有发现运行中的 QQ 音乐，请打开客户端并登录后重试。")

    deadline = time.monotonic() + 45
    buffer_size = 1024 * 1024
    buffer = ctypes.create_string_buffer(buffer_size)
    for _, pid in sorted(candidates):
        process = open_process(0x0400 | 0x0010, False, pid)
        if not process:
            continue
        try:
            # Keep the read scoped to a QQ Music installation, not arbitrary processes.
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if not image_name(process, 0, path, ctypes.byref(length)):
                continue
            exe = Path(path.value)
            if exe.name.lower() not in _QQ_PROCESSES or "qqmusic" not in str(exe.parent).lower():
                continue
            address, carry = 0, b""
            while time.monotonic() < deadline:
                region = MemoryRegion()
                if not query(process, address, ctypes.byref(region), ctypes.sizeof(region)):
                    break
                base = region.base or 0
                end = base + region.size
                if end <= address:
                    break
                if region.state == 0x1000 and not region.protect & (0x01 | 0x100):
                    for pos in range(base, end, buffer_size):
                        if time.monotonic() >= deadline:
                            break
                        count = min(buffer_size, end - pos)
                        read_count = ctypes.c_size_t()
                        if read(process, pos, buffer, count, ctypes.byref(read_count)) and read_count.value:
                            joined = carry + buffer.raw[:read_count.value]
                            token = _extract_authst(joined)
                            if token:
                                return _Credentials(uin=uin, authst=token)
                            carry = joined[-2048:]
                        else:
                            carry = b""
                else:
                    carry = b""
                address = end
        finally:
            close(process)
    raise MusicExError("无法读取当前 QQ 音乐登录会话；请确认已登录，且网页服务和 QQ 音乐以相同权限级别运行。")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_musicex_key(footer: MusicExFooter) -> str:
    credentials = _read_windows_credentials()
    payload = {
        "comm": {
            "authst": credentials.authst, "ct": "19", "cv": "1859",
            "uin": credentials.uin, "tmeLoginType": credentials.login_type,
        },
        "req_1": {
            "module": "music.vkey.GetEVkey", "method": "CgiGetEVkey",
            "param": {
                "filename": [footer.filename], "guid": "10000", "songmid": [footer.song_mid],
                "songtype": [1], "uin": credentials.uin, "loginflag": 1,
                "platform": "27", "ctx": 1,
            },
        },
    }
    request = urllib.request.Request(
        "https://u.y.qq.com/cgi-bin/musicu.fcg",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "QQMusic/20 QMUnlock"},
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=25) as response:
            result = json.loads(response.read(1024 * 1024))
        detail = result["req_1"]["data"]["midurlinfo"][0]
        key = detail.get("ekey")
        if isinstance(key, str) and key:
            return key
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    # Never include the API payload, response, account ID, or key in errors/logs.
    raise MusicExError("QQ 音乐未返回当前文件的解密密钥。请确认歌曲仍可正常播放，并重新登录客户端后重试。")
