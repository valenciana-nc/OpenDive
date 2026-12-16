"""The desktop conversation window and session-only chat navigator."""

from __future__ import annotations

from datetime import datetime
from html import escape

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import ROOT, env
from .shore import Shore
from .style import IconButton, button, icon, theme_qss
from .win32_input import apply_window_theme

_CENTER = Qt.AlignmentFlag.AlignCenter
_PLAIN = Qt.TextFormat.PlainText


class _ModelLabel(QLabel):
    def paintEvent(self, event):
        p = QPainter(self)
        value = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        p.setPen(self.palette().windowText().color())
        p.drawText(self.rect(), _CENTER, value)
        p.end()


class _Message(QTextEdit):
    """Selectable plain text with unbroken paths and URLs wrapped to the feed."""

    def __init__(self, text: str, user: bool):
        super().__init__(objectName="UserBubble" if user else "AssistantBubble")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.document().setDocumentMargin(0)
        self.setPlainText(text)
        self.document().documentLayout().documentSizeChanged.connect(self._resize_height)

    def _resize_height(self, size):
        self.setFixedHeight(round(size.height()) + 22)

    def sizeHint(self):
        width = max(self.fontMetrics().horizontalAdvance(line) for line in self.toPlainText().split("\n"))
        return QSize(min(558, width + 40), self.height())

    def minimumSizeHint(self):
        return QSize(40, self.height())

    def wheelEvent(self, event):
        event.ignore()


class _HandsFree(QPushButton):
    def __init__(self):
        super().__init__("Hands-free", objectName="Flat", checkable=True)
        self.setToolTip("Listen for voice commands without holding a button")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(145, 34)
        self.dark = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if self.underMouse() or self.hasFocus():
            p.setBrush(QColor(147, 133, 177, 30))
            p.drawRoundedRect(self.rect(), 10, 10)
        color = "#dddbe6" if self.dark else "#393843"
        if not self.isEnabled():
            color = "#94939d"
        icon("wave", color).paint(p, 8, 8, 18, 18)
        p.setPen(QColor(color))
        p.drawText(QRectF(29, 0, 74, 34), _CENTER, self.text())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#8043cd" if self.isChecked() else "#565463" if self.dark else "#c3c2cd"))
        p.drawRoundedRect(QRectF(107, 8, 30, 18), 9, 9)
        p.setBrush(QColor("white"))
        p.drawEllipse(QPointF(128 if self.isChecked() else 116, 17), 7, 7)
        p.end()


