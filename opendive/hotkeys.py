"""Global keyboard listener that never reacts to the keys OpenDive presses itself."""
from __future__ import annotations

import ctypes
import sys
from typing import Any, Callable

from .win32_input import VK_MAP, is_own_input

_ALIASES = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl", "control": "ctrl", "shift_l": "shift", "shift_r": "shift",
    "alt_l": "alt", "alt_r": "alt", "cmd": "win", "cmd_l": "win", "cmd_r": "win", "escape": "esc", " ": "space",
}


def key_name(key: Any) -> str | None:
    """A stable lower-case name for a pynput key, whatever modifiers or keyboard layout are active."""
    vk = getattr(key, "vk", None)
    if isinstance(vk, int):
        if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
            return chr(vk).lower()
        if vk == 0x20:
            return "space"
    for value in (getattr(key, "name", None), getattr(key, "char", None)):
        if isinstance(value, str) and value:
            return _ALIASES.get(value.lower(), value.lower())
    return None


def is_down(name: str) -> bool:
    """Whether Windows reports the key as held right now. Keys without a known code count as held."""
    vk = VK_MAP.get(name) or (ord(name.upper()) if len(name) == 1 and name.isascii() and name.isalnum() else 0)
    if sys.platform != "win32" or not vk:
        return True
    codes = (0x5B, 0x5C) if name == "win" else (vk,)
    return any(ctypes.windll.user32.GetAsyncKeyState(code) & 0x8000 for code in codes)


class Hotkey:
    """Calls fire() once each time a combination such as "ctrl+shift+space" is pressed."""

    def __init__(self, combo: str, fire: Callable[[], None]) -> None:
        names = (part.strip().lower() for part in combo.split("+"))
        self.keys = {_ALIASES.get(name, name) for name in names if name}
        self._fire = fire
        self._pressed: set[str] = set()
        self._armed = True

    def press(self, name: str) -> None:
        self._pressed.add(name)
        if not self.keys or name not in self.keys or not self.keys <= self._pressed:
            return
        # Key releases on the lock screen or in an administrator window never reach the listener,
        # so a modifier can look held long after it was let go. Windows knows better.
        self._pressed -= {key for key in self.keys - {name} if not is_down(key)}
        if not self.keys <= self._pressed:
            self._armed = True
        elif self._armed:
            self._armed = False
            self._fire()

    def release(self, name: str) -> None:
        self._pressed.discard(name)
        if not self.keys <= self._pressed:
            self._armed = True


def listen(on_press: Callable[[Any], None], on_release: Callable[[Any], None] | None = None):
    """Start listening to the user's keyboard. Call stop() on the returned listener to end it."""
    from pynput import keyboard

    listener = keyboard.Listener(
        on_press=on_press, on_release=on_release,
        win32_event_filter=lambda _msg, data: not is_own_input(data),
    )
    listener.start()
    return listener
