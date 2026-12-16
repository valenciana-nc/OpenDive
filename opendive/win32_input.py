"""Native Win32 SendInput mouse/keyboard/Unicode typing, focus, launch, and mouse takeover."""
from __future__ import annotations

import ctypes
import os
import shlex
import subprocess
import sys
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_WHEEL_DELTA = 120

_SHELL_META = frozenset("&|<>^`\r\n")
_WEB_SCHEMES = frozenset({"http", "https"})

VK_MAP: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21, "pagedown": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "meta": 0x5B, "super": 0x5B, "cmd": 0x5B, "apps": 0x5D,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _is_windows_gui() -> bool:
    if sys.platform != "win32":
        return False
    try:
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        return app is None or app.platformName() == "windows"
    except Exception:
        return True


def exclude_from_capture(widget) -> bool:
    if not _is_windows_gui():
        return False
    try:
        fn = ctypes.windll.user32.SetWindowDisplayAffinity
        fn.argtypes = [wintypes.HWND, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        return bool(fn(int(widget.winId()), 0x11))
    except Exception:
        return False


def _send(*events: _INPUT) -> None:
    if sys.platform != "win32" or not events:
        return
    arr = (_INPUT * len(events))(*events)
    ctypes.windll.user32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(_INPUT))


def _abs_coords(x: int, y: int) -> tuple[int, int]:
    u32 = ctypes.windll.user32
    vx, vy = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)
    vw, vh = max(1, u32.GetSystemMetrics(78)), max(1, u32.GetSystemMetrics(79))
    nx = max(0, min(65535, round((x - vx) * 65535 / max(1, vw - 1))))
    ny = max(0, min(65535, round((y - vy) * 65535 / max(1, vh - 1))))
    return nx, ny


def _mouse_event(flags: int, x: int = 0, y: int = 0, data: int = 0) -> _INPUT:
    return _INPUT(_INPUT_MOUSE, _INPUT_UNION(mi=_MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, 0)))


def _key_event(vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
    return _INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=_KEYBDINPUT(vk, scan, flags, 0, 0)))


def cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def user_moved_mouse(expected: tuple[int, int] | None, threshold: int = 24) -> bool:
    if expected is None or sys.platform != "win32":
        return False
    cx, cy = cursor_pos()
    return abs(cx - expected[0]) > threshold or abs(cy - expected[1]) > threshold


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def foreground_hwnd() -> int:
    """Return the active external (non-OpenDive) window handle, or 0."""
    if sys.platform != "win32":
        return 0
    u32 = ctypes.windll.user32
    hwnd = int(u32.GetForegroundWindow())
    if hwnd and _window_pid(hwnd) != os.getpid():
        return hwnd
    cur = hwnd
    for _ in range(60):
        cur = int(u32.GetWindow(cur, 2))  # GW_HWNDNEXT
        if not cur:
            break
        if u32.IsWindowVisible(cur) and _window_pid(cur) != os.getpid():
            rect = wintypes.RECT()
            if u32.GetWindowRect(cur, ctypes.byref(rect)) and rect.right - rect.left > 80:
                return cur
    return 0


def foreground_title(hwnd: int | None = None) -> str:
    if sys.platform != "win32":
        return ""
    target = foreground_hwnd() if hwnd is None else hwnd
    if not target:
        return ""
    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(target, buf, len(buf))
    return buf.value


def focus_hwnd(hwnd: int) -> bool:
    """Reliably restore foreground focus on Windows using AttachThreadInput fallback."""
    if sys.platform != "win32" or not hwnd:
        return False
    u32 = ctypes.windll.user32
    if int(u32.GetForegroundWindow()) == hwnd:
        return True
    cur_fg = int(u32.GetForegroundWindow())
    cur_tid = u32.GetWindowThreadProcessId(cur_fg, None) if cur_fg else 0
    dst_tid = u32.GetWindowThreadProcessId(hwnd, None)
    attached = False
    try:
        if cur_tid and dst_tid and cur_tid != dst_tid:
            attached = bool(u32.AttachThreadInput(cur_tid, dst_tid, True))
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            u32.AttachThreadInput(cur_tid, dst_tid, False)
    return int(u32.GetForegroundWindow()) == hwnd


def move(x: int, y: int) -> tuple[int, int]:
    if sys.platform == "win32":
        nx, ny = _abs_coords(x, y)
        _send(_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, nx, ny))
    return (x, y)


def click(x: int, y: int, *, button: str = "left", clicks: int = 1) -> tuple[int, int]:
    move(x, y)
    down = _MOUSEEVENTF_RIGHTDOWN if button == "right" else _MOUSEEVENTF_LEFTDOWN
    up = _MOUSEEVENTF_RIGHTUP if button == "right" else _MOUSEEVENTF_LEFTUP
    for idx in range(max(1, clicks)):
        _send(_mouse_event(down), _mouse_event(up))
        if idx + 1 < clicks:
            time.sleep(0.04)
    return (x, y)


def live_click(x: int, y: int) -> tuple[int, int]:
    """Move and click in one SendInput call after the final window check."""
    nx, ny = _abs_coords(x, y)
    _send(_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, nx, ny),
          _mouse_event(_MOUSEEVENTF_LEFTDOWN), _mouse_event(_MOUSEEVENTF_LEFTUP))
    return x, y


def drag(x1: int, y1: int, x2: int, y2: int, *, should_abort=None) -> tuple[int, int]:
    move(x1, y1)
    _send(_mouse_event(_MOUSEEVENTF_LEFTDOWN))
    try:
        steps = 8
        for step in range(1, steps + 1):
            if should_abort and should_abort():
                break
            t = step / steps
            move(round(x1 + (x2 - x1) * t), round(y1 + (y2 - y1) * t))
            time.sleep(0.015)
    finally:
        _send(_mouse_event(_MOUSEEVENTF_LEFTUP))
    return (x2, y2)


