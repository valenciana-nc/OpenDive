"""OpenDive entrypoint: voice-first desktop orb or one-shot CLI."""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from dataclasses import asdict

from opendive import DEFAULT_MODEL, ROOT, auth, env, env_bool, save_env
from opendive.agent import SkydiveAgent
from opendive.capture import ScreenCapture
from opendive.client import CodexClient
from opendive.voice import Speaker, VoiceListener, transcribe_wav, warm_up_voice
from opendive.win32_input import enable_dpi_awareness, setup_windows_app

log = logging.getLogger("opendive")
ICON_PATH = ROOT / "assets" / "opendive_logo.ico"


def _cli_confirm(reason: str, summary: str) -> bool:
    if not sys.stdin.isatty():
        return False
    ans = input(f"[Confirm] {reason}\nActions: {summary}\nAllow? [y/N] ")
    return ans.strip().lower() in {"y", "yes"}


def _approval_box(reason: str, summary: str, abort: threading.Event) -> bool:
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import QMessageBox

    if abort.is_set():
        return False
    box = QMessageBox()
    box.setWindowTitle("Allow OpenDive action")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(f"{reason}\n\n{summary}")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    timer = QTimer(box)
    timer.timeout.connect(lambda: box.reject() if abort.is_set() else None)
    timer.start(50)
    try:
        return box.exec() == QMessageBox.StandardButton.Yes and not abort.is_set()
    finally:
        timer.stop()


def _run_cli(goal: str, *, model: str | None, live_window: str | None = None) -> int:
    enable_dpi_awareness()
    abort = threading.Event()
    app = pill = listener = None

    def approve_live(reason, summary):
        nonlocal app, pill, listener
        if not sys.stdin.isatty():
            return False
        if app is None:
            from pynput import keyboard
            from PyQt6.QtWidgets import QApplication
            from opendive.ui import StatusPill

            app = QApplication.instance() or QApplication([])
            app.setQuitOnLastWindowClosed(False)
            pill = StatusPill()
            pill.move(20, 20)
            listener = keyboard.Listener(on_press=lambda key: abort.set() if key == keyboard.Key.esc else None)
            listener.start()
        return _approval_box(reason, summary, abort)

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

    agent = SkydiveAgent(
        client=CodexClient(model=model),
        capture=ScreenCapture(max_edge=int(env("OPENDIVE_MAX_EDGE", "1280"))),
        confirm=approve_live if live_window is not None else _cli_confirm,
        live_window=live_window,
        max_steps=int(env("OPENDIVE_MAX_STEPS", "25")),
        timeout_s=float(env("OPENDIVE_TIMEOUT_SEC", "180")),
    )
    try:
        report = agent.run(goal, should_abort=should_abort, on_event=on_event)
        print(json.dumps(asdict(report), ensure_ascii=True))
        return 0 if report.ok else 1
    except KeyboardInterrupt:
        abort.set()
        return 130
    finally:
        if listener is not None:
            listener.stop()
        if pill is not None:
            pill.close()


