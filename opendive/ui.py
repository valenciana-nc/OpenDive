"""Floating purple lava orb, status pill, breathing computer-use aura, and smooth ghost cursor."""
from __future__ import annotations

import math

from PyQt6.QtCore import QEasingCurve, QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPushButton, QVBoxLayout, QWidget,
)

from . import DEFAULT_MODEL, env
from .dashboard import OpenDiveWindow as OpenDiveWindow
from .lava import animation_enabled, paint_orb
from .style import IconButton, theme_qss
from .client import validate_base_url
from .win32_input import apply_window_theme, exclude_from_capture

AURA_LOW, AURA_HIGH = QColor("#c79bff"), QColor("#b478ff")
BANNER_TEXT = "OpenDive is using your computer  ·  Move mouse or Esc to stop"


class FloatingOrb(QWidget):
    """Floating purple orb: click to type, hold to speak, right-click for menu."""

    chat_submitted = pyqtSignal(str)
    open_app_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    voice_hold_started = pyqtSignal()
    voice_hold_finished = pyqtSignal()
    hands_free_toggled = pyqtSignal(bool)
    muted_changed = pyqtSignal(bool)
    dark_mode_toggled = pyqtSignal(bool)
    login_requested = pyqtSignal()
    logout_requested = pyqtSignal()
    quit_requested = pyqtSignal()
    moved = pyqtSignal()

    IDLE, LISTENING, THINKING, SPEAKING = "idle", "listening", "thinking", "speaking"
    W_CLOSED, W_OPEN, HEIGHT = 140, 404, 112
    BUBBLE_MIN_W, BUBBLE_MAX_W, BUBBLE_PAD_X = 114, 320, 13
    ORB_R = 32.
    ORB_Y = 40.
    BUBBLE_RECT = QRectF(13, 71, 114, 30)
    PLAY_BTN_CENTER = QPointF(109, 86)
    PLAY_BTN_R = 10.

    def __init__(self, *, account_label=lambda: None, dark: bool = False) -> None:
        super().__init__()
        self._account_label = account_label
        self.state, self.hands_free, self.muted, self.dark = self.IDLE, False, False, bool(dark)
        self._status_text = ""
        self._chat_open = self._dragging = self._hold_active = False
        self._bar_shift = 0
        self._bubble_shift = 0
        self._press_zone: str | None = None
        self._drag_offset: QPoint | None = None
        self._press_global: QPointF | None = None

        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self, interval=40, timeout=self.update)
        self._hold_timer = QTimer(self, singleShot=True, interval=260, timeout=self._on_hold)

        self.setFixedSize(self.W_CLOSED, self.HEIGHT)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setToolTip("Click to type · Hold to talk · Right-click for options")
        self.setWindowTitle("OpenDive")

        self._input = QLineEdit(self, placeholderText="Ask OpenDive…")
        self._listen = IconButton("Hands-free", 34)
        self._listen.setParent(self)
        self._listen.setGeometry(self.W_OPEN - 98, 23, 34, 34)
        self._listen.clicked.connect(self.toggle_listening)
        self._listen.hide()
        self._send = IconButton("Send", 36)
        self._send.setParent(self)
        self._send.setGeometry(self.W_OPEN - 56, 22, 36, 36)
        self._send.clicked.connect(self._submit)
        self._send.hide()
        self._input.setFont(QFont("Segoe UI", 10))
        self._apply_input_style()
        self._input.returnPressed.connect(self._submit)
        self._input.installEventFilter(self)
        self._input.hide()

    def _apply_input_style(self) -> None:
        self._voice_icon()
        self._listen.setStyleSheet("QPushButton { background: transparent; border: none; border-radius: 17px; }"
                                  "QPushButton:hover { background: rgba(147, 121, 225, 45); }")
        self._send.set_action("Send", "up", "#ffffff")
        self._send.setStyleSheet("QPushButton { background: #7536c4; border: none; border-radius: 18px; }"
                                 "QPushButton:hover { background: #8e75d1; }")
        fg = "#f4f4f6" if self.dark else "#141417"
        self._input.setStyleSheet(f"QLineEdit {{ background: transparent; border: none; color: {fg}; padding: 0; }}")

    def _voice_icon(self):
        if self.muted:
            self._listen.set_action("Unmute", "mute", "#8d50dd")
        elif self.hands_free:
            self._listen.set_action("Stop hands-free listening", "stop", "#a781fa" if self.dark else "#7536d0")
        else:
            self._listen.set_action("Start hands-free listening", "wave", "#cdc8df" if self.dark else "#646171")

    def set_dark_mode(self, dark: bool) -> None:
        self.dark = bool(dark)
        self._apply_input_style()
        self.update()

    def _bubble_font(self) -> QFont:
        font = QFont("Segoe UI Variable Text", 9, QFont.Weight.DemiBold)
        font.setPixelSize(12)
        return font

    def _closed_width(self) -> int:
        if not self._status_text:
            return self.W_CLOSED
        text_w = QFontMetrics(self._bubble_font()).horizontalAdvance(self._status_text)
        bubble_w = max(self.BUBBLE_MIN_W, min(self.BUBBLE_MAX_W, text_w + 48))
        return int(bubble_w + 2 * self.BUBBLE_PAD_X)

    def _bubble_rect(self) -> QRectF:
        w = max(self.BUBBLE_MIN_W, self.width() - 2 * self.BUBBLE_PAD_X)
        return QRectF(self.BUBBLE_PAD_X, 71, w, 30)

    def _play_btn_center(self) -> QPointF:
        br = self._bubble_rect()
        return QPointF(br.right() - 18, br.center().y())

    def _orb_center(self) -> QPointF:
        return QPointF(43.0 if self._chat_open else self.width() / 2.0, self.ORB_Y)

    def _hit_zone(self, pos: QPointF) -> str | None:
        if not self._chat_open and self._bubble_rect().contains(pos):
            return "bubble"
        c = self._orb_center()
        if math.hypot(pos.x() - c.x(), pos.y() - c.y()) <= self.ORB_R + 2.0:
            return "orb"
        if self._chat_open and 5.0 <= pos.y() <= 73.0:
            return "chat"
        return None

    def set_status_text(self, text: str) -> None:
        clean = " ".join((text or "").split())[:120]
        if clean == self._status_text:
            return
        self._status_text = clean
        if not self._chat_open:
            target_w = self._closed_width()
            if target_w != self.width():
                anchor = self.pos() + self._orb_center().toPoint()
                self.setFixedSize(target_w, self.HEIGHT)
                origin = anchor - self._orb_center().toPoint()
                if not self._status_text:
                    origin.setX(origin.x() - self._bubble_shift)
                    self._bubble_shift = 0
                if self.screen():
                    bounds = self.screen().availableGeometry()
                    requested = origin.x()
                    origin.setX(max(bounds.left(), min(origin.x(), bounds.right() + 1 - self.width())))
                    if self._status_text:
                        self._bubble_shift += origin.x() - requested
                self.move(origin)
        self.update()

    def set_state(self, state: str) -> None:
        self.state = state
        self.update()

    def set_hands_free(self, enabled: bool) -> None:
        self.hands_free = bool(enabled)
        self._voice_icon()
        self.update()

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)
        self._voice_icon()
        self.muted_changed.emit(self.muted)
        self.update()

    def toggle_chat(self, open_state: bool | None = None) -> None:
        target = (not self._chat_open) if open_state is None else bool(open_state)
        if target == self._chat_open:
            if target:
                self.activateWindow()
                self._input.setFocus()
            return
        # Leave the orb under the pointer as the bar expands, even on a screen edge.
        anchor = self.pos() + self._orb_center().toPoint()
        self._chat_open = target
        self.setFixedSize(self.W_OPEN if target else self._closed_width(), 82 if target else self.HEIGHT)
        origin = anchor - self._orb_center().toPoint()
        if not target:
            origin.setX(origin.x() - self._bar_shift)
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
            self._input.setGeometry(88, 22, self.W_OPEN - 190, 36)
            self._input.show()
            self.activateWindow()
            self._input.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self._input.hide()
        self.update()

    def _submit(self) -> None:
        text = self._input.text().strip()
        if text:
            self._input.clear()
            self.toggle_chat(False)
            self.chat_submitted.emit(text)

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj is self._input and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.toggle_chat(False)
            return True
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if animation_enabled(self):
            self._timer.start()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        super().hideEvent(event)

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        self.moved.emit()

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
            # Anywhere on the orb or its bubble opens the menu (Quit is at the bottom).
            self._show_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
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
                    if self.state == self.THINKING:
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
        menu.addAction("Open OpenDive", self.open_app_requested.emit)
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

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        t = self._clock.elapsed() / 1000.0 if self._timer.isActive() else 0.
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        listening = self.hands_free or self.state == self.LISTENING
        energy = {self.IDLE: .24 if listening else 0., self.LISTENING: .6,
                  self.THINKING: .72, self.SPEAKING: .96}.get(self.state, 0.)
        bg = QColor("#242232" if self.dark else "#ffffff")
        ink = QColor("#f5f3ff" if self.dark else "#282439")
        accent = QColor("#bfabff" if self.dark else "#7451c1")
        border = QColor("#524a67" if self.dark else "#dfdbe9")

        def capsule(rect, active=False):
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(7, 0, -1):
                p.setBrush(QColor(20, 11, 47, 3 + 2*(7-i)))
                outer = rect.adjusted(-i, -i, i, i).translated(0, 2)
                p.drawRoundedRect(outer, outer.height()/2, outer.height()/2)
            p.setPen(QPen(accent if active else border, 1))
            p.setBrush(bg)
            p.drawRoundedRect(rect, rect.height()/2, rect.height()/2)

        if self._chat_open:
            capsule(QRectF(10, 8, self.width()-20, 64), listening)
        else:
            capsule(self._bubble_rect(), listening or self.state == self.THINKING or bool(self._status_text))
            self._paint_label(p, listening, ink, accent, bg, t)
        c = self._orb_center()
        r = self.ORB_R * (1 + (.008 + .042*energy) * math.sin(t * (2 + 5*energy)))
        paint_orb(p, QRectF(c.x()-r, c.y()-r, 2*r, 2*r), t, energy=energy)
        p.end()

    def _paint_label(self, p, listening, ink, accent, bg, t):
        br = self._bubble_rect()
        busy = self.state == self.THINKING
        p.setPen(ink)
        font = self._bubble_font()
        p.setFont(font)
        if self._status_text:
            label = QFontMetrics(font).elidedText(self._status_text, Qt.TextElideMode.ElideRight, max(20, int(br.width() - 44)))
            p.drawText(br.adjusted(14, 0, -34, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), label)
        else:
            label = {self.LISTENING: "Listening", self.THINKING: "Working",
                     self.SPEAKING: "Speaking"}.get(self.state, "Listening" if listening else "OpenDive")
            if self.muted and self.state == self.IDLE:
                label = "Muted"
            p.drawText(br.adjusted(4, 0, -30, 0), Qt.AlignmentFlag.AlignCenter, label)
        c = self._play_btn_center()
        active_btn = listening or busy
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent if active_btn else QColor("#44365c" if self.dark else "#ede8fc"))
        p.drawEllipse(c, self.PLAY_BTN_R, self.PLAY_BTN_R)
        p.setBrush(bg if active_btn else accent)
        if busy:
            p.drawRoundedRect(QRectF(c.x() - 3.6, c.y() - 3.6, 7.2, 7.2), 1.4, 1.4)
        elif listening:
            for i in (-1, 0, 1):
                h = 3.8 - abs(i)*1.1 + 1.4*math.sin(7*t + i*1.7)
                p.drawRoundedRect(QRectF(c.x() + 3*i - .85, c.y()-h, 1.7, 2*h), .8, .8)
        else:
            p.drawPolygon(QPolygonF([c + QPointF(-2.2, -4), c + QPointF(4.2, 0), c + QPointF(-2.2, 4)]))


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
            exclude_from_capture(self)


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
        g = anchor.frameGeometry()
        screen = anchor.screen() or QApplication.primaryScreen()
        top_limit = screen.availableGeometry().top() + 8 if screen is not None else 8
        y = g.top() - self.height() - 8
        if y < top_limit:
            y = g.bottom() + 8
        x = g.center().x() - self.width() // 2
        if screen is not None:
            bounds = screen.availableGeometry()
            x = max(bounds.left(), min(x, bounds.right() - self.width() + 1))
        self.move(x, y)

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


