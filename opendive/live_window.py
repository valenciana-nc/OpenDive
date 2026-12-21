"""Capture only the approved Win32 client. No desktop or bounding-box fallback."""
from __future__ import annotations

import ctypes
import hashlib
import io
import multiprocessing
import os
import struct
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from PIL import Image

from .client import CancelledError

PERIOD = 0.125
MAX_SAMPLE_AGE = 0.35


class ScopeError(RuntimeError):
    pass


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
        ("menu", wintypes.HWND), ("move", wintypes.HWND), ("caret", wintypes.HWND),
        ("rect", wintypes.RECT),
    ]


@dataclass(frozen=True)
class Window:
    hwnd: int
    tid: int
    pid: int
    title: str
    left: int
    top: int
    width: int
    height: int

    @classmethod
    def select(cls, title: str) -> Window:
        import win32gui as gui

        matches = []

        def collect(hwnd, _):
            if gui.IsWindowVisible(hwnd) and gui.GetWindowText(hwnd) == title:
                matches.append(hwnd)

        gui.EnumWindows(collect, None)
        if not title.strip() or len(matches) != 1:
            raise ScopeError("Specify the exact title of one visible test window.")
        target = cls._read(matches[0])
        if target.pid == os.getpid() or target.title != title:
            raise ScopeError("Choose an external test window.")
        return target

    @classmethod
    def _read(cls, hwnd: int) -> Window:
        import win32gui as gui
        import win32process

        if not gui.IsWindowVisible(hwnd) or gui.IsIconic(hwnd) or not gui.IsWindowEnabled(hwnd):
            raise ScopeError("Test window unavailable or minimized.")
        tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        left, top = gui.ClientToScreen(hwnd, (0, 0))
        _, _, width, height = gui.GetClientRect(hwnd)
        if min(width, height) < 2 or width * height > 16_000_000:
            raise ScopeError("Unsupported test window size.")
        return cls(hwnd, tid, pid, gui.GetWindowText(hwnd), left, top, width, height)

    def active(self) -> bool:
        import win32gui as gui

        return gui.GetForegroundWindow() == self.hwnd

    def check(self, point: tuple[int, int] | None = None) -> int:
        import win32gui as gui
        import win32process

        if not self.active() or self._read(self.hwnd) != self:
            raise ScopeError("Test window changed, moved or lost focus.")
        info = _GuiThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        if (not ctypes.windll.user32.GetGUIThreadInfo(self.tid, ctypes.byref(info))
                or info.active != self.hwnd or not info.focus or info.capture or info.menu or info.move):
            raise ScopeError("The test window no longer has exclusive input focus.")
        recipients = [info.focus]
        if point is not None:
            recipients.append(gui.WindowFromPoint(point))
        for child in recipients:
            if (not child or gui.GetAncestor(child, 2) != self.hwnd
                    or win32process.GetWindowThreadProcessId(child)[1] != self.pid):
                raise ScopeError("Another window would receive input.")
        return info.focus

    def point(self, x: float, y: float) -> tuple[int, int]:
        return (self.left + round(x * (self.width - 1) / 1000),
                self.top + round(y * (self.height - 1) / 1000))


