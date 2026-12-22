"""Skydive-speed action-batching agent with pixel-delta settling and mouse takeover."""
from __future__ import annotations

import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from . import safety, win32_input
from .capture import Frame, ScreenCapture, frame_diff
from .client import CancelledError, CodexClient, UnreadableReply

log = logging.getLogger("opendive.agent")

ConfirmFn = Callable[[str, str], bool | str]
EventFn = Callable[[str, Any], None]


@dataclass(frozen=True)
class RunReport:
    ok: bool
    status: str  # done | answer | ask | cancelled | stopped | failed
    reply: str
    steps: int = 0
    actions: int = 0
    elapsed_s: float = 0.0


# Only complete launch requests for known destinations enter the local path.
# Never treat arbitrary dictated text, arguments or protocols as launch targets.
_SITES = {
    "youtube": ("YouTube", "https://www.youtube.com/"),
    "youtube music": ("YouTube Music", "https://music.youtube.com/"),
    "google": ("Google", "https://www.google.com/"),
    "gmail": ("Gmail", "https://mail.google.com/"),
    "google maps": ("Google Maps", "https://maps.google.com/"),
    "google drive": ("Google Drive", "https://drive.google.com/"),
    "github": ("GitHub", "https://github.com/"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com/"),
}
_OPEN = re.compile(
    r"(?:(?:hey )?open ?dive )?(?:please )?(?:(?:can|could|would) you )?(?:please )?"
    r"(?:open(?: up)?|launch|start|go to|take me to|pull up) (?:my |the )?"
    r"(?P<site>[a-z. ]+?)(?: please)?"
)


def quick_launch(goal: str) -> tuple[str, str] | None:
    text = " ".join(goal.casefold().replace(",", " ").split()).rstrip(".?!")
    match = _OPEN.fullmatch(text)
    if not match:
        return None
    name = match["site"]
    if name in {"yt", "y t", "y.t", "y. t", "you tube", "youtube.com", "www.youtube.com"}:
        name = "youtube"
    # Speech recognition splits brand names ("chat gpt", "git hub", "g mail").
    return _SITES.get(name) or _SITES_COMPACT.get(name.replace(" ", ""))


_SITES_COMPACT = {key.replace(" ", ""): value for key, value in _SITES.items()}


def _coord(val: Any, default: float = -1.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _int_val(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _action_caption(action: dict) -> str:
    """Fallback live action caption for the OpenDive bubble when 'say' is omitted."""
    label = (action.get("label") or "").strip()
    if label:
        return label
    kind = action.get("kind") or ""
    if kind == "open":
        target = (action.get("text") or action.get("target") or "").strip()
        target = target.replace("https://", "").replace("http://", "").replace("www.", "").split("/")[0]
        return f"Opening {target}" if target else "Opening app…"
    if kind == "type":
        return "Typing…"
    if kind in {"click", "double_click", "right_click"}:
        return "Clicking…"
    if kind == "scroll":
        return "Scrolling…"
    if kind == "key":
        keys = "+".join(action.get("keys") or [])
        return f"Pressing {keys}" if keys else "Pressing key…"
    if kind == "wait":
        return "Waiting…"
    return "Working…"


class SkydiveAgent:
    """Fast vision + batched Win32 execution loop with instant physical interruption."""

    def __init__(
        self, *, client: CodexClient | None = None, capture: ScreenCapture | None = None,
        driver: Any = win32_input, confirm: ConfirmFn | None = None, max_steps: int = 25, timeout_s: float = 180.0,
        live_window: str | None = None, safety_level: str = safety.DEFAULT_LEVEL,
    ) -> None:
        self.client = client or CodexClient()
        self.capture = capture or ScreenCapture()
        self.driver, self.confirm = driver, confirm
        self.live_window = live_window
        self._safety_level = safety.normalize_level(safety_level)
        self.max_steps, self.timeout_s = max(1, int(max_steps)), max(5.0, float(timeout_s))
        self._histories: dict[int, deque[dict[str, Any]]] = {}

    @property
    def safety_level(self) -> str:
        return self._safety_level

    @safety_level.setter
    def safety_level(self, value: str) -> None:
        self._safety_level = safety.normalize_level(value)

    def run(
        self, goal: str, *, chat_id: int = 0, should_abort: Callable[[], bool] | None = None, on_event: EventFn | None = None,
    ) -> RunReport:
        goal = (goal or "").strip()
        if not goal:
            return RunReport(False, "failed", "Empty request.")
        history = self._histories.setdefault(chat_id, deque(maxlen=8))
        abort, emit = should_abort or (lambda: False), on_event or (lambda _k, _v: None)
        started, steps, total_actions = time.monotonic(), 0, 0
        deadline = started + self.timeout_s
        note, last_sig, last_probe, stalled, active_cu = "", None, None, 0, False
        unreadable = 0  # model replies in a row that made no sense
        launcher: str | None = None  # text typed into the Run box or Windows search so far
        terminal_typed: str | None = None  # text typed before Enter in the active terminal/editor
        last_term_hwnd = 0
        task_approved = False
        # Where the pointer should be. Set from the first action to the end of the run, so moving the
        # mouse stops the agent during keyboard steps and while the model is thinking too.
        expected_cursor: tuple[int, int] | None = None

        def took_mouse() -> bool:
            return expected_cursor is not None and self.driver.user_moved_mouse(expected_cursor)

        def check_cancel() -> None:
            if abort():
                raise CancelledError("Stopped by user.")
            if took_mouse():
                raise CancelledError("Paused — you took back the mouse.")
            if time.monotonic() >= deadline:
                raise TimeoutError("Task reached its time budget.")

        def allowed(reason: str, summary: str) -> bool:
            """Ask the user. The time they take to answer does not count toward the time limit."""
            nonlocal deadline, task_approved
            if task_approved:
                return True
            asked = time.monotonic()
            try:
                if self.confirm is None:
                    return False
                ans = self.confirm(reason, summary)
                if ans == safety.APPROVE_TASK:
                    task_approved = True
                    return True
                return bool(ans)
            finally:
                deadline += time.monotonic() - asked

        def finish(kind: str, reply: str) -> RunReport:
            # Remember unfinished tasks too, so that "try again" or "keep going" makes sense to the model.
            said = reply if kind in {"done", "answer", "ask"} else f"[Not finished: {reply}]"
            history.append({"role": "user", "content": [{"type": "input_text", "text": goal}]})
            history.append({"role": "assistant", "content": [{"type": "output_text", "text": said}]})
            return RunReport(kind in {"done", "answer"}, kind, reply, steps, total_actions, time.monotonic() - started)

        try:
            target = quick_launch(goal)
            if target:
                check_cancel()
                name, url = target
                steps = 1
                action = {"kind": "open", "text": url, "label": f"Open {name}"}
                reason = safety.check_batch([action], "", level=self.safety_level)
                if reason and not allowed(reason, action["label"]):
                    return finish("ask", f"Confirmation required: {reason}")
                emit("status", f"Opening {name}…")
                check_cancel()
                self.driver.launch(url)
                total_actions = 1
                return finish("done", f"Opening {name}.")

            if self.live_window is not None:
                from .live import LiveRun

                return LiveRun(self, goal, abort, emit).run()

            for step in range(self.max_steps):
                check_cancel()
                steps = step + 1
                active_hwnd = self.driver.foreground_hwnd()
                capture_point = (
                    self.driver.window_center(active_hwnd)
                    if active_hwnd and hasattr(self.driver, "window_center")
                    else None
                )
                frame = self.capture.grab(capture_point) if capture_point is not None else self.capture.grab()
                title = self.driver.foreground_title()
                emit("thinking", "Thinking…" if steps == 1 else "Checking screen…")
                try:
                    dec = self.client.decide(
                        goal, frame.jpeg, window_title=title, history=list(history), note=note,
                        should_abort=lambda: abort() or took_mouse() or time.monotonic() >= deadline,
                        safety_level=self.safety_level,
                    )
                except CancelledError:
                    check_cancel()  # say which of the three it was
                    raise
                except UnreadableReply as exc:
                    unreadable += 1
                    if unreadable > 2:
                        raise
                    log.warning("Asking the model again: %s", type(exc).__name__)
                    if unreadable == 1:
                        note = f"{note} Your last reply could not be read. Return exactly one JSON object.".strip()
                    continue
                unreadable = 0
                check_cancel()
                kind, say, actions = dec["kind"], dec["say"], dec["actions"]
                if kind in {"done", "answer", "ask"}:
                    reply = say or ("Done." if kind == "done" else "Need more details.")
                    return finish(kind, reply)
                if not actions:
                    note = "Returned act with empty actions; act or return done/answer."
                    continue

                sig = tuple(
                    (
                        a.get("kind"), a.get("x"), a.get("y"), a.get("x2"), a.get("y2"),
                        a.get("text"), tuple(a.get("keys") or ()), a.get("amount"), a.get("clear_first"),
                    )
                    for a in actions
                )
                if sig == last_sig and last_probe is not None and frame_diff(last_probe, frame.probe) < 0.015:
                    stalled += 1
                    if stalled >= 2:
                        return finish("stopped", "Screen did not change after repeating that step.")
                    note = "Previous identical batch caused no visible change; try a different target or shortcut."
                    continue
                stalled = 0

                for a in actions:
                    if say and not str(a.get("label") or "").strip():
                        a["label"] = say  # the policy reads labels, so an unlabelled step borrows the caption
                # Judge the window that is in front now; it may have changed while the model was thinking.
                level = self.safety_level
                front_hwnd = self.driver.foreground_hwnd()
                if front_hwnd != last_term_hwnd:
                    terminal_typed = None
                    last_term_hwnd = front_hwnd
                window = self._window(front_hwnd)
                decisions = safety.batch_decisions(
                    actions, *window, typed=launcher, terminal_typed=terminal_typed, level=level,
                )
                blocked = list(dict.fromkeys(d.reason for d in decisions if d.blocked and d.reason))
                if blocked:
                    return finish("stopped", f"Blocked in {safety.LEVEL_LABELS[level]} mode: " + "\n".join(blocked))
                reasons = [d.reason if d.needs_confirm else "" for d in decisions]
                reason = "\n".join(dict.fromkeys(filter(None, reasons)))
                if reason and not task_approved:
                    if not allowed(reason, safety.describe_batch(actions, *window[:2])):
                        return finish("ask", f"Confirmation required: {reason}")
                    if active_cu:
                        expected_cursor = self.driver.cursor_pos()  # the mouse was needed to answer
                    check_cancel()

                if not active_cu:
                    expected_cursor = self.driver.cursor_pos()
                    active_cu = True
                    emit("computer_use", True)
                emit("status", say or _action_caption(actions[0]))

                opened, before_hwnd = False, self.driver.foreground_hwnd()
                current_hwnd = before_hwnd
                executed_labels: list[str] = []
                failure = ""
                for idx, action in enumerate(actions):
                    check_cancel()
                    if idx > 0:
                        live_hwnd = self.driver.foreground_hwnd()
                        if live_hwnd and live_hwnd != before_hwnd:
                            if live_hwnd != current_hwnd:
                                terminal_typed = None
                            window = self._window(live_hwnd)
                            mid_level = self.safety_level
                            mid_dec = safety.evaluate_action(
                                action, *window, typed=launcher, terminal_typed=terminal_typed, level=mid_level,
                            )
                            if mid_dec.blocked:
                                return finish("stopped", f"Blocked in {safety.LEVEL_LABELS[mid_level]} mode: {mid_dec.reason}")
                            if mid_dec.needs_confirm and mid_dec.reason != reasons[idx] and not task_approved:
                                summary = safety.describe_batch([action], *window[:2])
                                if not allowed(mid_dec.reason, summary):
                                    return finish("ask", f"Confirmation required: {mid_dec.reason}")
                                expected_cursor = self.driver.cursor_pos()  # the mouse was needed to answer
                                check_cancel()
                            current_hwnd = live_hwnd
                    try:
                        new_cursor, did_open, did_exec = self._exec_one(action, frame, current_hwnd, emit, abort)
                    except (OSError, ValueError, win32_input.LaunchError) as exc:
                        # An unknown app or key is the model's to correct. The rest of the batch relied on it.
                        failure = f"{safety.describe(action)} failed: {exc}"
                        log.warning("Step failed (%s): %s", action.get("kind"), exc)
                        break
                    launcher = safety.follow_launcher(action, launcher)
                    terminal_typed = safety.follow_terminal(action, terminal_typed)
                    last_term_hwnd = current_hwnd
                    if new_cursor is not None:
                        expected_cursor = new_cursor
                    if did_open:
                        opened = True
                    if did_exec:
                        total_actions += 1
                        executed_labels.append(action.get("label") or action.get("kind", ""))
                    if action.get("kind") in {"click", "double_click", "right_click", "drag", "open"}:
                        updated_hwnd = self.driver.foreground_hwnd()
                        if updated_hwnd:
                            current_hwnd = updated_hwnd

                last_sig, last_probe = sig, frame.probe
                note = (
                    "Executed: " + ", ".join(executed_labels)
                    if executed_labels
                    else "" if failure else "Skipped invalid actions with missing coordinates."
                )
                if failure:
                    note = f"{note}. {failure} Try another way.".lstrip(". ")
                self._wait_for_settle(
                    frame.probe, before_hwnd, opened=opened, deadline=deadline,
                    check_cancel=check_cancel, capture_point=capture_point,
                )

            return finish("stopped", "Reached maximum steps before finishing.")
        except CancelledError as exc:
            return finish("cancelled", str(exc))
        except TimeoutError as exc:
            return finish("stopped", str(exc))
        except Exception as exc:
            log.exception("Agent run failed")
            return finish("failed", str(exc))
        finally:
            if active_cu:
                emit("computer_use", False)
            emit("cursor_clear", None)

    def _window(self, hwnd: int) -> tuple[str, str, str]:
        """(title, program, window class) for the safety policy."""
        identity = self.driver.window_identity(hwnd) if hasattr(self.driver, "window_identity") else ("", "")
        return (self.driver.foreground_title(), *identity)

    def _exec_one(
        self, action: dict[str, Any], frame: Frame, target_hwnd: int, emit: EventFn, abort: Callable[[], bool],
    ) -> tuple[tuple[int, int] | None, bool, bool]:
        kind = action.get("kind", "")
        xn, yn = _coord(action.get("x"), -1.0), _coord(action.get("y"), -1.0)
        pos = frame.to_screen(xn, yn) if xn >= 0 and yn >= 0 else None
        if pos is not None:
            emit("cursor", pos)

        if kind in {"click", "double_click", "right_click"}:
            if pos is None:
                return None, False, False
            return self.driver.click(*pos, button="right" if kind == "right_click" else "left", clicks=2 if kind == "double_click" else 1), False, True
        if kind == "type":
            cursor = self.driver.click(*pos) if pos is not None else None
            if pos is not None:
                time.sleep(0.03)
            elif target_hwnd and hasattr(self.driver, "focus_hwnd"):
                self.driver.focus_hwnd(target_hwnd)
            if action.get("clear_first"):
                self.driver.press_keys(["ctrl", "a"])
                time.sleep(0.02)
            self.driver.type_text(str(action.get("text") or ""))
            return cursor, False, True
        if kind == "key":
            keys = [str(k) for k in (action.get("keys") or ()) if k]
            if keys:
                if target_hwnd and hasattr(self.driver, "focus_hwnd"):
                    self.driver.focus_hwnd(target_hwnd)
                self.driver.press_keys(keys)
                return None, False, True
            return None, False, False
        if kind == "scroll":
            amount = _int_val(action.get("amount"), 360)
            if amount == 0:
                return None, False, False
            return self.driver.scroll(*(pos or self.driver.cursor_pos()), amount), False, True
        if kind == "drag":
            x2n, y2n = _coord(action.get("x2"), -1.0), _coord(action.get("y2"), -1.0)
            if pos is None or x2n < 0 or y2n < 0:
                return None, False, False
            dst = frame.to_screen(x2n, y2n)
            emit("cursor", dst)
            return self.driver.drag(*pos, *dst, should_abort=abort), False, True
        if kind == "open":
            self.driver.launch(str(action.get("text") or ""))
            return None, True, True
        if kind == "wait":
            wait_ms = max(50, min(3000, _int_val(action.get("amount"), 300)))
            end = time.monotonic() + wait_ms / 1000.0
            while time.monotonic() < end:
                if abort():
                    raise CancelledError("Stopped by user.")
                time.sleep(min(0.04, max(0.0, end - time.monotonic())))
            return None, False, True
        return None, False, False

    def _wait_for_settle(
        self, before_probe, before_hwnd: int, *, opened: bool, deadline: float, check_cancel,
        capture_point: tuple[int, int] | None = None,
    ) -> None:
        max_wait, min_wait = (1.4, 0.25) if opened else (0.32, 0.06)
        start, prev, changed = time.monotonic(), before_probe, False
        end = min(deadline, start + max_wait)
        while time.monotonic() < end:
            check_cancel()
            time.sleep(min(0.04, max(0.0, end - time.monotonic())))
            cur = self.capture.grab_probe(capture_point) if capture_point is not None else self.capture.grab_probe()
            elapsed = time.monotonic() - start
            if opened and self.driver.foreground_hwnd() != before_hwnd and elapsed >= min_wait:
                return
            if frame_diff(before_probe, cur) > 0.015:
                changed = True
            if changed and elapsed >= min_wait and frame_diff(prev, cur) < 0.008:
                return
            prev = cur
