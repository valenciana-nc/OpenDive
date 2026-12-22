"""Global keyboard listener that never reacts to the keys OpenDive presses itself."""
from __future__ import annotations

from typing import Any, Callable

from .win32_input import is_own_input


def listen(on_press: Callable[[Any], None], on_release: Callable[[Any], None] | None = None):
    """Start listening to the user's keyboard. Call stop() on the returned listener to end it."""
    from pynput import keyboard

    listener = keyboard.Listener(
        on_press=on_press, on_release=on_release,
        win32_event_filter=lambda _msg, data: not is_own_input(data),
    )
    listener.start()
    return listener