def _run_desktop(model: str | None, *, background: bool = False, live_window: str | None = None) -> int:
    enable_dpi_awareness()
    if live_window is None:
        setup_windows_app(ROOT, ICON_PATH)
    from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
    from PyQt6.QtGui import QIcon
    from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
    from opendive.ui import ComputerUseOverlay, FloatingOrb, GhostCursor, OpenDiveWindow, ProviderDialog, StatusPill

    app = QApplication(sys.argv)
    app.setApplicationName("OpenDive")
    app.setApplicationDisplayName("OpenDive")
    app.setQuitOnLastWindowClosed(False)
    icon = QIcon(str(ICON_PATH)) if ICON_PATH.exists() else QIcon()
    app.setWindowIcon(icon)

    class DesktopController(QObject):
        sig_state = pyqtSignal(str)
        sig_status = pyqtSignal(str)
        sig_reply = pyqtSignal(str, bool)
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
        sig_account = pyqtSignal()
        sig_login_result = pyqtSignal(bool, str)

        def __init__(self) -> None:
            super().__init__()
            self._abort = threading.Event()
            self._busy = False
            self._restore_window = False
            self._provider_dialog: ProviderDialog | None = None
            self._speaker = Speaker()
            self._speak_replies = env_bool("OPENDIVE_SPEAK_REPLIES", False)
            self._dark = env("OPENDIVE_THEME", "light").lower() == "dark"
            self._client = CodexClient(model=model)
            self._window = OpenDiveWindow(model_name=self._client.model, dark=self._dark)
            self._window.setWindowIcon(icon)
            self._orb = FloatingOrb(account_label=self._account_email, dark=self._dark)
            self._pill = StatusPill(dark=self._dark)
            self._overlay = ComputerUseOverlay(app)
            self._cursor = GhostCursor(app)
            self._hide_timer = QTimer(self)
            self._hide_timer.setSingleShot(True)
            self._hide_timer.timeout.connect(self._clear_status)
            self._agent = SkydiveAgent(
                client=self._client,
                capture=ScreenCapture(max_edge=int(env("OPENDIVE_MAX_EDGE", "1280"))),
                confirm=self._confirm,
                live_window=live_window,
                max_steps=int(env("OPENDIVE_MAX_STEPS", "25")),
                timeout_s=float(env("OPENDIVE_TIMEOUT_SEC", "180")),
            )
            self._transcribing = False
            self._voice_serial = 0
            self._voice_t0 = self._goal_t0 = time.perf_counter()
            self._voice = VoiceListener(self.sig_voice_audio.emit, on_speech_start=self.sig_voice_start.emit)
            threading.Thread(target=warm_up_voice, name="opendive-warmup", daemon=True).start()

            self.sig_state.connect(self._set_state)
            self.sig_status.connect(self._show_status)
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
            self.sig_escape.connect(self._cancel)
            self.sig_speech_done.connect(lambda: self._set_state(FloatingOrb.IDLE) if not self._busy and not self._transcribing else None)
            self.sig_account.connect(self._refresh_account)
            self.sig_login_result.connect(self._on_login_result)

            self._window.goal_submitted.connect(self._start_goal)
            self._window.stop_requested.connect(self._cancel)
            self._window.hands_free_toggled.connect(self._set_hands_free)
            self._window.voice_hold_started.connect(self._start_ptt)
            self._window.voice_hold_finished.connect(self._stop_ptt)
            self._window.muted_toggled.connect(self._orb.set_muted)
            self._window.provider_requested.connect(self._open_provider_dialog)
            self._window.quick_chat_requested.connect(lambda: self._orb.toggle_chat(True))
            self._window.dark_mode_toggled.connect(self._set_dark_mode)

            self._orb.open_app_requested.connect(self._show_window)
            self._orb.stop_requested.connect(self._cancel)
            self._orb.chat_submitted.connect(self._start_goal)
            self._orb.voice_hold_started.connect(self._start_ptt)
            self._orb.voice_hold_finished.connect(self._stop_ptt)
            self._orb.hands_free_toggled.connect(self._set_hands_free)
            self._orb.muted_changed.connect(self._on_muted)
            self._orb.dark_mode_toggled.connect(self._set_dark_mode)
            self._orb.login_requested.connect(self._start_login)
            self._orb.logout_requested.connect(self._sign_out)
            self._orb.quit_requested.connect(self.shutdown)
            self._orb.moved.connect(lambda: self._pill.reanchor(self._orb) if self._pill.isVisible() else None)

            screen = app.primaryScreen()
            if screen:
                g = screen.availableGeometry()
                self._orb.move(g.center().x() - self._orb.width() // 2, g.top() + 12)
            self._refresh_account()
            self._orb.show()
            if not background:
                self._show_window()
            self._setup_tray()
            self._setup_hotkeys()
            if env_bool("OPENDIVE_VOICE_LISTEN", False) and self._voice.available():
                self._set_hands_free(True)
            if not auth.is_signed_in() and not self._client._use_api_key:
                self._show_status("Add a provider for screen tasks", auto_hide_ms=3500)

        def _account_email(self) -> str | None:
            return (auth.account_email() or "ChatGPT") if auth.is_signed_in() else None

        def _refresh_account(self) -> None:
            self._client.reload()
            email = self._account_email()
            tip = (f"Active: {self._client.provider_summary}"
                   + (f" ({email})" if email and not self._client._use_api_key else ""))
            self._window.set_provider_summary(
                self._client.provider_summary, tip, connected=bool(email or self._client._use_api_key)
            )
            if self._provider_dialog is not None:
                self._provider_dialog.set_chatgpt_account(email)

        def _open_provider_dialog(self) -> None:
            dlg = ProviderDialog(
                email=self._account_email(), model=self._client.model, dark=self._dark, parent=self._window
            )
            self._provider_dialog = dlg
            dlg.chatgpt_login_requested.connect(self._start_login)
            dlg.chatgpt_use_requested.connect(self._use_chatgpt_provider)
            dlg.chatgpt_logout_requested.connect(self._sign_out)
            dlg.api_key_saved.connect(self._save_api_provider)
            try:
                dlg.exec()
            finally:
                self._provider_dialog = None
                dlg.deleteLater()

        def _use_chatgpt_provider(self) -> None:
            save_env({"OPENDIVE_USE_API_KEY": "0"})
            self._refresh_account()
            self._show_status(f"Switched to {self._client.provider_summary}.")

        def _save_api_provider(self, api_key: str, base_url: str, model_id: str) -> None:
            save_env({
                "OPENAI_API_KEY": api_key,
                "OPENDIVE_API_BASE_URL": base_url,
                "OPENDIVE_MODEL": model_id,
                "OPENDIVE_USE_API_KEY": "1",
            })
            self._refresh_account()
            self._show_status(f"Saved API provider: {self._client.provider_summary}.")

        def _show_window(self) -> None:
            if self._window.isMinimized():
                self._window.showNormal()
            self._window.show()
            self._window.raise_()
            self._window.activateWindow()

        def _set_dark_mode(self, dark: bool) -> None:
            self._dark = bool(dark)
            self._window.set_dark_mode(self._dark)
            self._orb.set_dark_mode(self._dark)
            self._pill.set_dark_mode(self._dark)
            if self._provider_dialog is not None:
                self._provider_dialog.set_dark_mode(self._dark)
            save_env({"OPENDIVE_THEME": "dark" if self._dark else "light"})

        def _set_state(self, state: str) -> None:
            self._orb.set_state(state)
            self._window.set_state(state)

        def _on_computer_use(self, active: bool) -> None:
            self._overlay.set_active(active)
            if active and self._window.isVisible():
                self._restore_window = True
                self._window.hide()
            elif not active and self._restore_window:
                self._restore_window = False
                self._show_window()

        def _setup_tray(self) -> None:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                self._tray = None
                return
            tray = QSystemTrayIcon(icon, app)
            tray.setToolTip("OpenDive")
            menu = QMenu()
            menu.addAction("Open OpenDive", self._show_window)
            menu.addAction("Quick chat bar", lambda: self._orb.toggle_chat(True))
            menu.addAction("Sign in with ChatGPT", self._start_login)
            menu.addSeparator()
            menu.addAction("Quit OpenDive", self.shutdown)
            tray.setContextMenu(menu)
            tray.activated.connect(
                lambda r: self._show_window()
                if r in {QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick}
                else None
            )
            tray.show()
            self._tray = tray

        def _setup_hotkeys(self) -> None:
            self._listener = None
            try:
                from pynput import keyboard
                hotkey = {p.strip().lower() for p in env("OPENDIVE_HOTKEY", "ctrl+shift+space").split("+") if p.strip()}
                pressed: set[str] = set()
                aliases = {"ctrl_l": "ctrl", "ctrl_r": "ctrl", "shift_l": "shift", "shift_r": "shift",
                           "alt_l": "alt", "alt_r": "alt", " ": "space"}

                def kname(k):
                    raw = getattr(k, "char", None) or getattr(k, "name", None)
                    return aliases.get(raw.lower(), raw.lower()) if isinstance(raw, str) and raw else None

                def on_press(k):
                    n = kname(k)
                    if n == "esc":
                        self._abort.set()
                        self.sig_escape.emit()
                    elif n:
                        pressed.add(n)
                        if hotkey <= pressed:
                            self.sig_toggle_chat.emit()

                def on_release(k):
                    n = kname(k)
                    if n:
                        pressed.discard(n)

                self._listener = keyboard.Listener(on_press=on_press, on_release=on_release)
                self._listener.start()
            except Exception as exc:
                log.warning("Global hotkeys unavailable: %s", exc)

        def _set_hands_free(self, enabled: bool) -> None:
            if not enabled:
                if self._busy:
                    self._cancel()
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
            self._window.set_hands_free(ok)
            self._show_status(error or ("Listening…" if ok else ""), auto_hide_ms=5500 if error else 1600)

        def _on_muted(self, muted: bool) -> None:
            self._window.set_muted(muted)
            if muted:
                self._discard_voice()
                self._speaker.stop()
                self._voice.set_hands_free(False)
                self._orb.set_hands_free(False)
                self._window.set_hands_free(False)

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
            log.info("Voice: transcribed in %.0f ms -> %r", (time.perf_counter() - voice_t0) * 1000, text)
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
                self._show_status("Already working — press Esc to stop.", auto_hide_ms=2500)
                return
            if self._transcribing or self._orb.state == FloatingOrb.LISTENING:
                self._discard_voice()
            self._busy = True
            self._goal_t0 = time.perf_counter()
            self._abort.clear()
            self._speaker.stop()
            self._voice.set_paused(True)
            self._window.add_message("user", goal)
            self._set_state(FloatingOrb.THINKING)
            self._show_status("Thinking…")
            threading.Thread(
                target=self._run_worker, args=(goal, self._window.chat_id), name="opendive-agent", daemon=True
            ).start()

        def _run_worker(self, goal: str, chat_id: int) -> None:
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

            report = self._agent.run(goal, chat_id=chat_id, should_abort=self._abort.is_set, on_event=on_event)
            self.sig_reply.emit(report.reply, report.ok)

        def _confirm(self, reason: str, summary: str) -> bool:
            req = {"reason": reason, "summary": summary, "event": threading.Event(), "ok": False}
            self.sig_approval.emit(req)
            while not req["event"].wait(0.05):
                if self._abort.is_set():
                    return False
            return bool(req["ok"]) and not self._abort.is_set()

        @pyqtSlot(object)
        def _show_approval(self, req: dict) -> None:
            self._orb.set_attention(True)
            try:
                req["ok"] = _approval_box(req["reason"], req["summary"], self._abort)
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
            self._window.set_state(self._orb.state, text)
            if auto_hide_ms > 0 and text:
                self._hide_timer.start(auto_hide_ms)

        def _on_reply(self, text: str, ok: bool) -> None:
            log.info("Request finished in %.0f ms (from end of speech for voice)",
                     (time.perf_counter() - self._goal_t0) * 1000)
            self._busy = False
            self._on_computer_use(False)
            self._cursor.clear()
            self._voice.set_paused(False)
            self._window.add_message("assistant", text)
            self._set_state(FloatingOrb.IDLE)
            self._show_status(text, auto_hide_ms=max(3500, min(9000, 2200 + 35 * len(text))))
            self._orb.flash_done(ok and not self._abort.is_set())
            if ok and self._speak_replies and not self._orb.muted and not self._abort.is_set():
                self._set_state(FloatingOrb.SPEAKING)
                self._speaker.speak(text, on_done=self.sig_speech_done.emit)

        def _cancel(self) -> None:
            self._abort.set()
            self._discard_voice()
            self._speaker.stop()
            self._on_computer_use(False)
            self._cursor.clear()
            self._show_status("Stopped", auto_hide_ms=1400)

        def _start_login(self) -> None:
            self._show_status("Opening browser for ChatGPT sign-in…")

            def _do():
                try:
                    auth.login()
                    save_env({"OPENDIVE_USE_API_KEY": "0"})
                    email = auth.account_email() or "ChatGPT"
                    self.sig_login_result.emit(True, f"Signed in as {email} — ChatGPT is active.")
                except Exception as exc:
                    log.exception("ChatGPT sign-in failed")
                    self.sig_login_result.emit(False, f"Sign-in failed: {exc}")

            threading.Thread(target=_do, name="opendive-login", daemon=True).start()

        def _on_login_result(self, ok: bool, message: str) -> None:
            self._refresh_account()
            self._show_status(message, auto_hide_ms=3500)
            if ok:
                self._show_window()
            if self._provider_dialog is not None:
                self._provider_dialog.on_login_result(ok, message, self._account_email())

        def _sign_out(self) -> None:
            auth.sign_out()
            self._refresh_account()
            self._show_status("Signed out of ChatGPT.", auto_hide_ms=3000)

        def shutdown(self) -> None:
            app.exit(0)

        def cleanup(self) -> None:
            self._abort.set()
            self._voice_serial += 1
            self._speaker.stop()
            self._voice.close()
            if self._listener is not None:
                self._listener.stop()
            self._overlay.close()
            self._cursor.close()
            self._pill.hide()
            self._window.hide()
            self._orb.hide()
            if self._tray is not None:
                self._tray.hide()

    controller = DesktopController()
    app.aboutToQuit.connect(controller.cleanup)
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenDive — voice-first Skydive-speed Windows computer use")
    parser.add_argument("goal", nargs="*", help="Run a one-shot task in CLI mode")
    parser.add_argument("--model", default=None, help=f"Override model (default: {DEFAULT_MODEL})")
    parser.add_argument("--live-window", metavar="TITLE",
                        help="Opt into OpenAI Realtime for one exact Windows test window title (API key required)")
    parser.add_argument("--login", action="store_true", help="Sign in with ChatGPT subscription OAuth")
    parser.add_argument("--logout", action="store_true", help="Sign out and clear stored token")
    parser.add_argument("--background", action="store_true", help="Start minimized to the floating orb and tray")
    args = parser.parse_args(argv)

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        log_dir = ROOT / "logs"
        log_dir.mkdir(exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / "opendive.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    if args.logout:
        auth.sign_out()
        print("Signed out.")
        return 0
    if args.login:
        auth.login()
        print(f"Signed in as {auth.account_email() or 'ChatGPT'}.")
        return 0
    if args.goal:
        return _run_cli(" ".join(args.goal), model=args.model, live_window=args.live_window)
    return _run_desktop(model=args.model, background=args.background, live_window=args.live_window)


if __name__ == "__main__":
    raise SystemExit(main())
