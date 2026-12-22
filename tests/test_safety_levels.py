"""Tests for the 4-level safety policy, task-level approvals, prompt guidance, and Safety UI."""
from __future__ import annotations

import json
import threading
from collections import deque
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox

import main
from opendive import realtime, safety, win32_input
from opendive.agent import RunReport, SkydiveAgent
from opendive.client import CodexClient
from opendive.ui import ComputerUseOverlay, FloatingOrb, SettingsDialog
from tests.test_live import CLICK, DONE as LIVE_DONE, act as live_act, rig  # noqa: F401
from tests.test_opendive import _FakeCapture, _FakeDriver

DONE = {"kind": "done", "say": "Done.", "actions": []}


def act(*actions, say: str = ""):
    return {"kind": "act", "say": say, "actions": list(actions)}


def make_agent(*decisions, driver=None, confirm=None, **options) -> SkydiveAgent:
    client = MagicMock()
    client.decide.side_effect = list(decisions)
    return SkydiveAgent(
        client=client, capture=_FakeCapture(), driver=driver or _FakeDriver(), confirm=confirm, **options,
    )


def test_default_safety_level_is_trusted_and_normalizes_invalid_values():
    assert safety.DEFAULT_LEVEL == "trusted"
    assert safety.LEVELS == ("restricted", "balanced", "trusted", "unrestricted")
    assert safety.normalize_level(None) == "trusted"
    assert safety.normalize_level("") == "trusted"
    assert safety.normalize_level("  RESTRICTED ") == "restricted"
    assert safety.normalize_level("unknown") == "trusted"
    assert SkydiveAgent(client=MagicMock(), capture=_FakeCapture(), driver=_FakeDriver()).safety_level == "trusted"


def test_restricted_mode_allows_passive_confirms_mutating_and_blocks_system_and_terminals():
    # Passive actions run immediately.
    assert safety.evaluate_action({"kind": "scroll", "x": 100, "y": 100, "amount": 200}, level="restricted").verdict == "allow"
    assert safety.evaluate_action({"kind": "wait", "amount": 200}, level="restricted").verdict == "allow"

    # Mutating ordinary UI actions ask for confirmation.
    for action in (
        {"kind": "click", "x": 10, "y": 10, "label": "Next"},
        {"kind": "type", "text": "hello", "label": "Type note"},
        {"kind": "key", "keys": ["tab"], "label": "Tab"},
        {"kind": "open", "text": "https://example.com", "label": "Open web"},
        {"kind": "open", "text": "notepad", "label": "Open Notepad"},
        {"kind": "open", "text": "notepad C:/notes.txt", "label": "Open file"},
    ):
        dec = safety.evaluate_action(action, "Notepad", "notepad.exe", level="restricted")
        assert dec.verdict == "confirm" and dec.reason

    # Shells, scripts, non-web protocols, network shares, Win+X, and terminals are hard-blocked.
    blocked_cases = [
        ({"kind": "open", "text": "powershell", "confirm": True}, "Notepad", "notepad.exe", ""),
        ({"kind": "open", "text": "cmd /c dir"}, "Notepad", "notepad.exe", ""),
        ({"kind": "open", "text": "setup.ps1"}, "Notepad", "notepad.exe", ""),
        ({"kind": "open", "text": "file:///C:/Windows"}, "Notepad", "notepad.exe", ""),
        ({"kind": "open", "text": r"\\server\share\tool.exe"}, "Notepad", "notepad.exe", ""),
        ({"kind": "key", "keys": ["win", "x"]}, "Notepad", "notepad.exe", ""),
        ({"kind": "type", "text": "dir"}, "Windows PowerShell", "windowsterminal.exe", ""),
        ({"kind": "key", "keys": ["enter"]}, "Windows PowerShell", "windowsterminal.exe", ""),
        ({"kind": "key", "keys": ["enter"]}, "Run", "explorer.exe", "#32770"),
    ]
    for action, title, proc, wcls in blocked_cases:
        dec = safety.evaluate_action(action, title, proc, wcls, level="restricted")
        assert dec.blocked and dec.reason

    # Run box launching a shell is hard-blocked, while launching notepad only asks for confirmation.
    run_shell = safety.batch_decisions(
        [{"kind": "key", "keys": ["win", "r"]}, {"kind": "type", "text": "powershell"}, {"kind": "key", "keys": ["enter"]}],
        "Notepad", "notepad.exe", level="restricted",
    )
    assert run_shell[-1].blocked
    run_notepad = safety.batch_decisions(
        [{"kind": "key", "keys": ["win", "r"]}, {"kind": "type", "text": "notepad"}, {"kind": "key", "keys": ["enter"]}],
        "Notepad", "notepad.exe", level="restricted",
    )
    assert not any(d.blocked for d in run_notepad) and run_notepad[-1].needs_confirm


