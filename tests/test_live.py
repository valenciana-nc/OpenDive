"""No real display, provider, OS input, voice or credentials needed."""
from __future__ import annotations

import json
import multiprocessing
import threading
import time
from collections import deque
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

import main
from opendive import live, live_window, realtime
from opendive.agent import SkydiveAgent
from opendive.client import CancelledError, CodexClient
from opendive.live_window import Sample, ScopeError, Window

CLICK = {"kind": "click", "x": 1000, "y": 0, "confirm": False, "label": "Target"}
KEY = {"kind": "key", "keys": ["tab"], "confirm": False, "label": "Next"}
DONE = {"kind": "done", "say": "Reached target", "actions": []}


def act(action):
    return {"kind": "act", "actions": [action], "say": "Working"}


class Wire:
    """Script the actual Realtime client events, not CodexClient.decide."""
    def __init__(self):
        self.events = deque([{"type": "session.created"}])
        self.sent = []
        self.results = deque([act(CLICK), DONE])
        self.closed = False
        self.on_reply = lambda response: None
        self.idle = lambda: None

    def send(self, message):
        assert not self.closed
        event = json.loads(message)
        self.sent.append(event)
        if event["type"] == "session.update":
            self.events.append({"type": "session.updated"})
        elif event["type"] == "response.create":
            info = {"metadata": event["response"]["metadata"], "id": str(len(self.sent))}
            self.events.append({"type": "response.created", "response": info})
            result = self.results.popleft()
            if result is None:
                return
            output = {"type": "message", "role": "assistant",
                      "content": [{"type": "output_text", "text": json.dumps(result)}]}
            reply = dict(info, status="completed", output=[output])
            self.on_reply(reply)
            self.events.append({"type": "response.done", "response": reply})

    def poll(self):
        if self.events:
            return self.events.popleft()
        self.idle()

    def close(self):
        self.closed = True