class _AuraWindow(_OverlayWindow):
    def __init__(self, screen) -> None:
        super().__init__(screen)
        self._sec = 0.0

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p, b = QPainter(self), QRectF(self.rect())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pulse = (1.0 - math.cos(math.tau * (self._sec % 3.6) / 3.6)) / 2.0
        d = min(84.0, max(44.0, b.height() * 0.08)) * (1.0 + 0.4 * pulse)
        shade = QColor(*(round(a + (c - a) * pulse) for a, c in zip(AURA_LOW.getRgb()[:3], AURA_HIGH.getRgb()[:3])))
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
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        bw = min(b.width() - 24, QFontMetricsF(p.font()).horizontalAdvance(BANNER_TEXT) + 28)
        chip = QRectF(b.center().x() - bw / 2, b.height() - 64, bw, 34)
        fill = QLinearGradient(chip.topLeft(), chip.topRight())
        fill.setColorAt(0, QColor("#272337"))
        fill.setColorAt(1, QColor("#473571"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(chip, 17, 17)
        p.setPen(QColor("#ffffff"))
        p.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), BANNER_TEXT)


class ComputerUseOverlay(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self._active = False
        self._windows = [_AuraWindow(s) for s in app.screens()]
        self._clock = QElapsedTimer()
        self._timer = QTimer(self, interval=33, timeout=self._tick)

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
        for w in self._windows:
            w.close()
            w.deleteLater()
        self._windows.clear()


class _PointerWindow(_OverlayWindow):
    def __init__(self, screen) -> None:
        super().__init__(screen)
        self._pt: QPointF | None = None

    def show_physical(self, x: float, y: float) -> None:
        g, dpr = self._screen.geometry(), max(0.5, float(self._screen.devicePixelRatio() or 1.0))
        native = QRect(round(g.x() * dpr), round(g.y() * dpr), round(g.width() * dpr), round(g.height() * dpr))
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
        for pos, alpha in ((0.0, 110), (0.5, 40), (1.0, 0)):
            halo.setColorAt(pos, QColor(199, 155, 255, alpha))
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
        self._windows = [_PointerWindow(s) for s in app.screens()]
        self._cur: QPointF | None = None
        self._src, self._dst = QPointF(), QPointF()
        self._clock = QElapsedTimer()
        self._ease = QEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer = QTimer(self, interval=16, timeout=self._tick)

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
        for w in self._windows:
            w.close()
            w.deleteLater()
        self._windows.clear()


class ProviderDialog(QDialog):
    """Popup dialog to connect ChatGPT subscription OAuth or an OpenAI/compatible API key."""

    chatgpt_login_requested = pyqtSignal()
    chatgpt_use_requested = pyqtSignal()
    chatgpt_logout_requested = pyqtSignal()
    api_key_saved = pyqtSignal(str, str, str)  # api_key, base_url, model

    def __init__(self, *, email: str | None, model: str, dark: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dark = bool(dark)
        self.setWindowTitle("OpenDive")
        self.setModal(True)
        self.setFixedWidth(486)
        self.setStyleSheet(theme_qss(self._dark))

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 22)
        root.addWidget(QLabel("Model provider", objectName="Heading"))
        root.setSpacing(14)

        # Card 1: ChatGPT subscription OAuth
        cg = QFrame(objectName="Card")
        cg_col = QVBoxLayout(cg)
        cg_col.setContentsMargins(16, 14, 16, 14)
        cg_col.setSpacing(8)
        cg_title = QLabel("ChatGPT", objectName="Section")
        cg_title.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
        cg_desc = QLabel("Use your ChatGPT subscription without an API key.", objectName="MutedText")
        cg_desc.setWordWrap(True)
        self._cg_status = QLabel("", objectName="MutedText")
        self._cg_status.setTextFormat(Qt.TextFormat.PlainText)
        self._cg_status.setWordWrap(True)
        cg_col.addWidget(cg_title)
        cg_col.addWidget(cg_desc)
        cg_col.addWidget(self._cg_status)

        cg_row = QHBoxLayout()
        cg_row.setSpacing(8)
        self._cg_login_btn = QPushButton("Sign in with ChatGPT", objectName="PrimaryBtn")
        self._cg_login_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cg_login_btn.clicked.connect(self._on_chatgpt_login)
        self._cg_use_btn = QPushButton("Use ChatGPT")
        self._cg_use_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cg_use_btn.clicked.connect(self._on_use_chatgpt)
        self._cg_logout_btn = QPushButton("Sign out")
        self._cg_logout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cg_logout_btn.clicked.connect(self.chatgpt_logout_requested.emit)
        cg_row.addWidget(self._cg_login_btn)
        cg_row.addWidget(self._cg_use_btn)
        cg_row.addWidget(self._cg_logout_btn)
        cg_row.addStretch()
        cg_col.addLayout(cg_row)
        root.addWidget(cg)

        # Card 2: API key
        ak = QFrame(objectName="Card")
        ak_col = QVBoxLayout(ak)
        ak_col.setContentsMargins(16, 14, 16, 14)
        ak_col.setSpacing(10)
        ak_title = QLabel("API key", objectName="Section")
        ak_title.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
        ak_desc = QLabel(
            "Connect OpenAI or a compatible service such as OpenRouter.",
            objectName="MutedText",
        )
        ak_desc.setWordWrap(True)
        ak_col.addWidget(ak_title)
        ak_col.addWidget(ak_desc)

        form = QFormLayout()
        form.setSpacing(8)
        self._key_input = QLineEdit(env("OPENAI_API_KEY"))
        self._key_input.setPlaceholderText("sk-...")
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self._key_input, 1)
        self._show_btn = QPushButton("Show", checkable=True)
        self._show_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._show_btn.toggled.connect(self._toggle_key)
        key_row.addWidget(self._show_btn)
        form.addRow("API key", key_row)

        self._base_input = QLineEdit(env("OPENDIVE_API_BASE_URL"))
        self._base_input.setPlaceholderText("https://api.openai.com/v1 (optional)")
        form.addRow("Base URL", self._base_input)

        self._model_input = QLineEdit(model or DEFAULT_MODEL)
        self._model_input.setPlaceholderText(DEFAULT_MODEL)
        form.addRow("Model", self._model_input)
        ak_col.addLayout(form)

        self._api_msg = QLabel("")
        self._api_msg.setTextFormat(Qt.TextFormat.PlainText)
        self._api_msg.setStyleSheet("color: #622099; font-size: 8.5pt;" if not self._dark else "color: #e1caff; font-size: 8.5pt;")
        self._api_msg.setWordWrap(True)
        self._api_msg.hide()
        ak_col.addWidget(self._api_msg)

        ak_row = QHBoxLayout()
        ak_row.addStretch()
        cancel = QPushButton("Close")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save and connect", objectName="PrimaryBtn")
        save.setCursor(Qt.CursorShape.PointingHandCursor)
        save.clicked.connect(self._on_save_api)
        ak_row.addWidget(cancel)
        ak_row.addWidget(save)
        ak_col.addLayout(ak_row)
        root.addWidget(ak)

        self.set_chatgpt_account(email)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_window_theme(self, self._dark)

    def set_dark_mode(self, dark: bool) -> None:
        self._dark = bool(dark)
        self.setStyleSheet(theme_qss(self._dark))
        apply_window_theme(self, self._dark)

    def _status_color(self, kind: str) -> str:
        if self._dark:
            return {"ok": "#d5b0ff", "accent": "#c4a1ff", "err": "#e1caff"}.get(kind, "#9898a8")
        return {"ok": "#6d37aa", "accent": "#7c3aed", "err": "#622099"}.get(kind, "#666676")

    def set_chatgpt_account(self, email: str | None) -> None:
        signed_in = bool(email)
        col = self._status_color("ok" if signed_in else "muted")
        self._cg_status.setStyleSheet(f"color: {col}; font-size: 9pt;")
        self._cg_status.setText(f"✓ Signed in as {email}" if signed_in else "")
        self._cg_status.setVisible(signed_in)
        self._cg_login_btn.setText("Re-authenticate" if signed_in else "Sign in with ChatGPT")
        self._cg_login_btn.setEnabled(True)
        self._cg_use_btn.setVisible(signed_in)
        self._cg_logout_btn.setVisible(signed_in)

    def on_login_result(self, ok: bool, message: str, email: str | None = None) -> None:
        self._cg_login_btn.setEnabled(True)
        self._cg_status.show()
        if ok:
            self.set_chatgpt_account(email)
            self._cg_status.setStyleSheet(f"color: {self._status_color('ok')}; font-size: 9pt; font-weight: 600;")
            self._cg_status.setText(f"✓ {message}")
            self.raise_()
            self.activateWindow()
        else:
            self._cg_status.setStyleSheet(f"color: {self._status_color('err')}; font-size: 9pt;")
            self._cg_status.setText(message)

    def _on_chatgpt_login(self) -> None:
        self._cg_status.show()
        self._cg_login_btn.setEnabled(False)
        self._cg_status.setStyleSheet(f"color: {self._status_color('accent')}; font-size: 9pt;")
        self._cg_status.setText("Waiting for ChatGPT sign-in in your browser…")
        self.chatgpt_login_requested.emit()

    def _on_use_chatgpt(self) -> None:
        self.chatgpt_use_requested.emit()
        self.accept()

    def _toggle_key(self, visible: bool) -> None:
        self._key_input.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        self._show_btn.setText("Hide" if visible else "Show")

    def _on_save_api(self) -> None:
        key = self._key_input.text().strip()
        base = self._base_input.text().strip().rstrip("/")
        model = self._model_input.text().strip() or DEFAULT_MODEL
        if not key:
            self._api_msg.setText("Enter an API key first.")
            self._api_msg.show()
            return
        err = validate_base_url(base)
        if err:
            self._api_msg.setText(err)
            self._api_msg.show()
            return
        self._api_msg.hide()
        self.api_key_saved.emit(key, base, model)
        self.accept()
