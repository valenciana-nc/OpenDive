"""Opt-in, one-window vision loop. No automatic replay or scope expansion."""
from __future__ import annotations

import sys
import time
from contextlib import ExitStack

from . import safety
from .agent import RunReport
from .client import CancelledError
from .live_window import MAX_SAMPLE_AGE, ScopeError, Window, WindowFeed, check_input
from .realtime import FALLBACK, RealtimeSession, Unavailable
from .win32_input import InputBlocked, process_name

MAX_DECISION_AGE = 4.0
UNCHANGED_TIMEOUT = 4.0


class LiveRun:
    def __init__(self, agent, goal, abort, emit):
        self.agent, self.goal, self.abort, self.emit = agent, goal, abort, emit
        self.started = time.monotonic()
        self.asked, self.waited = None, 0.0  # when the open question was asked, and time spent on earlier ones
        self.steps = self.actions = 0
        self.cursor = None
        self.target = None

    def ask(self, prompt, *args):
        """Ask the user. The time they take to answer does not count toward the time limit."""
        self.asked = time.monotonic()
        try:
            return prompt(*args)
        finally:
            self.waited += time.monotonic() - self.asked
            self.asked = None

    def check_time(self):
        now = time.monotonic() if self.asked is None else self.asked
        if now - self.started - self.waited >= self.agent.timeout_s:
            raise TimeoutError("Task reached its time budget.")

    def check(self):
        if self.abort():
            raise CancelledError("Stopped by user.")
        self.check_time()
        if self.cursor is not None:
            check_input()
            if self.agent.driver.user_moved_mouse(self.cursor):
                raise CancelledError("Paused - you took back the mouse.")
            if not self.target.active():
                raise ScopeError("The approved window lost focus.")

    def report(self, kind, reply):
        return RunReport(kind in {"done", "answer"}, kind, reply, self.steps, self.actions,
                         time.monotonic() - self.started)

    def _wait_input_release(self, timeout_s: float = 1.5) -> None:
        """Let the user release mouse/modifier keys used to focus the window or click a dialog."""
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            if self.abort():
                raise CancelledError("Stopped by user.")
            try:
                check_input()
                return
            except CancelledError as exc:
                if "Escape" in str(exc):
                    raise
                time.sleep(0.02)

    def _wait_for_target_focus(self, timeout_s: float) -> None:
        end = time.monotonic() + timeout_s
        while not self.target.active():
            if self.abort():
                raise CancelledError("Stopped by user.")
            self.check_time()
            if time.monotonic() >= end:
                raise ScopeError("The approved window did not receive focus.")
            time.sleep(0.02)
        self._wait_input_release()
        self.cursor = self.agent.driver.cursor_pos()

    def run(self):
        try:
            self.check()
            level = getattr(self.agent, "safety_level", safety.DEFAULT_LEVEL)
            session = RealtimeSession(self.agent.client, self.check, safety_level=level)
            if sys.platform != "win32":
                raise ScopeError("Live window capture needs Windows.")
            self.target = Window.select(self.agent.live_window)
            label = f"{self.target.title} (PID {self.target.pid})"
            reason = (f"Allow live capture and single clicks or keys in this test window?\n"
                      f"Send the goal and changing window images to OpenAI {session.model}. "
                      "API charges may apply. Press Esc or move your mouse to stop.")
            approved = self.agent.confirm and self.ask(self.agent.confirm, reason, label)
            self.check()
            if not approved:
                return self.report("ask", "Live capture was not approved.")
            self.emit("computer_use", True)
            self.emit("status", "Focus the approved test window now.")
            self._wait_for_target_focus(10.0)
            self.target.check()
            with ExitStack() as cleanup:
                cleanup.callback(session.close)
                self.emit("status", "Connecting to OpenAI Realtime.")
                session.open()
                self.check()
                self.emit("capture", self.target.title)
                feed = WindowFeed(self.target, self.agent.capture.max_edge, self.check)
                cleanup.callback(feed.close)
                return self.loop(feed, session)
        except CancelledError as exc:
            return self.report("cancelled", str(exc))
        except (TimeoutError, ScopeError, InputBlocked) as exc:
            return self.report("stopped", str(exc))
        except Unavailable as exc:
            return self.report("failed", f"{exc} {FALLBACK}")
        except Exception:
            # Never log provider payloads, credentials or pixels.
            return self.report("failed", f"Live window or connection unavailable. {FALLBACK}")
        finally:
            self.emit("capture", "")
            self.emit("computer_use", False)

    def loop(self, feed, session):
        version, last_digest, last_jpeg, note = 0, None, None, "No actions yet."
        task_approved = False
        until = time.monotonic() + UNCHANGED_TIMEOUT
        while self.steps < self.agent.max_steps:
            self.check()
            sample = feed.latest(version)
            if (sample is None or sample.digest == last_digest or sample.jpeg == last_jpeg
                    or time.monotonic() - sample.captured > MAX_SAMPLE_AGE):
                if sample is not None and (sample.digest == last_digest or sample.jpeg == last_jpeg):
                    version = sample.version
                if time.monotonic() >= until:
                    return self.report("stopped", "No fresh, changed frame. Stopped without replaying input.")
                time.sleep(0.03)
                continue

            def fresh():
                return feed.verify(sample) and time.monotonic() - sample.captured <= MAX_SAMPLE_AGE

            self.emit("status", "Live capture - checking test window.")
            decision = session.decide(self.goal, sample, note, fresh)
            self.check()
            if decision is None:  # Superseded before upload.
                if time.monotonic() >= until:
                    raise ScopeError("No stable frame to send.")
                time.sleep(0.03)
                continue
            self.steps += 1
            version, last_digest, last_jpeg = sample.version, sample.digest, sample.jpeg
            until = time.monotonic() + UNCHANGED_TIMEOUT
            note = "Skipped stale result. No action taken."
            if not self.current(feed, sample):
                continue
            if decision["kind"] != "act":
                return self.report(decision["kind"], decision["say"] or "Finished.")
            action = decision["actions"][0]
            level = getattr(self.agent, "safety_level", safety.DEFAULT_LEVEL)
            dec = safety.evaluate_action(action, self.target.title, process_name(self.target.pid), level=level)
            if dec.blocked:
                return self.report("stopped", f"Blocked in {safety.LEVEL_LABELS[level]} mode: {dec.reason}")
            reason = dec.reason if dec.needs_confirm else ""
            waited = 0.0
            if reason and not task_approved:
                asked = time.monotonic()
                allowed = self.agent.confirm and self.ask(
                    feed.confirm, self.agent.confirm, reason, safety.describe(action))
                if allowed == safety.APPROVE_TASK:
                    task_approved = True
                if not allowed:
                    if self.abort():
                        raise CancelledError("Stopped by user.")
                    return self.report("ask", "Confirmation required. No action taken.")
                # Confirmation dialogs steal focus and require mouse/key input; re-sync before resuming.
                if not self.target.active() and hasattr(self.agent.driver, "focus_hwnd"):
                    self.agent.driver.focus_hwnd(self.target.hwnd)
                self._wait_for_target_focus(2.0)
                self.check()
                waited = time.monotonic() - asked
            self.emit("status", "Live capture - verifying input.")
            point = self.target.point(action["x"], action["y"]) if action["kind"] == "click" else None
            if not self.current(feed, sample, point, waited=waited):
                continue
            if point is not None:
                self.cursor = self.agent.driver.live_click(*point)
            else:
                self.agent.driver.press_keys(action["keys"])
            self.actions += 1
            self.emit("timing", {"frame": version, "action": action["kind"],
                                 "capture_to_input_ms": round((time.monotonic() - sample.captured) * 1000, 2)})
            feed.after_input()
            note = "Executed " + action["label"]
            until = time.monotonic() + UNCHANGED_TIMEOUT
        return self.report("stopped", "Reached the live step limit.")

    def current(self, feed, sample, point=None, *, waited=0.0):
        """Whether the window still looks as it did for this decision. Time spent asking you is not counted
        as age, because feed.verify() compares the window with the very image you were asked about."""
        self.check()
        if time.monotonic() - sample.captured - waited > MAX_DECISION_AGE:
            raise ScopeError("Live decision expired. No action taken.")
        if not feed.verify(sample):
            self.emit("status", "Live capture - skipped a changed frame.")
            return False
        if self.target.check(point) != sample.focus:
            raise ScopeError("Keyboard focus changed. No action taken.")
        self.check()
        return time.monotonic() - sample.captured - waited <= MAX_DECISION_AGE
