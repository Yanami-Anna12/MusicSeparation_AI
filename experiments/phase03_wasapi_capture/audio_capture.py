"""Callback-based WASAPI capture; callback only stores PCM and counters."""
import threading
import time
import math
import sys

from device_inspector import pa, probe_formats, FORMATS
from capture_buffer import CaptureBuffer


class AudioCapture:
    def __init__(self, device=None, duration=10, max_seconds=300, max_bytes=256*1024**2):
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Capture duration must be positive and finite")
        self.device_index = device
        self.duration = duration
        self.max_seconds = max_seconds
        self.max_bytes = max_bytes
        self.done = threading.Event()
        self.stream = None
        self.manager = None
        self.buffer = None
        self.started = None
        self.metadata = {"callbacks": 0, "overflow_events": 0, "read_errors": 0,
                         "status_flags": {}, "reason": None, "errors": [],
                         "stream_closed": False, "manager_terminated": False,
                         "callback_stopped": False, "reported_lost_frames": None}

    def _callback(self, data, count, timing, flags):
        m = self.metadata
        m["callbacks"] += 1
        key = str(flags)
        m["status_flags"][key] = m["status_flags"].get(key, 0) + 1
        if flags & pa.paInputOverflow:
            m["overflow_events"] += 1
        try:
            if data is None or len(data) != count * self.buffer.frame_bytes:
                raise ValueError("Callback frame count mismatch")
            keep_going = self.buffer.append(data)
            if not keep_going:
                m["reason"] = m["limit_reason"]
                self.done.set()
                return (None, pa.paComplete)
            if self.done.is_set():
                return (None, pa.paComplete)
        except Exception as exc:
            m["read_errors"] += 1
            m["errors"].append(str(exc))
            m["reason"] = "callback_error"
            self.done.set()
            return (None, pa.paAbort)
        return (None, pa.paContinue)

    def start(self):
        if self.manager is not None or self.started is not None:
            raise RuntimeError("Use a new AudioCapture object per session")
        try:
            self.manager = pa.PyAudio()
            p = self.manager
            d = (p.get_default_wasapi_loopback() if self.device_index is None
                 else p.get_device_info_by_index(self.device_index))
            if not d.get("isLoopbackDevice") or p.get_host_api_info_by_index(d["hostApi"])["type"] != pa.paWASAPI:
                raise ValueError("Selected endpoint is not WASAPI loopback")
            rate, channels = int(d["defaultSampleRate"]), d["maxInputChannels"]
            supported = probe_formats(p, d["index"], channels, rate)
            dtype = next((name for name in FORMATS if supported[name]), None)
            if dtype is None:
                raise RuntimeError("No supported PCM format at default rate/channel count")
            self.buffer = CaptureBuffer(rate, channels, dtype, min(self.duration, self.max_seconds), self.max_bytes)
            self.metadata.update(device=d, rate=rate, channels=channels, dtype=dtype,
                                 supported_formats=supported, target_frames=self.buffer.max_frames,
                                 limit_reason=("cache_limit" if self.buffer.max_frames < int(self.duration*rate)
                                               else "frame_limit"))
            self.stream = p.open(format=FORMATS[dtype], channels=channels, rate=rate, input=True,
                                 input_device_index=d["index"], frames_per_buffer=1024,
                                 stream_callback=self._callback, start=False)
            self.started = time.monotonic()
            self.stream.start_stream()
        except BaseException as exc:
            self.metadata["errors"].append(str(exc))
            self.metadata["reason"] = "open_error"
            self.stop()
            raise

    def wait(self):
        # Silent endpoints may deliver no callbacks. A wall-clock deadline is mandatory.
        deadline = self.started + self.duration + 2.0
        while not self.done.wait(0.05):
            if time.monotonic() >= deadline:
                self.metadata["reason"] = "wall_timeout"
                break
            if not self.stream.is_active():
                self.metadata["reason"] = "unexpected_stream_stop"
                break

    def stop(self, reason="user_stop"):
        self.done.set()
        m = self.metadata
        m["reason"] = m["reason"] or reason
        if self.stream is not None:
            try:
                if self.stream.is_active():
                    self.stream.stop_stream()
                m["callback_stopped"] = not self.stream.is_active()
            except Exception as exc:
                m["errors"].append(str(exc))
            try:
                self.stream.close()
                m["stream_closed"] = True
            except Exception as exc:
                m["errors"].append(str(exc))
            self.stream = None
        if self.manager is not None:
            try:
                self.manager.terminate()
                m["manager_terminated"] = True
            except Exception as exc:
                m["errors"].append(str(exc))
            self.manager = None
        if self.started is not None:
            m["elapsed_seconds"] = time.monotonic() - self.started
        if self.buffer is not None:
            m.update(frames=self.buffer.frames, pcm_bytes=self.buffer.nbytes,
                     boundary_frames_rejected=self.buffer.rejected_frames,
                     capture_seconds=self.buffer.frames/self.buffer.rate,
                     chunk_storage_bytes=sys.getsizeof(self.buffer.chunks)+sum(sys.getsizeof(chunk) for chunk in self.buffer.chunks))
