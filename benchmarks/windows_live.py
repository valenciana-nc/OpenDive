"""Offline loop comparison on a private Win32 desktop. Run with python -m benchmarks.windows_live."""
from __future__ import annotations

import base64
import io
import json
import math
import os
import statistics
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from unittest.mock import patch

import numpy as np
import win32api
import win32con as con
import win32gui as gui
import win32service
from PIL import Image

from opendive import live, live_window, realtime, win32_input
from opendive.agent import SkydiveAgent
from opendive.capture import Frame
from opendive.live_window import Window

TRIALS = 20
SIZE = (480, 240)
POINTS = [(60, 60), (360, 180), (210, 90), (90, 180), (420, 60)]
_worker_desktop = None


class DemoWindow(Window):
    """A non-input desktop has no global foreground. Check ownership and geometry instead."""

    def active(self):
        return gui.IsWindow(self.hwnd) and gui.GetWindowText(self.hwnd) == self.title

    def check(self, point=None):
        global _worker_desktop
        if os.getpid() != self.pid and _worker_desktop is None:
            _worker_desktop = win32service.OpenDesktop(
                self.title, 0, False, con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
            )
            _worker_desktop.SetThreadDesktop()
        if not self.active() or self._read(self.hwnd) != self:
            raise RuntimeError("Demo window identity changed")
        return self.hwnd


class Demo:
    """Draw, capture and dispatch only to our own private HWND. Never switch desktops or inject system input."""
    max_edge = 640

    def __init__(self):
        self.name = "OpenDiveBench-" + uuid.uuid4().hex
        self.desktop = win32service.CreateDesktop(self.name, 0, con.GENERIC_ALL, None)
        self.desktop.SetThreadDesktop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.window_thread, daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise RuntimeError("Test window startup timed out")
        self.target = DemoWindow._read(self.hwnd)
        if self.target.pid != os.getpid() or self.target.title != self.name:
            raise RuntimeError("Expected our private test window")

    def window_thread(self):
        # Process paint messages independently of agent polling and socket scheduling.
        self.desktop.SetThreadDesktop()
        self.index = 0
        cls = gui.WNDCLASS()
        cls.hInstance = win32api.GetModuleHandle(None)
        cls.lpszClassName = self.name
        cls.lpfnWndProc = self.proc
        atom = gui.RegisterClass(cls)
        self.hwnd = gui.CreateWindow(atom, self.name, con.WS_VISIBLE | con.WS_POPUP, 0, 0, *SIZE,
                                     0, 0, cls.hInstance, None)
        self.ready.set()
        gui.PumpMessages()

    def proc(self, hwnd, msg, wp, lp):
        if msg == con.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        if msg == con.WM_APP:
            self.index, self.times = 0, []
            self.paint()
            return 0
        if msg in (con.WM_PAINT, con.WM_PRINTCLIENT, con.WM_PRINT):
            if msg == con.WM_PAINT:
                dc, ps = gui.BeginPaint(hwnd)
            else:
                dc = wp
            gui.FillRect(dc, (0, 0, *SIZE), gui.GetStockObject(con.WHITE_BRUSH))
            gui.FillRect(dc, (0, 0, SIZE[0], 8), gui.GetStockObject(con.BLACK_BRUSH))
            if self.index <= TRIALS:
                x, y = POINTS[self.index % len(POINTS)]
                brush = gui.CreateSolidBrush(win32api.RGB(0, 210, 0))
                gui.FillRect(dc, (x - 30, y - 30, x + 30, y + 30), brush)
                gui.DeleteObject(brush)
            if msg == con.WM_PAINT:
                gui.EndPaint(hwnd, ps)
            return 0
        if msg == con.WM_LBUTTONUP:
            x, y = POINTS[self.index % len(POINTS)]
            if abs((lp & 65535) - x) < 30 and abs((lp >> 16) - y) < 30:
                self.times.append((time.perf_counter() - self.changed_at) * 1000)
                self.index += 1
                self.paint()
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    def paint(self):
        gui.InvalidateRect(self.hwnd, None, False)
        gui.UpdateWindow(self.hwnd)
        self.changed_at = time.perf_counter()

    def grab(self):
        shot = live_window._sample(self.target, self.max_edge, None)
        image = Image.open(io.BytesIO(shot.jpeg))
        return Frame(shot.jpeg, *SIZE, 0, 0, 1.0, np.asarray(image.resize((96, 64))))

    def grab_probe(self):
        return np.asarray(live_window._print_client(self.target).resize((96, 64)))

    def click(self, x, y, **_):
        self.target.check()
        lp = y << 16 | x
        gui.SendMessage(self.hwnd, con.WM_LBUTTONDOWN, con.MK_LBUTTON, lp)
        gui.SendMessage(self.hwnd, con.WM_LBUTTONUP, 0, lp)
        return x, y

    live_click = click

    def foreground_title(self):
        return self.target.title

    def foreground_hwnd(self):
        return self.hwnd

    def cursor_pos(self):
        return 0, 0

    def user_moved_mouse(self, _):
        return False

    def run(self, mode):
        agent = SkydiveAgent(client=Detector(), capture=self, driver=self, max_steps=TRIALS + 2,
                             live_window=self.target.title if mode == "live" else None, confirm=lambda *_: True)
        with (patch.object(live.Window, "select", return_value=self.target),
              patch.object(live, "check_input", lambda: None), patch.object(realtime, "_Socket", Detector)):
            gui.SendMessage(self.hwnd, con.WM_APP, 0, 0)
            report = agent.run("Click every green square")
        warm = self.times[1:]
        print(json.dumps({"mode": mode, "offline": True, "status": report.status, "detail": report.reply,
                          "cold_ms": round(self.times[0], 2) if self.times else None,
                          "warm_successes": len(warm), "trials": TRIALS,
                          "p50_ms": round(statistics.median(warm), 2) if warm else None,
                          "p95_ms": round(sorted(warm)[math.ceil(.95 * len(warm)) - 1], 2) if warm else None,
                          "samples_ms": [round(v, 2) for v in warm]}), flush=True)
        return report.ok and len(warm) == TRIALS