class OpenDiveWindow(QMainWindow):
    """A single live session with independent conversation histories."""

    goal_submitted = pyqtSignal(str)
    stop_requested = pyqtSignal()
    hands_free_toggled = pyqtSignal(bool)
    voice_hold_started = pyqtSignal()
    voice_hold_finished = pyqtSignal()
    muted_toggled = pyqtSignal(bool)
    provider_requested = pyqtSignal()
    dark_mode_toggled = pyqtSignal(bool)
    quick_chat_requested = pyqtSignal()

    def __init__(self, *, model_name: str, dark: bool = False) -> None:
        super().__init__()
        self._busy = False
        self._dark = dark
        self._collapsed = False
        self._chats: dict[int, list[tuple[str, str]]] = {}
        self._drafts: dict[int, str] = {}
        self.chat_id = 0
        self._scroll_timer = QTimer(self, singleShot=True, interval=20, timeout=self._scroll_to_bottom)
        self._notice_timer = QTimer(self, singleShot=True, interval=6000, timeout=self._clear_notice)
        self.setWindowTitle("OpenDive")
        self.setMinimumSize(540, 440)
        bounds = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1080, bounds.width() - 48), min(748, bounds.height() - 64))
        central = QWidget(objectName="Central")
        self.setCentralWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self._sidebar = self._create_sidebar()
        shell.addWidget(self._sidebar)
        self._desk = QWidget()
        shell.addWidget(self._desk, 1)
        main = QVBoxLayout(self._desk)
        main.setSpacing(0)
        main.setContentsMargins(0, 0, 0, 0)
        main.addLayout(self._toolbar(model_name))

        column = QWidget()
        column.setMaximumWidth(780)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        center = QHBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.addWidget(column)
        main.addLayout(center, 1)
        self._body = QVBoxLayout(column)
        self._body.setContentsMargins(30, 0, 30, 24)
        self._body.setSpacing(0)
        self._scroll = QScrollArea(widgetResizable=True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._feed_host = QWidget(objectName="Feed")
        self._feed = QVBoxLayout(self._feed_host)
        self._feed.setContentsMargins(2, 18, 10, 18)
        self._feed.setSpacing(14)
        self._feed.addStretch()
        self._scroll.setWidget(self._feed_host)
        self._scroll.verticalScrollBar().rangeChanged.connect(self._keep_bottom)
        self._scroll.hide()
        self._body.addWidget(self._scroll, 1)
        self._body.addStretch(5)
        self._intro = self._create_intro()
        self._welcome = self._intro
        self._body.addWidget(self._intro)
        self._live_status = QLabel(objectName="AccentText")
        self._live_status.setTextFormat(_PLAIN)
        self._live_status.setFixedHeight(32)
        self._live_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._live_status.hide()
        self._body.addWidget(self._live_status)
        self._composer = self._create_composer()
        self._body.addWidget(self._composer)
        self._ideas = self._create_ideas()
        self._body.addWidget(self._ideas, alignment=Qt.AlignmentFlag.AlignHCenter)
        self._body.addStretch(7)
        self._apply_palette()
        self._refresh_chats()
        self._set_sidebar(self.width() >= 780)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_chat)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._find_chat)
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self._toggle_sidebar)
        self._input.setFocus()

    def _create_sidebar(self):
        side = QFrame(objectName="Sidebar")
        side.setFixedWidth(240)
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        nav = QVBoxLayout()
        nav.setContentsMargins(12, 12, 12, 0)
        nav.setSpacing(3)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 16)
        brand.setSpacing(9)
        logo = QLabel()
        logo.setPixmap(
            QPixmap(str(ROOT / "assets/opendive_logo.png")).scaled(
                28, 28, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        brand.addWidget(logo)
        brand.addWidget(QLabel("OpenDive", objectName="Brand"))
        brand.addStretch()
        self._hide_btn = IconButton("Hide sidebar")
        self._hide_btn.clicked.connect(self._toggle_sidebar)
        brand.addWidget(self._hide_btn)
        nav.addLayout(brand)
        self._nav = []
        for label, glyph, shortcut, action in [
            ("New chat", "compose", "Ctrl+N", self.new_chat),
            ("Search chats", "search", "Ctrl+K", self._find_chat),
            ("Quick bar", "quick", env("OPENDIVE_HOTKEY", "Ctrl+Shift+Space").title(), self.quick_chat_requested.emit),
        ]:
            btn = button(label, "Nav", tip=f"{label} ({shortcut})")
            btn.setFixedHeight(38)
            btn.clicked.connect(action)
            row = QHBoxLayout(btn)
            row.setContentsMargins(0, 0, 11, 0)
            row.addStretch()
            hint = QLabel(shortcut.replace("+", " "), objectName="Key")
            hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(hint)
            nav.addWidget(btn)
            self._nav.append((btn, glyph))
        nav.addSpacing(20)
        self._search = QLineEdit(placeholderText="Find a chat…")
        self._search.setClearButtonEnabled(True)
        self._search.installEventFilter(self)
        self._search.textChanged.connect(self._refresh_chats)
        self._search.returnPressed.connect(self._open_first_result)
        self._search.hide()
        nav.addWidget(self._search)
        nav.addWidget(QLabel("Recent chats", objectName="Recent"))
        self._empty = QLabel("Chats stay here until you quit.", objectName="MutedText")
        self._empty.setContentsMargins(10, 6, 2, 0)
        nav.addWidget(self._empty)
        self._list = QListWidget()
        self._list.setIconSize(QSize(16, 16))
        self._list.setMinimumHeight(36)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.itemClicked.connect(self._select_item)
        self._list.itemActivated.connect(self._select_item)
        nav.addWidget(self._list, 1)
        layout.addLayout(nav, 1)
        self._shore = Shore()
        foot = QHBoxLayout(self._shore)
        foot.setContentsMargins(12, 0, 14, 9)
        foot.setAlignment(Qt.AlignmentFlag.AlignBottom)
        self._provider_btn = button("Add provider", "Foot")
        self._provider_btn.setFixedHeight(36)
        self._provider_btn.setIcon(icon("sliders", "#ffffff", gap=7))
        self._provider_btn.clicked.connect(self.provider_requested.emit)
        self._theme_btn = IconButton("Dark mode", 36)
        self._theme_btn.setObjectName("Foot")
        self._theme_btn.clicked.connect(lambda: self.dark_mode_toggled.emit(not self._dark))
        foot.addWidget(self._provider_btn, 1)
        foot.addWidget(self._theme_btn)
        layout.addWidget(self._shore)
        return side

    def _toolbar(self, model_name):
        row = QHBoxLayout()
        row.setContentsMargins(18, 12, 18, 12)
        row.setSpacing(6)
        self._show_btn = IconButton("Show sidebar")
        self._show_btn.clicked.connect(self._toggle_sidebar)
        row.addWidget(self._show_btn)
        self._model = button("", tip="Choose a model provider")
        self._model.setFixedHeight(34)
        self._model.clicked.connect(self.provider_requested.emit)
        model = QHBoxLayout(self._model)
        model.setContentsMargins(10, 0, 10, 0)
        model.setSpacing(7)
        self._cube, self._down = QLabel(), QLabel()
        self._subtitle = _ModelLabel(model_name, objectName="Model")
        self._subtitle.setTextFormat(_PLAIN)
        self._subtitle.setMaximumWidth(230)
        for label in (self._cube, self._subtitle, self._down):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            model.addWidget(label)
        row.addWidget(self._model)
        row.addStretch()
        self._hf_btn = _HandsFree()
        self._hf_btn.toggled.connect(self.hands_free_toggled.emit)
        row.addWidget(self._hf_btn)
        self._mute_btn = IconButton("Mute")
        self._mute_btn.setCheckable(True)
        self._mute_btn.toggled.connect(self.muted_toggled.emit)
        row.addWidget(self._mute_btn)
        return row

    def _create_intro(self):
        intro = QWidget()
        v = QVBoxLayout(intro)
        v.setContentsMargins(0, 0, 0, 26)
        self._greeting = QLabel(objectName="Greeting", alignment=_CENTER)
        self._update_greeting()
        v.addWidget(self._greeting)
        return intro

    def _create_composer(self):
        frame = QFrame(objectName="Composer")
        frame.setFixedHeight(58)
        self._shadow = QGraphicsDropShadowEffect(frame)
        self._shadow.setBlurRadius(23)
        self._shadow.setOffset(0, 5)
        frame.setGraphicsEffect(self._shadow)
        row = QHBoxLayout(frame)
        row.setContentsMargins(16, 0, 10, 0)
        row.setSpacing(6)
        self._input = QLineEdit(objectName="PromptInput", placeholderText="Ask anything or describe a task…")
        self._input.setMinimumWidth(40)
        self._input.installEventFilter(self)
        self._input.returnPressed.connect(self._on_submit)
        row.addWidget(self._input, 1)
        self._ptt_btn = button("Hold to talk", "Voice", tip="Press and hold to talk")
        self._ptt_btn.pressed.connect(self.voice_hold_started.emit)
        self._ptt_btn.released.connect(self.voice_hold_finished.emit)
        row.addWidget(self._ptt_btn)
        self._send_btn = IconButton("Send", 36)
        self._send_btn.clicked.connect(self._on_action_btn)
        row.addWidget(self._send_btn)
        return frame

    def _create_ideas(self):
        ideas = QWidget()
        ideas.setFixedWidth(358)
        stack = QVBoxLayout(ideas)
        stack.setContentsMargins(0, 26, 0, 0)
        stack.setSpacing(2)
        self._starters = []
        for text, glyph in [
            ("Summarize what's on my screen", "screen"),
            ("Open my Downloads folder", "folder"),
            ("Start a note in Notepad", "note"),
        ]:
            btn = button(text, "Idea")
            btn.setFixedHeight(40)
            btn.clicked.connect(lambda checked=False, prompt=text: self._stage(prompt))
            layout = QHBoxLayout(btn)
            layout.setContentsMargins(0, 0, 12, 0)
            layout.addStretch()
            arrow = QLabel()
            arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(arrow)
            self._starters.append((btn, glyph, arrow))
            stack.addWidget(btn)
        return ideas

    def _stage(self, prompt):
        self._input.setText(prompt)
        self._input.setFocus()

    def _apply_palette(self):
        dark = self._dark
        self.setStyleSheet(theme_qss(dark))
        self._sidebar.setStyleSheet(f"QFrame#Sidebar {{ background: {'#211a2c' if dark else '#f8f6fc'}; }}")
        self._shore.dark = dark
        self._shore.update()
        self._shadow.setColor(QColor(0, 0, 0, 95) if dark else QColor(35, 23, 65, 31))
        self._dim = "#b9b7c5" if dark else "#60606e"
        for btn, glyph in self._nav:
            btn.setIcon(icon(glyph, "#dfddea" if dark else "#484857", gap=7))
        for btn, glyph, arrow in self._starters:
            btn.setIcon(icon(glyph, "#c8a4ff" if dark else "#8043cd", gap=7))
            arrow.setPixmap(icon("arrow", self._dim, 15).pixmap(15, 15))
        self._hide_btn.set_action("Hide sidebar (Ctrl+B)", "panel", self._dim)
        self._show_btn.set_action("Show sidebar (Ctrl+B)", "panel", self._dim)
        self._theme_btn.set_action("Light mode" if dark else "Dark mode", "sun" if dark else "moon", "#ffffff")
        self._ptt_btn.setIcon(icon("mic", self._dim))
        self._cube.setPixmap(icon("box", self._dim).pixmap(18, 18))
        self._down.setPixmap(icon("down", self._dim, 14).pixmap(14, 14))
        self._hf_btn.dark = dark
        self.set_muted(self._mute_btn.isChecked())
        self._update_send()

    def _set_sidebar(self, visible):
        self._sidebar.setVisible(visible)
        self._show_btn.setVisible(not visible)
        self._adapt()

    def _toggle_sidebar(self):
        self._collapsed = not self._sidebar.isHidden()
        self._set_sidebar(not self._collapsed)

    def _adapt(self):
        available = self.width() - (0 if self._sidebar.isHidden() else 240)
        compact = available < 490
        short = self.height() < 610
        self._shore.setFixedHeight(max(56, min(310, self.height() - 345)))
        self._ptt_btn.setText("" if compact else "Hold to talk")
        self._subtitle.setVisible(available >= 440)
        self._down.setVisible(available >= 440)
        space = max(52, min(230, available - 318))
        self._subtitle.setFixedWidth(min(space, self._subtitle.sizeHint().width() + 2))
        self._model.layout().invalidate()
        self._model.setFixedWidth(self._model.layout().sizeHint().width())
        self._input.setPlaceholderText("Ask OpenDive…" if compact else "Ask anything or describe a task…")
        self._ideas.setVisible(not short and not compact and self._welcome is not None)
        self._body.setContentsMargins(12 if compact else 30, 0, 12 if compact else 30, 20)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._set_sidebar(not self._collapsed and self.width() >= 780)

    def showEvent(self, event):
        super().showEvent(event)
        apply_window_theme(self, self._dark)
        self._update_greeting()

    def _update_greeting(self):
        hour = datetime.now().hour
        self._greeting.setText("Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening")

    def closeEvent(self, event):
        event.ignore()
        self.hide()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_input", None) and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._composer.setProperty("focused", event.type() == QEvent.Type.FocusIn)
            self._composer.style().polish(self._composer)
        if obj is self._search and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self._end_search()
            return True
        return super().eventFilter(obj, event)

    def _find_chat(self):
        if not self._search.isHidden() and not self._sidebar.isHidden() and self.sender() is self._nav[1][0]:
            self._end_search()
            return
        self._collapsed = False
        self._set_sidebar(True)
        self._search.show()
        self._search.setFocus()
        self._search.selectAll()

    def _end_search(self):
        self._search.clear()
        self._search.hide()
        self._input.setFocus()

    def _refresh_chats(self):
        query = self._search.text().casefold().strip()
        self._list.clear()
        for key, messages in reversed(self._chats.items()):
            if query and not any(query in text.casefold() for _, text in messages):
                continue
            title = " ".join(messages[0][1].split())
            item = QListWidgetItem(icon("chat", self._dim, 16), title[:100], self._list)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(f"<p>{escape(title[:180])}</p>")
            if key == self.chat_id:
                self._list.setCurrentItem(item)
        self._empty.setText("No matching chats" if query else "Chats stay here until you quit.")
        self._empty.setVisible(self._list.count() == 0)

    def _open_first_result(self):
        if self._list.count():
            self._select_item(self._list.item(0))

    def _select_item(self, item):
        self._switch_chat(item.data(Qt.ItemDataRole.UserRole))

    def new_chat(self):
        self._switch_chat(len(self._chats))

    def _switch_chat(self, key):
        if self._busy:
            return
        self._end_search()
        if self.width() < 780:
            self._set_sidebar(False)
        if key == self.chat_id:
            return
        self._drafts[self.chat_id] = self._input.text()
        self.chat_id = key
        self._input.setText(self._drafts.pop(key, ""))
        self._live_status.hide()
        while self._feed.count() > 1:
            row = self._feed.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        messages = self._chats.get(key, [])
        self._show_feed(bool(messages))
        for role, text in messages:
            self._append_bubble(role, text)
        self._refresh_chats()
        self._scroll_timer.start()

    def _show_feed(self, active):
        self._welcome = None if active else self._intro
        if not active:
            self._update_greeting()
        self._intro.setVisible(not active)
        self._scroll.setVisible(active)
        self._body.setStretch(1, 0 if active else 5)
        self._body.setStretch(self._body.count() - 1, 0 if active else 7)
        self._adapt()

    def add_message(self, role: str, text: str):
        clean = (text or "").strip()
        if not clean:
            return
        # Reinserting bumps the most recently active chat without changing its ID.
        messages = self._chats.pop(self.chat_id, [])
        messages.append((role, clean))
        self._chats[self.chat_id] = messages
        if self._welcome:
            self._show_feed(True)
        self._refresh_chats()
        self._append_bubble(role, clean)
        self._scroll_timer.start()

    def _append_bubble(self, role, text):
        user = role == "user"
        host = QWidget()
        host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        bubble = _Message(text, user)
        if user:
            row.addStretch()
        row.addWidget(bubble)
        if not user:
            row.addStretch()
        self._feed.insertWidget(self._feed.count() - 1, host)

    def _keep_bottom(self, minimum, maximum):
        if self._scroll_timer.isActive():
            self._scroll.verticalScrollBar().setValue(maximum)

    def _scroll_to_bottom(self):
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def set_dark_mode(self, dark: bool):
        self._dark = bool(dark)
        self._apply_palette()
        self._refresh_chats()
        self._adapt()
        apply_window_theme(self, self._dark)

    def set_provider_summary(self, summary: str, tooltip: str = "", *, connected: bool = True):
        self._provider_btn.setText("Model settings" if connected else "Add provider")
        self._provider_btn.setAccessibleName(self._provider_btn.text())
        self._subtitle.setText(summary if connected else "Choose provider")
        self._adapt()
        self._model.setToolTip(tooltip or summary)
        self._model.setAccessibleName(self._subtitle.text())
        self._provider_btn.setToolTip(tooltip or summary)

    def set_hands_free(self, enabled: bool):
        blocked = self._hf_btn.blockSignals(True)
        self._hf_btn.setChecked(bool(enabled))
        self._hf_btn.blockSignals(blocked)

    def set_muted(self, muted: bool):
        blocked = self._mute_btn.blockSignals(True)
        self._mute_btn.setChecked(bool(muted))
        self._mute_btn.blockSignals(blocked)
        self._mute_btn.set_action("Unmute" if muted else "Mute", "mute" if muted else "speaker", self._dim)
        self._hf_btn.setEnabled(not muted)
        self._ptt_btn.setEnabled(not muted and not self._busy)

    def _update_send(self):
        if self._busy:
            self._send_btn.set_action("Stop (Esc)", "stop", "#ffffff")
        else:
            self._send_btn.set_action("Send", "up", "#ffffff")
        self._send_btn.setObjectName("Stop" if self._busy else "Send")
        self._send_btn.style().polish(self._send_btn)

    def _clear_notice(self):
        if not self._busy:
            self._live_status.hide()

    def set_state(self, state: str, status_text: str = ""):
        self._notice_timer.stop()
        self._busy = state == "thinking"
        self._list.setEnabled(not self._busy)
        self._nav[0][0].setEnabled(not self._busy)
        self._ptt_btn.setEnabled(not self._busy and not self._mute_btn.isChecked())
        self._update_send()
        messages = self._chats.get(self.chat_id, [])
        if messages and messages[-1][1] == status_text:
            status_text = ""
        text = status_text or {"thinking": "Working…", "listening": "Listening…", "speaking": "Speaking…"}.get(
            state, ""
        )
        self._live_status.setVisible(bool(text))
        if text:
            self._live_status.setToolTip(f"<p>{escape(text)}</p>")
            self._live_status.setText(
                self._live_status.fontMetrics().elidedText(
                    " ".join(text.split()), Qt.TextElideMode.ElideRight, max(100, self._composer.width() - 20)
                )
            )
            if state == "idle":
                self._notice_timer.start()

    def _on_action_btn(self):
        if self._busy:
            self.stop_requested.emit()
        else:
            self._on_submit()

    def _on_submit(self):
        text = self._input.text().strip()
        if text and not self._busy:
            self._input.clear()
            self.goal_submitted.emit(text)
