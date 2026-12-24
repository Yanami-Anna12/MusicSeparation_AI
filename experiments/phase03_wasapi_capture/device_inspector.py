"""Enumerate current PortAudio endpoints and probe their supported formats."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "_deps"))
import pyaudiowpatch as pa

FORMATS = {"float32": pa.paFloat32, "int32": pa.paInt32, "int16": pa.paInt16}


def probe_formats(p, device, channels, rate, direction="input"):
    results = {}
    for name, fmt in FORMATS.items():
        try:
            results[name] = bool(p.is_format_supported(
                rate, **{f"{direction}_device": device, f"{direction}_channels": channels,
                         f"{direction}_format": fmt}))
        except (ValueError, OSError):
            results[name] = False
    return results


def inspect():
    with pa.PyAudio() as p:
        hosts = [p.get_host_api_info_by_index(i) for i in range(p.get_host_api_count())]
        devices = []
        for i in range(p.get_device_count()):
            d = dict(p.get_device_info_by_index(i))
            d["host_name"] = hosts[d["hostApi"]]["name"]
            for direction in ("input", "output"):
                channels = d["max" + direction.title() + "Channels"]
                d[direction + "_formats_at_default_rate_max_channels"] = (
                    probe_formats(p, i, channels, int(d["defaultSampleRate"]), direction)
                    if channels else {})
            devices.append(d)
        result = {"hosts": hosts, "devices": devices, "wasapi": [], "loopbacks": [],
                  "default_playback": None, "default_loopback": None, "match_error": None}
        try:
            host = p.get_host_api_info_by_type(pa.paWASAPI)
            result["wasapi"] = [d for d in devices if d["hostApi"] == host["index"]]
            result["loopbacks"] = [d for d in result["wasapi"] if d.get("isLoopbackDevice")]
            result["default_playback"] = p.get_device_info_by_index(host["defaultOutputDevice"])
            result["default_loopback"] = p.get_default_wasapi_loopback()
        except (OSError, ValueError, LookupError) as exc:
            result["match_error"] = str(exc)
        return result


if __name__ == "__main__":
    print(json.dumps(inspect(), ensure_ascii=True, indent=2))
