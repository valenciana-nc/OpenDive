"""Floating liquid orb with its tucked-in pill, status pill, breathing computer-use aura, and smooth ghost cursor."""
from __future__ import annotations

import math

from PyQt6.QtCore import QEasingCurve, QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QFont, QFontMetrics, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen,
    QPolygonF, QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QFrame, QLineEdit, QMenu, QTextEdit, QWidget

from . import safety
from .lava import animation_enabled, paint_orb, tint
from .settings import SettingsDialog as SettingsDialog
from .style import TOKENS, IconButton, icon, theme_qss
from .win32_input import _is_windows_gui, exclude_from_capture, focus_hwnd

BANNER_TEXT = "OpenDive is using your computer  ·  Move mouse or Esc to stop"
UNRESTRICTED_BANNER_TEXT = "OpenDive is using your computer (Unrestricted)  ·  Move mouse or Esc to stop"


def _ease_out(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1.0 - (1.0 - x) ** 3


def _phase(seconds: float, period: float) -> float:
    """Where a repeating motion is in its cycle, from 0 to 1."""
    return (seconds / period) % 1.0


class FloatingOrb(QWidget):
    """Floating liquid orb with a small pill tucked under it.

    Click the orb to type, hold it to talk, drag to move, right-click for the menu.
    Click the pill to start or stop hands-free listening, or to stop a running task or a spoken reply.
    """

    chat_submitted = pyqtSignal(str)
    settings_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    voice_hold_started = pyqtSignal()
    voice_hold_finished = pyqtSignal()
    hands_free_toggled = pyqtSignal(bool)
    muted_changed = pyqtSignal(bool)
    dark_mode_toggled = pyqtSignal(bool)
    safety_level_requested = pyqtSignal(str)
    login_requested = pyqtSignal()
    logout_requested = pyqtSignal()
    quit_requested = pyqtSignal()
    moved = pyqtSignal()

    IDLE, LISTENING, THINKING, SPEAKING = "idle", "listening", "thinking", "speaking"
    # W_CLOSED fits the orb-hover hint, so hovering never resizes the window or cuts the hint off.
    W_CLOSED, W_OPEN, HEIGHT, OPEN_HEIGHT = 200, 404, 110, 130
    ORB_R = 32.
    ORB_Y = 54.
    # The pill tucks under the orb like OpenAgent's mascot name tag.
    PILL_H, PILL_TUCK, PILL_MIN_W, PILL_MAX_W = 24., 10., 80., 300.
    BAR_H = 40.
    BEAD_R = 9.
    SIDE_PAD = 13
    BUBBLE_RECT = QRectF(W_CLOSED / 2 - PILL_MIN_W / 2, ORB_Y + ORB_R - PILL_TUCK, PILL_MIN_W, PILL_H)
    PLAY_BTN_CENTER = QPointF(BUBBLE_RECT.right() - 3 - BEAD_R, BUBBLE_RECT.center().y())

    def __init__(self, *, account_label=lambda: None, dark: bool = False,
                 safety_level: str = safety.DEFAULT_LEVEL) -> None:
        super().__init__()
        self._account_label = account_label
        self.state, self.hands_free, self.muted, self.dark = self.IDLE, False, False, bool(dark)
        self.safety_level = safety.normalize_level(safety_level)
        self._status_text = ""
        self._chat_open = self._dragging = self._hold_active = False
        self._attention = self._done = False
        self._hover: str | None = None
        self._bar_shift = 0
        self._bubble_shift = 0
        self._press_zone: str | None = None
        self._drag_offset: QPoint | None = None
        self._press_global: QPointF | None = None
        self._flow = 0.0
        self._last_t = 0.0
        self._pop_t0: float | None = None
        self._open_t0 = -1.0
        self._open_from = self.PILL_MIN_W
        self._spec_key: tuple = ()
        self._spec_t0 = -1.0
        self._pill_w = self.PILL_MIN_W

        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self, interval=33, timeout=self.update)
        self._hold_timer = QTimer(self, singleShot=True, interval=260, timeout=self._on_hold)

        self.setFixedSize(self.W_CLOSED, self.HEIGHT)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setToolTip(
            "Unrestricted mode (no confirmations) · Click to type · Hold to talk · Right-click for options"
            if self.safety_level == "unrestricted"
            else "Click to type · Hold to talk · Right-click for options"
        )
        self.setWindowTitle("OpenDive")

        self._input = QLineEdit(self, placeholderText="Ask OpenDive…")
        self._listen = IconButton("Hands-free", 28)
        self._listen.setParent(self)
        self._listen.clicked.connect(self.toggle_listening)
        self._listen.hide()
        self._send = IconButton("Send", 28)
        self._send.setParent(self)
        self._send.clicked.connect(self._submit)
        self._send.hide()
        for btn in (self._listen, self._send):
            btn.setIconSize(QSize(15, 15))
        bar = self._bar_rect()
        self._input.setGeometry(int(bar.left()) + 16, int(bar.top()) + 2, int(bar.width()) - 16 - 2 * 28 - 18, 36)
        self._send.move(int(bar.right()) - 6 - 28, int(bar.top()) + 6)
        self._listen.move(int(bar.right()) - 6 - 28 - 4 - 28, int(bar.top()) + 6)
        font = QFont("Segoe UI Variable Text")
        font.setPointSizeF(10.5)
        self._input.setFont(font)
        self._apply_input_style()
        self._input.returnPressed.connect(self._submit)
        self._input.installEventFilter(self)
        self._input.hide()

    # ----- look ---------------------------------------------------------------------------

    def _palette(self) -> dict:
        if self.dark:
            return {"paper": QColor("#2c2c2c"), "ink": QColor("#f4f4f6"), "muted": QColor("#a1a1a1"),
                    "accent": tint(167, 129, 250), "edge": QColor(255, 255, 255, 18), "shadow": 3}
        return {"paper": QColor("#ffffff"), "ink": QColor("#232329"), "muted": QColor("#76747e"),
                "accent": tint(117, 54, 196), "edge": QColor(0, 0, 0, 12), "shadow": 1}

    def _apply_input_style(self) -> None:
        self._voice_icon()
        h = tint(147, 121, 225)
        self._listen.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 14px; }"
            f"QPushButton:hover {{ background: rgba({h.red()}, {h.green()}, {h.blue()}, 45); }}"
        )
        self._send.set_action("Send", "up", "#ffffff")
        self._send.setStyleSheet(f"QPushButton {{ background: {tint(117, 54, 196).name()}; border: none; border-radius: 14px; }}"
                                 f"QPushButton:hover {{ background: {tint(142, 90, 216).name()}; }}")
        fg = "#f4f4f6" if self.dark else "#141417"
        self._input.setStyleSheet(f"QLineEdit {{ background: transparent; border: none; color: {fg}; padding: 0; }}")

    def _voice_icon(self):
        if self.muted:
            self._listen.set_action("Unmute", "mute", tint(141, 80, 221).name())
        elif self.hands_free:
            self._listen.set_action("Stop hands-free listening", "stop", self._palette()["accent"].name())
        else:
            self._listen.set_action("Start hands-free listening", "wave", "#cdc8df" if self.dark else "#646171")

    def set_dark_mode(self, dark: bool) -> None:
        self.dark = bool(dark)
        self._apply_input_style()
        self.update()

    def refresh_colors(self) -> None:
        """Repaint after the orb color preset changes."""
        self._apply_input_style()
        self.update()

    @staticmethod
    def _pill_font() -> QFont:
        font = QFont("Segoe UI Variable Text")
        font.setPointSizeF(9.4)
        font.setWeight(QFont.Weight.Medium)
        return font

    # ----- the pill -----------------------------------------------------------------------

    def _pill_action(self) -> str:
        """What clicking the pill does, shown as a small round bead."""
        if self.state in (self.THINKING, self.SPEAKING):
            return "stop"
        if self.muted:
            return "unmute"
        return "pause" if self.hands_free else "play"

    def _pill_spec(self, hover: str | None = None) -> dict:
        """The pill's contents: a leading mark, one line of text and an optional bead."""
        action = self._pill_action()
        bead = action  # always shown, not only while the pointer is over the pill
        if self._attention:
            return {"lead": "amber", "text": "Needs your OK"}
        if self.state == self.THINKING:
            return {"lead": "spinner", "text": self._status_text or "Working", "shimmer": True, "bead": "stop"}
        if self.state == self.LISTENING:
            return {"lead": "bars", "text": "Listening", "bead": bead}
        if self.state == self.SPEAKING:
            return {"lead": "check" if self._done and self._status_text else None,
                    "text": self._status_text or "Speaking", "dots": True, "bead": bead}
        if self._status_text:
            lead = "check" if self._done else ("unrestricted" if self.safety_level == "unrestricted" else None)
            return {"lead": lead, "text": self._status_text, "bead": bead}
        if self.muted:
            return {"lead": "mute", "text": "Muted", "dim": True, "bead": bead}
        if hover == "orb":
            return {"text": "Click · Hold to talk", "bead": bead}
        if self.hands_free:
            return {"lead": "bars", "text": "Listening", "bead": bead}
        if self.safety_level == "unrestricted":
            return {"lead": "unrestricted", "text": "Unrestricted", "bead": bead}
        return {"text": "OpenDive", "bead": bead}

    _LEAD_W = {"bars": 14., "spinner": 11., "amber": 7., "unrestricted": 7., "mute": 13., "check": 18.}

    def _pill_layout(self, spec: dict, bead: bool) -> tuple[float, float]:
        """Return (room for everything but the text, natural text width)."""
        lead = spec.get("lead")
        lead_w = self._LEAD_W.get(lead, 0.)
        fixed = (3. if lead == "check" else 10.) + (3. if bead else 10.) + lead_w
        fixed += (6. if lead_w else 0.) + (6. + 2 * self.BEAD_R if bead else 0.) + (16. if spec.get("dots") else 0.)
        return fixed, QFontMetricsF(self._pill_font()).horizontalAdvance(spec["text"])

    def fits_pill(self, text: str) -> bool:
        """Whether the pill can show all of the text. Longer answers need a ReplyCard."""
        fixed, text_w = self._pill_layout({"lead": "check", "text": " ".join((text or "").split())}, True)
        return fixed + text_w <= self.PILL_MAX_W

    def _pill_target(self, spec: dict | None = None, *, reserve_bead: bool = False) -> float:
        spec = spec or self._pill_spec(self._hover)
        fixed, text_w = self._pill_layout(spec, bool(spec.get("bead")) or reserve_bead)
        return max(self.PILL_MIN_W, min(self.PILL_MAX_W, fixed + text_w))

    def _pill_rect(self) -> QRectF:
        w = self._pill_w if self._timer.isActive() else self._pill_target()
        w = min(w, self.width() - 2 * self.SIDE_PAD)
        return QRectF(self.width() / 2 - w / 2, self.ORB_Y + self.ORB_R - self.PILL_TUCK, w, self.PILL_H)

    def _bar_rect(self) -> QRectF:
        return QRectF(12, self.ORB_Y + self.ORB_R - self.PILL_TUCK, self.W_OPEN - 24, self.BAR_H)

    def _play_btn_center(self) -> QPointF:
        r = self._pill_rect()
        return QPointF(r.right() - 3 - self.BEAD_R, r.center().y())

    def _closed_width(self) -> int:
        # Leave room for the hover bead so the window never resizes under the pointer.
        pill = self._pill_target(self._pill_spec(), reserve_bead=self.state != self.THINKING)
        return max(self.W_CLOSED, math.ceil(pill + 2 * self.SIDE_PAD))

    def _orb_center(self) -> QPointF:
        return QPointF(self.width() / 2.0, self.ORB_Y)

    def _hit_zone(self, pos: QPointF) -> str | None:
        if not self._chat_open and self._pill_rect().contains(pos):
            return "bubble"
        c = self._orb_center()
        if math.hypot(pos.x() - c.x(), pos.y() - c.y()) <= self.ORB_R + 2.0:
            return "orb"
        if self._chat_open and self._bar_rect().adjusted(0, -2, 0, 2).contains(pos):
            return "chat"
        return None

    def _should_animate(self) -> bool:
        if not self.isVisible() or not animation_enabled(self):
            return False
        frozen = self.muted and self.state == self.IDLE and not self._attention
        if not frozen:
            return True
        # Keep animating briefly while pill width/bar/pop settles, then pause to avoid idle CPU usage.
        now = self._clock.elapsed() / 1000.0
        settling_pill = abs(self._pill_w - self._pill_target()) >= 0.5
        settling_fade = self._spec_t0 >= 0.0 and (now - self._spec_t0) < 0.22
        settling_open = self._open_t0 >= 0.0 and (now - self._open_t0) < 0.26
        return settling_pill or settling_fade or settling_open or self._pop_t0 is not None

    def _sync_timer(self) -> None:
        want = self._should_animate()
        # The idle orb drifts slowly, so 20 frames a second look the same as 30.
        calm = self.state == self.IDLE and self._hover is None and not (self._chat_open or self._attention)
        if self._timer.interval() != (50 if calm else 33):
            self._timer.setInterval(50 if calm else 33)
        if want and not self._timer.isActive():
            self._last_t = self._clock.elapsed() / 1000.0
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()

    def _refit(self) -> None:
        """Grow or shrink the window around the orb so the pill fits, keeping the orb in place."""
        if self._chat_open:
            self._sync_timer()
            self.update()
            return
        target_w = self._closed_width()
        if target_w != self.width():
            anchor = self.pos() + self._orb_center().toPoint()
            self.setFixedSize(target_w, self.HEIGHT)
            origin = anchor - self._orb_center().toPoint()
            grown = target_w > self.W_CLOSED
            if not grown:
                origin.setX(origin.x() - self._bubble_shift)
                self._bubble_shift = 0
            if self.screen():
                bounds = self.screen().availableGeometry()
                requested = origin.x()
                origin.setX(max(bounds.left(), min(origin.x(), bounds.right() + 1 - self.width())))
                if grown:
                    self._bubble_shift += origin.x() - requested
            self.move(origin)
        self._sync_timer()
        self.update()

    # ----- state from the app -------------------------------------------------------------

    def set_status_text(self, text: str) -> None:
        clean = " ".join((text or "").split())[:120]
        if clean == self._status_text:
            return
        self._status_text = clean
        if not clean:
            self._done = False
        self._refit()

    def set_state(self, state: str) -> None:
        self.state = state
        if state in (self.THINKING, self.LISTENING):
            self._done = False
        self._refit()

    def set_hands_free(self, enabled: bool) -> None:
        self.hands_free = bool(enabled)
        self._voice_icon()
        self._refit()

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)
        self._voice_icon()
        self.muted_changed.emit(self.muted)
        self._refit()

    def set_attention(self, on: bool) -> None:
        """Glow amber while OpenDive waits for you to approve something."""
        self._attention = bool(on)
        self._refit()

    def set_safety_level(self, level: str) -> None:
        """Update the displayed safety level (shows a warning indicator in Unrestricted mode)."""
        self.safety_level = safety.normalize_level(level)
        if self.safety_level == "unrestricted":
            self.setToolTip("Unrestricted mode (no confirmations) · Click to type · Hold to talk · Right-click for options")
        else:
            self.setToolTip("Click to type · Hold to talk · Right-click for options")
        self._refit()

    def flash_done(self, ok: bool) -> None:
        """A quick pop and a green check after a task finishes."""
        self._done = bool(ok)
        if ok and self._timer.isActive():
            self._pop_t0 = self._clock.elapsed() / 1000.0
        self._refit()

    # ----- quick bar ----------------------------------------------------------------------

    def toggle_chat(self, open_state: bool | None = None) -> None:
        hidden = not self.isVisible()
        target = (hidden or not self._chat_open) if open_state is None else bool(open_state)
        if target and hidden:
            self.show()
            self.raise_()
        if target == self._chat_open:
            if target:
                if _is_windows_gui():
                    focus_hwnd(int(self.winId()))
                self.activateWindow()
                self._input.setFocus()
            return
        # Leave the orb under the pointer as the bar expands, even on a screen edge.
        anchor = self.pos() + self._orb_center().toPoint()
        self._open_from = self._pill_rect().width()
        self._open_t0 = self._clock.elapsed() / 1000.0
        self._chat_open = target
        closed_w = self._closed_width()
        self.setFixedSize(self.W_OPEN if target else closed_w, self.OPEN_HEIGHT if target else self.HEIGHT)
        origin = anchor - self._orb_center().toPoint()
        if not target:
            origin.setX(origin.x() - self._bar_shift)
            self._bar_shift = 0
            if closed_w <= self.W_CLOSED and self._bubble_shift:
                origin.setX(origin.x() - self._bubble_shift)
                self._bubble_shift = 0
        if self.screen():
            bounds = self.screen().availableGeometry()
            requested = origin.x()
            origin.setX(max(bounds.left(), min(origin.x(), bounds.right() + 1 - self.width())))
            if target:
                self._bar_shift = origin.x() - requested
        self.move(origin)
        self.moved.emit()
        self._send.setVisible(target)
        self._listen.setVisible(target)
        if target:
            self._input.show()
            if _is_windows_gui():
                focus_hwnd(int(self.winId()))
            self.activateWindow()
            self._input.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self._input.hide()
        self._sync_timer()
        self.update()

    def _submit(self) -> None:
        text = self._input.text().strip()
        if text:
            self._input.clear()
            self.toggle_chat(False)
            self.chat_submitted.emit(text)

    def keep_draft(self, text: str) -> None:
        """Put text back into the quick bar, unless something new was typed there since."""
        if not self._input.text().strip():
            self._input.setText(text)

    # ----- events -------------------------------------------------------------------------

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj is self._input and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.toggle_chat(False)
            return True
        return super().eventFilter(obj, event)

    def _cancel_hold(self) -> None:
        self._hold_timer.stop()
        if self._hold_active:
            self._hold_active = False
            self.voice_hold_finished.emit()
        self._drag_offset = self._press_global = self._press_zone = None
        self._dragging = False

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        exclude_from_capture(self)
        if animation_enabled(self):
            self._last_t = self._clock.elapsed() / 1000.0
            self._pill_w = self._pill_target()
            self._sync_timer()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._cancel_hold()
        self._timer.stop()
        super().hideEvent(event)

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        self.moved.emit()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._set_hover(None)
        super().leaveEvent(event)

    def _set_hover(self, zone: str | None) -> None:
        if zone != self._hover:
            self._hover = zone
            self.setCursor(Qt.CursorShape.PointingHandCursor if zone in ("orb", "bubble") else Qt.CursorShape.ArrowCursor)
            self._sync_timer()
            self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            zone = self._hit_zone(event.position())
            if zone is None:
                return
            self._press_zone = zone
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._press_global, self._dragging, self._hold_active = event.globalPosition(), False, False
            if zone == "orb":
                self._hold_timer.start()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._cancel_hold()
            # Anywhere on the orb or its pill opens the menu (Quit is at the bottom).
            self._show_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if not event.buttons():
            self._set_hover(self._hit_zone(event.position()))
            return
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton and not self._hold_active:
            if self._press_global and (event.globalPosition() - self._press_global).manhattanLength() > 4:
                self._bar_shift = 0
                self._bubble_shift = 0
                self._dragging = True
                self._hold_timer.stop()
            if self._dragging:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._hold_timer.stop()
            if self._hold_active:
                self._hold_active = False
                self.voice_hold_finished.emit()
            elif not self._dragging:
                if self._press_zone == "bubble":
                    if self._pill_action() == "stop":
                        self.stop_requested.emit()
                    else:
                        self.toggle_listening()
                elif self._press_zone == "orb":
                    self.toggle_chat()
            self._drag_offset = self._press_global = self._press_zone = None
            self._dragging = False
            event.accept()

    def toggle_listening(self) -> None:
        if self.muted:
            self.set_muted(False)
            return
        self.hands_free_toggled.emit(not self.hands_free)

    def _on_hold(self) -> None:
        if self._drag_offset is not None and not self._dragging and self._press_zone == "orb":
            self._hold_active = True
            self.voice_hold_started.emit()

    def build_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(theme_qss(self.dark))
        menu.addAction("Settings…", self.settings_requested.emit)
        menu.addAction("Quick chat bar", lambda: self.toggle_chat(True))
        hf = menu.addAction("Hands-free voice")
        hf.setCheckable(True)
        hf.setChecked(self.hands_free)
        hf.setEnabled(not self.muted)
        hf.toggled.connect(self.hands_free_toggled.emit)
        menu.addAction("Unmute" if self.muted else "Mute", lambda: self.set_muted(not self.muted))
        dm = menu.addAction("Dark mode")
        dm.setCheckable(True)
        dm.setChecked(self.dark)
        dm.toggled.connect(self.dark_mode_toggled.emit)
        safety_menu = menu.addMenu(f"Safety: {safety.LEVEL_LABELS[self.safety_level]}")
        safety_menu.setStyleSheet(theme_qss(self.dark))
        for lvl in safety.LEVELS:
            label = safety.LEVEL_LABELS[lvl]
            if lvl == "unrestricted" and self.safety_level != "unrestricted":
                label += "…"
            act = safety_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(lvl == self.safety_level)
            act.triggered.connect(lambda _=False, name=lvl: self.safety_level_requested.emit(name))
        menu.addSeparator()
        email = self._account_label()
        if email:
            menu.addAction(f"ChatGPT: {email}").setEnabled(False)
            menu.addAction("Sign out", self.logout_requested.emit)
        else:
            menu.addAction("Sign in with ChatGPT", self.login_requested.emit)
        menu.addSeparator()
        menu.addAction("Hide orb", self.hide)
        menu.addAction("Quit OpenDive", self.quit_requested.emit)
        return menu

    def _show_menu(self, pos: QPoint) -> None:
        menu = self.build_menu()
        # A tool window that never activated can lose the popup at once; take focus first.
        self.raise_()
        self.activateWindow()
        menu.exec(pos)
        menu.deleteLater()

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        # Keyboard menu key / Shift+F10; mouse right-clicks are handled on press.
        if event.reason() != event.Reason.Mouse:
            self._show_menu(event.globalPos())
        event.accept()

    # ----- painting -----------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        live = self._timer.isActive()
        now = self._clock.elapsed() / 1000.0 if live else 0.
        dt = min(0.1, max(0., now - self._last_t))
        self._last_t = now
        frozen = self.muted and self.state == self.IDLE
        flow = {self.LISTENING: 2.2, self.THINKING: 2.6, self.SPEAKING: 1.8}.get(
            self.state, 1.3 if self.hands_free else 1.0)
        if live and not frozen:
            self._flow += dt * flow
        spec = self._pill_spec(self._hover)
        key = (spec.get("lead"), spec["text"], spec.get("bead"), spec.get("dots"))
        if key != self._spec_key:
            self._spec_key, self._spec_t0 = key, now
        target = self._pill_target(spec)
        self._pill_w = self._pill_w + (target - self._pill_w) * min(1.0, dt * 14) if live else target
        if abs(target - self._pill_w) < .5:
            self._pill_w = target  # land exactly, or the text stays one pixel short and shows "…"

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self._palette()
        c = self._orb_center()
        self._paint_effects(p, c, now, live)
        self._paint_orb(p, c, now, live, frozen)
        if self._chat_open:
            full = self._bar_rect()
            grow = _ease_out((now - self._open_t0) / 0.22) if live else 1.0
            w = self._open_from + (full.width() - self._open_from) * grow
            h = self.PILL_H + (self.BAR_H - self.PILL_H) * grow
            self._paper(p, QRectF(full.center().x() - w / 2, full.top(), w, h), pal)
        else:
            rect = self._pill_rect()
            self._paper(p, rect, pal)
            p.setOpacity(_ease_out((now - self._spec_t0) / 0.18) if live else 1.0)
            self._paint_pill(p, rect, spec, pal, now, live)
            p.setOpacity(1.0)
        p.end()
        if frozen:
            self._sync_timer()

    def _paper(self, p: QPainter, rect: QRectF, pal: dict) -> None:
        """OpenAgent's name-tag paper: white (or raised grey), a hairline and a soft 6px shadow."""
        p.setPen(Qt.PenStyle.NoPen)
        for spread, alpha in ((6, 5), (4, 7), (2, 9)):
            r = rect.adjusted(-spread, -spread + 1, spread, spread + 1)
            p.setBrush(QColor(0, 0, 0, alpha * pal["shadow"]))
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setBrush(pal["paper"])
        p.setPen(QPen(pal["edge"], 1))
        inner = rect.adjusted(.5, .5, -.5, -.5)
        p.drawRoundedRect(inner, inner.height() / 2, inner.height() / 2)

    def _paint_effects(self, p: QPainter, c: QPointF, now: float, live: bool) -> None:
        r = self.ORB_R
        light = tint(167, 129, 250)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._hover == "orb" and not self._chat_open and self.state == self.IDLE:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tint(167, 129, 250, 46))
            p.drawEllipse(c, r + 4, r + 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
        if self.safety_level == "unrestricted" and not self._attention and not self.muted:
            ring_col = QColor(TOKENS[self.dark]["danger"])
            ring_col.setAlpha(190)
            p.setPen(QPen(ring_col, 2.0))
            p.drawEllipse(c, r + 2.5, r + 2.5)
        halo = QColor(245, 158, 11) if self._attention else light if self.state == self.SPEAKING else None
        if self._attention:
            glow = QRadialGradient(c, r + 16)
            glow.setColorAt(r / (r + 16), QColor(245, 158, 11, 120))
            glow.setColorAt(1, QColor(245, 158, 11, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(c, r + 16, r + 16)
            p.setBrush(Qt.BrushStyle.NoBrush)
        if halo is not None and live:
            ph = _phase(now, 1.6)
            col = QColor(halo)
            col.setAlpha(round(150 * (1 - ph)))
            p.setPen(QPen(col, 2 + 4 * (1 - ph)))
            p.drawEllipse(c, r + 2 + 13 * ph, r + 2 + 13 * ph)
        if live and (self.state == self.LISTENING or (self.hands_free and self.state == self.IDLE and not self.muted)):
            # Ripples follow your voice; one slow ripple while hands-free waits.
            rings = ((1.6, 0.), (1.6, .5)) if self.state == self.LISTENING else ((3.2, 0.),)
            for period, offset in rings:
                ph = (_phase(now, period) + offset) % 1.0
                col = QColor(light)
                col.setAlpha(round((190 if self.state == self.LISTENING else 90) * (1 - ph)))
                p.setPen(QPen(col, 1.5))
                rr = r * (1 + .62 * _ease_out(ph))
                p.drawEllipse(c, rr, rr)
        if self.state == self.THINKING:
            # A comet of light circles the orb while it works.
            comet = QConicalGradient(c, (-360 * now / .96) % 360)
            comet.setColorAt(0, QColor(255, 255, 255))
            comet.setColorAt(.03, tint(167, 129, 250, 235))
            comet.setColorAt(.42, tint(167, 129, 250, 0))
            comet.setColorAt(1, tint(167, 129, 250, 0))
            pen = QPen(QBrush(comet), 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawEllipse(c, r + 6, r + 6)
        if self._pop_t0 is not None and live:
            e = (now - self._pop_t0) / .7
            if 0 <= e < 1:
                col = QColor(22, 163, 74, round(215 * (1 - e)))
                p.setPen(QPen(col, 2))
                rr = r * (1 + .75 * _ease_out(e))
                p.drawEllipse(c, rr, rr)

    def _paint_orb(self, p: QPainter, c: QPointF, now: float, live: bool, frozen: bool) -> None:
        dy, sx, sy = 0., 1., 1.
        if live and not frozen:
            if not self._chat_open:
                dy = -1.5 + 1.5 * math.cos(math.tau * now / 4.8)
            if self.state == self.LISTENING:
                s = 1 + .045 * (.5 + .25 * math.sin(now * 7.3) + .25 * math.sin(now * 11.9 + 1.1))
                sx = sy = s
            elif self.state == self.SPEAKING:
                k = math.sin(math.tau * now / .8)
                sx, sy = 1 + .03 * k, 1 - .025 * k
            else:
                sx = sy = 1 + .0125 * (1 - math.cos(math.tau * now / 2.4))
        if self._pop_t0 is not None and live:
            e = now - self._pop_t0
            if e < .08:
                pop = 1 + .13 * e / .08
            elif e < .16:
                pop = 1.13 - .17 * (e - .08) / .08
            elif e < .26:
                pop = .96 + .04 * (e - .16) / .1
            else:
                pop = 1.
                if e > 1:
                    self._pop_t0 = None
            sx, sy = sx * pop, sy * pop
        energy = {self.IDLE: .24 if self.hands_free else 0., self.LISTENING: .6,
                  self.THINKING: .72, self.SPEAKING: .96}.get(self.state, 0.)
        r = self.ORB_R
        p.save()
        p.translate(c.x(), c.y() + dy)
        p.scale(sx, sy)
        paint_orb(p, QRectF(-r, -r, 2 * r, 2 * r), self._flow, energy=energy, muted=frozen)
        p.restore()

    def _paint_pill(self, p: QPainter, rect: QRectF, spec: dict, pal: dict, now: float, live: bool) -> None:
        font = self._pill_font()
        p.setFont(font)
        lead, bead = spec.get("lead"), spec.get("bead")
        cy = rect.center().y()
        x = rect.left() + (3. if lead == "check" else 10.)
        accent, ink = pal["accent"], pal["muted"] if spec.get("dim") else pal["ink"]
        p.setPen(Qt.PenStyle.NoPen)
        if lead == "bars":
            p.setBrush(accent)
            for i, period in enumerate((.8, 1.2, 1.6, 1.2)):
                level = .5 + .5 * math.sin(math.tau * now / period + i * 1.3) if live else .4 + .15 * i
                h = 12 * (.3 + .7 * level)
                p.drawRoundedRect(QRectF(x + i * 4, cy - h / 2, 2, h), 1, 1)
        elif lead == "spinner":
            # OpenAgent's activity spinner: a faint ring with a turning accent arc.
            ring = QColor(accent)
            ring.setAlpha(72)
            p.setPen(QPen(ring, 1.75))
            p.drawEllipse(QPointF(x + 5.5, cy), 4.6, 4.6)
            arc = QPen(accent, 1.75)
            arc.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(arc)
            p.drawArc(QRectF(x + .9, cy - 4.6, 9.2, 9.2), round(-360 * 16 * now / .8) % 5760, 90 * 16)
            p.setPen(Qt.PenStyle.NoPen)
        elif lead == "amber":
            p.setBrush(QColor(245, 158, 11))
            p.drawEllipse(QPointF(x + 3.5, cy), 3.5, 3.5)
            if live:
                ph = _phase(now, 1.6)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(245, 158, 11, round(150 * (1 - ph))), 1.5))
                p.drawEllipse(QPointF(x + 3.5, cy), 3.5 + 4 * ph, 3.5 + 4 * ph)
                p.setPen(Qt.PenStyle.NoPen)
        elif lead == "unrestricted":
            danger = QColor(TOKENS[self.dark]["danger"])
            p.setBrush(danger)
            p.drawEllipse(QPointF(x + 3.5, cy), 3.5, 3.5)
            if live:
                ph = _phase(now, 2.0)
                ring = QColor(danger)
                ring.setAlpha(round(140 * (1 - ph)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(ring, 1.5))
                p.drawEllipse(QPointF(x + 3.5, cy), 3.5 + 3.5 * ph, 3.5 + 3.5 * ph)
                p.setPen(Qt.PenStyle.NoPen)
        elif lead == "mute":
            icon("mute", pal["muted"].name(), 13).paint(p, round(x), round(cy - 6.5), 13, 13)
        elif lead == "check":
            self._bead(p, QPointF(x + self.BEAD_R, cy), "check", QColor(22, 163, 74))
        x += self._LEAD_W.get(lead, 0.) + (6. if lead else 0.)
        fixed, _ = self._pill_layout(spec, bool(bead))
        # +2: the pill is sized to fit the text exactly; without slack, rounding elides it to "…".
        room = max(0.0, rect.width() - fixed + 2.0)
        if room > 4.0:
            text = QFontMetricsF(font).elidedText(spec["text"], Qt.TextElideMode.ElideRight, room)
            text_w = min(room, QFontMetricsF(font).horizontalAdvance(text))
            box = QRectF(x, rect.top(), text_w + 1, rect.height())
            if spec.get("shimmer") and live:
                # A soft light sweeps across the live step.
                shine = QLinearGradient(box.left(), 0, box.right(), 0)
                shine.setColorAt(0, ink)
                shine.setColorAt(1, ink)
                pos = -.3 + 1.6 * _phase(now, 1.6)
                for off, col in ((-.16, ink), (0., tint(167, 129, 250)), (.16, ink)):
                    if 0 < pos + off < 1:
                        shine.setColorAt(pos + off, col)
                p.setPen(QPen(QBrush(shine), 1))
            else:
                p.setPen(ink)
            p.drawText(box, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
            if spec.get("dots"):
                p.setPen(Qt.PenStyle.NoPen)
                dots_limit = (rect.right() - 3 - 2 * self.BEAD_R - 4) if bead else (rect.right() - 6)
                for i in range(3):
                    dx = box.right() + 5 + i * 5
                    if dx + 1.5 > dots_limit:
                        break
                    b = max(0., math.sin(math.tau * (now / 1.2 - i * .125))) if live else 0.
                    col = QColor(ink)
                    col.setAlpha(round(255 * (.5 + .5 * b)))
                    p.setBrush(col)
                    p.drawEllipse(QPointF(dx, cy + 2.5 - 3 * b), 1.5, 1.5)
        if bead:
            self._bead(p, QPointF(rect.right() - 3 - self.BEAD_R, cy), bead, accent)

    def _bead(self, p: QPainter, c: QPointF, kind: str, color: QColor) -> None:
        """A small round action inside the pill."""
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(c, self.BEAD_R, self.BEAD_R)
        white = QColor(255, 255, 255)
        p.setBrush(white)
        if kind == "play":
            p.drawPolygon(QPolygonF([c + QPointF(-2.2, -4), c + QPointF(4.2, 0), c + QPointF(-2.2, 4)]))
        elif kind == "stop":
            p.drawRoundedRect(QRectF(c.x() - 3.6, c.y() - 3.6, 7.2, 7.2), 1.4, 1.4)
        elif kind == "pause":
            p.drawRoundedRect(QRectF(c.x() - 3.3, c.y() - 4, 2.4, 8), 1, 1)
            p.drawRoundedRect(QRectF(c.x() + .9, c.y() - 4, 2.4, 8), 1, 1)
        elif kind == "unmute":
            icon("mic", "#ffffff", 11).paint(p, round(c.x() - 5.5), round(c.y() - 5.5), 11, 11)
        elif kind == "check":
            pen = QPen(white, 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF([c + QPointF(-3.6, .2), c + QPointF(-1, 2.8), c + QPointF(3.8, -2.6)]))


class _OverlayWindow(QWidget):
    """Click-through, capture-excluded per-monitor overlay base."""

    def __init__(self, screen) -> None:
        super().__init__()
        self._screen = screen
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint
        )
        for attr in (Qt.WidgetAttribute.WA_TranslucentBackground, Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                     Qt.WidgetAttribute.WA_ShowWithoutActivating):
            self.setAttribute(attr, True)
        if screen is not None:
            self.setGeometry(screen.geometry())
            screen.geometryChanged.connect(self._fit_screen)
        exclude_from_capture(self)

    def _fit_screen(self, geometry: QRect) -> None:
        self.setGeometry(geometry)

    def dispose(self) -> None:
        """Stop following the monitor before going away, because the monitor usually outlives this window."""
        if self._screen is not None:
            try:
                self._screen.geometryChanged.disconnect(self._fit_screen)
            except (RuntimeError, TypeError):
                pass  # the monitor was unplugged and its connections went with it
        self.close()
        self.deleteLater()


def _place_near(widget: QWidget, anchor: QWidget) -> None:
    """Put a window above the anchor, or below it when there is no room, and keep it on the screen."""
    g = anchor.frameGeometry()
    screen = anchor.screen() or QApplication.primaryScreen()
    top_limit = screen.availableGeometry().top() + 8 if screen is not None else 8
    y = g.top() - widget.height() - 8
    if y < top_limit:
        y = g.bottom() + 8
    x = g.center().x() - widget.width() // 2
    if screen is not None:
        bounds = screen.availableGeometry()
        x = max(bounds.left(), min(x, bounds.right() - widget.width() + 1))
        y = max(bounds.top(), min(y, bounds.bottom() - widget.height() + 1))
    widget.move(x, y)


class StatusPill(_OverlayWindow):
    """Floating preview chip anchored near the orb (below when at top, above otherwise)."""

    def __init__(self, *, dark: bool = False) -> None:
        super().__init__(None)
        self.dark = bool(dark)
        self._text, self._font = "", QFont("Segoe UI", 9)
        self.hide()

    def set_dark_mode(self, dark: bool) -> None:
        self.dark = bool(dark)
        self.update()

    def reanchor(self, anchor: QWidget) -> None:
        _place_near(self, anchor)

    def set_text(self, text: str, anchor: QWidget | None = None) -> None:
        self._text = " ".join((text or "").split())[:220]
        if not self._text:
            self.hide()
            return
        m = QFontMetrics(self._font)
        w = max(120, min(420, m.horizontalAdvance(self._text) + 28))
        h = max(28, min(96, m.boundingRect(0, 0, w - 24, 200, int(Qt.TextFlag.TextWordWrap), self._text).height() + 14))
        self.setFixedSize(w, h)
        if anchor is not None:
            self.reanchor(anchor)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        r = min(12.0, rect.height() / 2)
        p.setBrush(QColor(26, 26, 33, 245) if self.dark else QColor(255, 255, 255, 248))
        p.setPen(QPen(QColor("#363645") if self.dark else QColor("#d6d6e0"), 1.0))
        p.drawRoundedRect(rect, r, r)
        p.setFont(self._font)
        p.setPen(QColor("#f4f4f6") if self.dark else QColor("#141417"))
        p.drawText(rect.adjusted(10, 4, -10, -4), int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self._text)


class ReplyCard(QWidget):
    """An answer too long for the pill: complete, selectable, and open long enough to read.

    It closes by itself after a generous reading time, but never while the pointer is on it.
    """

    WIDTH, MAX_TEXT_H, PAD, CLOSE = 380, 340, 16, 26

    def __init__(self, *, dark: bool = False) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle("OpenDive reply")
        self.dark = bool(dark)
        self._view = QTextEdit(self, readOnly=True)
        self._view.setFrameShape(QFrame.Shape.NoFrame)
        self._view.setAccessibleName("OpenDive reply")
        self._view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._view.document().setDocumentMargin(0)
        self._close = IconButton("Close", self.CLOSE)
        self._close.setParent(self)
        self._close.setIconSize(QSize(14, 14))
        self._close.clicked.connect(self.hide)
        self._timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.set_dark_mode(dark)

    def text(self) -> str:
        return self._view.toPlainText()

    def set_dark_mode(self, dark: bool) -> None:
        self.dark = bool(dark)
        t = TOKENS[self.dark]
        self.setStyleSheet(theme_qss(self.dark) + f"QTextEdit {{ background: transparent; border: none; color: {t['ink']}; "
                           f"selection-background-color: {t['accent']}; selection-color: white; }}")
        self._close.set_action("Close", "close", t["muted"])
        self.update()

    def show_reply(self, text: str, anchor: QWidget) -> None:
        text = (text or "").strip()
        self._view.setPlainText(text)
        width = self.WIDTH - 2 * self.PAD - self.CLOSE
        doc = self._view.document()
        doc.setTextWidth(width)
        height = min(self.MAX_TEXT_H, math.ceil(doc.size().height()) + 2)
        self._view.setGeometry(self.PAD, self.PAD, width, height)
        self.setFixedSize(self.WIDTH, height + 2 * self.PAD)
        self._close.move(self.WIDTH - self.CLOSE - 8, 8)
        self._timer.setInterval(min(180_000, max(15_000, 5_000 + 80 * len(text))))
        _place_near(self, anchor)
        self.show()
        self.raise_()
        self._timer.start()

    def reanchor(self, anchor: QWidget) -> None:
        _place_near(self, anchor)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._timer.start()
        super().leaveEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        exclude_from_capture(self)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        t = TOKENS[self.dark]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(t["raised"]))
        p.setPen(QPen(QColor(t["line"]), 1.0))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 14, 14)


class _AuraWindow(_OverlayWindow):
    def __init__(self, screen, *, unrestricted: bool = False) -> None:
        super().__init__(screen)
        self._sec = 0.0
        self._unrestricted = bool(unrestricted)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p, b = QPainter(self), QRectF(self.rect())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pulse = (1.0 - math.cos(math.tau * (self._sec % 3.6) / 3.6)) / 2.0
        d = min(84.0, max(44.0, b.height() * 0.08)) * (1.0 + 0.4 * pulse)
        low, high = tint(199, 155, 255), tint(180, 120, 255)
        shade = QColor(*(round(a + (c - a) * pulse) for a, c in zip(low.getRgb()[:3], high.getRgb()[:3])))
        for rect, s, e, op in (
            (QRectF(0, 0, b.width(), d), b.topLeft(), QPointF(0, d), 1.0),
            (QRectF(0, b.height() - d, b.width(), d), b.bottomLeft(), QPointF(0, b.height() - d), 0.8),
            (QRectF(0, 0, d, b.height()), b.topLeft(), QPointF(d, 0), 0.7),
            (QRectF(b.width() - d, 0, d, b.height()), b.topRight(), QPointF(b.width() - d, 0), 0.7),
        ):
            grad = QLinearGradient(s, e)
            for pos, alpha in ((0.0, 56), (0.35, 22), (1.0, 0)):
                col = QColor(shade)
                col.setAlpha(round(alpha * op * (1.0 + 0.7 * pulse)))
                grad.setColorAt(pos, col)
            p.fillRect(rect, grad)
        banner = UNRESTRICTED_BANNER_TEXT if self._unrestricted else BANNER_TEXT
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        bw = min(b.width() - 24, QFontMetricsF(p.font()).horizontalAdvance(banner) + 28)
        chip = QRectF(b.center().x() - bw / 2, b.height() - 64, bw, 34)
        fill = QLinearGradient(chip.topLeft(), chip.topRight())
        if self._unrestricted:
            fill.setColorAt(0, QColor("#4a1d28"))
            fill.setColorAt(1, QColor("#7c2d3e"))
        else:
            fill.setColorAt(0, QColor("#272337"))
            fill.setColorAt(1, tint(71, 53, 113))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(chip, 17, 17)
        p.setPen(QColor("#ffffff"))
        p.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), banner)


