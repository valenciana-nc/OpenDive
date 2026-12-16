"""Floating purple lava orb, status pill, breathing computer-use aura, and smooth ghost cursor."""
from __future__ import annotations

import math

from PyQt6.QtCore import QEasingCurve, QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from . import DEFAULT_MODEL, ROOT, env
from .client import validate_base_url
from .win32_input import apply_window_theme, exclude_from_capture

AURA_LOW, AURA_HIGH = QColor("#c79bff"), QColor("#b478ff")
BANNER_TEXT = "OpenDive is using your computer  ·  Move mouse or Esc to stop"
_ORB_MARK_CACHE: QPixmap | None = None


def _orb_mark_pixmap() -> QPixmap:
    """Lazily load the transparent white OpenDive cursor mark for embedding inside the orb."""
    global _ORB_MARK_CACHE
    if _ORB_MARK_CACHE is None:
        path = ROOT / "assets" / "opendive_mark_white.png"
        _ORB_MARK_CACHE = QPixmap(str(path)) if path.exists() else QPixmap()
    return _ORB_MARK_CACHE


def paint_orb(painter: QPainter, rect: QRectF, seconds: float, *, energy: float = 0.0) -> None:
    """Luminous violet glass orb with the white OpenDive cursor mark centered inside."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    radius = min(rect.width(), rect.height()) / 2.0
    painter.translate(rect.center())
    painter.scale(radius, radius)
    painter.setPen(Qt.PenStyle.NoPen)

    halo = QRadialGradient(0, 0.05, 1.25)
    halo.setColorAt(0.7, QColor(183, 132, 241, 30 + int(energy * 36)))
    halo.setColorAt(1.0, QColor(183, 132, 241, 0))
    painter.setBrush(halo)
    painter.drawEllipse(QRectF(-1.25, -1.20, 2.5, 2.5))

    body = QLinearGradient(-0.15, -1.0, 0.2, 1.0)
    for pos, col in ((0.0, "#e2c9ff"), (0.28, "#b782f7"), (0.65, "#8f52e0"), (1.0, "#682ec0")):
        body.setColorAt(pos, QColor(col))
    painter.setBrush(body)
    painter.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))

    spec = QRadialGradient(-0.25 + math.sin(seconds * 1.1) * 0.16, -0.45 + math.cos(seconds * 0.9) * 0.08, 0.85)
    for pos, alpha in ((0.0, 140), (0.45, 45), (1.0, 0)):
        spec.setColorAt(pos, QColor(255, 255, 255, alpha))
    painter.setBrush(spec)
    painter.drawEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))

    mark = _orb_mark_pixmap()
    if not mark.isNull():
        painter.drawPixmap(QRectF(-0.56, -0.56, 1.12, 1.12), mark, QRectF(mark.rect()))

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(255, 255, 255, 220), 0.04))
    painter.drawEllipse(QRectF(-0.98, -0.98, 1.96, 1.96))
    painter.restore()


class FloatingOrb(QWidget):
    """Floating purple orb: click to type, hold to speak, right-click for menu."""

    chat_submitted = pyqtSignal(str)
    open_app_requested = pyqtSignal()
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
    W_CLOSED, W_OPEN, HEIGHT = 132, 360, 90
    ORB_R = 26.0
    ORB_Y = 33.0
    BUBBLE_RECT = QRectF(8, 58, 116, 28)
    PLAY_BTN_CENTER = QPointF(110, 72)
    PLAY_BTN_R = 10.0

    def __init__(self, *, account_label=lambda: None, dark: bool = False) -> None:
        super().__init__()
        self._account_label = account_label
        self.state, self.hands_free, self.muted, self.dark = self.IDLE, False, False, bool(dark)
        self._chat_open = self._dragging = self._hold_active = False
        self._press_zone: str | None = None
        self._drag_offset: QPoint | None = None
        self._press_global: QPointF | None = None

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
        self.setToolTip("Click orb to type · Click OpenDive ▶ to listen · Right-click for menu")
        self.setWindowTitle("OpenDive")

        self._input = QLineEdit(self, placeholderText="Ask or tell OpenDive what to do…")
        self._input.setFont(QFont("Segoe UI", 10))
        self._apply_input_style()
        self._input.returnPressed.connect(self._submit)
        self._input.installEventFilter(self)
        self._input.hide()

    def _apply_input_style(self) -> None:
        fg = "#f4f4f6" if self.dark else "#141417"
        self._input.setStyleSheet(f"QLineEdit {{ background: transparent; border: none; color: {fg}; padding: 0; }}")

    def set_dark_mode(self, dark: bool) -> None:
        self.dark = bool(dark)
        self._apply_input_style()
        self.update()

    def _orb_center(self) -> QPointF:
        return QPointF(31.0 if self._chat_open else self.W_CLOSED / 2.0, self.ORB_Y)

    def _hit_zone(self, pos: QPointF) -> str | None:
        if self.BUBBLE_RECT.contains(pos):
            return "bubble"
        c = self._orb_center()
        if math.hypot(pos.x() - c.x(), pos.y() - c.y()) <= self.ORB_R + 2.0:
            return "orb"
        if self._chat_open and 6.0 <= pos.y() <= 60.0:
            return "chat"
        return None

    def set_state(self, state: str) -> None:
        self.state = state
        self.update()

    def set_hands_free(self, enabled: bool) -> None:
        self.hands_free = bool(enabled)
        self.update()

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)
        self.muted_changed.emit(self.muted)
        self.update()

    def toggle_chat(self, open_state: bool | None = None) -> None:
        target = (not self._chat_open) if open_state is None else bool(open_state)
        if target == self._chat_open:
            return
        self._chat_open = target
        self.setFixedSize(self.W_OPEN if target else self.W_CLOSED, self.HEIGHT)
        if target:
            self._input.setGeometry(64, 17, self.W_OPEN - 80, 32)
            self._input.clear()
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
            if self._hit_zone(event.position()) is not None:
                self._show_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton and not self._hold_active:
            if self._press_global and (event.globalPosition() - self._press_global).manhattanLength() > 4:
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
                    self.toggle_listening()
                elif self._press_zone == "orb":
                    self.toggle_chat()
            self._drag_offset = self._press_global = self._press_zone = None
            self._dragging = False
            event.accept()

    def toggle_listening(self) -> None:
        self.hands_free_toggled.emit(not self.hands_free)

    def _on_hold(self) -> None:
        if self._drag_offset is not None and not self._dragging and self._press_zone == "orb":
            self._hold_active = True
            self.voice_hold_started.emit()

    def _show_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("Open OpenDive", self.open_app_requested.emit)
        menu.addAction("Quick chat bar", lambda: self.toggle_chat(True))
        hf = menu.addAction("Hands-free voice")
        hf.setCheckable(True)
        hf.setChecked(self.hands_free)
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
        menu.addAction("Quit OpenDive", self.quit_requested.emit)
        menu.exec(pos)
        menu.deleteLater()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        t, p = self._clock.elapsed() / 1000.0, QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._chat_open:
            pill = QRectF(5, 7, self.width() - 10, 52)
            p.setBrush(QColor(28, 28, 34, 245) if self.dark else QColor(255, 255, 255, 248))
            p.setPen(QPen(QColor("#363645") if self.dark else QColor("#d6d6e0"), 1.0))
            p.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)

        listening_active = self.hands_free or self.state == self.LISTENING

        # Rounded bubble directly beneath the orb: "OpenDive" + circular play (▶) / stop (■) icon
        br = self.BUBBLE_RECT
        if self.dark:
            bg, text_col, btn_idle, icon_idle = QColor(22, 22, 28, 242), QColor("#f4f4f6"), QColor("#2f2f3c"), QColor("#ffffff")
            border_col = QColor("#9b6bff") if listening_active else QColor("#363645")
        else:
            bg, text_col, btn_idle, icon_idle = QColor(255, 255, 255, 248), QColor("#141417"), QColor("#ececf3"), QColor("#141417")
            border_col = QColor("#8f55dc") if listening_active else QColor("#d8d8e3")
        p.setBrush(bg)
        p.setPen(QPen(border_col, 1.2))
        p.drawRoundedRect(br, br.height() / 2, br.height() / 2)

        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        p.setPen(text_col)
        text_rect = QRectF(br.left() + 12, br.top(), br.width() - 36, br.height())
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), "OpenDive")

        # Circular play / stop button inside the right side of the bubble
        bc = self.PLAY_BTN_CENTER
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#8f55dc") if listening_active else btn_idle)
        p.drawEllipse(bc, self.PLAY_BTN_R, self.PLAY_BTN_R)

        p.setBrush(QColor("#ffffff") if listening_active else icon_idle)
        if listening_active:
            # Square icon = currently listening (click to stop)
            p.drawRoundedRect(QRectF(bc.x() - 3.6, bc.y() - 3.6, 7.2, 7.2), 1.4, 1.4)
        else:
            # Play arrow icon = click to start listening
            tri = QPolygonF([
                QPointF(bc.x() - 2.6, bc.y() - 4.2),
                QPointF(bc.x() + 4.4, bc.y()),
                QPointF(bc.x() - 2.6, bc.y() + 4.2),
            ])
            p.drawPolygon(tri)

        # Floating purple orb drawn on top so its full circular rim rests flush against the bubble
        energy = {self.IDLE: 0.25 if listening_active else 0.0, self.LISTENING: 0.55,
                  self.THINKING: 0.70, self.SPEAKING: 0.9}.get(self.state, 0.0)
        c = self._orb_center()
        r = self.ORB_R * (1.0 + 0.025 * math.sin(t * (4.0 if energy > 0.2 else 1.5)))
        paint_orb(p, QRectF(c.x() - r, c.y() - r, r * 2, r * 2), t, energy=energy)
        p.end()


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
        self.move(g.center().x() - self.width() // 2, y)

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
        chip = QRectF(b.center().x() - bw / 2, 34, bw, 34)
        fill = QLinearGradient(chip.topLeft(), chip.topRight())
        fill.setColorAt(0, QColor("#9254de"))
        fill.setColorAt(1, QColor("#7b3dcc"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(chip, 6, 6)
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


_LIGHT_QSS = """
QMainWindow, QDialog, QWidget#Central { background: #ffffff; color: #141417; font-family: 'Segoe UI'; }
QFrame#TopBar { background: #fafafa; border-bottom: 1px solid #e7e7ee; }
QFrame#Card { background: #f7f7fa; border: 1px solid #e4e4ec; border-radius: 12px; }
QFrame#Composer { background: #f6f6f9; border: 1px solid #dfdfe8; border-radius: 14px; }
QLabel#MutedText { color: #666676; font-size: 9pt; }
QLabel#SubText { color: #666676; font-size: 8.5pt; }
QLabel#WelcomeSub { color: #666676; font-size: 9.5pt; }
QLabel#AccentText { color: #7c3aed; font-size: 9pt; padding-left: 4px; }
QLabel#UserBubble { background: #f2ebff; color: #2b1354; border: 1px solid #d9c2ff; border-radius: 14px; padding: 10px 14px; font-size: 10pt; }
QLabel#AssistantBubble { background: #f5f5f8; color: #18181f; border: 1px solid #e4e4ec; border-radius: 14px; padding: 10px 14px; font-size: 10pt; }
QLineEdit { background: #ffffff; border: 1px solid #d8d8e2; border-radius: 8px; color: #141417; font-size: 9.5pt; padding: 6px 10px; }
QLineEdit:focus { border-color: #8f55dc; }
QLineEdit#PromptInput { background: transparent; border: none; color: #141417; font-size: 10.5pt; padding: 4px 6px; }
QPushButton { background: #f3f3f7; color: #1d1d24; border: 1px solid #dcdce5; border-radius: 9px; padding: 6px 12px; font-size: 9pt; }
QPushButton:hover { background: #e9e9f1; border-color: #c6c6d4; }
QPushButton:disabled { color: #9a9aa8; background: #f7f7fa; border-color: #e6e6ee; }
QPushButton:checked { background: #eaf8f0; color: #0f7a49; border-color: #86d8ad; }
QPushButton#PrimaryBtn { background: #8f55dc; color: #ffffff; border: none; font-weight: 600; padding: 7px 16px; }
QPushButton#PrimaryBtn:hover { background: #7d43cb; }
QPushButton#StopBtn { background: #dc2626; color: #ffffff; border: none; font-weight: 600; padding: 7px 16px; }
QPushButton#ChipBtn { background: #f7f7fa; color: #343440; border: 1px solid #e2e2eb; border-radius: 14px; padding: 6px 14px; }
QPushButton#ChipBtn:hover { background: #f1ebff; color: #5a2ba8; border-color: #8f55dc; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { width: 8px; background: transparent; }
QScrollBar::handle:vertical { background: #d2d2de; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""

_DARK_QSS = """
QMainWindow, QDialog, QWidget#Central { background: #141417; color: #f4f4f6; font-family: 'Segoe UI'; }
QFrame#TopBar { background: #18181d; border-bottom: 1px solid #26262f; }
QFrame#Card { background: #1b1b21; border: 1px solid #2a2a35; border-radius: 12px; }
QFrame#Composer { background: #1c1c22; border: 1px solid #2d2d38; border-radius: 14px; }
QLabel#MutedText { color: #9898a8; font-size: 9pt; }
QLabel#SubText { color: #9898a8; font-size: 8.5pt; }
QLabel#WelcomeSub { color: #9898a8; font-size: 9.5pt; }
QLabel#AccentText { color: #c4a1ff; font-size: 9pt; padding-left: 4px; }
QLabel#UserBubble { background: #2b1f42; color: #f7f4ff; border: 1px solid #4d357a; border-radius: 14px; padding: 10px 14px; font-size: 10pt; }
QLabel#AssistantBubble { background: #1d1d24; color: #ececf2; border: 1px solid #2b2b36; border-radius: 14px; padding: 10px 14px; font-size: 10pt; }
QLineEdit { background: #141418; border: 1px solid #2f2f3c; border-radius: 8px; color: #f4f4f6; font-size: 9.5pt; padding: 6px 10px; }
QLineEdit:focus { border-color: #8f55dc; }
QLineEdit#PromptInput { background: transparent; border: none; color: #f4f4f6; font-size: 10.5pt; padding: 4px 6px; }
QPushButton { background: #23232b; color: #e8e8ee; border: 1px solid #32323e; border-radius: 9px; padding: 6px 12px; font-size: 9pt; }
QPushButton:hover { background: #2c2c36; border-color: #454556; }
QPushButton:disabled { color: #666677; background: #1a1a20; border-color: #25252e; }
QPushButton:checked { background: #22352a; color: #6ee7b7; border-color: #2f6f4e; }
QPushButton#PrimaryBtn { background: #8f55dc; color: #ffffff; border: none; font-weight: 600; padding: 7px 16px; }
QPushButton#PrimaryBtn:hover { background: #a16be8; }
QPushButton#StopBtn { background: #dc2626; color: #ffffff; border: none; font-weight: 600; padding: 7px 16px; }
QPushButton#ChipBtn { background: #1c1c22; color: #c7c7d4; border: 1px solid #2c2c38; border-radius: 14px; padding: 6px 14px; }
QPushButton#ChipBtn:hover { background: #252530; color: #ffffff; border-color: #8f55dc; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { width: 8px; background: transparent; }
QScrollBar::handle:vertical { background: #343442; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


def theme_qss(dark: bool) -> str:
    return _DARK_QSS if dark else _LIGHT_QSS


class ProviderDialog(QDialog):
    """Popup dialog to connect ChatGPT subscription OAuth or an OpenAI/compatible API key."""

    chatgpt_login_requested = pyqtSignal()
    chatgpt_use_requested = pyqtSignal()
    chatgpt_logout_requested = pyqtSignal()
    api_key_saved = pyqtSignal(str, str, str)  # api_key, base_url, model

    def __init__(self, *, email: str | None, model: str, dark: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dark = bool(dark)
        self.setWindowTitle("Add provider")
        self.setModal(True)
        self.setFixedWidth(460)
        self.setStyleSheet(theme_qss(self._dark))

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(14)

        # Card 1: ChatGPT subscription OAuth
        cg = QFrame(objectName="Card")
        cg_col = QVBoxLayout(cg)
        cg_col.setContentsMargins(16, 14, 16, 14)
        cg_col.setSpacing(8)
        cg_title = QLabel("ChatGPT Subscription")
        cg_title.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
        cg_desc = QLabel("Sign in with your ChatGPT account (no API key needed).", objectName="MutedText")
        cg_desc.setWordWrap(True)
        self._cg_status = QLabel("", objectName="MutedText")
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
        ak_title = QLabel("API Key")
        ak_title.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
        ak_desc = QLabel(
            "Use an OpenAI key or any OpenAI-compatible endpoint (OpenRouter, xAI, Ollama, …).",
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
        self._api_msg.setStyleSheet("color: #dc2626; font-size: 8.5pt;" if not self._dark else "color: #f87171; font-size: 8.5pt;")
        self._api_msg.setWordWrap(True)
        self._api_msg.hide()
        ak_col.addWidget(self._api_msg)

        ak_row = QHBoxLayout()
        ak_row.addStretch()
        cancel = QPushButton("Close")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save & use API key", objectName="PrimaryBtn")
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
            return {"ok": "#6ee7b7", "accent": "#c4a1ff", "err": "#f87171"}.get(kind, "#9898a8")
        return {"ok": "#0f7a49", "accent": "#7c3aed", "err": "#dc2626"}.get(kind, "#666676")

    def set_chatgpt_account(self, email: str | None) -> None:
        signed_in = bool(email)
        col = self._status_color("ok" if signed_in else "muted")
        self._cg_status.setStyleSheet(f"color: {col}; font-size: 9pt;")
        self._cg_status.setText(f"✓ Signed in as {email}" if signed_in else "Not signed in yet.")
        self._cg_login_btn.setText("Re-authenticate" if signed_in else "Sign in with ChatGPT")
        self._cg_login_btn.setEnabled(True)
        self._cg_use_btn.setVisible(signed_in)
        self._cg_logout_btn.setVisible(signed_in)

    def on_login_result(self, ok: bool, message: str, email: str | None = None) -> None:
        self._cg_login_btn.setEnabled(True)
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


class MiniOrb(QWidget):
    """Animated purple orb badge embedded inside the desktop app window."""

    def __init__(self, size: int = 34, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.energy = 0.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self, interval=33, timeout=self.update)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        pad = self.width() * 0.1
        painter = QPainter(self)
        paint_orb(painter, QRectF(self.rect()).adjusted(pad, pad, -pad, -pad),
                  self._clock.elapsed() / 1000.0, energy=self.energy)
        painter.end()


class OpenDiveWindow(QMainWindow):
    """Native Windows desktop app window for voice + chat + live computer-use feed."""

    goal_submitted = pyqtSignal(str)
    stop_requested = pyqtSignal()
    hands_free_toggled = pyqtSignal(bool)
    voice_hold_started = pyqtSignal()
    voice_hold_finished = pyqtSignal()
    muted_toggled = pyqtSignal(bool)
    provider_requested = pyqtSignal()
    dark_mode_toggled = pyqtSignal(bool)

    def __init__(self, *, model_name: str, dark: bool = False) -> None:
        super().__init__()
        self._busy = False
        self._dark = bool(dark)
        self._scroll_timer = QTimer(self, singleShot=True, interval=10, timeout=self._scroll_to_bottom)
        self.setWindowTitle("OpenDive")
        self.resize(780, 620)
        self.setMinimumSize(540, 440)
        self.setStyleSheet(theme_qss(self._dark))

        central = QWidget(objectName="Central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header bar
        top = QFrame(objectName="TopBar")
        top_row = QHBoxLayout(top)
        top_row.setContentsMargins(18, 12, 18, 12)
        top_row.setSpacing(10)
        self._header_orb = MiniOrb(34)
        top_row.addWidget(self._header_orb)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title = QLabel("OpenDive")
        title.setFont(QFont("Segoe UI", 12, QFont.Weight.DemiBold))
        self._subtitle = QLabel(f"{model_name} · Ready", objectName="SubText")
        title_col.addWidget(title)
        title_col.addWidget(self._subtitle)
        top_row.addLayout(title_col)
        top_row.addStretch()

        self._hf_btn = QPushButton("Mic off", checkable=True)
        self._hf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hf_btn.toggled.connect(self.hands_free_toggled.emit)
        top_row.addWidget(self._hf_btn)

        self._mute_btn = QPushButton("Mute", checkable=True)
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.toggled.connect(self.muted_toggled.emit)
        top_row.addWidget(self._mute_btn)

        self._provider_btn = QPushButton("Add provider")
        self._provider_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._provider_btn.clicked.connect(self.provider_requested.emit)
        top_row.addWidget(self._provider_btn)

        self._theme_btn = QPushButton("Light mode" if self._dark else "Dark mode")
        self._theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._theme_btn.setToolTip("Switch between Light and Dark theme")
        self._theme_btn.clicked.connect(lambda: self.dark_mode_toggled.emit(not self._dark))
        top_row.addWidget(self._theme_btn)
        root.addWidget(top)

        # Scrollable conversation + activity feed
        self._scroll = QScrollArea(widgetResizable=True)
        self._feed_host = QWidget()
        self._feed_host.setStyleSheet("background: transparent;")
        self._feed = QVBoxLayout(self._feed_host)
        self._feed.setContentsMargins(24, 20, 24, 16)
        self._feed.setSpacing(10)

        self._welcome = QWidget()
        w_col = QVBoxLayout(self._welcome)
        w_col.setAlignment(Qt.AlignmentFlag.AlignCenter)
        w_col.setSpacing(12)
        self._hero_orb = MiniOrb(84)
        w_col.addWidget(self._hero_orb, alignment=Qt.AlignmentFlag.AlignCenter)
        hero = QLabel("Speak or type to control your PC")
        hero.setFont(QFont("Segoe UI", 16, QFont.Weight.DemiBold))
        hero.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub = QLabel(
            "Click OpenDive ▶ to start voice listening, or type below. Move your mouse or press Esc anytime to stop.",
            objectName="WelcomeSub",
        )
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        w_col.addWidget(hero)
        w_col.addWidget(sub)
        chips = QHBoxLayout()
        chips.setSpacing(8)
        for prompt in ("Open Notepad and type hello", "What's on my screen?", "Open Windows Settings"):
            btn = QPushButton(prompt, objectName="ChipBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=prompt: self.goal_submitted.emit(p))
            chips.addWidget(btn)
        w_col.addLayout(chips)
        self._feed.addStretch()
        self._feed.addWidget(self._welcome)
        self._feed.addStretch()
        self._scroll.setWidget(self._feed_host)
        root.addWidget(self._scroll, 1)

        # Live status banner + composer footer
        foot = QVBoxLayout()
        foot.setContentsMargins(20, 4, 20, 18)
        foot.setSpacing(8)
        self._live_status = QLabel("", objectName="AccentText")
        self._live_status.hide()
        foot.addWidget(self._live_status)

        composer = QFrame(objectName="Composer")
        c_row = QHBoxLayout(composer)
        c_row.setContentsMargins(12, 8, 10, 8)
        c_row.setSpacing(8)
        self._input = QLineEdit(objectName="PromptInput", placeholderText="Ask anything or give OpenDive a task…")
        self._input.returnPressed.connect(self._on_submit)
        c_row.addWidget(self._input, 1)

        self._ptt_btn = QPushButton("Hold to talk")
        self._ptt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ptt_btn.pressed.connect(self.voice_hold_started.emit)
        self._ptt_btn.released.connect(self.voice_hold_finished.emit)
        c_row.addWidget(self._ptt_btn)

        self._send_btn = QPushButton("Send", objectName="PrimaryBtn")
        self._send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send_btn.clicked.connect(self._on_action_btn)
        c_row.addWidget(self._send_btn)
        foot.addWidget(composer)
        root.addLayout(foot)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_window_theme(self, self._dark)

    def set_dark_mode(self, dark: bool) -> None:
        self._dark = bool(dark)
        self._theme_btn.setText("Light mode" if self._dark else "Dark mode")
        self.setStyleSheet(theme_qss(self._dark))
        apply_window_theme(self, self._dark)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        # Keep the floating orb & voice alive when closing the main window; Quit exits completely.
        event.ignore()
        self.hide()

    def set_provider_summary(self, summary: str, tooltip: str = "") -> None:
        self._subtitle.setText(summary)
        self._provider_btn.setToolTip(tooltip or summary)

    def set_hands_free(self, enabled: bool) -> None:
        blocked = self._hf_btn.blockSignals(True)
        self._hf_btn.setChecked(bool(enabled))
        self._hf_btn.setText("Listening" if enabled else "Mic off")
        self._hf_btn.blockSignals(blocked)

    def set_muted(self, muted: bool) -> None:
        blocked = self._mute_btn.blockSignals(True)
        self._mute_btn.setChecked(bool(muted))
        self._mute_btn.setText("Unmute" if muted else "Mute")
        self._mute_btn.blockSignals(blocked)

    def set_state(self, state: str, status_text: str = "") -> None:
        energy = {"idle": 0.0, "listening": 0.45, "thinking": 0.65, "speaking": 0.9}.get(state, 0.0)
        self._header_orb.energy = energy
        if self._hero_orb is not None:
            self._hero_orb.energy = energy
        self._busy = state == "thinking"
        self._send_btn.setText("Stop (Esc)" if self._busy else "Send")
        self._send_btn.setObjectName("StopBtn" if self._busy else "PrimaryBtn")
        style = self._send_btn.style()
        style.unpolish(self._send_btn)
        style.polish(self._send_btn)
        if status_text:
            self._live_status.setText(status_text)
            self._live_status.show()
        elif not self._busy:
            self._live_status.hide()

    def add_message(self, role: str, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        if self._welcome is not None:
            self._welcome.hide()
            if self._hero_orb is not None:
                self._hero_orb._timer.stop()
                self._hero_orb = None
            welcome, self._welcome = self._welcome, None
            while self._feed.count():
                self._feed.takeAt(0)
            welcome.deleteLater()
            self._feed.addStretch()
        bubble = QLabel(clean)
        bubble.setWordWrap(True)
        bubble.setTextFormat(Qt.TextFormat.PlainText)
        bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bubble.setMaximumWidth(560)
        is_user = role == "user"
        bubble.setObjectName("UserBubble" if is_user else "AssistantBubble")
        row = QHBoxLayout()
        if is_user:
            row.addStretch()
            row.addWidget(bubble)
        else:
            row.addWidget(bubble)
            row.addStretch()
        self._feed.insertLayout(self._feed.count() - 1, row)
        self._scroll_timer.start()

    def _scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_action_btn(self) -> None:
        if self._busy:
            self.stop_requested.emit()
        else:
            self._on_submit()

    def _on_submit(self) -> None:
        text = self._input.text().strip()
        if text and not self._busy:
            self._input.clear()
            self.goal_submitted.emit(text)