def test_trusted_mode_allows_dev_flow_but_confirms_high_impact_and_destructive_terminal():
    # Routine UI, Delete key, editor Enter, benign terminal commands, and benign app paths run freely.
    for action, title, proc in (
        ({"kind": "click", "x": 10, "y": 10, "label": "Next"}, "Chrome", "chrome.exe"),
        ({"kind": "key", "keys": ["delete"]}, "Explorer", "explorer.exe"),
        ({"kind": "key", "keys": ["enter"]}, "main.py - Visual Studio Code", "code.exe"),
        ({"kind": "type", "text": "dir\n"}, "Ubuntu", "windowsterminal.exe"),
        ({"kind": "type", "text": "pytest tests -q\n"}, "Windows PowerShell", "windowsterminal.exe"),
        ({"kind": "type", "text": "ruff format .\n"}, "Windows PowerShell", "windowsterminal.exe"),
        ({"kind": "key", "keys": ["enter"]}, "Search", "searchhost.exe"),
        ({"kind": "open", "text": "notepad C:/notes.txt"}, "Notepad", "notepad.exe"),
    ):
        assert safety.evaluate_action(action, title, proc, level="trusted").verdict == "allow"

    # High-impact actions still require confirmation.
    for action, title, proc in (
        ({"kind": "click", "label": "Pay $50"}, "Checkout", "chrome.exe"),
        ({"kind": "click", "label": "Delete repository"}, "GitHub", "chrome.exe"),
        ({"kind": "click", "label": "Send"}, "Gmail", "chrome.exe"),
        ({"kind": "key", "keys": ["enter"]}, "general", "slack.exe"),
        ({"kind": "click", "label": "Continue", "confirm": True}, "Shop", "chrome.exe"),
        ({"kind": "open", "text": "powershell -c whoami"}, "Notepad", "notepad.exe"),
        ({"kind": "open", "text": "setup.ps1"}, "Notepad", "notepad.exe"),
        ({"kind": "open", "text": "file:///C:/Windows"}, "Notepad", "notepad.exe"),
        ({"kind": "key", "keys": ["win", "x"]}, "Desktop", "explorer.exe"),
        ({"kind": "type", "text": "Remove-Item C:/work -Recurse\n", "label": "List"}, "PowerShell", "windowsterminal.exe"),
        ({"kind": "type", "text": "rm -rf build\n"}, "Ubuntu", "windowsterminal.exe"),
        ({"kind": "type", "text": "git push --force origin main\n"}, "VS Code", "code.exe"),
        ({"kind": "type", "text": "cmd /c del secret.txt\n"}, "Terminal", "windowsterminal.exe"),
    ):
        dec = safety.evaluate_action(action, title, proc, level="trusted")
        assert dec.needs_confirm and dec.reason


def test_trusted_mode_tracks_destructive_terminal_command_across_steps_and_turns():
    # Single batch: type destructive command then press Enter.
    batch = safety.batch_decisions(
        [{"kind": "type", "text": "rm -rf /tmp/data"}, {"kind": "key", "keys": ["enter"]}],
        "Ubuntu", "windowsterminal.exe", level="trusted",
    )
    assert batch[0].verdict == "allow" and batch[1].needs_confirm

    # Across two model turns in the same terminal window.
    driver = _FakeDriver()
    driver.title, driver.identity = "Ubuntu", ("windowsterminal.exe", "")
    asked = []
    agent = make_agent(
        act({"kind": "type", "text": "Remove-Item C:/important"}),
        act({"kind": "key", "keys": ["enter"]}),
        DONE,
        driver=driver,
        confirm=lambda reason, summary: asked.append((reason, summary)) or False,
        safety_level="trusted",
    )
    report = agent.run("clean folder")
    assert report.status == "ask" and len(asked) == 1 and "destructive" in asked[0][0].lower()