def scroll(x: int, y: int, amount: int) -> tuple[int, int]:
    move(x, y)
    # Positive amount scrolls down (matches browser/model convention); Win32 wheel is inverted.
    wheel = -max(_WHEEL_DELTA, round(abs(amount) / 120) * _WHEEL_DELTA) * (1 if amount > 0 else -1)
    _send(_mouse_event(_MOUSEEVENTF_WHEEL, data=wheel))
    return (x, y)


def type_text(text: str) -> None:
    """Clipboard-free Unicode typing via SendInput KEYEVENTF_UNICODE."""
    if not text or sys.platform != "win32":
        return
    events: list[_INPUT] = []
    for ch in text:
        if ch == "\n":
            events.extend((_key_event(vk=0x0D), _key_event(vk=0x0D, flags=_KEYEVENTF_KEYUP)))
        elif ch == "\t":
            events.extend((_key_event(vk=0x09), _key_event(vk=0x09, flags=_KEYEVENTF_KEYUP)))
        elif ch == "\r":
            continue
        else:
            raw = ch.encode("utf-16-le")
            for i in range(0, len(raw), 2):
                code = int.from_bytes(raw[i : i + 2], "little")
                events.append(_key_event(scan=code, flags=_KEYEVENTF_UNICODE))
                events.append(_key_event(scan=code, flags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP))
    for i in range(0, len(events), 128):
        _send(*events[i : i + 128])


def _resolve_vk(key: str) -> tuple[int, bool]:
    k = key.strip().casefold()
    if k in VK_MAP:
        return VK_MAP[k], False
    if len(key) == 1 and sys.platform == "win32":
        res = ctypes.windll.user32.VkKeyScanW(ord(key))
        if res != -1:
            return res & 0xFF, bool((res >> 8) & 1)
    raise ValueError(f"Unsupported key: {key!r}")


def press_keys(keys: list[str] | tuple[str, ...]) -> None:
    if not keys or sys.platform != "win32":
        return
    lowered = [k.strip().casefold() for k in keys]
    has_chord_mod = any(k in {"ctrl", "control", "alt", "win", "meta", "super", "cmd"} for k in lowered)
    explicit_shift = "shift" in lowered
    vks: list[int] = []
    for key in keys:
        lookup = key.lower() if (has_chord_mod and not explicit_shift and len(key) == 1 and key.isalpha()) else key
        vk, need_shift = _resolve_vk(lookup)
        if need_shift and 0x10 not in vks:
            vks.append(0x10)
        vks.append(vk)
    events = [_key_event(vk=vk) for vk in vks] + [_key_event(vk=vk, flags=_KEYEVENTF_KEYUP) for vk in reversed(vks)]
    _send(*events)


def launch(target: str) -> None:
    """Safely launch an http(s) URL, ms-settings URI, file, or executable without a shell."""
    value = str(target or "").strip()
    if not value or any(ch in value for ch in _SHELL_META):
        raise ValueError("Invalid or unsafe launch target.")
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme in _WEB_SCHEMES:
        if not parsed.netloc or not webbrowser.open(value, new=0, autoraise=True):
            raise RuntimeError("Could not open web URL.")
        return
    if scheme == "ms-settings" or Path(value).exists():
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            raise RuntimeError("Shell launch unavailable on this platform.")
        startfile(value)
        return
    argv = shlex.split(value, posix=False)
    if not argv:
        raise ValueError("Empty launch command.")
    subprocess.Popen(
        argv,
        shell=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
    )


APP_USER_MODEL_ID = "OpenDive.Desktop"


def apply_window_theme(widget, dark: bool = False) -> None:
    """Match the native Windows 11 title bar to OpenDive's light or dark chrome."""
    if not _is_windows_gui():
        return
    try:
        hwnd = ctypes.c_void_p(int(widget.winId()))
        flag = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(flag), 4)
        caption = ctypes.c_uint(0x171414 if dark else 0xFFFFFF)  # BGR: #141417 dark, #ffffff light
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), 4)
    except Exception:
        pass


def apply_dark_titlebar(widget) -> None:
    """Backwards-compatible wrapper for dark Windows 11 title bar styling."""
    apply_window_theme(widget, dark=True)


def setup_windows_app(root: Path, icon_path: Path) -> list[Path]:
    """Register Windows taskbar identity and create Start Menu + Desktop shortcuts."""
    if sys.platform != "win32":
        return []
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
    # The installer owns these shortcuts and honors the desktop shortcut preference.
    if (root / "OpenDive.exe").is_file():
        return []
    try:
        import pythoncom
        from win32com.propsys import propsys, pscon
        from win32com.shell import shell
    except Exception:
        return []

    pyw = root / ".venv" / "Scripts" / "pythonw.exe"
    target = str(pyw if pyw.exists() else Path(sys.executable))
    args = f'"{root / "main.py"}"'
    buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
    desktop = (
        Path(buf.value)
        if ctypes.windll.shell32.SHGetFolderPathW(0, 0x10, 0, 0, buf) == 0 and buf.value
        else Path.home() / "Desktop"
    )
    destinations: list[Path] = [desktop / "OpenDive.lnk"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        destinations.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "OpenDive.lnk")

    created: list[Path] = []
    for path in destinations:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
            link.SetPath(target)
            link.SetArguments(args)
            link.SetWorkingDirectory(str(root))
            if icon_path.exists():
                link.SetIconLocation(str(icon_path), 0)
            store = link.QueryInterface(propsys.IID_IPropertyStore)
            store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(APP_USER_MODEL_ID))
            store.Commit()
            link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), 0)
            created.append(path)
        except Exception:
            continue
    if created:
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
    return created
