"""Native Win32 SendInput mouse/keyboard/Unicode typing, focus, launch, and mouse takeover."""
from __future__ import annotations

import ctypes
import logging
import os
import shlex
import subprocess
import sys
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import user_data_dir

log = logging.getLogger("opendive.win32")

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
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_WHEEL_DELTA = 120
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_DWMWA_CLOAKED = 14

# Marks every event OpenDive sends, so its keyboard listener can tell them from the user's own input.
# Injected events in general must still count: on-screen keyboards and voice access use them too.
INPUT_TAG = 0x4F70656E

_SHELL_META = frozenset("&|<>^`\r\n")
_WEB_SCHEMES = frozenset({"http", "https"})

VK_MAP: dict[str, int] = {
    "backspace": 0x08, "bs": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "shift_l": 0x10, "shift_r": 0x10,
    "ctrl": 0x11, "control": 0x11, "ctrl_l": 0x11, "ctrl_r": 0x11,
    "alt": 0x12, "alt_l": 0x12, "alt_r": 0x12,
    "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "print": 0x2C, "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "meta": 0x5B, "super": 0x5B, "cmd": 0x5B, "rwin": 0x5C, "apps": 0x5D, "menu": 0x5D,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF, "mediaplaypause": 0xB3,
    "semicolon": 0xBA, "plus": 0xBB, "equal": 0xBB, "equals": 0xBB, "comma": 0xBC,
    "minus": 0xBD, "period": 0xBE, "dot": 0xBE, "slash": 0xBF, "backtick": 0xC0, "grave": 0xC0,
    "bracketleft": 0xDB, "backslash": 0xDC, "bracketright": 0xDD, "quote": 0xDE, "apostrophe": 0xDE,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}

_EXTENDED_VKS = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D,
})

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


_win32_configured = False


def _configure_win32() -> None:
    global _win32_configured
    if _win32_configured or sys.platform != "win32":
        return
    u32 = ctypes.windll.user32
    u32.SendInput.argtypes = [wintypes.UINT, wintypes.LPVOID, ctypes.c_int]
    u32.SendInput.restype = wintypes.UINT
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.GetCursorPos.restype = wintypes.BOOL
    u32.GetForegroundWindow.argtypes = []
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.GetTopWindow.argtypes = [wintypes.HWND]
    u32.GetTopWindow.restype = wintypes.HWND
    u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.GetWindow.restype = wintypes.HWND
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.IsWindowVisible.restype = wintypes.BOOL
    u32.IsIconic.argtypes = [wintypes.HWND]
    u32.IsIconic.restype = wintypes.BOOL
    u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.GetWindowLongW.restype = wintypes.LONG
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    u32.AttachThreadInput.restype = wintypes.BOOL
    u32.BringWindowToTop.argtypes = [wintypes.HWND]
    u32.BringWindowToTop.restype = wintypes.BOOL
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    u32.SetForegroundWindow.restype = wintypes.BOOL
    u32.VkKeyScanW.argtypes = [wintypes.WCHAR]
    u32.VkKeyScanW.restype = wintypes.SHORT
    u32.WindowFromPoint.argtypes = [wintypes.POINT]
    u32.WindowFromPoint.restype = wintypes.HWND
    try:
        dwm = ctypes.windll.dwmapi
        dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
        dwm.DwmGetWindowAttribute.restype = wintypes.LONG
        dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
        dwm.DwmSetWindowAttribute.restype = wintypes.LONG
    except Exception:
        pass
    try:
        ctypes.windll.shell32.SHChangeNotify.argtypes = [wintypes.LONG, wintypes.UINT, wintypes.LPVOID, wintypes.LPVOID]
        ctypes.windll.shell32.SHChangeNotify.restype = None
    except Exception:
        pass
    _win32_configured = True


class InputBlocked(PermissionError):
    """Windows did not pass our input on. The message is safe to pass back to the model."""


