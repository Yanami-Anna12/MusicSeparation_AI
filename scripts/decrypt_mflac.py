#!/usr/bin/env python
"""Prepare MFLAC and MGG inputs as verified original-format audio."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from qmunlock_core import qmc2
from qmunlock_core.musicex import MusicExError, fetch_musicex_key, parse_musicex


@dataclass(frozen=True)
class FlacInfo:
    sample_rate: int
    channels: int
    bits: int
    frames: int
    md5: str

    def has_checksum(self) -> bool:
        return self.md5 != "0" * 32


@dataclass(frozen=True)
class DecodeCheck:
    exit_code: int
    frames: int
    md5: str

    def matches(self, info: FlacInfo) -> bool:
        return self.frames > 0 and (not info.frames or self.frames == info.frames) and (
            not info.has_checksum() or self.md5 == info.md5
        )


def progress(percent: int, message: str) -> None:
    print(f"MFLAC_PROGRESS {percent} {message}", flush=True)


def flac_info(path: Path) -> FlacInfo:
    with path.open("rb") as stream:
        header = stream.read(42)
    if len(header) != 42 or header[:4] != b"fLaC" or header[4] & 0x7F or int.from_bytes(header[5:8], "big") != 34:
        raise MusicExError("解密结果不是有效的 FLAC STREAMINFO。")
    packed = int.from_bytes(header[18:26], "big")
    info = FlacInfo(
        sample_rate=packed >> 44,
        channels=((packed >> 41) & 7) + 1,
        bits=((packed >> 36) & 31) + 1,
        frames=packed & ((1 << 36) - 1),
        md5=header[26:42].hex(),
    )
    if not info.sample_rate or not 4 <= info.bits <= 32:
        raise MusicExError("FLAC 音频参数无效。")
    return info


def decode_check(path: Path, info: FlacInfo, *, strict: bool) -> DecodeCheck:
    """Hash the actual original-width signed PCM samples, not the FLAC container."""
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if strict:
        command.append("-xerror")
    command += ["-i", str(path), "-map", "0:a:0", "-c:a", "pcm_s32le", "-f", "s32le", "-"]
    checksum = hashlib.md5()
    count = 0
    pending = b""
    width = (info.bits + 7) // 8
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as process:
            assert process.stdout is not None
            while block := process.stdout.read(1024 * 1024):
                data = pending + block
                usable = len(data) & ~3
                pending = data[usable:]
                if not usable:
                    continue
                samples = np.frombuffer(data[:usable], dtype="<i4") >> (32 - info.bits)
                packed = samples.astype("<i4", copy=False).view(np.uint8).reshape(-1, 4)
                checksum.update(packed[:, :width].tobytes())
                count += len(samples)
            code = process.wait()
    if pending or count % info.channels:
        raise MusicExError("FLAC 解码得到不完整的 PCM 样本。")
    return DecodeCheck(code, count // info.channels, checksum.hexdigest())


def decrypt_musicex(source: Path, raw: Path, expected_header: bytes = b"fLaC") -> None:
    footer = parse_musicex(source)
    expected_extension = ".mgg" if expected_header == b"OggS" else ".mflac"
    if not Path(footer.filename).suffix.lower().startswith(expected_extension):
        raise MusicExError("MusicEx 资源格式与所选文件不匹配。")
    progress(7, "读取 QQ 音乐当前登录会话并获取本曲密钥")
    encoded_key = fetch_musicex_key(footer)
    try:
        key = qmc2.derive_key(encoded_key)
    except (ValueError, IndexError) as exc:
        raise MusicExError("QQ 音乐返回的文件密钥格式无法处理。") from exc
    finally:
        del encoded_key
    if not key:
        raise MusicExError("文件解密密钥为空。")
    rc4 = qmc2.RC4(key) if len(key) > 300 else None
    processed = 0
    last_percent = 0
    with source.open("rb") as reader, raw.open("xb") as writer:
        while processed < footer.audio_length:
            size = min(1024 * 1024, footer.audio_length - processed)
            block = bytearray(reader.read(size))
            if len(block) != size:
                raise MusicExError("QQ 音乐文件未下载完整。")
            if rc4:
                rc4.decrypt_into(block, processed)
            else:
                qmc2.map_decrypt(block, key, processed)
            if not processed and not block.startswith(expected_header):
                raise MusicExError("未得到预期音频容器；密钥可能已失效或与文件不匹配。")
            writer.write(block)
            processed += size
            percent = processed * 10 // footer.audio_length
            if percent > last_percent:
                last_percent = percent
                progress(8 + percent // 2, f"正在解密 QQ 音乐文件（{percent * 10}%）")


def normalize_flac(source: Path, destination: Path, report_path: Path | None = None) -> dict:
    """Decrypt MusicEx or copy plaintext FLAC; accept only verified output."""
    if not source.is_file():
        raise MusicExError("输入文件不存在。")
    if destination.exists():
        raise MusicExError("输出 FLAC 已存在，拒绝覆盖。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as stream:
        encrypted = stream.read(4) != b"fLaC"
    progress(6, "正在识别 MFLAC 内容")
    with tempfile.TemporaryDirectory(prefix="mflac-", dir=destination.parent) as name:
        work = Path(name)
        raw = work / "decoded.flac"
        if encrypted:
            decrypt_musicex(source, raw)
        else:
            shutil.copyfile(source, raw)
        progress(14, "正在完整校验无损 FLAC")
        info = flac_info(raw)
        decoded = decode_check(raw, info, strict=True)
        repaired = False
        verified = raw
        if decoded.exit_code or not decoded.matches(info):
            # Some MusicEx files contain invalid FLAC frame markers even though the
            # full PCM is intact. Never repair if the original sample checksum fails.
            original = decode_check(raw, info, strict=False)
            if not info.has_checksum() or not info.frames or not original.matches(info):
                raise MusicExError("解密后的音频未通过原始 PCM 完整性校验，无法保证无损，已停止处理。")
            progress(16, "正在无损修复 FLAC 封装")
            candidate = work / "repaired.flac"
            sample_format = "s16" if info.bits <= 16 else "s32"
            result = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(raw),
                    "-map", "0:a:0", "-map_metadata", "0", "-c:a", "flac",
                    "-compression_level", "8", "-sample_fmt", sample_format,
                    "-bits_per_raw_sample", str(info.bits), str(candidate),
                ],
                capture_output=True, timeout=1800,
            )
            if result.returncode or not candidate.is_file():
                raise MusicExError("无损 FLAC 封装修复失败。")
            repaired_info = flac_info(candidate)
            clean = decode_check(candidate, repaired_info, strict=True)
            if repaired_info != info or clean.exit_code or not clean.matches(info):
                raise MusicExError("修复后音频不符合原始 PCM 校验值，已停止处理。")
            decoded, verified, repaired = clean, candidate, True
        # Rename a candidate only after it passes a full decode and PCM verification.
        # Windows rename fails rather than overwriting an existing destination.
        verified.rename(destination)
    report = {
        "format": "flac",
        "encrypted_input": encrypted,
        "sample_rate": info.sample_rate,
        "channels": info.channels,
        "bits_per_sample": info.bits,
        "sample_frames": decoded.frames,
        "duration": decoded.frames / info.sample_rate,
        "source_pcm_md5_verified": info.has_checksum() and decoded.md5 == info.md5,
        "full_decode_passed": True,
        "container_repaired_losslessly": repaired,
        "size": destination.stat().st_size,
    }
    if report_path:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    progress(18, "无损 FLAC 已生成并通过完整校验")
    return report


def normalize_ogg(source: Path, destination: Path, report_path: Path | None = None) -> dict:
    """Verify Ogg audio and preserve the original encoded stream byte for byte."""
    if not source.is_file():
        raise MusicExError("输入文件不存在。")
    if destination.exists():
        raise MusicExError("输出 OGG 已存在，拒绝覆盖。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as stream:
        encrypted = stream.read(4) != b"OggS"
    progress(6, "正在识别 MGG 内容")
    with tempfile.TemporaryDirectory(prefix="mgg-", dir=destination.parent) as name:
        raw = Path(name) / "decoded.ogg"
        if encrypted:
            decrypt_musicex(source, raw, b"OggS")
        else:
            shutil.copyfile(source, raw)
        progress(14, "正在完整验证 OGG 音频")
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,sample_rate,channels,duration:format=format_name,duration",
             "-of", "json", str(raw)], capture_output=True, check=True, timeout=60,
        )
        metadata = json.loads(probe.stdout)
        streams = metadata.get("streams", [])
        if len(streams) != 1 or metadata.get("format", {}).get("format_name") != "ogg":
            raise MusicExError("解密结果不是可识别的 OGG 音频。")
        audio = streams[0]
        duration = float(audio.get("duration") or metadata["format"].get("duration") or 0)
        sample_rate = int(audio.get("sample_rate") or 0)
        channels = int(audio.get("channels") or 0)
        if not np.isfinite(duration) or duration <= 0 or sample_rate <= 0 or channels <= 0:
            raise MusicExError("OGG 音频参数无效。")
        decoded = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-xerror", "-i", str(raw),
             "-map", "0:a:0", "-f", "null", "-"],
            capture_output=True, timeout=1800,
        )
        if decoded.returncode or decoded.stderr:
            raise MusicExError("OGG 音频未通过完整解码校验，已停止处理。")
        raw.rename(destination)
    report = {
        "format": "ogg",
        "codec": audio["codec_name"],
        "encrypted_input": encrypted,
        "sample_rate": sample_rate,
        "channels": channels,
        "duration": duration,
        "full_decode_passed": True,
        "source_pcm_md5_verified": False,
        "container_repaired_losslessly": False,
        "size": destination.stat().st_size,
    }
    if report_path:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    progress(18, "原始 OGG 已生成并通过完整解码校验")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        normalize = normalize_ogg if args.input.suffix.lower() == ".mgg" else normalize_flac
        normalize(args.input.resolve(), args.output.resolve(), args.report)
    except MusicExError as exc:
        print(f"MFLAC_ERROR: {exc}", flush=True)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Do not print unfiltered exception data from the QQ Music login/key flow.
        print(f"MFLAC_ERROR: 音频处理失败（{type(exc).__name__}）。请检查 FFmpeg、磁盘空间及文件权限。", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
