"""One regression test (or more) per bug from the December 2026 audit."""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QEvent, QRect, Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

import main
import opendive
from opendive import auth, hotkeys, lava, safety, voice, win32_input
from opendive.agent import RunReport, SkydiveAgent
from opendive.live import LiveRun
from opendive.realtime import RealtimeSession, Unavailable
from opendive.client import (
    CancelledError, ClientError, CodexClient, UnreadableReply, _parse_step, claude_command,
)
from opendive.ui import ComputerUseOverlay, GhostCursor, SettingsDialog
from tests.test_opendive import _FakeCapture, _FakeDriver

DONE = {"kind": "done", "say": "ok", "actions": []}


def act(*actions, say=""):
    return {"kind": "act", "say": say, "actions": list(actions)}


def make_agent(*decisions, driver=None, confirm=None, **options):
    """An agent with scripted model replies and a recording driver."""
    client = MagicMock()
    client.decide.side_effect = list(decisions)
    return SkydiveAgent(client=client, capture=_FakeCapture(), driver=driver or _FakeDriver(), confirm=confirm, **options)


@pytest.mark.parametrize("command", [
    'python -c "import os"', "node -e 1", "regsvr32 /s x.dll", "conhost cmd /c dir", "forfiles /c calc", "powershell_ise",
    "curl -o a.exe http://x", "taskkill /im x", "winget install x", "ssh host", "CMD.EXE", "cmd/c calc", "powershell.",
    "chrome --load-extension=C:/x", "notepad C:/secret.txt", "http://[broken",
])
def test_01_programs_that_can_run_code_need_approval(command):
    assert safety.check_action({"kind": "open", "text": command, "label": "Open calculator"}, level="balanced")


@pytest.mark.parametrize("command", [
    "notepad", "calc", "Spotify", "chrome https://example.com/?a=1&b=2", "visual studio code", "https://example.com",
    "ms-settings:display",
])
def test_01_ordinary_apps_and_pages_still_open_directly(command):
    assert safety.check_action({"kind": "open", "text": command}) == ""


ENTER = {"kind": "key", "keys": ["enter"]}
RUN_BOX = {"kind": "key", "keys": ["win", "r"]}


@pytest.mark.parametrize("title,process", [
    ("Ubuntu", "windowsterminal.exe"), ("MINGW64:/c/Users/me", "mintty.exe"), ("npm run dev", "conhost.exe"),
    ("me@pc: ~", "windowsterminal.exe"), ("main.py - Visual Studio Code", "code.exe"), ("pwsh", ""),
])
def test_02_enter_needs_approval_in_every_terminal(title, process):
    assert safety.check_action({"kind": "type", "text": "dir\n"}, title, process, level="balanced")
    assert safety.check_action(ENTER, title, process, level="balanced")
    assert not safety.check_action({"kind": "type", "text": "dir"}, title, process, level="balanced")


def test_02_run_box_and_search_are_judged_by_what_was_typed():
    def batch(text, opener=RUN_BOX):
        return safety.check_batch([opener, {"kind": "type", "text": text}, ENTER], "Notepad", "notepad.exe")

    assert batch("powershell -c Get-Date") and batch("cmd") and batch("command prompt", {"kind": "key", "keys": ["win"]})
    assert safety.check_batch([RUN_BOX, {"kind": "type", "text": "pwsh\n"}])
    assert not batch("notepad") and not batch("Spotify", {"kind": "key", "keys": ["win"]})
    # Editing keys make the text unknown, so it cannot be used to hide a command.
    assert safety.check_batch([RUN_BOX, {"kind": "type", "text": "cmdx"}, {"kind": "key", "keys": ["backspace"]}, ENTER])
    # Enter in a Run box that was already open, with unknown text.
    assert safety.check_action(ENTER, "Run", "explorer.exe", "#32770")


def test_02_run_box_text_is_followed_across_model_turns():
    asked = []
    agent = make_agent(act(RUN_BOX), act({"kind": "type", "text": "powershell"}), act(ENTER), DONE,
                       confirm=lambda reason, summary: asked.append(reason))
    assert agent.run("open something").status == "ask"
    assert len(asked) == 1 and "powershell" in asked[0]


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_02_process_name_reads_the_real_program():
    assert win32_input.process_name(os.getpid()).startswith("python")
    assert win32_input.process_name(0) == ""


@pytest.mark.parametrize("label", [
    "Send", "Place order", "Confirm order", "Post", "Tweet", "Share", "Checkout", "Complete payment", "Accept",
    "Empty Recycle Bin", "Shut down", "Restart", "Reply", "Sign", "Unsubscribe", "Clicking Send", "Deleting file",
])
def test_03_buttons_that_commit_need_approval(label):
    assert safety.check_action({"kind": "click", "label": label})


@pytest.mark.parametrize("action", [
    {"kind": "click", "label": "Sign in"}, {"kind": "click", "label": "Submit search"}, {"kind": "click", "label": "Next tab"},
    {"kind": "wait", "label": "Waiting for the payment page"}, {"kind": "open", "text": "https://x.com", "label": "Open post"},
    {"kind": "type", "text": "hello", "label": "Reply text"},
])
def test_03_harmless_steps_do_not_ask(action):
    assert safety.check_action(action, "Notepad", "notepad.exe") == ""


def test_03_enter_that_sends_a_message_needs_approval():
    text = {"kind": "type", "text": "see you\n"}
    assert safety.check_action(text, "general", "slack.exe")
    assert safety.check_action(ENTER, "WhatsApp - Google Chrome", "chrome.exe")
    assert safety.check_action(dict(text, label="Send message"), "Notes", "notepad.exe")
    assert safety.check_action(text, "Untitled - Notepad", "notepad.exe") == ""


def test_03_unlabelled_click_is_judged_by_the_caption():
    asked = []
    agent = make_agent(act({"kind": "click", "x": 5, "y": 5}, say="Placing order"),
                       confirm=lambda reason, summary: asked.append(reason))
    assert agent.run("buy it").status == "ask" and asked


def test_04_approval_shows_the_real_command_not_only_the_label():
    seen = []
    driver = _FakeDriver()
    driver.title, driver.identity = "Windows PowerShell", ("windowsterminal.exe", "")
    agent = make_agent(act({"kind": "type", "text": "Remove-Item C:/work -Recurse\n", "label": "List files"}), driver=driver,
                       confirm=lambda reason, summary: seen.append(summary))
    assert agent.run("tidy up").status == "ask"
    assert "Remove-Item C:/work -Recurse" in seen[0] and "windowsterminal.exe" in seen[0]
    assert 'the AI calls this "List files"' in seen[0]