@dataclass
class Detector:
    """Identical JPEG color detector for baseline and simulated Realtime. No model, network or real keys."""
    _explicit_model: str | None = None
    _api_key: str = "offline"
    _use_api_key = True

    def __post_init__(self):
        self.events = deque([{"type": "session.created"}])

    def _is_custom_compat(self):
        return False

    def decide(self, goal, jpeg, **kwargs):
        pixels = np.asarray(Image.open(io.BytesIO(jpeg)))
        ys, xs = np.where((pixels[:, :, 1] > 160) & (pixels[:, :, 0] < 70))
        if not len(xs):
            return {"kind": "done", "say": "No target left", "actions": []}
        return {"kind": "act", "say": "Click", "actions": [
            {"kind": "click", "x": round(xs.mean() * 1000 / SIZE[0]), "y": round(ys.mean() * 1000 / SIZE[1]),
             "confirm": False, "label": "Green square"}]}

    def send(self, raw):
        event = json.loads(raw)
        if event["type"] == "session.update":
            self.events.append({"type": "session.updated"})
        elif event["type"] == "conversation.item.delete":
            return
        elif event["type"] == "conversation.item.create":
            self.result = self.decide("", base64.b64decode(event["item"]["content"][1]["image_url"].split(",")[1]))
        else:
            metadata = event["response"]["metadata"]
            info = {"metadata": metadata, "id": metadata["frame"]}
            self.events.append({"type": "response.created", "response": info})
            output = {"type": "message", "role": "assistant",
                      "content": [{"type": "output_text", "text": json.dumps(self.result)}]}
            self.events.append({"type": "response.done", "response": dict(info, status="completed", output=[output])})

    def poll(self):
        return self.events.popleft()

    def close(self):
        pass


if __name__ == "__main__":
    win32_input.enable_dpi_awareness()
    demo = Demo()
    try:
        results = [demo.run(mode) for mode in ("baseline", "live")]
        raise SystemExit(0 if all(results) else 1)
    finally:
        gui.SendMessage(demo.hwnd, con.WM_CLOSE, 0, 0)
        demo.thread.join(2)
        try:
            demo.desktop.CloseDesktop()
        except Exception:
            pass
