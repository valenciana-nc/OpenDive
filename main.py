"""OpenDive entrypoint: voice-first desktop orb with a settings popup, or one-shot CLI."""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import threading
import time
from dataclasses import asdict

from opendive import DEFAULT_MODEL, ROOT, auth, env, env_bool, env_float, env_int, hotkeys, safety, save_env, user_data_dir
from opendive.agent import SkydiveAgent
from opendive.capture import ScreenCapture
from opendive.client import CodexClient
from opendive.voice import Speaker, VoiceListener, transcribe_wav, warm_up_voice
from opendive.win32_input import enable_dpi_awareness, setup_windows_app

log = logging.getLogger("opendive")
ICON_PATH = ROOT / "assets" / "opendive_logo.ico"


def _has_terminal() -> bool:
    """Whether someone can answer a question here. Programs started without a console have no input at all."""
    return sys.stdin is not None and sys.stdin.isatty()


def _cli_confirm(reason: str, summary: str) -> bool | str:
    if not _has_terminal():
        return False
    ans = input(f"[Confirm] {reason}\nActions: {summary}\nAllow? [y/N/a(ll for task)] ")
    choice = ans.strip().lower()
    if choice in {"a", "all", "task"}:
        return safety.APPROVE_TASK
    return choice in {"y", "yes"}


def _approval_box(reason: str, summary: str, abort: threading.Event, *, allow_task: bool = True) -> bool | str:
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import QMessageBox

    if abort.is_set():
        return False
    box = QMessageBox()
    box.setWindowTitle("Allow OpenDive action")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(f"{reason}\n\n{summary}")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    task_btn = box.addButton("Allow for this task", QMessageBox.ButtonRole.AcceptRole) if allow_task else None
    box.setDefaultButton(QMessageBox.StandardButton.No)
    # It has no parent window, so without this it can open behind the app that OpenDive is controlling.
    box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    timer = QTimer(box)
    timer.timeout.connect(lambda: box.reject() if abort.is_set() else None)
    timer.start(50)
    try:
        res = box.exec()
        if abort.is_set():
            return False
        if task_btn is not None and box.clickedButton() is task_btn:
            return safety.APPROVE_TASK
        return res == QMessageBox.StandardButton.Yes
    finally:
        timer.stop()


def _run_cli(
    goal: str, *, model: str | None, base_url: str | None = None, live_window: str | None = None,
    safety_level: str | None = None,
) -> int:
    enable_dpi_awareness()
    abort = threading.Event()
    app = pill = listener = None

    def approve_live(reason, summary):
        nonlocal app, pill
        if not _has_terminal():
            return False
        if app is None:
            from PyQt6.QtWidgets import QApplication
            from opendive.ui import StatusPill

            app = QApplication.instance() or QApplication([])
            app.setQuitOnLastWindowClosed(False)
            pill = StatusPill()
            pill.move(20, 20)
        allow_task = not str(reason).startswith("Allow live capture")
        return _approval_box(reason, summary, abort, allow_task=allow_task)

    def on_event(kind, value):
        if kind in {"status", "thinking", "timing"}:
            print(f"[{kind}] {value}", flush=True)
        if pill is not None and kind in {"status", "capture"}:
            if kind == "capture":
                value = f"Live capture - Esc to stop - {value}" if value else ""
                print("[capture] " + ("active" if value else "off"), flush=True)
            pill.set_text(value)
            app.processEvents()

    def should_abort():
        if app is not None:
            app.processEvents()
        return abort.is_set()

    resolved_safety = safety.normalize_level(safety_level or env("OPENDIVE_SAFETY_LEVEL", safety.DEFAULT_LEVEL))
    agent = SkydiveAgent(
        client=CodexClient(model=model, base_url=base_url),
        capture=ScreenCapture(max_edge=env_int("OPENDIVE_MAX_EDGE", 1280, minimum=320)),
        confirm=approve_live if live_window is not None else _cli_confirm,
        live_window=live_window,
        max_steps=env_int("OPENDIVE_MAX_STEPS", 25, minimum=1),
        timeout_s=env_float("OPENDIVE_TIMEOUT_SEC", 180.0, minimum=5.0),
        safety_level=resolved_safety,
    )
    try:
        listener = hotkeys.listen(lambda key: abort.set() if hotkeys.key_name(key) == "esc" else None)
    except Exception as exc:
        log.warning("Esc cannot stop this task, use Ctrl+C: %s", exc)
    try:
        report = agent.run(goal, should_abort=should_abort, on_event=on_event)
        print(json.dumps(asdict(report), ensure_ascii=True))
        return 0 if report.ok else 1
    except KeyboardInterrupt:
        abort.set()
        return 130
    finally:
        agent.capture.close()
        if listener is not None:
            listener.stop()
        if pill is not None:
            pill.close()
            if app is not None:
                app.processEvents()