def test_04_every_risky_step_in_a_batch_is_listed():
    seen = []
    agent = make_agent(act({"kind": "open", "text": "python x.py", "label": "a"}, {"kind": "click", "x": 1, "y": 1, "label": "Pay"}),
                       confirm=lambda reason, summary: seen.append((reason, summary)))
    agent.run("go")
    reason, summary = seen[0]
    assert "python" in reason and "Pay" in reason and "python x.py" in summary


def test_04_hidden_characters_and_long_text_are_visible():
    text = safety.describe({"kind": "type", "text": "safe\u202eevil\n" + "x" * 5000 + "END"})
    assert "\u202e" not in text and "\u23ce" in text and "more characters" in text and "END" in text


def test_04_an_approved_step_is_not_asked_about_twice():
    asked = []
    agent = make_agent(act({"kind": "open", "text": "notepad"}, {"kind": "key", "keys": ["delete"]}), DONE,
                       confirm=lambda reason, summary: asked.append(reason) or True, safety_level="balanced")
    assert agent.run("go").ok and len(asked) == 1


@pytest.mark.parametrize("step", [
    {"kind": "key", "keys": ["tab"]}, {"kind": "type", "text": "abc"}, {"kind": "open", "text": "notepad"},
])
def test_05_moving_the_mouse_stops_keyboard_steps(step):
    driver = _FakeDriver()
    agent = make_agent(act(step, step), DONE, driver=driver)
    for name in ("press_keys", "type_text", "launch"):
        setattr(driver, name, lambda *_a: setattr(driver, "moved", True) or driver.calls.append("step"))
    report = agent.run("go")
    assert report.status == "cancelled" and "mouse" in report.reply and driver.calls.count("step") == 1


def test_05_moving_the_mouse_stops_the_agent_while_the_model_thinks():
    driver = _FakeDriver()
    agent = make_agent(driver=driver)
    replies = iter([act({"kind": "click", "x": 5, "y": 5})])

    def decide(*_a, should_abort, **_k):
        for reply in replies:
            return reply
        driver.moved = True
        assert should_abort()
        raise CancelledError("Stopped by user.")

    agent.client.decide.side_effect = decide
    report = agent.run("go")
    assert report.status == "cancelled" and "mouse" in report.reply


def test_05_moving_the_mouse_before_control_starts_is_fine():
    driver = _FakeDriver()
    driver.moved = True
    assert make_agent({"kind": "answer", "say": "4", "actions": []}, driver=driver).run("2+2?").ok


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_06_every_event_opendive_sends_is_marked(monkeypatch):
    sent = []
    monkeypatch.setattr(win32_input, "_send", lambda *events: sent.extend(events))
    win32_input.press_keys(["esc"])
    win32_input.type_text("a\n")
    win32_input.click(5, 5)
    marks = {e.union.ki.dwExtraInfo if e.type == 1 else e.union.mi.dwExtraInfo for e in sent}
    assert len(sent) >= 9 and marks == {win32_input.INPUT_TAG}


def test_06_listener_ignores_own_keys_but_not_the_users(monkeypatch):
    options = {}
    monkeypatch.setattr("pynput.keyboard.Listener", lambda **kw: options.update(kw) or MagicMock())
    hotkeys.listen(lambda key: None)
    passes = options["win32_event_filter"]
    assert passes(0, SimpleNamespace(dwExtraInfo=win32_input.INPUT_TAG)) is False
    assert passes(0, SimpleNamespace(dwExtraInfo=None)) and passes(0, SimpleNamespace(dwExtraInfo=7))


def test_06_the_users_escape_still_stops_a_task(desktop):
    from pynput import keyboard

    desktop.c._busy = True
    desktop.keys["press"](keyboard.Key.esc)
    assert desktop.c._abort.is_set()
    desktop.c._busy = False


def test_07_web_addresses_with_several_parameters_open(monkeypatch):
    opened = []
    monkeypatch.setattr(win32_input.webbrowser, "open", lambda url, **_kw: opened.append(url) or True)
    win32_input.launch("https://www.google.com/search?q=a+b&hl=en&tbm=isch#top")
    win32_input.launch('https://example.com/?q="x y"|z')
    assert opened == ["https://www.google.com/search?q=a+b&hl=en&tbm=isch#top", "https://example.com/?q=%22x%20y%22%7Cz"]


@pytest.mark.parametrize("target", ["https://example.com/\ncalc", "notepad & calc", "", "https://"])
def test_07_unsafe_targets_are_still_refused(monkeypatch, target):
    monkeypatch.setattr(win32_input.webbrowser, "open", MagicMock(return_value=True))
    with pytest.raises((ValueError, RuntimeError)):
        win32_input.launch(target)


@pytest.mark.parametrize("error", [
    win32_input.LaunchError('No program called "spotfy" was found.'), PermissionError(13, "Access is denied"),
    ValueError("Unsupported key: 'x'"),
])
def test_08_a_failed_step_goes_back_to_the_model(error):
    driver = _FakeDriver()
    driver.launch = MagicMock(side_effect=error)
    agent = make_agent(act({"kind": "open", "text": "spotfy"}, {"kind": "type", "text": "jazz"}), DONE, driver=driver)
    report = agent.run("play jazz")
    assert report.ok and report.steps == 2
    assert str(error) in agent.client.decide.call_args_list[1].kwargs["note"]
    assert not any(call[0] == "type" for call in driver.calls)  # later steps of the batch must not run blind


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_08_unknown_app_names_explain_what_to_do():
    with pytest.raises(win32_input.LaunchError, match="win key"):
        win32_input.launch("no-such-app-opendive")


LONG_ANSWER = "Canberra is the capital of Australia. " * 30


def test_09_long_answers_open_in_full(desktop, monkeypatch):
    c = desktop.c
    c._on_reply(LONG_ANSWER, True)
    assert c._card.isVisible() and c._card.text() == LONG_ANSWER.strip()
    assert c._card._timer.interval() >= 60_000  # about 180 words need more than the old 9 seconds
    monkeypatch.setattr(c, "_run_worker", lambda goal: None)
    c._start_goal("next question")
    assert not c._card.isVisible()
    c._busy = False