def _integrity_level(pid: int) -> int | None:
    """How privileged a program is: 0x2000 for a normal one, 0x3000 when run as administrator. None if unknown."""
    kernel32, advapi32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetSidSubAuthorityCount.argtypes = [wintypes.LPVOID]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [wintypes.LPVOID, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        info, size = ctypes.create_string_buffer(256), wintypes.DWORD()
        if not advapi32.GetTokenInformation(token, 25, info, len(info), ctypes.byref(size)):  # TokenIntegrityLevel
            return None
        sid = ctypes.cast(info, ctypes.POINTER(ctypes.c_void_p))[0]
        return int(advapi32.GetSidSubAuthority(sid, advapi32.GetSidSubAuthorityCount(sid)[0] - 1)[0])
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)


def _check_reach(event: _INPUT) -> None:
    """Windows silently drops input meant for a program with higher rights than ours. Say so instead."""
    if event.type == _INPUT_KEYBOARD:
        hwnd = foreground_hwnd()
    elif event.union.mi.dwFlags & (_MOUSEEVENTF_LEFTDOWN | _MOUSEEVENTF_RIGHTDOWN | _MOUSEEVENTF_WHEEL):
        hwnd = ctypes.windll.user32.WindowFromPoint(wintypes.POINT(*cursor_pos()))
    else:
        return  # moving the pointer always works, and letting go of a button must never be skipped
    pid = _window_pid(hwnd) if hwnd else 0
    theirs, ours = (_integrity_level(pid) if pid else None), _integrity_level(os.getpid())
    if theirs is not None and ours is not None and theirs > ours:
        name = process_name(pid) or "this program"
        raise InputBlocked(f"Windows blocks input to {name} because it runs as administrator. The user has to do this part.")


def _send(*events: _INPUT) -> int:
    if sys.platform != "win32" or not events:
        return 0
    _configure_win32()
    _check_reach(events[0])
    arr = (_INPUT * len(events))(*events)
    sent = int(ctypes.windll.user32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(_INPUT)))
    if sent < len(events):
        log.warning("SendInput delivered %d/%d events.", sent, len(events))
        raise InputBlocked("Windows did not accept the input. The screen may be locked or showing an administrator prompt.")
    return sent


def _abs_coords(x: int, y: int) -> tuple[int, int]:
    u32 = ctypes.windll.user32
    vx, vy = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)
    vw, vh = max(1, u32.GetSystemMetrics(78)), max(1, u32.GetSystemMetrics(79))
    nx = max(0, min(65535, round((x - vx) * 65535 / max(1, vw - 1))))
    ny = max(0, min(65535, round((y - vy) * 65535 / max(1, vh - 1))))
    return nx, ny


def _mouse_event(flags: int, x: int = 0, y: int = 0, data: int = 0) -> _INPUT:
    return _INPUT(_INPUT_MOUSE, _INPUT_UNION(mi=_MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, INPUT_TAG)))


def _key_event(vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
    return _INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=_KEYBDINPUT(vk, scan, flags, 0, INPUT_TAG)))


def is_own_input(data: object) -> bool:
    """Whether a low-level hook event (KBDLLHOOKSTRUCT) was sent by OpenDive."""
    return getattr(data, "dwExtraInfo", None) == INPUT_TAG


def cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (0, 0)
    _configure_win32()
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def user_moved_mouse(expected: tuple[int, int] | None, threshold: int = 24) -> bool:
    if expected is None or sys.platform != "win32":
        return False
    cx, cy = cursor_pos()
    return abs(cx - expected[0]) > threshold or abs(cy - expected[1]) > threshold


def _window_pid(hwnd: int) -> int:
    _configure_win32()
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def process_name(pid: int) -> str:
    """Executable name of a process, lower case (e.g. "windowsterminal.exe"), or "" when Windows will not say."""
    if sys.platform != "win32" or not pid:
        return ""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return Path(buf.value).name.casefold()
    finally:
        k32.CloseHandle(handle)


def window_identity(hwnd: int) -> tuple[str, str]:
    """Return (program, window class). Unlike the title, the window's contents cannot change these."""
    if sys.platform != "win32" or not hwnd:
        return "", ""
    buf = ctypes.create_unicode_buffer(256)
    get_class = ctypes.windll.user32.GetClassNameW
    get_class.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    get_class.restype = ctypes.c_int
    get_class(hwnd, buf, len(buf))
    return process_name(_window_pid(hwnd)), buf.value