class ComputerUseOverlay(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self._app = app
        self._active = False
        self._unrestricted = False
        self._windows: list[_AuraWindow] = []
        self._clock = QElapsedTimer()
        self._timer = QTimer(self, interval=33, timeout=self._tick)
        self._rebuild_windows()
        self._app.screenAdded.connect(self._on_screens_changed)
        self._app.screenRemoved.connect(self._on_screens_changed)

    def _on_screens_changed(self, *_args) -> None:
        self._rebuild_windows()

    def _rebuild_windows(self) -> None:
        for w in self._windows:
            w.dispose()
        self._windows = []
        for s in self._app.screens():
            w = _AuraWindow(s, unrestricted=self._unrestricted)
            if self._active:
                w.show()
                w.raise_()
            self._windows.append(w)

    def set_unrestricted(self, unrestricted: bool) -> None:
        self._unrestricted = bool(unrestricted)
        for w in self._windows:
            w._unrestricted = self._unrestricted
            w.update()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if self._active:
            self._clock.start()
            self._timer.start()
        else:
            self._timer.stop()
        for w in self._windows:
            w.show() if self._active else w.hide()
            if self._active:
                w.raise_()

    def _tick(self) -> None:
        sec = self._clock.elapsed() / 1000.0
        for w in self._windows:
            w._sec = sec
            w.update()

    def close(self) -> None:
        self.set_active(False)
        for sig in (self._app.screenAdded, self._app.screenRemoved):
            try:
                sig.disconnect(self._on_screens_changed)
            except TypeError:
                pass
        for w in self._windows:
            w.dispose()
        self._windows.clear()


class _PointerWindow(_OverlayWindow):
    def __init__(self, screen) -> None:
        super().__init__(screen)
        self._pt: QPointF | None = None

    def show_physical(self, x: float, y: float) -> None:
        try:
            g = self._screen.geometry()
            dpr = max(0.5, float(self._screen.devicePixelRatio() or 1.0))
        except RuntimeError:
            self._pt = None
            self.hide()
            return
        # On Qt6 Windows QPA, screen.geometry().topLeft() is already in unscaled virtual desktop coordinates
        # while width/height are scaled by 1/dpr.
        native = QRect(g.x(), g.y(), round(g.width() * dpr), round(g.height() * dpr))
        if not native.contains(int(x), int(y)):
            self._pt = None
            self.hide()
            return
        self._pt = QPointF((x - native.x()) / dpr, (y - native.y()) / dpr)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        if self._pt is None:
            return
        p, x, y = QPainter(self), self._pt.x(), self._pt.y()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        halo = QRadialGradient(QPointF(x + 5, y + 6), 34)
        hc = tint(199, 155, 255)
        for pos, alpha in ((0.0, 110), (0.5, 40), (1.0, 0)):
            halo.setColorAt(pos, QColor(hc.red(), hc.green(), hc.blue(), alpha))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(x + 5, y + 6), 34, 34)
        p.translate(x, y)
        path = QPainterPath()
        path.addPolygon(QPolygonF([QPointF(0, 0), QPointF(15, 4.5), QPointF(7.2, 8.3), QPointF(4.2, 15)]))
        path.closeSubpath()
        p.setPen(QPen(QColor("#ffffff"), 1.8))
        p.setBrush(QColor("#111111"))
        p.drawPath(path)