def test_09_short_answers_stay_in_the_pill(desktop):
    desktop.c._on_reply("Opened Notepad.", True)
    assert not desktop.c._card.isVisible() and desktop.c._orb._status_text == "Opened Notepad."


def test_09_escape_closes_the_answer(desktop):
    from pynput import keyboard

    desktop.c._on_reply(LONG_ANSWER, True)
    desktop.keys["press"](keyboard.Key.esc)
    assert not desktop.c._card.isVisible()


@pytest.fixture
def silent_server():
    """Accepts connections and never answers, like a local model that is still thinking."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield f"http://127.0.0.1:{server.getsockname()[1]}/v1"


def test_10_escape_stops_a_request_the_server_is_not_answering(silent_server):
    client = CodexClient(model="m", base_url=silent_server)
    started = time.monotonic()
    with pytest.raises(CancelledError):
        client.decide("hi", b"jpg", should_abort=lambda: time.monotonic() - started > 0.2)
    assert time.monotonic() - started < 1.5


def test_10_the_time_budget_also_limits_one_slow_request(silent_server):
    agent = make_agent(driver=_FakeDriver())
    agent.client, agent.timeout_s = CodexClient(model="m", base_url=silent_server), 0.3
    started = time.monotonic()
    report = agent.run("hi")
    assert report.status == "stopped" and "time budget" in report.reply
    assert time.monotonic() - started < 1.5


def test_10_the_callers_stop_check_never_runs_on_the_request_thread(silent_server):
    import threading

    seen = set()

    def stop():
        seen.add(threading.current_thread())
        return len(seen) > 1 or time.monotonic() - started > 0.15

    started = time.monotonic()
    with pytest.raises(CancelledError):
        CodexClient(model="m", base_url=silent_server).decide("hi", b"jpg", should_abort=stop)
    assert seen == {threading.current_thread()}


@pytest.fixture
def slot_errors(monkeypatch):
    """Errors raised inside Qt slots. Without a hook PyQt would end the whole test process."""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, exc, _tb: errors.append(exc))
    return errors


@pytest.mark.parametrize("kind", [ComputerUseOverlay, GhostCursor])
def test_11_resolution_change_after_a_monitor_change_is_safe(kind, slot_errors):
    app = QApplication.instance() or QApplication([])
    overlay = kind(app)
    try:
        overlay._rebuild_windows()  # what adding or removing a monitor does
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.primaryScreen().geometryChanged.emit(QRect(0, 0, 1280, 720))
        assert slot_errors == []
        assert overlay._windows[0].geometry() == QRect(0, 0, 1280, 720)
    finally:
        overlay.close()


def test_12_settings_that_cannot_be_saved_do_not_close_the_app(desktop, monkeypatch, slot_errors):
    monkeypatch.setattr(main, "save_env", MagicMock(side_effect=OSError(28, "No space left on device")))
    monkeypatch.setenv("OPENDIVE_THEME", "light")
    desktop.c._orb.dark_mode_toggled.emit(True)
    assert slot_errors == [] and "No space left" in desktop.c._orb._status_text
    assert os.environ["OPENDIVE_THEME"] == "dark"  # still applies for this session


def test_12_an_unexpected_error_is_logged_and_shown(desktop, monkeypatch, caplog):
    monkeypatch.setattr(sys, "excepthook", desktop.excepthook)

    def broken():
        raise RuntimeError("boom")

    desktop.c._orb.stop_requested.connect(broken)
    desktop.c._orb.stop_requested.emit()  # without a hook, PyQt ends the process here
    assert "boom" in caplog.text and "went wrong" in desktop.c._orb._status_text


@pytest.fixture
def clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("OPENDIVE_") or name.endswith("_API_KEY"):
            monkeypatch.delenv(name)
    return monkeypatch.setenv


@pytest.mark.parametrize("provider", ["claude", "gemini", "grok"])
def test_13_a_missing_key_is_never_replaced_by_another_providers(provider, clean_env):
    clean_env("OPENDIVE_PROVIDER", provider)
    clean_env("OPENAI_API_KEY", "sk-openai")
    session = MagicMock()
    client = CodexClient(session=session)
    assert not client.ready and not client.uses_chatgpt
    with pytest.raises(ClientError, match="key in Settings"):
        client.decide("hi", b"jpg")
    session.post.assert_not_called()


def test_13_a_custom_api_without_a_key_does_not_fall_back_to_chatgpt(clean_env):
    clean_env("OPENDIVE_PROVIDER", "api")
    clean_env("OPENDIVE_API_BASE_URL", "https://example.com/v1")
    client = CodexClient(session=MagicMock())
    with pytest.raises(ClientError, match="custom API key"):
        client.decide("hi", b"jpg")


def test_13_ready_providers(clean_env):
    clean_env("OPENDIVE_PROVIDER", "gemini")
    clean_env("GEMINI_API_KEY", "g")
    assert CodexClient().ready and CodexClient()._api_key == "g"
    clean_env("OPENDIVE_PROVIDER", "claude_cli")
    assert CodexClient().ready


def parsed(*actions):
    return _parse_step(json.dumps(act(*actions)))["actions"]


@pytest.mark.parametrize("keys,expected", [
    ("enter", ["enter"]), ("ctrl+l", ["ctrl", "l"]), (["ctrl+shift+t"], ["ctrl", "shift", "t"]), (["ctrl", "l"], ["ctrl", "l"]),
    ("ctrl++", ["ctrl", "plus"]), (["+"], ["+"]), (" ", ["space"]), ([5], ["5"]),
])
def test_14_keys_are_understood_in_every_common_form(keys, expected):
    assert parsed({"kind": "key", "keys": keys})[0]["keys"] == expected


def test_14_wrong_types_are_repaired():
    action, = parsed({"kind": "type", "text": 42, "label": 7, "x": "120", "y": None, "clear_first": "true", "amount": "x"})
    assert (action["text"], action["label"], action["x"], action["y"]) == ("42", "7", 120.0, -1.0)
    assert action["clear_first"] is True and action["amount"] is None


@pytest.mark.parametrize("bad", ["click", None, {"kind": "press"}, {"kind": ["click"]}, {"kind": "key", "keys": {}},
                                 {"kind": "key", "keys": [None]}, {"kind": "open", "text": ""}])
def test_14_a_step_that_makes_no_sense_ends_the_batch(bad):
    good = {"kind": "click", "x": 5, "y": 5}
    assert len(parsed(good, bad, {"kind": "type", "text": "x"})) == 1


def test_14_non_finite_coordinates_are_not_clicked():
    raw = '{"kind": "act", "say": "", "actions": [{"kind": "click", "x": Infinity, "y": NaN, "amount": Infinity}]}'
    assert _parse_step(raw)["actions"][0]["x"] == -1.0


NPM_SHIM = """@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\\node.exe" (
  SET "_prog=%dp0%\\node.exe"
) ELSE (
  SET "_prog=node"
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\{target}" %*
"""


@pytest.mark.parametrize("target", ["node_modules\\@anthropic-ai\\claude-code\\cli.js",
                                    "node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"])
def test_16_npm_shim_is_replaced_by_the_real_program(tmp_path, monkeypatch, target):
    shim = tmp_path / "claude.cmd"
    shim.write_text(NPM_SHIM.replace("{target}", target), encoding="utf-8")
    program = tmp_path.joinpath(*target.split("\\"))
    program.parent.mkdir(parents=True)
    program.touch()
    monkeypatch.setattr("opendive.client.shutil.which", lambda name: "C:/node/node.exe")
    expected = [str(program)] if target.endswith(".exe") else ["C:/node/node.exe", str(program)]
    assert claude_command(str(shim)) == expected


def test_16_native_program_and_broken_shim(tmp_path):
    assert claude_command("C:/bin/claude.exe") == ["C:/bin/claude.exe"]
    broken = tmp_path / "claude.cmd"
    broken.write_text("@echo hello", encoding="utf-8")
    with pytest.raises(ClientError, match="native Claude Code"):
        claude_command(str(broken))


@pytest.fixture
def codex_login(monkeypatch, tmp_path):
    """Only the Codex CLI is signed in. Returns a function that sets how long its token still works."""
    path = tmp_path / "auth.json"
    monkeypatch.setattr(auth, "CODEX_AUTH_PATH", path)
    monkeypatch.setattr(auth, "TOKEN_STORE_PATH", tmp_path / "store" / "auth.dpapi")
    monkeypatch.setattr(auth.keyring, "get_password", lambda *_a: None)

    def expires_in(seconds):
        from tests.test_opendive import _fake_jwt

        path.write_text(json.dumps({"tokens": {"access_token": _fake_jwt({"exp": time.time() + seconds}),
                                               "refresh_token": "codex-refresh", "account_id": "acct"}}), encoding="utf-8")

    return expires_in


def test_17_codex_refresh_token_is_never_spent(codex_login, monkeypatch):
    post = MagicMock()
    monkeypatch.setattr(auth.requests, "post", post)
    codex_login(3600)
    assert auth.is_signed_in() and auth.get_credentials()[1] == "acct"
    codex_login(-10)
    assert not auth.is_signed_in()
    for force in (False, True):
        with pytest.raises(auth.NotSignedIn, match="Codex sign-in has expired"):
            auth.get_credentials(force_refresh=force)
    post.assert_not_called()
    codex_login(3600)  # Codex renewed its own token, so OpenDive can use it again
    assert auth.is_signed_in() and auth.get_credentials()


def test_18_clicking_yes_during_a_batch_is_not_a_takeover():
    driver = _FakeDriver()
    driver.pointer = (100, 100)
    driver.cursor_pos = lambda: driver.pointer
    driver.user_moved_mouse = lambda expected: expected is not None and expected != driver.pointer

    def click(x, y, **_kw):
        driver.pointer, driver.hwnd = (x, y), 77  # the click opens another window, a terminal
        driver.title, driver.identity = "Terminal", ("windowsterminal.exe", "")
        return x, y

    asked = []

    def confirm(_reason, _summary):
        asked.append(_reason)
        driver.pointer = (900, 500)  # the user moves to the Yes button
        return True

    driver.click = click
    agent = make_agent(act({"kind": "click", "x": 5, "y": 5}, {"kind": "type", "text": "dir\n"}), DONE, driver=driver,
                       confirm=confirm, safety_level="balanced")
    report = agent.run("list files")
    assert report.ok and len(asked) == 1 and ("type", "dir\n") in driver.calls


def test_19_text_sent_while_busy_is_kept(desktop):
    c = desktop.c
    c._busy = True
    c._orb.toggle_chat(True)
    c._orb._input.setText("also email the report")
    c._orb._submit()
    assert c._orb._input.text() == "also email the report" and "kept" in c._orb._status_text
    c._busy = False


@pytest.mark.parametrize("bar_was_open", [False, True])
def test_20_hotkey_brings_back_a_hidden_orb(desktop, bar_was_open):
    orb = desktop.c._orb
    orb.toggle_chat(bar_was_open)
    orb.hide()
    desktop.c.sig_toggle_chat.emit()
    assert orb.isVisible() and orb._chat_open
    desktop.c.sig_toggle_chat.emit()
    assert orb.isVisible() and not orb._chat_open


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_21_a_second_launch_shows_the_running_app(desktop, monkeypatch):
    orb = desktop.c._orb
    orb.hide()
    monkeypatch.setattr(main, "_acquire_single_instance_mutex", lambda *_a: 0)
    monkeypatch.setattr(main, "_signal_show_event", lambda send=main._signal_show_event: send(main.SHOW_EVENT))
    assert main._run_desktop(None) == 0
    end = time.monotonic() + 3
    while not orb.isVisible() and time.monotonic() < end:
        desktop.app.processEvents()
        time.sleep(0.01)
    assert orb.isVisible() and "Already running" in orb._status_text


@pytest.mark.parametrize("status,declined,spoken", [
    ("ask", False, True), ("ask", True, False), ("done", False, True), ("failed", False, False),
])
def test_22_questions_are_spoken_like_answers(desktop, status, declined, spoken):
    c = desktop.c
    c._speak_replies = True

    def run(_goal, **_kw):
        c._declined = declined
        return RunReport(status == "done", status, "Which account should I use?")

    c._agent.run = run
    c._run_worker("pay the bill")
    assert c._speaker.speak.called == spoken


@pytest.mark.parametrize("on", [False, True])
def test_23_speaking_up_interrupts_a_reply_when_enabled(desktop, on):
    c = desktop.c
    c._open_settings()
    c._settings._barge.setChecked(on)
    assert c._barge_in == on and ({"OPENDIVE_BARGE_IN": "1"} in desktop.saved) == on
    c._settings.hide()
    c._speak_replies = True
    c._orb.set_hands_free(True)
    c._voice.set_paused(True)  # as during a task
    c._on_reply("A long spoken answer.", True)
    assert c._orb.state == "speaking" and c._voice._paused == (not on)
    c._speaker.stop.reset_mock()
    if on:
        c._on_speech_barge_in()
        assert c._speaker.stop.called and c._orb.state == "listening"


def test_24_turning_hands_free_off_leaves_the_task_running(desktop):
    c = desktop.c
    c._busy = True
    c._show_status("Opening Notepad")
    c._set_hands_free(False)
    assert not c._abort.is_set() and c._orb._status_text == "Opening Notepad" and not c._orb.hands_free
    c._busy = False


@pytest.fixture
def held(monkeypatch):
    """The keys Windows reports as held."""
    keys = set()
    monkeypatch.setattr(hotkeys, "is_down", keys.__contains__)
    return keys


def test_25_plain_space_after_a_missed_release_does_nothing(held):
    fired = []
    hotkey = hotkeys.Hotkey("ctrl+shift+space", lambda: fired.append(1))
    held |= {"ctrl", "shift", "space"}
    for key in ("ctrl", "shift", "space", "space"):  # the last one is keyboard auto-repeat
        hotkey.press(key)
    assert fired == [1]
    hotkey.release("space")
    held.clear()  # ctrl and shift were let go on the lock screen, where no release event arrives
    hotkey.press("space")
    assert fired == [1]
    hotkey.release("space")
    held |= {"ctrl", "shift", "space"}
    for key in ("ctrl", "shift", "space"):
        hotkey.press(key)
    assert fired == [1, 1]


def test_25_the_hotkey_still_opens_the_bar(desktop, held):
    from pynput import keyboard

    held |= {"ctrl", "shift"}
    for key in (keyboard.Key.ctrl_l, keyboard.Key.shift_r, keyboard.Key.space):
        desktop.keys["press"](key)
    assert desktop.c._orb._chat_open


def test_25_key_names():
    from pynput.keyboard import Key, KeyCode

    keys = [Key.cmd_r, Key.ctrl_l, Key.esc, KeyCode.from_vk(0x41), KeyCode.from_char(" "), KeyCode.from_vk(0xFF)]
    assert [hotkeys.key_name(key) for key in keys] == ["win", "ctrl", "esc", "a", "space", None]
    assert hotkeys.Hotkey("Win + J", list).keys == {"win", "j"}


def test_26_stopping_during_a_reply_is_not_an_error():
    stop = threading.Event()

    def lines():
        yield b'data: {"type": "response.output_text.delta", "delta": "{"}'
        stop.set()  # the user presses Esc, which closes the connection under the reader
        raise AttributeError("'NoneType' object has no attribute 'read'")

    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_lines.side_effect = lines
    session = MagicMock()
    session.post.return_value = response
    client = CodexClient(model="m", base_url="http://localhost:1/v1", session=session)
    with pytest.raises(CancelledError):
        client.decide("hi", b"jpg", should_abort=stop.is_set)


def test_27_saved_settings_survive_a_restart_with_two_env_files(tmp_path, monkeypatch):
    app, user = tmp_path / "app", tmp_path / "user" / "OpenDive"
    app.mkdir()
    user.mkdir(parents=True)
    (app / ".env").write_text("OPENDIVE_THEME=light\nOPENDIVE_EFFORT=high\n", encoding="utf-8")
    (user / ".env").write_text("OPENDIVE_THEME=light\nOPENDIVE_MODEL=from-file\n", encoding="utf-8")
    monkeypatch.setattr(opendive, "ROOT", app)
    start = {"LOCALAPPDATA": str(tmp_path / "user"), "OPENDIVE_MODEL": "from-shell"}
    with patch.dict(os.environ, start, clear=True):
        opendive.load_env_files()
        assert (opendive.env("OPENDIVE_MODEL"), opendive.env("OPENDIVE_EFFORT")) == ("from-shell", "high")
        opendive.save_env({"OPENDIVE_THEME": "dark"})
    with patch.dict(os.environ, start, clear=True):  # the next start
        opendive.load_env_files()
        assert opendive.env("OPENDIVE_THEME") == "dark"


def test_28_a_local_server_without_a_key_keeps_the_saved_openai_key(desktop):
    desktop.c._save_api_provider("", "http://localhost:1234/v1", "llava")
    saved = desktop.saved[-1]
    assert "OPENAI_API_KEY" not in saved
    assert (saved["OPENDIVE_PROVIDER"], saved["OPENDIVE_USE_LOCAL"]) == ("local", "1")  # and never sends it there
    desktop.c._save_api_provider("sk-new", "https://example.com/v1", "m")
    assert desktop.saved[-1]["OPENAI_API_KEY"] == "sk-new"


def http_reply(status=200, *lines, headers=None):
    response = MagicMock(status_code=status, headers=headers or {}, text="")
    response.__enter__.return_value = response
    response.iter_lines.return_value = iter(lines)
    return response


def test_29_claude_has_room_to_think_and_answer(clean_env):
    clean_env("OPENDIVE_PROVIDER", "claude")
    clean_env("ANTHROPIC_API_KEY", "sk-ant")
    answer = json.dumps({"kind": "answer", "say": "Hi", "actions": []})
    events = [
        {"type": "message_start", "message": {"content": []}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Let me see {"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "abc"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": answer[:9]}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": answer[9:]}},
        {"type": "message_stop"},
    ]
    session = MagicMock()
    session.post.return_value = http_reply(200, *(f"data: {json.dumps(e)}" for e in events))
    assert CodexClient(session=session).decide("hi", b"jpg")["say"] == "Hi"
    request = session.post.call_args.kwargs["json"]
    assert request["max_tokens"] >= 8_000 and request["stream"] is True


SAY_HI = json.dumps({"choices": [{"message": {"content": json.dumps({"kind": "answer", "say": "Hi", "actions": []})}}]})
AT_ONCE = {"Retry-After": "0"}


def test_30_an_overloaded_server_is_tried_again():
    session = MagicMock()
    session.post.side_effect = [http_reply(529, headers=AT_ONCE), http_reply(200, SAY_HI)]
    client = CodexClient(model="m", base_url="http://localhost:1/v1", session=session)
    assert client.decide("hi", b"jpg")["say"] == "Hi"


def test_30_the_sign_in_is_renewed_once_per_request(clean_env, monkeypatch):
    clean_env("OPENDIVE_PROVIDER", "chatgpt")
    renewals = []
    monkeypatch.setattr(auth, "get_credentials",
                        lambda force_refresh=False: renewals.append(force_refresh) or ("token", None))
    session = MagicMock()
    session.post.side_effect = [http_reply(401), http_reply(503, headers=AT_ONCE), http_reply(200, SAY_HI)]
    assert CodexClient(session=session).decide("hi", b"jpg")["say"] == "Hi"
    assert renewals == [False, True, False]


@pytest.mark.parametrize("raw", ["", "Sure! I will click it.", '{"kind": "dance"}', "[1, 2]"])
def test_31_a_reply_in_the_wrong_format_is_recognised(raw):
    with pytest.raises(UnreadableReply):
        _parse_step(raw)


def test_31_one_unreadable_reply_does_not_end_the_task():
    click = act({"kind": "click", "x": 5, "y": 5})
    agent = make_agent(click, UnreadableReply("x"), UnreadableReply("x"), DONE)
    assert agent.run("click it").ok
    notes = [call.kwargs["note"] for call in agent.client.decide.call_args_list]
    assert "could not be read" not in notes[1] and notes[2] == notes[3]
    assert notes[2].startswith("Executed: ") and notes[2].count("could not be read") == 1


def test_31_a_model_that_never_answers_properly_still_fails():
    agent = make_agent(*[UnreadableReply("Model returned an empty response.")] * 5)
    report = agent.run("click it")
    assert report.status == "failed" and "empty" in report.reply and agent.client.decide.call_count == 3


@pytest.mark.parametrize("ending,status,remembered", [
    (ClientError("Server is down."), "failed", "[Not finished: Server is down.]"),
    (CancelledError("Stopped by user."), "cancelled", "[Not finished: Stopped by user.]"),
    ({"kind": "ask", "say": "Which one?", "actions": []}, "ask", "Which one?"),
])
def test_32_an_unfinished_task_is_remembered(ending, status, remembered):
    agent = make_agent(ending, DONE)
    assert agent.run("rename the file to notes").status == status
    assert agent.run("try again").ok
    history = agent.client.decide.call_args.kwargs["history"]
    assert [turn["content"][0]["text"] for turn in history] == ["rename the file to notes", remembered]


def test_33_the_approval_box_stays_on_top(desktop, monkeypatch):
    boxes = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: boxes.append(box) or QMessageBox.StandardButton.Yes)
    assert main._approval_box("This sends a message.", "Click Send", threading.Event())
    flags = boxes[0].windowFlags()
    assert flags & Qt.WindowType.WindowStaysOnTopHint and flags & Qt.WindowType.Dialog


def test_34_time_spent_on_an_approval_is_not_charged_to_the_task():
    delete = act({"kind": "click", "x": 5, "y": 5, "label": "Delete repository"})
    agent = make_agent(delete, DONE, confirm=lambda *_a: time.sleep(1.2) or True)
    agent.timeout_s = 1.0
    assert agent.run("delete it").ok


def test_34_live_mode_also_pauses_its_clock_for_questions():
    run = LiveRun(SimpleNamespace(timeout_s=0.2), "goal", lambda: False, None)

    def slow_answer(text):
        time.sleep(0.3)
        run.check()  # the capture feed keeps checking while the question is open
        return text

    assert run.ask(slow_answer, "yes") == "yes"
    run.check()
    time.sleep(0.25)
    with pytest.raises(TimeoutError):
        run.check()


@pytest.fixture
def send_input(monkeypatch):
    """Replaces the Windows call that delivers input. Returns the number of events of each call."""
    win32_input._configure_win32()
    calls = []
    monkeypatch.setattr(ctypes.windll.user32, "SendInput", lambda n, *_a: calls.append(n) or n)
    return calls


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_35_input_to_an_administrator_window_is_reported(send_input, monkeypatch):
    levels = {os.getpid(): 0x2000, 4321: 0x3000}
    monkeypatch.setattr(win32_input, "_integrity_level", levels.get)
    monkeypatch.setattr(win32_input, "_window_pid", lambda _hwnd: 4321)
    monkeypatch.setattr(win32_input, "foreground_hwnd", lambda: 99)
    monkeypatch.setattr(win32_input, "process_name", lambda _pid: "taskmgr.exe")
    for act_on_it in (lambda: win32_input.press_keys(["f24"]), lambda: win32_input.type_text("hello")):
        with pytest.raises(win32_input.InputBlocked, match="taskmgr.exe because it runs as administrator"):
            act_on_it()
    assert send_input == []
    levels[4321] = 0x2000
    win32_input.press_keys(["f24"])
    assert send_input == [2]


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_35_refused_input_is_reported(monkeypatch):
    win32_input._configure_win32()
    monkeypatch.setattr(ctypes.windll.user32, "SendInput", lambda *_a: 0)  # what happens on the lock screen
    monkeypatch.setattr(win32_input, "_check_reach", lambda _event: None)
    with pytest.raises(win32_input.InputBlocked, match="did not accept"):
        win32_input.press_keys(["f24"])


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_35_our_own_rights_can_be_read():
    assert win32_input._integrity_level(os.getpid()) >= 0x1000
    assert win32_input._integrity_level(0) is None


def test_35_the_model_hears_that_input_was_blocked():
    driver = _FakeDriver()
    driver.click = MagicMock(side_effect=win32_input.InputBlocked("Windows blocks input to taskmgr.exe."))
    agent = make_agent(act({"kind": "click", "x": 5, "y": 5}), DONE, driver=driver)
    report = agent.run("end the task")
    note = agent.client.decide.call_args.kwargs["note"]
    assert "Windows blocks input to taskmgr.exe." in note and "Executed" not in note and report.actions == 0


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_36_a_launched_console_program_gets_a_visible_window(monkeypatch):
    popen = MagicMock()
    monkeypatch.setattr(win32_input.subprocess, "Popen", popen)
    win32_input.launch("ping localhost")
    options = popen.call_args.kwargs
    assert options["creationflags"] == subprocess.CREATE_NEW_CONSOLE
    assert not options["shell"] and "stdout" not in options  # redirected output would leave the window empty


def test_37_escape_stops_a_command_line_task(monkeypatch, capsys):
    from pynput.keyboard import Key

    listener, keys = MagicMock(), []
    monkeypatch.setattr(hotkeys, "listen", lambda press: keys.append(press) or listener)

    def run(_agent, _goal, *, should_abort, on_event):
        keys[0](Key.shift)
        assert not should_abort()
        keys[0](Key.esc)
        return RunReport(not should_abort(), "cancelled", "Stopped by user.")

    monkeypatch.setattr(SkydiveAgent, "run", run)
    assert main._run_cli("tidy my desktop", model=None) == 1
    assert "Stopped by user." in capsys.readouterr().out and listener.stop.called


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_38_long_answers_are_spoken_to_the_end(monkeypatch):
    import comtypes.client

    text, clock = "word " * 300, [0.0]  # 1,500 characters, about 100 seconds of speech
    sapi = MagicMock()

    def wait(_ms):
        clock[0] += 1.0
        return clock[0] >= 100

    sapi.WaitUntilDone.side_effect = wait
    monkeypatch.setattr(comtypes.client, "CreateObject", lambda _name: sapi)
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    voice.Speaker()._speak_sapi(text, threading.Event())
    assert clock[0] == 100


@pytest.fixture
def microphone(monkeypatch):
    """A fake audio system and clock. ``block()`` delivers 32 ms of sound from the newest stream."""
    rig = SimpleNamespace(sd=MagicMock(), now=100.0)
    monkeypatch.setattr(voice, "sd", rig.sd)
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: rig.now))
    rig.block = lambda: rig.sd.InputStream.call_args.kwargs["callback"](
        voice.np.zeros((voice.BLOCK_SAMPLES, 1), dtype="int16"), voice.BLOCK_SAMPLES, None, None)
    return rig


def test_39_a_lost_microphone_is_opened_again(microphone):
    listener = voice.VoiceListener(lambda _wav: None)
    assert listener.check()  # nothing to do while it is off
    listener.set_hands_free(True)
    for _ in range(3):
        microphone.now += 1.5
        microphone.block()
        assert listener.check()
    assert microphone.sd.InputStream.call_count == 1
    for expected in (2, 3):  # unplugged twice, and replaced each time
        microphone.now += 5
        assert listener.check() and microphone.sd.InputStream.call_count == expected
        assert microphone.sd._initialize.called and listener._hands_free
        microphone.block()


@pytest.mark.parametrize("opens", [True, False])
def test_39_a_microphone_that_is_gone_is_reported(desktop, microphone, opens):
    c = desktop.c
    c._set_hands_free(True)
    assert c._orb.hands_free
    if not opens:
        microphone.sd.InputStream.side_effect = OSError("Error querying device -1")
    for _ in range(2):
        microphone.now += 5
        c._check_microphone()
    assert not c._orb.hands_free and c._orb._status_text == "Microphone disconnected"
    assert c._voice.check() and c._voice._stream is None


def test_39_a_microphone_plugged_in_later_is_found(microphone):
    microphone.sd.InputStream.side_effect = [OSError("Error querying device -1"), MagicMock()]
    assert voice.VoiceListener(lambda _wav: None).start_ptt()
    assert microphone.sd._initialize.called


def test_40_what_you_say_or_type_is_not_logged(desktop, monkeypatch, caplog):
    caplog.set_level("DEBUG")
    c = desktop.c
    monkeypatch.setattr(c, "_start_goal", lambda _goal: None)
    c._transcribing = True
    c._finish_transcription(c._voice_serial, "my pin is hunter2", "")
    driver = _FakeDriver()
    driver.type_text = MagicMock(side_effect=OSError("blocked"))
    make_agent(act({"kind": "type", "text": "hunter2"}), DONE, driver=driver).run("log in")
    assert "transcribed 4 words" in caplog.text and "Step failed (type): blocked" in caplog.text
    assert "hunter2" not in caplog.text


@pytest.fixture
def claude_cli(clean_env, monkeypatch, tmp_path):
    """Asks the Claude CLI provider, with a small Python program in place of the CLI."""
    clean_env("OPENDIVE_PROVIDER", "claude_cli")

    def ask(program):
        script = tmp_path / "cli.py"
        script.write_text("import json, sys, time\n" + program, encoding="utf-8")
        monkeypatch.setattr(opendive.client, "find_claude_cli", lambda: "claude")
        monkeypatch.setattr(opendive.client, "claude_command", lambda _cli: [sys.executable, str(script)])
        return CodexClient().decide("hi", b"jpg")

    return ask


def test_41_a_chatty_cli_does_not_block(claude_cli):
    answer = claude_cli("""
sys.stderr.write("warning " * 40_000)
sys.stdin.read()
step = json.dumps({"kind": "answer", "say": "Hi", "actions": []})
print(json.dumps({"type": "result", "result": step}))
""")
    assert answer["say"] == "Hi"


def test_41_a_cli_that_hangs_is_stopped(claude_cli, monkeypatch):
    monkeypatch.setattr(opendive.client, "CLAUDE_CLI_TIMEOUT_S", 1.0)
    started = time.monotonic()
    with pytest.raises(ClientError, match="did not answer within 1 seconds"):
        claude_cli("time.sleep(30)")
    assert time.monotonic() - started < 10


def test_41_the_clis_own_error_is_shown(claude_cli):
    with pytest.raises(ClientError, match="Please run claude to sign in"):
        claude_cli("sys.stdin.read(); sys.stderr.write('Please run claude to sign in'); sys.exit(1)")


def test_42_an_idle_orb_reuses_its_frames(desktop):
    lava._smoke.cache_clear()
    loop = [lava.math.tau * i / 360 for i in range(360)]  # 12 seconds at 30 frames a second
    first = [lava._ball(64, t, 0.0, False) for t in loop]
    drawn = lava._smoke.cache_info().misses
    assert drawn == lava._SMOKE_STEPS
    assert [lava._ball(64, t, 0.0, False) for t in loop] == first
    assert lava._smoke.cache_info().misses == drawn  # the second time round costs nothing
    assert first[0] != first[90]  # and it does move


def test_42_the_idle_orb_repaints_less_often(desktop):
    orb = desktop.c._orb
    orb.set_state("thinking")
    busy = orb._timer.interval()
    orb.set_state("idle")
    assert orb._timer.interval() > busy


def test_43_no_pillow_with_known_vulnerabilities():
    allowed = [line for line in (opendive.ROOT / "requirements.txt").read_text().splitlines() if line.startswith("Pillow")]
    pinned = [line for line in (opendive.ROOT / "installer" / "windows-x64.txt").read_text().splitlines()
              if line.startswith("pillow")]
    assert allowed == ["Pillow>=13,<14"] and pinned == ["pillow==13.0.0"]


def test_44_retired_models_are_not_offered():
    offered = {*opendive.client.CLAUDE_MODELS, *opendive.client.GEMINI_MODELS, *opendive.client.GROK_MODELS}
    assert not any(name.startswith(("gemini-2", "grok-2", "claude-sonnet-4", "claude-opus-4")) for name in offered)
    assert {"claude-sonnet-5-6", "gemini-3.8-flash", "grok-4.7"} <= offered


@pytest.fixture
def model_server():
    """A local model that answers at once. ``connections`` counts how often a client connected."""
    rig = SimpleNamespace(connections=0)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            rig.connections += 1
            super().setup()

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", str(len(SAY_HI)))
            self.end_headers()
            self.wfile.write(SAY_HI.encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    rig.url = f"http://127.0.0.1:{server.server_port}/v1"
    yield rig
    server.shutdown()
    server.server_close()


def test_45_commands_share_one_connection(model_server):
    client, replies = CodexClient(model="m", base_url=model_server.url), []
    for _ in range(3):  # the app runs every command on a new thread
        command = threading.Thread(target=lambda: replies.append(client.decide("hi", b"jpg")["say"]))
        command.start()
        command.join(10)
    assert replies == ["Hi"] * 3 and model_server.connections == 1


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_46_a_deleted_shortcut_stays_deleted(tmp_path, monkeypatch):
    pytest.importorskip("win32com.shell")
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(ctypes.windll.shell32, "SHGetFolderPathW", lambda *_a: 1)  # so it asks for the home folder
    monkeypatch.setattr(win32_input.Path, "home", lambda: tmp_path / "home")
    app = tmp_path / "app"
    app.mkdir()
    desktop, start_menu = created = win32_input.setup_windows_app(app, app / "x.ico")
    assert all(tmp_path in path.parents and path.is_file() for path in created)
    desktop.unlink()
    assert win32_input.setup_windows_app(app, app / "x.ico") == [start_menu]  # kept up to date
    assert not desktop.exists()


@pytest.mark.parametrize("provider", ["claude_cli", "claude", "gemini", "grok", "local", "chatgpt"])
def test_47_live_mode_never_uses_openai_for_another_provider(provider, clean_env):
    clean_env("OPENAI_API_KEY", "sk-openai")
    clean_env("OPENDIVE_USE_API_KEY", "1")
    RealtimeSession(CodexClient(), lambda: None)  # fine with the OpenAI provider
    clean_env("OPENDIVE_PROVIDER", provider)
    if provider == "local":
        clean_env("OPENDIVE_API_BASE_URL", "http://localhost:1234/v1")
    with pytest.raises(Unavailable, match="needs the OpenAI API key provider"):
        RealtimeSession(CodexClient(), lambda: None)


@pytest.mark.parametrize("provider,model,shown", [
    ("gemini", "gemini-3.8-flash", opendive.DEFAULT_MODEL), ("claude_cli", "claude-opus-5-6", opendive.DEFAULT_MODEL),
    ("api", "openrouter/some-model", "openrouter/some-model"),
])
def test_48_the_custom_api_tab_does_not_suggest_another_providers_model(desktop, clean_env, provider, model, shown):
    clean_env("OPENDIVE_PROVIDER", provider)
    dialog = SettingsDialog(email=None, model=model, active_provider=provider)
    assert dialog._model_input.text() == shown
    dialog.deleteLater()


def test_49_closing_settings_while_it_looks_for_models(desktop, monkeypatch):
    from PyQt6 import sip

    closed, errors = threading.Event(), []
    monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))
    monkeypatch.setattr("opendive.settings.discover_local_models", lambda _base: closed.wait(5) and ["llava"])
    dialog = SettingsDialog(email=None, model="m")
    dialog._on_detect_local_models()
    search, = (t for t in threading.enumerate() if t.name == "opendive-local-detect")
    sip.delete(dialog)
    closed.set()
    search.join(5)
    assert not search.is_alive() and errors == []


@pytest.mark.parametrize("provider,key,host", [
    ("claude", "ANTHROPIC_API_KEY", "api.anthropic.com"), ("grok", "XAI_API_KEY", "api.x.ai"),
])
def test_50_a_network_error_names_the_right_server(clean_env, provider, key, host):
    clean_env("OPENDIVE_PROVIDER", provider)
    clean_env(key, "key")
    session = MagicMock()
    session.post.side_effect = opendive.client.requests.ConnectionError("no route")
    with pytest.raises(ClientError, match=f"Network error contacting {host}: no route"):
        CodexClient(session=session).decide("hi", b"jpg")


def test_51_a_question_without_a_console_is_a_no(monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)  # as under pythonw.exe
    assert main._cli_confirm("This deletes a file.", "Press Delete") is False


def test_52_an_update_removes_old_program_files_but_no_user_data():
    script = (opendive.ROOT / "installer" / "OpenDive.iss").read_text(encoding="utf-8")
    section = script.split("[InstallDelete]")[1].split("[Files]")[0]
    names = [line.split('Name: "')[1].rstrip('"') for line in section.splitlines() if line.startswith("Type:")]
    assert names == ["{app}\\opendive", "{app}\\runtime"]


@pytest.mark.parametrize("muted", [False, True])
def test_53_clicking_the_pill_stops_a_spoken_reply(desktop, muted):
    from PyQt6.QtTest import QTest

    c = desktop.c
    c._orb.set_muted(muted)
    c._speaker.stop.reset_mock()
    c._orb.set_state("speaking")
    assert c._orb._pill_spec()["bead"] == "stop"
    QTest.mouseClick(c._orb, Qt.MouseButton.LeftButton, pos=c._orb._pill_rect().center().toPoint())
    assert c._speaker.stop.called and c._orb.state == "idle"
    assert c._orb.muted == muted and not c._orb.hands_free


def test_54_a_choice_in_settings_beats_the_command_line(desktop, clean_env, monkeypatch):
    c = desktop.c
    monkeypatch.setattr(main, "save_env", lambda updates: [clean_env(*item) for item in updates.items()])
    c._client._explicit_model, c._client._explicit_base_url = "from-command-line", "http://localhost:1/v1"
    c._set_speak_replies(False)  # an unrelated setting changes nothing
    c._refresh_account()
    assert c._client.model == "from-command-line"
    c._save_preset_api_provider("gemini", "key", "gemini-3.8-flash")
    assert (c._client.model, c._client.active_provider) == ("gemini-3.8-flash", "gemini")