def test_restricted_agent_hard_blocks_batch_and_mid_batch_window_switch():
    # Hard block stops the entire batch before running earlier clicks or asking confirmation.
    driver = _FakeDriver()
    confirm = MagicMock(return_value=True)
    agent = make_agent(
        act({"kind": "click", "x": 5, "y": 5, "label": "Focus"}, {"kind": "open", "text": "powershell"}),
        DONE,
        driver=driver,
        confirm=confirm,
        safety_level="restricted",
    )
    report = agent.run("open powershell")
    assert report.status == "stopped" and "Blocked in Restricted mode" in report.reply
    assert driver.calls == []
    confirm.assert_not_called()

    # Mid-batch switch into a terminal window also hard-blocks immediately.
    driver2 = _FakeDriver()
    orig_click = driver2.click

    def open_terminal(x, y, **kw):
        res = orig_click(x, y, **kw)
        driver2.hwnd = 99
        driver2.title, driver2.identity = "Windows PowerShell", ("windowsterminal.exe", "")
        return res

    driver2.click = open_terminal
    agent2 = make_agent(
        act({"kind": "click", "x": 5, "y": 5, "label": "Open app"}, {"kind": "type", "text": "dir\n"}),
        DONE,
        driver=driver2,
        confirm=lambda _r, _s: True,
        safety_level="restricted",
    )
    report2 = agent2.run("run dir")
    assert report2.status == "stopped" and "Blocked in Restricted mode" in report2.reply
    assert not any(c[0] == "type" for c in driver2.calls)


def test_unrestricted_skips_confirmations_but_keeps_kill_switches_and_injection_guards():
    driver = _FakeDriver()
    confirm = MagicMock(return_value=False)
    agent = make_agent(
        act({"kind": "open", "text": "powershell"}, {"kind": "click", "x": 5, "y": 5, "label": "Delete everything", "confirm": True}),
        DONE,
        driver=driver,
        confirm=confirm,
        safety_level="unrestricted",
    )
    report = agent.run("do everything")
    assert report.ok and report.actions == 2
    confirm.assert_not_called()

    # Physical kill switch (Esc / abort) still cancels immediately in unrestricted mode.
    agent_abort = make_agent(act({"kind": "click", "x": 5, "y": 5}), DONE, safety_level="unrestricted")
    assert agent_abort.run("go", should_abort=lambda: True).status == "cancelled"

    # Shell injection guard still refuses metacharacters regardless of level.
    with pytest.raises(ValueError):
        win32_input.launch("notepad & calc")


def test_allow_for_this_task_applies_only_to_current_run_and_never_bypasses_hard_blocks():
    asked = []

    def approve_task(reason, _summary):
        asked.append(reason)
        return safety.APPROVE_TASK

    client = MagicMock()
    client.decide.side_effect = [
        act({"kind": "click", "x": 5, "y": 5, "label": "Delete item 1"}),
        act({"kind": "click", "x": 6, "y": 6, "label": "Delete item 2"}),
        DONE,
        # Second separate task must ask again!
        act({"kind": "click", "x": 7, "y": 7, "label": "Delete item 3"}),
        DONE,
    ]
    agent = SkydiveAgent(
        client=client, capture=_FakeCapture(), driver=_FakeDriver(), confirm=approve_task, safety_level="trusted",
    )
    assert agent.run("clean up batch 1").ok
    assert len(asked) == 1  # step 2 skipped confirmation thanks to APPROVE_TASK
    assert agent.run("clean up batch 2").ok
    assert len(asked) == 2  # task approval reset for the new run

    # Even after APPROVE_TASK in Restricted mode, hard blocks STILL block.
    driver = _FakeDriver()
    agent_r = make_agent(
        act({"kind": "click", "x": 5, "y": 5, "label": "Button"}),
        act({"kind": "open", "text": "powershell"}),
        DONE,
        driver=driver,
        confirm=lambda _r, _s: safety.APPROVE_TASK,
        safety_level="restricted",
    )
    report_r = agent_r.run("click then shell")
    assert report_r.status == "stopped" and "Blocked in Restricted mode" in report_r.reply
    assert len(driver.calls) == 1  # only the confirmed click ran; powershell was blocked


def test_live_mode_unrestricted_skips_action_confirm_but_keeps_initial_consent(rig):  # noqa: F811
    agent, wire, _, _ = rig
    agent.safety_level = "unrestricted"
    wire.results = deque([live_act(dict(CLICK, label="Delete everything")), LIVE_DONE])
    assert agent.run("delete it").ok
    assert agent.confirm.call_count == 1  # initial live consent only


