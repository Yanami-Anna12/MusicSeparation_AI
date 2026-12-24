"""Bounded PCM chunk storage. One producer, read only after capture stops."""
import numpy as np


class CaptureBuffer:
    def __init__(self, rate, channels, dtype, max_seconds, max_bytes):
        self.rate = int(rate)
        self.channels = int(channels)
        self.dtype = np.dtype(dtype)
        if self.rate <= 0 or self.channels <= 0 or max_seconds <= 0 or max_bytes <= 0:
            raise ValueError("Invalid buffer capacity or PCM format")
        self.frame_bytes = self.channels * self.dtype.itemsize
        self.max_frames = min(int(max_seconds * self.rate), max_bytes // self.frame_bytes)
        if self.max_frames < 1:
            raise ValueError("Buffer cannot hold one frame")
        self.chunks = []
        self.frames = 0
        self.rejected_frames = 0

    @property
    def nbytes(self):
        return self.frames * self.frame_bytes

    def append(self, data):
        if len(data) % self.frame_bytes:
            raise ValueError("Partial PCM frame")
        frames = len(data) // self.frame_bytes
        accepted = min(frames, self.max_frames - self.frames)
        if accepted:
            self.chunks.append(data[:accepted * self.frame_bytes])
            self.frames += accepted
        self.rejected_frames += frames - accepted
        return self.frames < self.max_frames

    def array(self):
        return np.frombuffer(b"".join(self.chunks), dtype=self.dtype).reshape(-1, self.channels)

    def float32(self):
        data = self.array()
        if self.dtype == np.dtype("float32"):
            return data
        return (data.astype(np.float64) / (2 ** (8 * self.dtype.itemsize - 1))).astype(np.float32)
