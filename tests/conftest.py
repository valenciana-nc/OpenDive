"""Shared Qt test hygiene.

Every widget fixture in this suite tears widgets down with
``close()`` + ``deleteLater()`` + ``processEvents()``. On this stack
(PyQt6 6.7.1, offscreen platform) ``processEvents()`` does not deliver
``QEvent.Type.DeferredDelete`` -- only a running event loop or an
explicit ``sendPostedEvents`` flush does, as proven by direct probe:
a plain widget survived repeated ``processEvents()`` calls but died
under ``sendPostedEvents(widget, DeferredDelete)``.

Without the flush, every window a test builds leaks its widgets into
the next test. By the time the suite reaches the desktop
lifecycle tests, ``QApplication.allWidgets()`` holds 10,000+ leaked
widgets, and every ``app.setStyleSheet`` repolish over that pile takes
minutes -- the full suite grinds to what looks like a hang.

This autouse fixture flushes every pending deferred deletion after
each test, so the fixtures' ``deleteLater()`` calls actually take
effect. It is a no-op for tests that never created a QApplication.
"""

import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def desktop(monkeypatch):
    """The real desktop app without a microphone, speaker, tray icon, keyboard hook or settings file.

    ``c`` is the controller, ``keys`` holds the hotkey callbacks and ``saved`` every settings change.
    """
    from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

    import main
    from opendive import auth, hotkeys, voice

    rig = SimpleNamespace(c=None, keys={}, saved=[], app=QApplication.instance() or QApplication([]))
    monkeypatch.setattr(main, "_acquire_single_instance_mutex", lambda *_a: None)
    monkeypatch.setattr(main, "SHOW_EVENT", f"Local\\OpenDive.Test.{os.getpid()}")
    monkeypatch.setattr(main, "_create_show_event", lambda create=main._create_show_event: create(main.SHOW_EVENT))
    monkeypatch.setattr(main, "setup_windows_app", lambda *_a: [])
    monkeypatch.setattr(main, "warm_up_voice", lambda: None)
    monkeypatch.setattr(main, "Speaker", MagicMock)
    monkeypatch.setattr(main, "save_env", rig.saved.append)
    monkeypatch.setattr(voice, "sd", None)
    monkeypatch.setattr(auth, "is_signed_in", lambda: False)
    monkeypatch.setattr(auth, "account_email", lambda: None)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    monkeypatch.setattr(hotkeys, "listen", lambda press, release=None: rig.keys.update(press=press, release=release)
                        or MagicMock())

    def instead_of_event_loop(*_args):
        rig.c = sys._getframe(1).f_locals["controller"]
        rig.excepthook = sys.excepthook
        return 0

    monkeypatch.setattr(QApplication, "exec", instead_of_event_loop)
    main._run_desktop(None)
    yield rig
    rig.app.aboutToQuit.disconnect(rig.c.cleanup)
    rig.c.cleanup()


@pytest.fixture(autouse=True)
def _flush_qt_deferred_deletions():
    yield
    try:
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        return
    app = QApplication.instance()
    if app is None:
        return
    # Flush every pending deferred deletion, not just one widget's:
    # Widgets detached with setParent(None) + deleteLater() are only
    # reclaimed by the global flush.
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