@pytest.fixture
def rig(monkeypatch):
    # Keep platform checks in production. Simulate Win32 only inside the live loop on other hosts.
    monkeypatch.setattr(live, "sys", MagicMock(platform="win32"))
    monkeypatch.setattr(live, "check_input", lambda: None)
    monkeypatch.setenv("OPENDIVE_USE_API_KEY", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-key")
    monkeypatch.setenv("OPENDIVE_API_BASE_URL", "")
    wire, feed = Wire(), MagicMock()
    socket = MagicMock(return_value=wire)
    monkeypatch.setattr(realtime, "_Socket", socket)
    monkeypatch.setattr(live, "WindowFeed", MagicMock(return_value=feed))
    target = MagicMock(wraps=Window(10, 2, 3, "Demo", -20, 40, 240, 140))
    target.title, target.pid = "Demo", 3
    target.active.return_value = True
    target.check.return_value = 20
    monkeypatch.setattr(Window, "select", MagicMock(return_value=target))
    feed.latest.side_effect = lambda version: Sample(version + 1, time.monotonic(), bytes([version]), 20,
                                                     b"jpeg" + bytes([version]))
    feed.verify.return_value = True
    feed.confirm.side_effect = lambda prompt, *args: prompt(*args)
    driver = MagicMock()
    driver.user_moved_mouse.return_value = False
    driver.cursor_pos.return_value = (0, 0)
    driver.live_click.side_effect = lambda x, y: (x, y)
    client = CodexClient()
    client.decide = MagicMock()
    agent = SkydiveAgent(client=client, driver=driver, confirm=MagicMock(return_value=True),
                         capture=MagicMock(max_edge=640), live_window="Demo")
    return agent, wire, feed, target


def test_single_persistent_session_bound_to_fresh_frames(rig):
    agent, wire, feed, target = rig
    events = []
    report = agent.run("hit target", on_event=lambda k, v: events.append((k, v)))
    assert report.ok and report.actions == 1 and report.steps == 2
    assert wire.closed and feed.close.call_count == 1
    assert ("capture", "Demo") in events and ("capture", "") in events
    assert any(k == "timing" and v["frame"] == 1 for k, v in events)
    assert [e["type"] for e in wire.sent] == ["session.update", "conversation.item.create", "response.create",
                                               "conversation.item.create", "response.create"]
    assert wire.sent[1]["item"]["content"][1]["type"] == "input_image"
    assert wire.sent[2]["response"]["metadata"]["frame"] == "1"
    assert wire.sent[4]["response"]["metadata"]["frame"] == "2"
    assert realtime._Socket.call_count == 1
    target.check.assert_any_call((219, 40))
    agent.driver.live_click.assert_called_once_with(219, 40)
    agent.capture.grab.assert_not_called()
    agent.client.decide.assert_not_called()


@pytest.mark.parametrize("field,value", [("id", "stale"), ("metadata", {"frame": "old"}), ("status", "cancelled")])
def test_unmatched_reply_never_acts_or_downgrades(rig, field, value):
    agent, wire, feed, _ = rig
    wire.on_reply = lambda reply: reply.update({field: value})
    report = agent.run("demo")
    assert report.status == "failed" and report.actions == 0 and wire.closed
    feed.close.assert_called_once()
    agent.driver.live_click.assert_not_called()
    agent.client.decide.assert_not_called()


@pytest.mark.parametrize("action", [CLICK, KEY])
@pytest.mark.parametrize("changes_at", [2, 3])
def test_changed_pixels_skip_stale_response_and_last_moment_race(rig, action, changes_at):
    agent, wire, feed, _ = rig
    wire.results[0] = act(action)
    feed.verify.side_effect = [True] * (changes_at - 1) + [False, True, True]
    report = agent.run("demo")
    assert report.ok and report.actions == 0
    agent.driver.live_click.assert_not_called()
    agent.driver.press_keys.assert_not_called()


def test_expired_decision(rig, monkeypatch):
    agent, wire, _, _ = rig
    wire.on_reply = lambda _: monkeypatch.setattr(live, "MAX_DECISION_AGE", -1)
    report = agent.run("demo")
    assert report.status == "stopped" and "expired" in report.reply
    agent.driver.live_click.assert_not_called()


@pytest.mark.parametrize("changed", [False, True])
def test_slow_approval_still_counts_unless_the_window_changed(rig, monkeypatch, changed):
    agent, wire, feed, _ = rig
    wire.results = deque([act(dict(CLICK, label="Send message")), DONE])
    now = [time.monotonic()]
    monkeypatch.setattr(live.time, "monotonic", lambda: now[0])

    def answer(reason, _label):
        if "Send" in reason:
            now[0] += 60  # longer than MAX_DECISION_AGE
            feed.verify.side_effect = [not changed, True, True, True]
        return True

    agent.confirm.side_effect = answer
    agent.run("send it")
    assert agent.driver.live_click.call_count == (0 if changed else 1)


def test_changed_target_and_changed_focus(rig):
    agent, wire, _, target = rig
    target.check.side_effect = [20, 20, ScopeError("Covered by another window")]
    assert agent.run("demo").status == "stopped"
    agent.driver.live_click.assert_not_called()


def test_stale_key_focus(rig):
    agent, wire, _, target = rig
    wire.results[0] = act(KEY)
    target.check.side_effect = [20, 20, 21]
    assert agent.run("demo").status == "stopped"
    agent.driver.press_keys.assert_not_called()
    agent.driver.focus_hwnd.assert_not_called()


def test_key_is_approved_then_reverified(rig):
    agent, wire, feed, _ = rig
    agent.safety_level = "balanced"
    wire.results[0] = act(dict(KEY, keys=["delete"]))
    assert agent.run("demo").ok
    assert agent.confirm.call_count == 2
    feed.confirm.assert_called_once()
    agent.driver.press_keys.assert_called_once_with(["delete"])


def test_permission_denied_before_network_or_capture(rig):
    agent, wire, _, _ = rig
    agent.confirm.return_value = False
    assert agent.run("demo").status == "ask"
    assert not wire.sent
    realtime._Socket.assert_not_called()
    live.WindowFeed.assert_not_called()


def test_confirm_denied(rig):
    agent, wire, _, _ = rig
    agent.confirm.side_effect = [True, False]
    wire.results[0] = act(dict(CLICK, label="Send message"))
    assert agent.run("demo").status == "ask"
    agent.driver.live_click.assert_not_called()


@pytest.mark.parametrize("when", ["handshake", "response", "before_input", "mouse"])
def test_interrupt_in_flight_and_close(rig, when):
    agent, wire, feed, _ = rig
    cancel = threading.Event()
    if when == "handshake":
        wire.events.clear()
    elif when in {"response", "mouse"}:
        wire.results[0] = None
    else:
        feed.verify.side_effect = lambda _: (cancel.set() if feed.verify.call_count == 3 else None) or True
    wire.idle = (lambda: setattr(agent.driver.user_moved_mouse, "return_value", True)) if when == "mouse" else cancel.set
    report = agent.run("demo", should_abort=cancel.is_set)
    assert report.status == "cancelled" and report.actions == 0 and wire.closed
    assert feed.close.call_count == (when != "handshake")
    agent.driver.live_click.assert_not_called()
    agent.driver.press_keys.assert_not_called()


@pytest.mark.parametrize("new_digest", [b"same", b"pixel change invisible in JPEG"])
def test_unchanged_and_old_frames_never_upload(rig, monkeypatch, new_digest):
    agent, wire, feed, _ = rig
    sample = Sample(1, time.monotonic(), b"same", 20, b"jpeg")
    feed.latest.side_effect = [replace(sample, captured=0), sample, replace(sample, version=4, digest=new_digest)]
    wire.on_reply = lambda _: monkeypatch.setattr(live, "UNCHANGED_TIMEOUT", 0)
    assert agent.run("demo").status == "stopped"
    assert sum(e["type"] == "conversation.item.create" for e in wire.sent) == 1
    agent.driver.live_click.assert_called_once()


def test_obsolete_before_send_uses_only_latest(rig):
    agent, wire, feed, _ = rig
    first = Sample(1, time.monotonic(), b"a", 20, b"old")
    feed.latest.side_effect = [first, replace(first, version=8, digest=b"new", jpeg=b"new")]
    feed.verify.side_effect = [False, True, True]
    wire.results[0] = DONE
    assert agent.run("demo").ok
    assert wire.sent[2]["response"]["metadata"]["frame"] == "8"
    assert len(wire.sent) == 3


@pytest.mark.parametrize("provider", ["oauth", "custom", "unsupported", "rejected"])
def test_fallback_is_explicit_and_never_widens_capture(rig, provider):
    agent, wire, _, _ = rig
    if provider == "oauth":
        agent.client._use_api_key = False
    elif provider == "custom":
        agent.client._base_url = "https://example.org"
    elif provider == "unsupported":
        agent.client._explicit_model = "screenshot-model"
    else:
        wire.events[0] = {"type": "error", "error": {"message": "dummy-key"}}
    result = agent.run("demo")
    assert not result.ok and "without --live-window" in result.reply
    assert "dummy-key" not in result.reply
    live.WindowFeed.assert_not_called()
    agent.client.decide.assert_not_called()
    agent.capture.grab.assert_not_called()
    if provider != "rejected":
        realtime._Socket.assert_not_called()


@pytest.mark.parametrize("action", [dict(CLICK, x=-1), dict(CLICK, y=1001), dict(CLICK, x=True),
                                    dict(CLICK, kind="open"), dict(KEY, keys=["alt", "tab"]),
                                    dict(KEY, keys=["win"]), dict(KEY, confirm="no")])
def test_reject_out_of_scope_actions(action):
    with pytest.raises(ValueError):
        realtime.parse_decision(json.dumps(act(action)))


def test_same_pixels_stable_but_change_and_return_get_new_id():
    target = MagicMock()
    target.check.return_value = 30
    first = Image.new("RGB", (100, 100))
    changed = first.copy()
    changed.putpixel((2, 3), (1, 1, 1))
    with patch.object(live_window, "_print_client", side_effect=[first.copy(), first.copy(), changed, first]):
        a = live_window._sample(target, 80, None)
        b = live_window._sample(target, 80, a)
        c = live_window._sample(target, 80, b)
        d = live_window._sample(target, 80, c)
    assert [a.version, b.version, c.version, d.version] == [1, 1, 2, 3]
    assert a.digest == d.digest and a.jpeg is b.jpeg


def test_shortcut_still_local_and_default_cli_is_legacy(rig):
    agent, wire, _, _ = rig
    assert agent.run("Open YouTube").ok
    agent.driver.launch.assert_called_once()
    agent.confirm.assert_not_called()
    assert not wire.sent
    with patch("main.SkydiveAgent.run", autospec=True, return_value=live.RunReport(True, "done", "Done")) as run:
        assert main.main(["Open", "Notepad"]) == 0
        assert run.call_args.args[0].live_window is None
        assert main.main(["--live-window", "Demo", "Click"]) == 0
        assert run.call_args.args[0].live_window == "Demo"


def test_qt_websocket_loopback_from_desktop_worker(monkeypatch):
    """Exercise Qt's real socket and worker event loop with an in-process local server."""
    from PyQt6.QtCore import QUrl
    from PyQt6.QtNetwork import QHostAddress, QNetworkRequest
    from PyQt6.QtWebSockets import QWebSocketServer
    from PyQt6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("OPENDIVE_USE_API_KEY", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-key")
    monkeypatch.setenv("OPENDIVE_API_BASE_URL", "")
    app = QApplication.instance() or QApplication([])
    server = QWebSocketServer("demo", QWebSocketServer.SslMode.NonSecureMode)
    assert server.listen(QHostAddress.SpecialAddress.LocalHost, 0)
    peers, urls, results, errors = [], [], [], []
    wire = Wire()

    def local_request(url):
        urls.append(url.toString())
        return QNetworkRequest(QUrl(f"ws://127.0.0.1:{server.serverPort()}"))

    monkeypatch.setattr("PyQt6.QtNetwork.QNetworkRequest", local_request)

    def accept():
        peer = server.nextPendingConnection()
        peers.append(peer)

        def respond(raw):
            wire.send(raw)
            while wire.events:
                peer.sendTextMessage(json.dumps(wire.poll()))

        peer.textMessageReceived.connect(respond)
        peer.sendTextMessage(json.dumps(wire.poll()))

    server.newConnection.connect(accept)

    def worker():
        session = realtime.RealtimeSession(CodexClient(), lambda: None)
        try:
            session.open()
            for i in (1, 2):
                shot = Sample(i, time.monotonic(), b"hash", 7, b"synthetic")
                results.append(session.decide("demo", shot, "test", lambda: True))
        except Exception as exc:
            errors.append(exc)
        finally:
            session.close()

    thread = threading.Thread(target=worker)
    thread.start()
    while thread.is_alive():
        app.processEvents()
        thread.join(0.002)
    server.close()
    assert not errors
    assert urls == [f"wss://api.openai.com/v1/realtime?model={realtime.DEFAULT_LIVE_MODEL}"]
    assert len(peers) == 1 and results == [act(CLICK), DONE]


class BlockedTarget:
    def __init__(self, started):
        self.started = started

    def check(self):
        self.started.set()
        time.sleep(30)
        raise AssertionError("Worker should be interrupted before any capture")


def test_cancel_interrupts_a_blocked_capture_and_reaps_the_process():
    started = multiprocessing.get_context("spawn").Event()

    def check():
        if started.is_set():
            raise CancelledError()

    feed = live_window.WindowFeed(BlockedTarget(started), 640, check)
    pid = feed.worker.pid
    try:
        with pytest.raises(CancelledError):
            feed.latest(0)
    finally:
        feed.close()
    assert started.is_set() and feed.pipe.closed
    assert all(child.pid != pid for child in multiprocessing.active_children())


def test_parse_decision_strips_markdown_fences_and_realtime_prunes_old_frames(rig):
    parsed = realtime.parse_decision("```json\n" + json.dumps(DONE) + "\n```")
    assert parsed["kind"] == "done"

    agent, wire, _, _ = rig
    wire.results = deque([act(CLICK), act(CLICK), DONE])
    report = agent.run("three frames")
    assert report.ok and report.steps == 3
    sent_types = [e["type"] for e in wire.sent]
    assert "conversation.item.delete" in sent_types


def test_mid_run_confirm_resyncs_cursor_after_dialog_click(rig):
    agent, wire, _, _ = rig
    agent.safety_level = "balanced"
    wire.results = deque([act(dict(KEY, keys=["delete"])), DONE])

    # Simulate user moving mouse to click "Yes" in the modal confirmation dialog.
    def confirm_and_move(reason, label):
        if "delete" in reason.lower() or label == "Next":
            agent.driver.cursor_pos.return_value = (500, 500)
            agent.driver.user_moved_mouse.side_effect = lambda exp: exp != (500, 500)
        return True

    agent.confirm.side_effect = confirm_and_move
    report = agent.run("delete item")
    assert report.ok and agent.confirm.call_count == 2
    agent.driver.press_keys.assert_called_once_with(["delete"])