def test_live_mode_allow_for_this_task_skips_subsequent_confirmations(rig):  # noqa: F811
    agent, wire, _, _ = rig
    agent.safety_level = "trusted"
    agent.confirm.side_effect = [True, safety.APPROVE_TASK]
    wire.results = deque([
        live_act(dict(CLICK, label="Send message 1")),
        live_act(dict(CLICK, label="Send message 2")),
        LIVE_DONE,
    ])
    assert agent.run("send two").ok
    assert agent.confirm.call_count == 2  # initial consent + first Send (APPROVE_TASK)


def test_live_mode_restricted_confirms_ordinary_click(rig):  # noqa: F811
    agent, wire, _, _ = rig
    agent.safety_level = "restricted"
    wire.results = deque([live_act(dict(CLICK, label="Target")), LIVE_DONE])
    assert agent.run("click target").ok
    assert agent.confirm.call_count == 2  # initial consent + restricted click confirmation


def test_client_and_realtime_prompts_include_active_safety_level():
    ok = MagicMock(status_code=200)
    ok.__enter__.return_value = ok
    step = json.dumps({"kind": "answer", "say": "OK.", "actions": []})
    ok.iter_lines.return_value = iter([json.dumps({"choices": [{"message": {"content": step}}]})])
    session = MagicMock()
    session.post.return_value = ok

    client = CodexClient(model="local-vlm", base_url="http://localhost:11434/v1", session=session)
    client.decide("hi", b"jpg", safety_level="restricted")
    sys_msg = session.post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "RESTRICTED" in sys_msg and "blocked" in sys_msg

    # Realtime session instructions include safety guidance too.
    sent = []

    class FakeSocket:
        def __init__(self, _m, _k):
            self.events = deque([{"type": "session.created"}, {"type": "session.updated"}])

        def send(self, msg):
            sent.append(json.loads(msg))

        def poll(self):
            return self.events.popleft() if self.events else None

        def close(self):
            pass

    with (
        patch.dict("os.environ", {"OPENDIVE_USE_API_KEY": "1", "OPENAI_API_KEY": "k", "OPENDIVE_API_BASE_URL": ""}, clear=False),
        patch.object(realtime, "_Socket", FakeSocket),
    ):
        rt = realtime.RealtimeSession(CodexClient(), lambda: None, safety_level="restricted")
        rt.open()
    assert "RESTRICTED" in sent[0]["session"]["instructions"]


def test_approval_box_and_cli_confirm_support_allow_for_this_task(monkeypatch):
    _ = QApplication.instance() or QApplication([])
    captured = []

    def click_task(box):
        captured.append(box)
        task_btn = next(b for b in box.buttons() if "Allow for this task" in b.text())
        monkeypatch.setattr(box, "clickedButton", lambda: task_btn)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", click_task)
    assert main._approval_box("May send.", "Click Send", threading.Event(), allow_task=True) == safety.APPROVE_TASK

    # allow_task=False omits the task button (used for initial live-capture consent).
    captured.clear()
    monkeypatch.setattr(QMessageBox, "exec", lambda box: captured.append(box) or QMessageBox.StandardButton.Yes)
    assert main._approval_box("Allow live capture?", "Demo", threading.Event(), allow_task=False) is True
    assert not any("Allow for this task" in b.text() for b in captured[0].buttons())

    # CLI confirmation supports y / a / n.
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _p: "a")
    assert main._cli_confirm("r", "s") == safety.APPROVE_TASK
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    assert main._cli_confirm("r", "s") is True
    monkeypatch.setattr("builtins.input", lambda _p: "n")
    assert main._cli_confirm("r", "s") is False


def test_settings_safety_tab_and_unrestricted_confirmation_flow():
    _ = QApplication.instance() or QApplication([])
    dlg = SettingsDialog(email=None, model="m")
    changes = []
    dlg.safety_level_changed.connect(lambda lvl, sess: changes.append((lvl, sess)))
    try:
        # Default is Trusted; warning box is hidden.
        assert dlg._safety_btns["trusted"].isChecked()
        assert dlg._unrestricted_box.isHidden()

        # Switching to Restricted or Balanced emits immediately.
        dlg._safety_btns["restricted"].click()
        assert changes == [("restricted", False)]
        assert "Blocks shells" in dlg._safety_desc.text()

        # Clicking Unrestricted shows the warning first and does NOT emit until confirmed.
        dlg._safety_btns["unrestricted"].click()
        assert len(changes) == 1
        assert not dlg._unrestricted_box.isHidden()
        assert not dlg._unrestricted_actions.isHidden()
        assert dlg._session_only_cb.isChecked()  # defaults to session-only

        # Cancel reverts to Restricted without emitting.
        dlg._unrestricted_cancel.click()
        assert len(changes) == 1
        assert dlg._safety_btns["restricted"].isChecked()
        assert dlg._unrestricted_box.isHidden()

        # Confirming Unrestricted emits with session_only=True by default.
        dlg._safety_btns["unrestricted"].click()
        dlg._unrestricted_confirm.click()
        assert changes[-1] == ("unrestricted", True)
        assert dlg._unrestricted_actions.isHidden()

        # Unchecking session-only while active updates persistence live.
        dlg._session_only_cb.setChecked(False)
        assert changes[-1] == ("unrestricted", False)
    finally:
        dlg.deleteLater()


