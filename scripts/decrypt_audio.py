"""Restore locally supplied encrypted audio, then verify its original container."""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from audio_formats import KUGOU_EXTENSIONS, QQ_EXTENSIONS, encrypted_extension
from decrypt_mflac import normalize_flac, normalize_ogg, progress
from qmunlock_core.musicex import MusicExError

ROOT = Path(__file__).resolve().parents[1]
UM = ROOT / "tools" / "unlock_music" / "um.exe"
QMPC = UM.with_name("qmpc-mmkv-cli.exe")
CONTAINERS = {
    "flac": ".flac", "ogg": ".ogg", "mp3": ".mp3", "wav": ".wav",
    "mov": ".m4a", "aac": ".aac", "ape": ".ape", "asf": ".wma",
    "aiff": ".aiff", "opus": ".opus",
}


def inspect_audio(path: Path) -> tuple[str, dict]:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,sample_rate,channels,duration:format=format_name,duration",
         "-of", "json", str(path)],
        capture_output=True, check=True, timeout=60,
    )
    metadata = json.loads(probe.stdout)
    streams = metadata.get("streams", [])
    container = metadata.get("format", {}).get("format_name", "").split(",")[0]
    if len(streams) != 1 or container not in CONTAINERS:
        raise MusicExError("解密结果不是受支持的标准音频容器。")
    audio = streams[0]
    rate, channels = int(audio.get("sample_rate") or 0), int(audio.get("channels") or 0)
    duration = 0.0
    for value in (audio.get("duration"), metadata["format"].get("duration")):
        try:
            candidate_duration = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(candidate_duration) and candidate_duration > 0:
            duration = candidate_duration
            break
    if rate <= 0 or channels <= 0 or not math.isfinite(duration) or duration <= 0:
        raise MusicExError("音频参数无效或时长无法确认。")
    return CONTAINERS[container], {
        "format": CONTAINERS[container][1:], "codec": audio["codec_name"],
        "sample_rate": rate, "channels": channels, "duration": duration,
    }


def validate_candidate(candidate: Path, output: Path) -> dict:
    extension, report = inspect_audio(candidate)
    destination = output / ("decoded" + extension)
    if destination.exists():
        raise MusicExError("输出音频已经存在，拒绝覆盖。")
    if extension == ".flac":
        report = normalize_flac(candidate, destination)
    elif extension == ".ogg":
        report = normalize_ogg(candidate, destination)
    else:
        progress(14, "正在完整验证原始音频")
        check = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-xerror", "-nostdin",
             "-i", str(candidate), "-map", "0:a:0", "-f", "null", "-"],
            capture_output=True, timeout=1800,
        )
        if check.returncode or check.stderr:
            raise MusicExError("音频未通过完整解码校验。")
        candidate.rename(destination)
        report.update(full_decode_passed=True, source_pcm_md5_verified=False,
                      container_repaired_losslessly=False, size=destination.stat().st_size)
    report["path"] = destination.name
    report["size"] = destination.stat().st_size
    return report


def restore_with_cli(source: Path, output: Path, extension: str) -> dict:
    if not UM.is_file():
        raise MusicExError("缺少 Unlock Music CLI 组件，请检查 tools/unlock_music。")
    progress(6, "正在本地解析加密音频")
    with tempfile.TemporaryDirectory(prefix="unlock-", dir=output) as name:
        work = Path(name)
        extra = []
        if extension in KUGOU_EXTENSIONS and os.environ.get("MUSICSEP_KGG_DB"):
            database = Path(os.environ["MUSICSEP_KGG_DB"])
            if not database.is_file():
                raise MusicExError("配置的酷狗本地密钥数据库不存在。")
            extra.extend(("--kgg-db", str(database.resolve())))
        # First try without loading QQ client keys. Only a failed QQ file can
        # trigger the official local key helper, and its output stays in memory.
        attempts = [extra]
        if extension in QQ_EXTENSIONS and QMPC.is_file():
            attempts.append([*extra, "--qmpc-mmkv-cli-exe", str(QMPC)])
        for index, flags in enumerate(attempts):
            restored = work / f"restored-{index}"
            restored.mkdir()
            result = subprocess.run(
                [str(UM), "--input", str(source.resolve()), "--output", str(restored),
                 "--skip-noop=false", *flags],
                cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=1800,
            )
            candidates = [p for p in restored.iterdir() if p.is_file() and not p.is_symlink()]
            if not result.returncode and len(candidates) == 1:
                report = validate_candidate(candidates[0], output)
                report["encrypted_input"] = True
                return report
        raise MusicExError(
            "本地解析失败。请确认文件完整、加密版本受支持，且所需的本机客户端密钥可用。"
        )


def decrypt_audio(source: Path, output: Path, report_path: Path | None = None) -> dict:
    extension = encrypted_extension(source.name)
    if not extension or not source.is_file():
        raise MusicExError("输入文件不存在或加密格式未登记。")
    output.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as handle:
        head = handle.read(4)
        handle.seek(max(0, source.stat().st_size - 16))
        tail = handle.read(16)
    is_v1 = len(tail) == 16 and tail[8:] == b"musicex\0" and int.from_bytes(tail[4:8], "little") == 1
    # Retain the real-tested Windows MusicEx V1 path for QQ FLAC and OGG.
    flac_family = extension.startswith(".mflac")
    ogg_family = extension.startswith(".mgg")
    try:
        if flac_family and (head == b"fLaC" or is_v1):
            report = normalize_flac(source, output / "decoded.flac")
            report["path"] = "decoded.flac"
        elif ogg_family and (head == b"OggS" or is_v1):
            report = normalize_ogg(source, output / "decoded.ogg")
            report["path"] = "decoded.ogg"
        else:
            report = restore_with_cli(source, output, extension)
    except MusicExError as direct_error:
        if not (is_v1 and (flac_family or ogg_family)) or not UM.is_file():
            raise
        progress(8, "MusicEx 自动解析遇到问题，尝试本地兼容引擎")
        try:
            report = restore_with_cli(source, output, extension)
        except MusicExError:
            raise direct_error from None
    report["input_extension"] = extension
    if report_path:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    progress(18, "音频已通过完整验证")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        decrypt_audio(args.input.resolve(), args.output_dir.resolve(), args.report)
        return 0
    except MusicExError as exc:
        print(f"MFLAC_ERROR: {exc}", flush=True)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"MFLAC_ERROR: 音频处理失败（{type(exc).__name__}）。", flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