def _acquire_single_instance_mutex(name: str = "Local\\OpenDive.Desktop.SingleInstance") -> int | None:
    """Acquire a Windows named mutex so duplicate desktop instances exit cleanly."""
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return 0
    return int(handle)


SHOW_EVENT = "Local\\OpenDive.Desktop.Show"


def _event_api():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateEventW.restype = kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    return kernel32


def _create_show_event(name: str = SHOW_EVENT) -> int | None:
    """An event that a second launch signals to ask this one to show itself."""
    if sys.platform != "win32":
        return None
    return _event_api().CreateEventW(None, False, False, name)


def _signal_show_event(name: str = SHOW_EVENT) -> bool:
    if sys.platform != "win32":
        return False
    kernel32 = _event_api()
    handle = kernel32.OpenEventW(0x0002, False, name)  # EVENT_MODIFY_STATE
    if not handle:
        return False
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def _release_single_instance_mutex(handle: int | None) -> None:
    if handle and sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _log_uncaught(exc_type, exc, tb) -> None:
    """Log an error nothing else handled. Without such a hook PyQt ends the app on any error in a slot."""
    if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        sys.__excepthook__(exc_type, exc, tb)
        return
    log.critical("Unexpected error", exc_info=(exc_type, exc, tb))


def _run_desktop(
    model: str | None, *, base_url: str | None = None, live_window: str | None = None,
    safety_level: str | None = None,
) -> int:
    mutex = _acquire_single_instance_mutex()
    if mutex == 0:
        log.info("OpenDive is already running; asking it to show the orb.")
        _signal_show_event()
        return 0
    previous_hooks = sys.excepthook, threading.excepthook
    sys.excepthook = _log_uncaught
    threading.excepthook = lambda args: _log_uncaught(args.exc_type, args.exc_value, args.exc_traceback)
    enable_dpi_awareness()
    if live_window is None:
        setup_windows_app(ROOT, ICON_PATH)
    from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
    from PyQt6.QtGui import QIcon
    from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
    from opendive.lava import set_orb_color
    from opendive.ui import ComputerUseOverlay, FloatingOrb, GhostCursor, ReplyCard, SettingsDialog, StatusPill

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("OpenDive")
    app.setApplicationDisplayName("OpenDive")
    app.setQuitOnLastWindowClosed(False)
    icon = QIcon(str(ICON_PATH)) if ICON_PATH.exists() else QIcon()
    app.setWindowIcon(icon)

    class DesktopController(QObject):
        sig_state = pyqtSignal(str)
        sig_status = pyqtSignal(str)
        sig_notice = pyqtSignal(str)
        sig_reply = pyqtSignal(str, bool, bool)  # text, ok, is a question
        sig_cu = pyqtSignal(bool)
        sig_capture = pyqtSignal(str)
        sig_cursor = pyqtSignal(int, int)
        sig_cursor_clear = pyqtSignal()
        sig_approval = pyqtSignal(object)
        sig_voice_start = pyqtSignal()
        sig_voice_audio = pyqtSignal(bytes)
        sig_transcript = pyqtSignal(int, str, str)
        sig_toggle_chat = pyqtSignal()
        sig_escape = pyqtSignal()
        sig_speech_done = pyqtSignal()
        sig_login_result = pyqtSignal(bool, str)

        def __init__(self) -> None:
            super().__init__()
            self._abort = threading.Event()
            self._busy = False
            self._logging_in = False
            self._settings: SettingsDialog | None = None
            self._tray = None
            self._tray_menu = None
            self._tray_acct_action = None
            self._tray_auth_action = None
            self._speaker = Speaker()
            self._speak_replies = env_bool("OPENDIVE_SPEAK_REPLIES", False)
            self._barge_in = env_bool("OPENDIVE_BARGE_IN", False)
            self._dark = env("OPENDIVE_THEME", "light").lower() == "dark"
            env_safety = safety.normalize_level(env("OPENDIVE_SAFETY_LEVEL", safety.DEFAULT_LEVEL))
            self._safety_level = safety.normalize_level(safety_level or env_safety)
            self._safety_session_only = (
                bool(safety_level) and self._safety_level == "unrestricted" and env_safety != "unrestricted"
            )
            set_orb_color(env("OPENDIVE_ORB_COLOR", "purple").lower())
            self._client = CodexClient(model=model, base_url=base_url)
            self._orb = FloatingOrb(
                account_label=self._account_email, dark=self._dark, safety_level=self._safety_level,
            )
            self._pill = StatusPill(dark=self._dark)
            self._card = ReplyCard(dark=self._dark)
            self._overlay = ComputerUseOverlay(app)
            self._overlay.set_unrestricted(self._safety_level == "unrestricted")
            self._cursor = GhostCursor(app)
            self._hide_timer = QTimer(self)
            self._hide_timer.setSingleShot(True)
            self._hide_timer.timeout.connect(self._clear_status)
            self._agent = SkydiveAgent(
                client=self._client,
                capture=ScreenCapture(max_edge=env_int("OPENDIVE_MAX_EDGE", 1280, minimum=320)),
                confirm=self._confirm,
                live_window=live_window,
                max_steps=env_int("OPENDIVE_MAX_STEPS", 25, minimum=1),
                timeout_s=env_float("OPENDIVE_TIMEOUT_SEC", 180.0, minimum=5.0),
                safety_level=self._safety_level,
            )
            self._transcribing = False
            self._voice_serial = 0
            self._voice_t0 = self._goal_t0 = time.perf_counter()
            self._voice = VoiceListener(self.sig_voice_audio.emit, on_speech_start=self.sig_voice_start.emit)
            self._mic_timer = QTimer(self, interval=3000, timeout=self._check_microphone)
            self._mic_timer.start()
            threading.Thread(target=warm_up_voice, name="opendive-warmup", daemon=True).start()

            self.sig_state.connect(self._set_state)
            self.sig_status.connect(self._show_status)
            self.sig_notice.connect(self._show_notice)
            self.sig_reply.connect(self._on_reply)
            self.sig_cu.connect(self._on_computer_use)
            self.sig_capture.connect(self._on_capture)
            self.sig_cursor.connect(self._cursor.move_to)
            self.sig_cursor_clear.connect(self._cursor.clear)
            self.sig_approval.connect(self._show_approval)
            self.sig_voice_start.connect(self._on_speech_barge_in)
            self.sig_voice_audio.connect(self._on_voice_wav)
            self.sig_transcript.connect(self._finish_transcription)
            self.sig_toggle_chat.connect(self._orb.toggle_chat)
            self.sig_escape.connect(self._on_global_escape)
            self.sig_speech_done.connect(self._on_speech_done)
            self.sig_login_result.connect(self._on_login_result)

            self._orb.settings_requested.connect(self._open_settings)
            self._orb.stop_requested.connect(self._cancel)
            self._orb.chat_submitted.connect(self._start_goal)
            self._orb.voice_hold_started.connect(self._start_ptt)
            self._orb.voice_hold_finished.connect(self._stop_ptt)
            self._orb.hands_free_toggled.connect(self._set_hands_free)
            self._orb.muted_changed.connect(self._on_muted)
            self._orb.dark_mode_toggled.connect(self._set_dark_mode)
            self._orb.safety_level_requested.connect(self._on_orb_safety_level)
            self._orb.login_requested.connect(self._start_login)
            self._orb.logout_requested.connect(self._sign_out)
            self._orb.quit_requested.connect(self.shutdown)
            self._orb.moved.connect(self._follow_orb)

            screen = app.primaryScreen()
            if screen:
                g = screen.availableGeometry()
                self._orb.move(g.center().x() - self._orb.width() // 2, g.top() + 12)
            self._orb.show()
            self._setup_tray()
            self._setup_show_event()
            self._refresh_account()
            self._setup_hotkeys()
            if env_bool("OPENDIVE_VOICE_LISTEN", False) and self._voice.available():
                self._set_hands_free(True)
            if not self._client.ready:
                self._show_status("Right-click for Settings to add a provider", auto_hide_ms=4500)

        def _follow_orb(self) -> None:
            for window in (self._pill, self._card):
                if window.isVisible():
                    window.reanchor(self._orb)

        def _account_email(self) -> str | None:
            return (auth.account_email() or "ChatGPT") if auth.is_signed_in() else None

        def _refresh_account(self) -> None:
            self._client.reload()
            email = self._account_email()
            summary = (
                self._client.provider_summary
                + (f" ({email})" if email and self._client.uses_chatgpt else "")
            )
            connected = self._client.ready
            if self._tray is not None:
                self._tray.setToolTip(f"OpenDive · Active: {summary}" if connected else "OpenDive")
                self._sync_tray_auth(email)
            if self._settings is not None:
                self._settings.set_chatgpt_account(email)
                self._settings.set_provider_summary(summary if connected else "")

        def _sync_tray_auth(self, email: str | None) -> None:
            if self._tray_acct_action is None or self._tray_auth_action is None:
                return
            try:
                self._tray_auth_action.triggered.disconnect()
            except TypeError:
                pass
            if email:
                self._tray_acct_action.setText(f"ChatGPT: {email}")
                self._tray_acct_action.setVisible(True)
                self._tray_auth_action.setText("Sign out")
                self._tray_auth_action.triggered.connect(self._sign_out)
            else:
                self._tray_acct_action.setVisible(False)
                self._tray_auth_action.setText("Sign in with ChatGPT")
                self._tray_auth_action.triggered.connect(self._start_login)

        def _open_settings(self) -> None:
            if self._settings is None:
                dlg = SettingsDialog(
                    email=self._account_email(), model=self._client.model,
                    active_provider=self._client.active_provider, dark=self._dark,
                    orb_color=env("OPENDIVE_ORB_COLOR", "purple").lower(),
                    speak_replies=self._speak_replies,
                    listen_on_start=env_bool("OPENDIVE_VOICE_LISTEN", False),
                    barge_in=self._barge_in,
                    safety_level=self._safety_level,
                    safety_session_only=self._safety_session_only,
                )
                dlg.setWindowIcon(icon)
                dlg.chatgpt_login_requested.connect(self._start_login)
                dlg.chatgpt_use_requested.connect(self._use_chatgpt_provider)
                dlg.chatgpt_logout_requested.connect(self._sign_out)
                dlg.claude_cli_saved.connect(self._save_claude_cli_provider)
                dlg.provider_api_saved.connect(self._save_preset_api_provider)
                dlg.local_provider_saved.connect(self._save_local_provider)
                dlg.api_key_saved.connect(self._save_api_provider)
                dlg.dark_mode_toggled.connect(self._set_dark_mode)
                dlg.orb_color_changed.connect(self._set_orb_color)
                dlg.speak_replies_toggled.connect(self._set_speak_replies)
                dlg.listen_on_start_toggled.connect(
                    lambda on: self._save({"OPENDIVE_VOICE_LISTEN": "1" if on else "0"}))
                dlg.barge_in_toggled.connect(self._set_barge_in)
                dlg.safety_level_changed.connect(self._set_safety_level)
                dlg.finished.connect(self._settings_closed)
                self._settings = dlg
                self._refresh_account()
            if self._settings.isMinimized():
                self._settings.showNormal()
            self._settings.show()
            self._settings.raise_()
            self._settings.activateWindow()

        def _settings_closed(self) -> None:
            if self._settings is not None:
                self._settings.deleteLater()
                self._settings = None

        def _save(self, updates: dict[str, str], done=None) -> None:
            """Save settings. With ``done``, also switch to the new provider and show done() as the status."""
            problem = ""
            try:
                save_env(updates)
            except OSError as exc:
                log.warning("Could not save settings: %s", exc)
                problem = f"Settings not saved ({exc.strerror or exc}). They last until you quit."
                os.environ.update(updates)
            if done is not None:
                self._provider_chosen()
            if problem:
                self._show_notice(problem)
            elif done is not None:
                self._show_status(done())

        def _provider_chosen(self) -> None:
            if live_window is None:  # in live mode --model names the live model, which Settings does not cover
                self._client.forget_command_line()
            self._refresh_account()

        def _set_orb_color(self, name: str) -> None:
            name = set_orb_color(name)
            self._orb.refresh_colors()
            if self._settings is not None:
                self._settings.set_orb_color(name)
            self._save({"OPENDIVE_ORB_COLOR": name})

        def _set_speak_replies(self, on: bool) -> None:
            self._speak_replies = bool(on)
            if not on:
                self._speaker.stop()
            self._save({"OPENDIVE_SPEAK_REPLIES": "1" if on else "0"})

        def _set_barge_in(self, on: bool) -> None:
            self._barge_in = bool(on)
            self._save({"OPENDIVE_BARGE_IN": "1" if on else "0"})

        def _on_orb_safety_level(self, level: str) -> None:
            lvl = safety.normalize_level(level)
            if lvl == "unrestricted" and self._safety_level != "unrestricted":
                self._open_settings()
                if self._settings is not None:
                    self._settings.prompt_unrestricted()
                return
            self._set_safety_level(lvl, session_only=False)

        def _set_safety_level(self, level: str, session_only: bool = False) -> None:
            lvl = safety.normalize_level(level)
            self._safety_level = lvl
            self._safety_session_only = bool(session_only) if lvl == "unrestricted" else False
            self._agent.safety_level = lvl
            self._orb.set_safety_level(lvl)
            self._overlay.set_unrestricted(lvl == "unrestricted")
            if self._settings is not None:
                self._settings.set_safety_level(lvl, session_only=self._safety_session_only)
            if lvl == "unrestricted" and self._safety_session_only:
                self._save({"OPENDIVE_SAFETY_LEVEL": safety.DEFAULT_LEVEL})
                if not self._busy:
                    self._show_status("Unrestricted for this session (resets on restart)", auto_hide_ms=4000)
            else:
                self._save({"OPENDIVE_SAFETY_LEVEL": lvl})
                if not self._busy:
                    self._show_status(f"Safety: {safety.LEVEL_LABELS[lvl]}", auto_hide_ms=2600)

        def _use_chatgpt_provider(self) -> None:
            updates = {"OPENDIVE_PROVIDER": "chatgpt", "OPENDIVE_USE_API_KEY": "0", "OPENDIVE_USE_LOCAL": "0"}
            if self._client._is_custom_compat() or not self._client.uses_chatgpt or "/" in self._client.model:
                updates["OPENDIVE_MODEL"] = DEFAULT_MODEL
            self._save(updates, lambda: f"Switched to {self._client.provider_summary}.")

        def _save_claude_cli_provider(self, model_id: str) -> None:
            self._save({
                "OPENDIVE_PROVIDER": "claude_cli",
                "OPENDIVE_MODEL": model_id,
                "OPENDIVE_USE_API_KEY": "0",
                "OPENDIVE_USE_LOCAL": "0",
            }, lambda: f"Connected Claude subscription: {self._client.provider_summary}.")

        def _save_preset_api_provider(self, provider: str, api_key: str, model_id: str) -> None:
            key_var = {
                "claude": "ANTHROPIC_API_KEY",
                "gemini": "GEMINI_API_KEY",
                "grok": "XAI_API_KEY",
            }.get(provider, "OPENAI_API_KEY")
            self._save({
                key_var: api_key,
                "OPENDIVE_PROVIDER": provider,
                "OPENDIVE_MODEL": model_id,
                "OPENDIVE_USE_API_KEY": "1",
                "OPENDIVE_USE_LOCAL": "0",
            }, lambda: f"Connected {self._client.provider_summary}.")

        def _save_local_provider(self, base_url: str, model_id: str) -> None:
            self._save({
                "OPENDIVE_PROVIDER": "local",
                "OPENDIVE_API_BASE_URL": base_url,
                "OPENDIVE_MODEL": model_id,
                "OPENDIVE_USE_LOCAL": "1",
                "OPENDIVE_USE_API_KEY": "0",
            }, lambda: f"Connected local model: {self._client.provider_summary}.")

        def _save_api_provider(self, api_key: str, base_url: str, model_id: str) -> None:
            if not api_key:  # only allowed for a server on this computer, so keep the key saved for OpenAI
                self._save_local_provider(base_url, model_id)
                return
            self._save({
                "OPENDIVE_PROVIDER": "api",
                "OPENAI_API_KEY": api_key,
                "OPENDIVE_API_BASE_URL": base_url,
                "OPENDIVE_MODEL": model_id,
                "OPENDIVE_USE_API_KEY": "1",
                "OPENDIVE_USE_LOCAL": "0",
            }, lambda: f"Saved API provider: {self._client.provider_summary}.")

        def _set_dark_mode(self, dark: bool) -> None:
            self._dark = bool(dark)
            self._orb.set_dark_mode(self._dark)
            self._pill.set_dark_mode(self._dark)
            self._card.set_dark_mode(self._dark)
            if self._settings is not None:
                self._settings.set_dark_mode(self._dark)
            self._save({"OPENDIVE_THEME": "dark" if self._dark else "light"})

        def _set_state(self, state: str) -> None:
            self._orb.set_state(state)

        def _on_computer_use(self, active: bool) -> None:
            self._overlay.set_active(active)

        def _setup_tray(self) -> None:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                self._tray = None
                return
            tray = QSystemTrayIcon(icon, app)
            tray.setToolTip("OpenDive")
            menu = QMenu()
            menu.addAction("Show orb", self._show_orb)
            menu.addAction("Quick chat bar", lambda: self._orb.toggle_chat(True))
            menu.addAction("Settings…", self._open_settings)
            menu.addSeparator()
            self._tray_acct_action = menu.addAction("")
            self._tray_acct_action.setEnabled(False)
            self._tray_acct_action.setVisible(False)
            self._tray_auth_action = menu.addAction("Sign in with ChatGPT", self._start_login)
            menu.addSeparator()
            menu.addAction("Quit OpenDive", self.shutdown)
            tray.setContextMenu(menu)
            tray.activated.connect(
                lambda r: self._show_orb()
                if r in {QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick}
                else None
            )
            tray.show()
            self._tray = tray
            self._tray_menu = menu

        def _show_orb(self) -> None:
            self._orb.show()
            self._orb.raise_()

        def _setup_show_event(self) -> None:
            self._show_event = _create_show_event()
            self._show_notifier = None
            if self._show_event:
                from PyQt6.QtCore import QWinEventNotifier

                self._show_notifier = QWinEventNotifier(self._show_event, self)
                self._show_notifier.activated.connect(self._launched_again)

        def _launched_again(self, *_args) -> None:
            self._show_orb()
            if not self._busy:
                self._show_status("Already running, right here", auto_hide_ms=3000)

        def _setup_hotkeys(self) -> None:
            self._listener = None
            try:
                hotkey = hotkeys.Hotkey(env("OPENDIVE_HOTKEY", "ctrl+shift+space"), self.sig_toggle_chat.emit)

                def on_press(k):
                    n = hotkeys.key_name(k)
                    if n == "esc":
                        if self._busy or self._transcribing or self._orb.state in {FloatingOrb.LISTENING, FloatingOrb.SPEAKING}:
                            self._abort.set()
                        self.sig_escape.emit()
                    elif n:
                        hotkey.press(n)

                def on_release(k):
                    n = hotkeys.key_name(k)
                    if n:
                        hotkey.release(n)

                self._listener = hotkeys.listen(on_press, on_release)
            except Exception as exc:
                log.warning("Global hotkeys unavailable: %s", exc)

        def _set_hands_free(self, enabled: bool) -> None:
            if not enabled:
                self._discard_voice()
            error = ""
            try:
                ok = self._voice.set_hands_free(enabled and not self._orb.muted)
                if enabled and not ok:
                    error = "Unmute first" if self._orb.muted else "Microphone unavailable"
            except Exception as exc:
                ok = False
                error = f"Mic error: {exc}"
            self._orb.set_hands_free(ok)
            if error or not self._busy:  # a running task keeps its own status
                self._show_status(error or ("Listening…" if ok else ""), auto_hide_ms=5500 if error else 1600)

        def _check_microphone(self) -> None:
            if self._voice.check():
                return
            self._orb.set_hands_free(False)
            if self._orb.state == FloatingOrb.LISTENING:
                self._set_state(FloatingOrb.IDLE)
            self._show_notice("Microphone disconnected")

        def _on_muted(self, muted: bool) -> None:
            if muted:
                self._discard_voice()
                self._speaker.stop()
                self._voice.set_hands_free(False)
                self._orb.set_hands_free(False)

        def _on_speech_barge_in(self) -> None:
            if self._busy or self._transcribing or self._orb.muted or not self._orb.hands_free:
                return
            self._speaker.stop()
            self._set_state(FloatingOrb.LISTENING)
            self._show_status("Listening…")

        def _start_ptt(self) -> None:
            if self._orb.muted or self._busy or self._transcribing:
                return
            self._speaker.stop()
            try:
                if not self._voice.start_ptt():
                    self._show_status("Microphone unavailable", auto_hide_ms=4500)
                    return
            except Exception as exc:
                self._show_status(f"Mic error: {exc}", auto_hide_ms=5500)
                return
            self._set_state(FloatingOrb.LISTENING)
            self._show_status("Listening…")

        def _stop_ptt(self) -> None:
            wav = self._voice.stop_ptt()
            if wav:
                self._begin_transcription(wav)
            elif not self._busy and not self._transcribing and self._orb.state == FloatingOrb.LISTENING:
                self._set_state(FloatingOrb.IDLE)
                self._show_status("Hold while speaking, then release", auto_hide_ms=3000)

        def _on_voice_wav(self, wav: bytes) -> None:
            if self._orb.hands_free:
                self._begin_transcription(wav)

        def _begin_transcription(self, wav: bytes) -> None:
            if self._busy or self._orb.muted or self._transcribing:
                return
            self._transcribing = True
            self._voice_serial += 1
            self._voice.set_paused(True)
            self._set_state(FloatingOrb.THINKING)
            self._show_status("Transcribing…")
            serial = self._voice_serial
            self._voice_t0 = time.perf_counter()

            def decode():
                try:
                    text = transcribe_wav(wav)
                except Exception as exc:
                    self.sig_transcript.emit(serial, "", f"Voice error: {exc}")
                else:
                    self.sig_transcript.emit(serial, text, "")

            threading.Thread(target=decode, name="opendive-decode", daemon=True).start()

        def _finish_transcription(self, serial: int, text: str, error: str) -> None:
            if serial != self._voice_serial or not self._transcribing:
                return
            self._transcribing = False
            voice_t0 = self._voice_t0
            log.info("Voice: transcribed %d words in %.0f ms", len(text.split()), (time.perf_counter() - voice_t0) * 1000)
            if text:
                self._start_goal(text)
                self._goal_t0 = voice_t0
            else:
                self._voice.set_paused(False)
                self._set_state(FloatingOrb.IDLE)
                self._show_status(error or "Didn't catch that. Try again.", auto_hide_ms=4500)

        def _discard_voice(self) -> None:
            # Escape, mute or a typed command supersedes any unfinished voice request.
            self._voice_serial += 1
            self._transcribing = False
            self._voice.cancel_ptt()
            if not self._busy:
                self._voice.set_paused(False)
                self._set_state(FloatingOrb.IDLE)
                self._clear_status()

        def _start_goal(self, goal: str) -> None:
            if self._busy:
                self._orb.keep_draft(goal)
                self._show_status("Still working. Your text is kept in the bar.", auto_hide_ms=3500)
                return
            if self._transcribing or self._orb.state == FloatingOrb.LISTENING:
                self._discard_voice()
            self._busy = True
            self._goal_t0 = time.perf_counter()
            self._abort.clear()
            self._card.hide()
            self._speaker.stop()
            self._voice.set_paused(True)
            self._set_state(FloatingOrb.THINKING)
            self._show_status("Thinking…")
            threading.Thread(
                target=self._run_worker, args=(goal,), name="opendive-agent", daemon=True
            ).start()

        def _run_worker(self, goal: str) -> None:
            self._declined = False

            def on_event(kind: str, val) -> None:
                if kind in {"status", "thinking"} and isinstance(val, str):
                    self.sig_status.emit(val)
                elif kind == "computer_use":
                    self.sig_cu.emit(bool(val))
                elif kind == "capture":
                    self.sig_capture.emit(val)
                elif kind == "timing":
                    log.info("Live input timing %s", val)
                elif kind == "cursor":
                    self.sig_cursor.emit(val[0], val[1])
                elif kind == "cursor_clear":
                    self.sig_cursor_clear.emit()

            try:
                report = self._agent.run(goal, should_abort=self._abort.is_set, on_event=on_event)
            finally:
                if hasattr(self._agent.capture, "close"):
                    self._agent.capture.close()
            question = report.status == "ask" and not self._declined
            self.sig_reply.emit(report.reply, report.ok, question)

        def _confirm(self, reason: str, summary: str) -> bool | str:
            req: dict[str, object] = {"reason": reason, "summary": summary, "event": threading.Event(), "ok": False}
            self.sig_approval.emit(req)
            while not req["event"].wait(0.05):
                if self._abort.is_set():
                    return False
            self._declined = not req["ok"]
            if self._abort.is_set() or not req["ok"]:
                return False
            return req["ok"]

        @pyqtSlot(object)
        def _show_approval(self, req: dict) -> None:
            self._orb.set_attention(True)
            try:
                allow_task = not str(req["reason"]).startswith("Allow live capture")
                req["ok"] = _approval_box(req["reason"], req["summary"], self._abort, allow_task=allow_task)
            finally:
                self._orb.set_attention(False)
                req["event"].set()

        def _on_capture(self, title: str) -> None:
            self._pill.set_text(f"Live capture - Esc to stop - {title}" if title else "", self._orb)

        def _clear_status(self) -> None:
            self._orb.set_status_text("")

        def _show_status(self, text: str, *, auto_hide_ms: int = 0) -> None:
            self._hide_timer.stop()
            self._orb.set_status_text(text)
            if auto_hide_ms > 0 and text:
                self._hide_timer.start(auto_hide_ms)

        def _show_notice(self, text: str) -> None:
            self._show_status(text, auto_hide_ms=8000)

        def _on_speech_done(self) -> None:
            if not self._busy and not self._transcribing:
                self._voice.set_paused(False)
                self._set_state(FloatingOrb.IDLE)

        def _on_reply(self, text: str, ok: bool, question: bool = False) -> None:
            log.info("Request finished in %.0f ms (from end of speech for voice)",
                     (time.perf_counter() - self._goal_t0) * 1000)
            self._busy = False
            self._on_computer_use(False)
            self._cursor.clear()
            will_speak = (ok or question) and self._speak_replies and not self._orb.muted and not self._abort.is_set()
            if not will_speak:
                self._voice.set_paused(False)
                self._set_state(FloatingOrb.IDLE)
            self._show_status(text, auto_hide_ms=max(3500, min(9000, 2200 + 35 * len(text))))
            if not self._orb.fits_pill(text):
                self._card.show_reply(text, self._orb)
            self._orb.flash_done(ok and not self._abort.is_set())
            if will_speak:
                self._set_state(FloatingOrb.SPEAKING)
                if self._barge_in:
                    self._voice.set_paused(False)
                self._speaker.speak(text, on_done=self.sig_speech_done.emit)

        def _on_global_escape(self) -> None:
            # Only cancel when OpenDive is actively doing something; ignore Esc meant for other apps.
            active = (
                self._busy
                or self._transcribing
                or self._orb.state in {FloatingOrb.LISTENING, FloatingOrb.SPEAKING}
            )
            if active:
                self._cancel()
            elif self._orb._chat_open:
                self._orb.toggle_chat(False)
            else:
                self._card.hide()

        def _cancel(self) -> None:
            self._abort.set()
            self._client.abort_active()
            self._discard_voice()
            self._speaker.stop()
            self._on_computer_use(False)
            self._cursor.clear()
            self._show_status("Stopped", auto_hide_ms=1400)

        def _start_login(self) -> None:
            if self._logging_in:
                self._show_status("ChatGPT sign-in is already in progress…", auto_hide_ms=2500)
                return
            self._logging_in = True
            self._show_status("Opening browser for ChatGPT sign-in…")

            def _do():
                try:
                    auth.login()
                    updates = {"OPENDIVE_PROVIDER": "chatgpt", "OPENDIVE_USE_API_KEY": "0", "OPENDIVE_USE_LOCAL": "0"}
                    if self._client._is_custom_compat() or not self._client.uses_chatgpt or "/" in self._client.model:
                        updates["OPENDIVE_MODEL"] = DEFAULT_MODEL
                    save_env(updates)
                    email = auth.account_email() or "ChatGPT"
                    self.sig_login_result.emit(True, f"Signed in as {email} — ChatGPT is active.")
                except Exception as exc:
                    log.exception("ChatGPT sign-in failed")
                    self.sig_login_result.emit(False, f"Sign-in failed: {exc}")

            threading.Thread(target=_do, name="opendive-login", daemon=True).start()

        def _on_login_result(self, ok: bool, message: str) -> None:
            self._logging_in = False
            if ok:
                self._provider_chosen()
            else:
                self._refresh_account()
            self._show_status(message, auto_hide_ms=3500)
            if self._settings is not None:
                self._settings.on_login_result(ok, message, self._account_email())

        def _sign_out(self) -> None:
            auth.sign_out()
            self._refresh_account()
            self._show_status("Signed out of ChatGPT.", auto_hide_ms=3000)

        def shutdown(self) -> None:
            # Set abort before app.exit so any open modal approval dialog exits instead of deadlocking.
            self._abort.set()
            self._client.abort_active()
            app.exit(0)

        def cleanup(self) -> None:
            self._abort.set()
            self._client.abort_active()
            self._voice_serial += 1
            self._speaker.stop()
            self._mic_timer.stop()
            self._voice.close()
            if self._listener is not None:
                self._listener.stop()
            if self._show_notifier is not None:
                self._show_notifier.setEnabled(False)
                _event_api().CloseHandle(self._show_event)
                self._show_notifier = None
            self._overlay.close()
            self._cursor.close()
            self._pill.hide()
            self._card.hide()
            if self._settings is not None:
                self._settings.hide()
            self._orb.hide()
            if self._tray is not None:
                self._tray.hide()
            nonlocal mutex
            _release_single_instance_mutex(mutex)
            mutex = None

    controller = DesktopController()
    app.aboutToQuit.connect(controller.cleanup)

    def report_uncaught(exc_type, exc, tb) -> None:
        _log_uncaught(exc_type, exc, tb)
        controller.sig_notice.emit("Something went wrong. The log has the details.")

    sys.excepthook = report_uncaught
    try:
        return app.exec()
    finally:
        sys.excepthook, threading.excepthook = previous_hooks
        _release_single_instance_mutex(mutex)
        mutex = None


def _configure_logging() -> None:
    root_logger = logging.getLogger()
    if root_logger.handlers:
        return
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    for log_dir in (ROOT / "logs", user_data_dir() / "logs"):
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            handlers.append(
                RotatingFileHandler(log_dir / "opendive.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
            )
            break
        except OSError:
            continue
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDive — voice-first Skydive-speed Windows computer use")
    parser.add_argument("goal", nargs="*", help="Run a one-shot task in CLI mode")
    parser.add_argument("--model", default=None, help=f"Override model (default: {DEFAULT_MODEL})")
    parser.add_argument("--base-url", default=None,
                        help="Override OpenAI-compatible or local server base URL (e.g. http://localhost:11434/v1)")
    parser.add_argument("--live-window", metavar="TITLE",
                        help="Opt into OpenAI Realtime for one exact Windows test window title (API key required)")
    parser.add_argument("--safety-level", choices=safety.LEVELS, default=None,
                        help=f"Safety restriction level: {', '.join(safety.LEVELS)} (default: {safety.DEFAULT_LEVEL})")
    parser.add_argument("--login", action="store_true", help="Sign in with ChatGPT subscription OAuth")
    parser.add_argument("--logout", action="store_true", help="Sign out and clear stored token")
    parser.add_argument("--background", action="store_true", help=argparse.SUPPRESS)  # kept for old shortcuts
    args = parser.parse_args(argv)

    _configure_logging()
    if args.logout:
        auth.sign_out()
        print("Signed out.")
        return 0
    if args.login:
        auth.login()
        print(f"Signed in as {auth.account_email() or 'ChatGPT'}.")
        return 0
    if args.goal:
        return _run_cli(
            " ".join(args.goal), model=args.model, base_url=args.base_url,
            live_window=args.live_window, safety_level=args.safety_level,
        )
    return _run_desktop(
        model=args.model, base_url=args.base_url, live_window=args.live_window, safety_level=args.safety_level,
    )


if __name__ == "__main__":
    raise SystemExit(main())