def test_orb_indicator_overlay_banner_and_desktop_controller_persistence(desktop):
    c = desktop.c
    c._clear_status()
    # Default level is Trusted.
    assert c._safety_level == "trusted"
    assert c._agent.safety_level == "trusted"
    assert c._orb._pill_spec()["text"] == "OpenDive"

    # Picking Unrestricted from the orb menu opens Settings to the warning instead of activating silently.
    c._orb.safety_level_requested.emit("unrestricted")
    assert c._safety_level == "trusted"
    assert c._settings is not None and not c._settings._unrestricted_box.isHidden()

    # Confirming with session-only=True activates Unrestricted in memory, updates orb + overlay,
    # and writes 'trusted' to .env so restarting resets to Trusted.
    c._settings._unrestricted_confirm.click()
    assert c._safety_level == "unrestricted"
    assert c._agent.safety_level == "unrestricted"
    assert c._orb._pill_spec()["lead"] == "unrestricted"
    c._clear_status()
    assert c._orb._pill_spec()["text"] == "Unrestricted"
    assert c._orb._pill_spec()["lead"] == "unrestricted"
    assert c._overlay._unrestricted is True
    assert desktop.saved[-1] == {"OPENDIVE_SAFETY_LEVEL": "trusted"}

    # Rendering both light and dark Unrestricted orb & overlay succeeds cleanly.
    for dark in (False, True):
        c._orb.set_dark_mode(dark)
        assert not c._orb.grab().isNull()
    c._overlay.set_active(True)
    for w in c._overlay._windows:
        assert w._unrestricted is True
        assert not w.grab().isNull()
    c._overlay.set_active(False)

    # Unchecking session-only persists 'unrestricted' to .env.
    c._settings._session_only_cb.setChecked(False)
    assert desktop.saved[-1] == {"OPENDIVE_SAFETY_LEVEL": "unrestricted"}

    # Switching back via orb menu applies immediately and clears the indicator.
    menu = c._orb.build_menu()
    safety_menus = [a.menu() for a in menu.actions() if a.menu() is not None and a.text().startswith("Safety:")]
    assert len(safety_menus) == 1
    menu.deleteLater()

    c._orb.safety_level_requested.emit("balanced")
    c._clear_status()
    assert c._safety_level == "balanced"
    assert c._agent.safety_level == "balanced"
    assert c._orb._pill_spec()["text"] == "OpenDive"
    assert c._overlay._unrestricted is False
    assert desktop.saved[-1] == {"OPENDIVE_SAFETY_LEVEL": "balanced"}

    c._settings.hide()


def test_cli_safety_level_flag_is_forwarded():
    with patch("main.SkydiveAgent.run", autospec=True, return_value=RunReport(True, "done", "OK")) as run:
        assert main.main(["--safety-level", "restricted", "Click", "button"]) == 0
        assert run.call_args.args[0].safety_level == "restricted"
        assert main.main(["Click", "button"]) == 0
        assert run.call_args.args[0].safety_level == "trusted"


def test_overlay_preserves_unrestricted_across_screen_rebuild():
    app = QApplication.instance() or QApplication([])
    orb = FloatingOrb(safety_level="unrestricted")
    overlay = ComputerUseOverlay(app)
    try:
        assert orb.safety_level == "unrestricted"
        assert "Unrestricted" in orb.toolTip()
        assert orb._pill_spec()["text"] == "Unrestricted"
        overlay.set_unrestricted(True)
        overlay._rebuild_windows()
        assert all(w._unrestricted for w in overlay._windows)
    finally:
        orb.close()
        orb.deleteLater()
        overlay.close()