def _print_client(window: Window) -> Image.Image:
    """Ask the HWND to paint into a cleared private bitmap (PW_CLIENTONLY)."""
    import win32gui

    size = (window.width, window.height)
    # Top-down 32-bit BI_RGB DIB. Never copy from a display DC.
    header = struct.pack("<IiiHHIIiiII", 40, size[0], -size[1], 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    create = ctypes.windll.gdi32.CreateDIBSection
    create.restype = wintypes.HBITMAP
    dc = win32gui.CreateCompatibleDC(0)
    bitmap = None
    try:
        bitmap = create(wintypes.HDC(dc), header, 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits.value:
            raise ScopeError("Could not allocate a window capture buffer.")
        previous = win32gui.SelectObject(dc, bitmap)
        try:
            length = size[0] * size[1] * 4
            ctypes.memset(bits, 0, length)
            if not ctypes.windll.user32.PrintWindow(wintypes.HWND(window.hwnd), wintypes.HDC(dc), 1):
                raise ScopeError("The test window cannot render its client area.")
            ctypes.windll.gdi32.GdiFlush()
            image = Image.frombytes("RGB", size, ctypes.string_at(bits, length), "raw", "BGRX")
            if all(low == high for low, high in image.getextrema()):
                raise ScopeError("Blank window capture. Use a test window that supports PrintWindow.")
            return image
        finally:
            win32gui.SelectObject(dc, previous)
    finally:
        win32gui.DeleteDC(dc)
        if bitmap:
            win32gui.DeleteObject(bitmap)


@dataclass(frozen=True)
class Sample:
    version: int
    captured: float
    digest: bytes
    focus: int
    jpeg: bytes


def _sample(target: Window, edge: int, previous: Sample | None) -> Sample:
    started = time.monotonic()
    focus = target.check()
    image = _print_client(target)
    if focus != target.check():
        raise ScopeError("Input focus changed during capture.")
    digest = hashlib.blake2b(image.tobytes(), digest_size=16).digest()
    if previous and previous.digest == digest and previous.focus == focus:
        return Sample(previous.version, started, digest, focus, previous.jpeg)
    image.thumbnail((edge, edge), Image.Resampling.BILINEAR)
    data = io.BytesIO()
    image.save(data, format="JPEG", quality=80)
    return Sample(previous.version + 1 if previous else 1, started, digest, focus, data.getvalue())


def _capture_worker(pipe, target: Window, edge: int) -> None:
    """Keep exactly one latest sample. Only return pixels on demand."""
    from .win32_input import enable_dpi_awareness

    enable_dpi_awareness()
    latest = None
    due = 0.0
    try:
        while True:
            command = pipe.recv() if pipe.poll(max(0.0, due - time.monotonic())) else "tick"
            if command == "pause":
                pipe.send(None)
                if pipe.recv() != "resume":
                    return
                due = 0.0
                continue
            if command == "advance":
                # Give the app a paint cycle after input, independent of the idle sampling cadence.
                due = min(due, time.monotonic() + 0.016)
                continue
            if command == "verify" or time.monotonic() >= due:
                latest = _sample(target, edge, latest)
                due = time.monotonic() + PERIOD
            if command == "verify":
                pipe.send((latest.version, latest.captured, latest.focus))
            elif command != "tick":
                pipe.send(latest if latest.version != command else None)
    except (EOFError, BrokenPipeError, ConnectionResetError):
        pass
    except Exception as exc:
        try:
            pipe.send(str(exc) if isinstance(exc, ScopeError) else "Window capture failed.")
        except (EOFError, BrokenPipeError, OSError):
            pass
    finally:
        pipe.close()


class WindowFeed:
    """PrintWindow can block. Own a disposable worker so cancellation can always interrupt it."""

    def __init__(self, target: Window, edge: int, check: Callable[[], None]):
        self.check = check
        context = multiprocessing.get_context("spawn")
        self.pipe, child = context.Pipe()
        self.worker = context.Process(target=_capture_worker, args=(child, target, edge), daemon=True)
        self.worker.start()
        child.close()

    def close(self):
        self.pipe.close()
        if self.worker.is_alive():
            self.worker.terminate()
        self.worker.join()
        self.worker.close()

    def _request(self, command):
        self.check()
        deadline = time.monotonic() + 5
        try:
            self.pipe.send(command)
            while not self.pipe.poll(0.015):
                self.check()
                if time.monotonic() >= deadline:
                    raise ScopeError("Window capture timed out.")
            result = self.pipe.recv()
        except (EOFError, BrokenPipeError, OSError):
            raise ScopeError("Window capture stopped.") from None
        self.check()
        if isinstance(result, str):
            raise ScopeError(result)
        return result

    def confirm(self, prompt, reason, label):
        self._request("pause")
        allowed = prompt(reason, label)
        if allowed:
            self.pipe.send("resume")
        return allowed

    def latest(self, previous_version: int) -> Sample | None:
        return self._request(previous_version)

    def after_input(self):
        self.check()
        self.pipe.send("advance")

    def verify(self, sample: Sample) -> bool:
        version, stamp, focus = self._request("verify")
        return (version == sample.version and focus == sample.focus
                and time.monotonic() - stamp <= MAX_SAMPLE_AGE)


def check_input() -> None:
    down = ctypes.windll.user32.GetAsyncKeyState
    if down(0x1B) & 0x8000:
        raise CancelledError("Stopped by Escape.")
    if any(down(vk) & 0x8000 for vk in (1, 2, 4, 0x10, 0x11, 0x12, 0x5B, 0x5C)):
        raise CancelledError("Stopped by user input.")
