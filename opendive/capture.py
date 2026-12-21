"""Ultra-fast persistent screen capture, JPEG encoding, and sub-millisecond frame diffing."""
from __future__ import annotations

import io
import threading
from dataclasses import dataclass

import mss
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Frame:
    jpeg: bytes
    width: int
    height: int
    origin_x: int
    origin_y: int
    scale: float
    probe: np.ndarray  # (64, 96, 3) uint8 RGB probe for instant change detection
    phys_width: int = 0
    phys_height: int = 0

    def to_screen(self, x_norm: float, y_norm: float) -> tuple[int, int]:
        """Map 0..1000 normalized screenshot coordinates to physical Win32 pixels."""
        x = max(0.0, min(1000.0, float(x_norm)))
        y = max(0.0, min(1000.0, float(y_norm)))
        if self.phys_width > 0 and self.phys_height > 0:
            px = self.origin_x + round(x * (self.phys_width - 1) / 1000.0)
            py = self.origin_y + round(y * (self.phys_height - 1) / 1000.0)
            return int(px), int(py)
        px = self.origin_x + round(x * self.width / (1000.0 * self.scale))
        py = self.origin_y + round(y * self.height / (1000.0 * self.scale))
        return int(px), int(py)


def probe_from_bgra(raw: bytes, width: int, height: int) -> np.ndarray:
    """Extract a 64x96 RGB probe directly from raw BGRA capture in <0.5ms."""
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4)
    ys = np.linspace(0, height - 1, 64, dtype=np.intp)
    xs = np.linspace(0, width - 1, 96, dtype=np.intp)
    return arr[np.ix_(ys, xs)][:, :, 2::-1].copy()


def frame_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Normalized mean absolute pixel difference in [0.0, 1.0]."""
    if a.shape != b.shape:
        return 1.0
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean() / 255.0)


def pick_monitor(monitors: list[dict], point: tuple[int, int] | None = None) -> dict:
    if not monitors:
        raise RuntimeError("No display is available for capture.")
    physical = monitors[1:]
    if point is not None:
        px, py = point
        for mon in physical:
            if mon["left"] <= px < mon["left"] + mon["width"] and mon["top"] <= py < mon["top"] + mon["height"]:
                return mon
    return physical[0] if physical else monitors[0]


class ScreenCapture:
    """Thread-local persistent mss capturer (~8-15ms per JPEG frame, ~3ms per probe)."""

    def __init__(self, max_edge: int = 1280, jpeg_quality: int = 72) -> None:
        self.max_edge = max(320, int(max_edge))
        self.jpeg_quality = max(35, min(95, int(jpeg_quality)))
        self._tls = threading.local()

    def _sct(self):
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._tls.sct = sct
        return sct

    def grab(self, point: tuple[int, int] | None = None) -> Frame:
        sct = self._sct()
        mon = pick_monitor(sct.monitors, point)
        shot = sct.grab(mon)
        probe = probe_from_bgra(shot.raw, shot.width, shot.height)
        img = Image.frombuffer("RGB", shot.size, shot.bgra, "raw", "BGRX", 0, 1)
        scale = min(1.0, self.max_edge / max(img.width, img.height))
        if scale < 1.0:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=self.jpeg_quality)
        return Frame(buf.getvalue(), img.width, img.height, mon["left"], mon["top"], scale, probe,
                     phys_width=shot.width, phys_height=shot.height)

    def grab_probe(self, point: tuple[int, int] | None = None) -> np.ndarray:
        sct = self._sct()
        mon = pick_monitor(sct.monitors, point)
        shot = sct.grab(mon)
        return probe_from_bgra(shot.raw, shot.width, shot.height)

    def close(self) -> None:
        sct = getattr(self._tls, "sct", None)
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass
            self._tls.sct = None