class GhostCursor(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self._app = app
        self._windows: list[_PointerWindow] = []
        self._cur: QPointF | None = None
        self._src, self._dst = QPointF(), QPointF()
        self._clock = QElapsedTimer()
        self._ease = QEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer = QTimer(self, interval=16, timeout=self._tick)
        self._rebuild_windows()
        self._app.screenAdded.connect(self._on_screens_changed)
        self._app.screenRemoved.connect(self._on_screens_changed)

    def _on_screens_changed(self, *_args) -> None:
        self._rebuild_windows()

    def _rebuild_windows(self) -> None:
        for w in self._windows:
            w.dispose()
        self._windows = [_PointerWindow(s) for s in self._app.screens()]

    def move_to(self, x: int, y: int) -> None:
        dst = QPointF(float(x), float(y))
        if self._cur is None:
            self._cur = dst
            for w in self._windows:
                w.show_physical(x, y)
            return
        self._src, self._dst = QPointF(self._cur), dst
        self._clock.start()
        self._timer.start()

    def _tick(self) -> None:
        t = min(1.0, self._clock.elapsed() / 220.0)
        e = self._ease.valueForProgress(t)
        self._cur = QPointF(self._src.x() + (self._dst.x() - self._src.x()) * e,
                            self._src.y() + (self._dst.y() - self._src.y()) * e)
        for w in self._windows:
            w.show_physical(self._cur.x(), self._cur.y())
        if t >= 1.0:
            self._timer.stop()

    def clear(self) -> None:
        self._timer.stop()
        self._cur = None
        for w in self._windows:
            w._pt = None
            w.hide()

    def close(self) -> None:
        self.clear()
        for sig in (self._app.screenAdded, self._app.screenRemoved):
            try:
                sig.disconnect(self._on_screens_changed)
            except TypeError:
                pass
        for w in self._windows:
            w.dispose()
        self._windows.clear()