def _is_cloaked(hwnd: int) -> bool:
    try:
        cloaked = wintypes.DWORD(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return hr == 0 and bool(cloaked.value)
    except Exception:
        return False


def foreground_hwnd() -> int:
    """Return the active external (non-OpenDive) window handle, or 0."""
    if sys.platform != "win32":
        return 0
    _configure_win32()
    u32 = ctypes.windll.user32
    hwnd = int(u32.GetForegroundWindow() or 0)
    if hwnd and _window_pid(hwnd) != os.getpid():
        return hwnd
    cur = hwnd or int(u32.GetTopWindow(0) or 0)
    for _ in range(80):
        if not cur:
            break
        if (
            cur != hwnd
            and u32.IsWindowVisible(cur)
            and not u32.IsIconic(cur)
            and not (u32.GetWindowLongW(cur, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW)
            and _window_pid(cur) != os.getpid()
            and not _is_cloaked(cur)
        ):
            rect = wintypes.RECT()
            if u32.GetWindowRect(cur, ctypes.byref(rect)) and rect.right - rect.left > 80:
                return cur
        cur = int(u32.GetWindow(cur, 2) or 0)  # GW_HWNDNEXT
    return 0


def window_center(hwnd: int) -> tuple[int, int] | None:
    """Return the screen center point of hwnd, or None if unavailable."""
    if sys.platform != "win32" or not hwnd:
        return None
    _configure_win32()
    rect = wintypes.RECT()
    if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left and rect.bottom > rect.top:
        return (int((rect.left + rect.right) // 2), int((rect.top + rect.bottom) // 2))
    return None


def foreground_title(hwnd: int | None = None) -> str:
    if sys.platform != "win32":
        return ""
    _configure_win32()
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
    _configure_win32()
    u32 = ctypes.windll.user32
    if int(u32.GetForegroundWindow() or 0) == hwnd:
        return True
    cur_fg = int(u32.GetForegroundWindow() or 0)
    cur_tid = int(u32.GetWindowThreadProcessId(cur_fg, None)) if cur_fg else 0
    dst_tid = int(u32.GetWindowThreadProcessId(hwnd, None))
    attached = False
    try:
        if cur_tid and dst_tid and cur_tid != dst_tid:
            attached = bool(u32.AttachThreadInput(cur_tid, dst_tid, True))
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            u32.AttachThreadInput(cur_tid, dst_tid, False)
    return int(u32.GetForegroundWindow() or 0) == hwnd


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
    if sys.platform == "win32":
        nx, ny = _abs_coords(x, y)
        _send(_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, nx, ny),
              _mouse_event(_MOUSEEVENTF_LEFTDOWN), _mouse_event(_MOUSEEVENTF_LEFTUP))
    return x, y


def drag(x1: int, y1: int, x2: int, y2: int, *, should_abort=None) -> tuple[int, int]:
    last_pos = move(x1, y1)
    _send(_mouse_event(_MOUSEEVENTF_LEFTDOWN))
    try:
        steps = 8
        for step in range(1, steps + 1):
            if (should_abort and should_abort()) or user_moved_mouse(last_pos):
                break
            t = step / steps
            last_pos = move(round(x1 + (x2 - x1) * t), round(y1 + (y2 - y1) * t))
            time.sleep(0.015)
    finally:
        _send(_mouse_event(_MOUSEEVENTF_LEFTUP))
    return last_pos


def scroll(x: int, y: int, amount: int) -> tuple[int, int]:
    move(x, y)
    if amount == 0:
        return (x, y)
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


def _resolve_vk(key: str) -> tuple[int, int]:
    k = key.strip().casefold()
    if k in VK_MAP:
        return VK_MAP[k], 0
    if len(key) == 1 and sys.platform == "win32":
        _configure_win32()
        res = ctypes.windll.user32.VkKeyScanW(key)
        if res != -1:
            return res & 0xFF, (res >> 8) & 0x07
    raise ValueError(f"Unsupported key: {key!r}")


def press_keys(keys: list[str] | tuple[str, ...]) -> None:
    if not keys or sys.platform != "win32":
        return
    lowered = [k.strip().casefold() for k in keys]
    has_chord_mod = any(k in {"ctrl", "control", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r", "win", "meta", "super", "cmd"} for k in lowered)
    explicit_shift = any(k in {"shift", "shift_l", "shift_r"} for k in lowered)
    vks: list[int] = []
    for key in keys:
        lookup = key.lower() if (has_chord_mod and not explicit_shift and len(key) == 1 and key.isalpha()) else key
        vk, mod_bits = _resolve_vk(lookup)
        for bit, mod_vk in ((1, 0x10), (2, 0x11), (4, 0x12)):
            if (mod_bits & bit) and mod_vk not in vks:
                vks.append(mod_vk)
        vks.append(vk)
    events = [
        _key_event(vk=vk, flags=_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0)
        for vk in vks
    ] + [
        _key_event(vk=vk, flags=_KEYEVENTF_KEYUP | (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0))
        for vk in reversed(vks)
    ]
    _send(*events)


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    return token


def _resolve_app_path(app_name: str) -> str | None:
    """Resolve Windows App Paths registry entries (e.g. chrome -> chrome.exe) without a shell."""
    if sys.platform != "win32" or not app_name or any(sep in app_name for sep in ("\\", "/")):
        return None
    try:
        import winreg
    except ImportError:
        return None
    exe = app_name if app_name.lower().endswith(".exe") else f"{app_name}.exe"
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                resolved, _ = winreg.QueryValueEx(key, "")
                if isinstance(resolved, str) and resolved.strip():
                    candidate = _strip_quotes(resolved.strip())
                    if Path(candidate).is_file():
                        return candidate
        except OSError:
            continue
    return None


class LaunchError(RuntimeError):
    """The target could not be opened. The message is safe to pass back to the model."""


def launch(target: str) -> None:
    """Safely launch an http(s) URL, ms-settings URI, file, or executable without a shell."""
    value = str(target or "").strip()
    if not value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Invalid or unsafe launch target.")
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme in _WEB_SCHEMES:
        # "&" is normal in a web address and never reaches a shell. Escape only what could end the address early.
        address = "".join(quote(ch) if ch in ' "<>\\^`{|}' else ch for ch in value)
        if not parsed.netloc or not webbrowser.open(address, new=0, autoraise=True):
            raise LaunchError("Could not open web URL.")
        return
    if any(ch in value for ch in _SHELL_META):
        raise ValueError("Invalid or unsafe launch target.")
    unquoted = _strip_quotes(value)
    is_explicit_path = Path(unquoted).is_absolute() or ("\\" in unquoted) or ("/" in unquoted)
    if scheme == "ms-settings" or (is_explicit_path and Path(unquoted).exists()):
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            raise LaunchError("Shell launch unavailable on this platform.")
        startfile(unquoted if scheme != "ms-settings" else value)
        return
    argv = [_strip_quotes(tok) for tok in shlex.split(value, posix=False)]
    if not argv or not argv[0]:
        raise ValueError("Empty launch command.")
    # Text-mode programs get a window of their own that shows their output. Others ignore this flag.
    options = {"shell": False, "creationflags": int(getattr(subprocess, "CREATE_NEW_CONSOLE", 0))}
    try:
        subprocess.Popen(argv, **options)
    except FileNotFoundError:
        resolved = _resolve_app_path(argv[0])
        if not resolved:
            raise LaunchError(
                f'No program called "{argv[0]}" was found. Press the win key, type the app\'s name and press enter instead.'
            ) from None
        subprocess.Popen([resolved, *argv[1:]], **options)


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

    marker = user_data_dir() / "shortcuts-created"
    created_before = marker.exists()
    created: list[Path] = []
    for path in destinations:
        if created_before and not path.exists():
            continue  # the user deleted this one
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
    if created and not created_before:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        except OSError as exc:
            log.warning("Could not remember the shortcuts: %s", exc)
    if created:
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
    return created
