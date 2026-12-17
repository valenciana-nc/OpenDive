"""The desktop conversation window and session-only chat navigator.

Component shapes (sidebar rows, rounded bubbles, raised pill controls, the
floating composer with a model chip, status cards) are inspired by OpenAgent;
the branding is OpenDive's own.
"""

from __future__ import annotations

from datetime import datetime
from html import escape

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer, pyqtSignal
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
from .style import TOKENS, IconButton, button, icon, theme_qss
from .win32_input import apply_window_theme

_CENTER = Qt.AlignmentFlag.AlignCenter
_PLAIN = Qt.TextFormat.PlainText
_SIDEBAR_W = 284
_PANEL_W = 316


class _ModelLabel(QLabel):
    def paintEvent(self, event):
        p = QPainter(self)
        value = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        p.setPen(self.palette().windowText().color())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, value)
        p.end()


class _Message(QTextEdit):
    """Selectable plain text with unbroken paths and URLs wrapped to the feed."""

    def __init__(self, text: str, user: bool):
        super().__init__(objectName="BubbleText")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.document().setDocumentMargin(0)
        self.setPlainText(text)
        self.document().documentLayout().documentSizeChanged.connect(self._resize_height)

    def _resize_height(self, size):
        self.setFixedHeight(round(size.height()) + 1)

    def text_width(self):
        return max(self.fontMetrics().horizontalAdvance(line) for line in self.toPlainText().split("\n")) + 6

    def wheelEvent(self, event):
        event.ignore()


class _Bubble(QFrame):
    """OpenAgent's rounded message bubble around selectable text."""

    def __init__(self, text: str, user: bool):
        super().__init__(objectName="UserBubble" if user else "AssistantBubble")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        self.text = _Message(text, user)
        lay.addWidget(self.text)

    def sizeHint(self):
        return QSize(min(600, self.text.text_width() + 28), self.text.height() + 16)

    def minimumSizeHint(self):
        return QSize(40, self.text.height() + 16)


class _HandsFree(QPushButton):
    """OpenAgent-style raised pill with a switch: 'Hands-free ◯'."""

    def __init__(self):
        super().__init__("Hands-free", objectName="Flat", checkable=True)
        self.setToolTip("Listen for voice commands without holding a button")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(150, 30)
        self.dark = False

    def paintEvent(self, event):
        t = TOKENS[self.dark]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.setPen(QColor(t["line"]))
        p.setBrush(QColor(t["raised"]))
        p.drawRoundedRect(r, 15, 15)
        ink = QColor(t["ink"] if self.isEnabled() else t["muted"])
        icon("wave", ink.name(), 16).paint(p, 10, 7, 16, 16)
        p.setPen(ink)
        p.drawText(r.adjusted(31, 0, -46, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.setPen(Qt.PenStyle.NoPen)
        on = self.isChecked()
        p.setBrush(QColor(t["ink"] if on else ("#555555" if self.dark else "#d6d6de")))
        p.drawRoundedRect(self.width() - 42, 7, 32, 16, 8, 8)
        p.setBrush(QColor(t["surface"] if on and self.dark else "#ffffff"))
        p.drawEllipse(self.width() - (24 if on else 40), 9, 12, 12)
        p.end()


class _ChatRow(QFrame):
    """A sidebar row: icon, title and the last line of the chat."""

    def __init__(self, title: str, subtitle: str, color: str):
        super().__init__(objectName="ChatRow")
        self.setFixedHeight(52)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 10, 0)
        row.setSpacing(11)
        fig = QLabel()
        fig.setFixedSize(18, 18)
        fig.setPixmap(icon("chat", color, 18).pixmap(18, 18))
        row.addWidget(fig)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel(title, objectName="RowTitle")
        self.sub = QLabel(subtitle, objectName="RowSub")
        for label in (self.title, self.sub):
            label.setTextFormat(_PLAIN)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            col.addWidget(label)
        col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row.addLayout(col, 1)
        self._full = (title, subtitle)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(40, self.width() - 56)
        for label, text in zip((self.title, self.sub), self._full):
            label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width))

    def set_selected(self, selected: bool):
        self.setProperty("selected", selected)
        self.style().polish(self)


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
        self._panel_open = False
        self._chats: dict[int, list[tuple[str, str]]] = {}
        self._drafts: dict[int, str] = {}
        self._rows: dict[int, _ChatRow] = {}
        self.chat_id = 0
        self._summary = model_name
        self._scroll_timer = QTimer(self, singleShot=True, interval=20, timeout=self._scroll_to_bottom)
        self._notice_timer = QTimer(self, singleShot=True, interval=6000, timeout=self._clear_notice)
        self.setWindowTitle("OpenDive")
        self.setMinimumSize(540, 440)
        bounds = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1180, bounds.width() - 48), min(780, bounds.height() - 64))
        central = QWidget(objectName="Central")
        self.setCentralWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        self._sidebar = self._create_sidebar()
        shell.addWidget(self._sidebar)
        self._desk = QWidget(objectName="Main")
        shell.addWidget(self._desk, 1)
        self._panel = self._create_panel()
        shell.addWidget(self._panel)
        main = QVBoxLayout(self._desk)
        main.setSpacing(0)
        main.setContentsMargins(0, 0, 0, 0)
        main.addWidget(self._top_chrome(model_name))

        column = QWidget()
        column.setMaximumWidth(800)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        center = QHBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.addWidget(column)
        main.addLayout(center, 1)
        self._body = QVBoxLayout(column)
        self._body.setContentsMargins(34, 0, 34, 14)
        self._body.setSpacing(0)
        self._scroll = QScrollArea(widgetResizable=True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._feed_host = QWidget(objectName="Feed")
        self._feed = QVBoxLayout(self._feed_host)
        self._feed.setContentsMargins(0, 16, 8, 16)
        self._feed.setSpacing(10)
        self._feed.addStretch()
        self._scroll.setWidget(self._feed_host)
        self._scroll.verticalScrollBar().rangeChanged.connect(self._keep_bottom)
        self._scroll.hide()
        self._body.addWidget(self._scroll, 1)
        self._body.addStretch(1)
        self._intro = self._create_intro()
        self._welcome = self._intro
        self._body.addWidget(self._intro)
        self._body.addStretch(1)
        self._live_row = self._create_live_row()
        self._body.addWidget(self._live_row)
        self._composer = self._create_composer()
        self._body.addWidget(self._composer)
        self._apply_palette()
        self._refresh_chats()
        self._set_sidebar(self.width() >= 780)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_chat)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._find_chat)
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self._toggle_sidebar)
        QShortcut(QKeySequence("Ctrl+Shift+E"), self, activated=self._toggle_panel)
        self._input.setFocus()

    # ----- building -------------------------------------------------------------------------

    def _create_sidebar(self):
        side = QFrame(objectName="Sidebar")
        side.setFixedWidth(_SIDEBAR_W)
        layout = QVBoxLayout(side)
        layout.setContentsMargins(8, 10, 8, 10)
        layout.setSpacing(0)
        tools = QHBoxLayout()
        tools.setContentsMargins(2, 0, 0, 8)
        self._hide_btn = IconButton("Hide sidebar", 30)
        self._hide_btn.clicked.connect(self._toggle_sidebar)
        tools.addWidget(self._hide_btn)
        tools.addStretch()
        layout.addLayout(tools)
        head = QHBoxLayout()
        head.setContentsMargins(6, 6, 2, 10)
        head.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(
            QPixmap(str(ROOT / "assets/opendive_logo.png")).scaled(
                26, 26, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        head.addWidget(logo)
        head.addWidget(QLabel("OpenDive", objectName="Brand"))
        head.addStretch()
        self._new_btn = IconButton("New chat", 30)
        self._new_btn.clicked.connect(self.new_chat)
        self._search_btn = IconButton("Search chats", 30)
        self._search_btn.clicked.connect(self._find_chat)
        head.addWidget(self._new_btn)
        head.addWidget(self._search_btn)
        layout.addLayout(head)
        self._search = QLineEdit(placeholderText="Find a chat…")
        self._search.setClearButtonEnabled(True)
        self._search.installEventFilter(self)
        self._search.textChanged.connect(self._refresh_chats)
        self._search.returnPressed.connect(self._open_first_result)
        self._search.hide()
        layout.addWidget(self._search)
        layout.addSpacing(4)
        self._empty = QLabel("Chats stay here until you quit.", objectName="MutedText")
        self._empty.setContentsMargins(12, 8, 2, 0)
        layout.addWidget(self._empty)
        self._list = QListWidget()
        self._list.setSpacing(1)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self._list.itemClicked.connect(self._select_item)
        self._list.itemActivated.connect(self._select_item)
        layout.addWidget(self._list, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 6, 0, 0)
        foot.setSpacing(2)
        self._provider_btn = button("Add provider", "Foot")
        self._provider_btn.setFixedHeight(36)
        self._provider_btn.clicked.connect(self.provider_requested.emit)
        self._theme_btn = IconButton("Dark mode", 34)
        self._theme_btn.clicked.connect(lambda: self.dark_mode_toggled.emit(not self._dark))
        foot.addWidget(self._provider_btn, 1)
        foot.addWidget(self._theme_btn)
        layout.addLayout(foot)
        return side

    def _top_chrome(self, model_name):
        bar = QWidget()
        bar.setFixedHeight(54)
        grid = QHBoxLayout(bar)
        grid.setContentsMargins(14, 12, 14, 0)
        grid.setSpacing(6)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._show_btn = IconButton("Show sidebar", 30)
        self._show_btn.clicked.connect(self._toggle_sidebar)
        grid.addWidget(self._show_btn)
        grid.addStretch()
        right = grid
        self._hf_btn = _HandsFree()
        self._hf_btn.toggled.connect(self.hands_free_toggled.emit)
        right.addWidget(self._hf_btn)
        self._mute_btn = IconButton("Mute", 30)
        self._mute_btn.setObjectName("Raised")
        self._mute_btn.setCheckable(True)
        self._mute_btn.toggled.connect(self.muted_toggled.emit)
        right.addWidget(self._mute_btn)
        self._panel_btn = IconButton("Toggle right sidebar", 30)
        self._panel_btn.setObjectName("Raised")
        self._panel_btn.setCheckable(True)
        self._panel_btn.clicked.connect(self._toggle_panel)
        right.addWidget(self._panel_btn)
        return bar

    def _create_intro(self):
        intro = QWidget()
        v = QVBoxLayout(intro)
        v.setContentsMargins(0, 0, 0, 28)
        v.setSpacing(18)
        self._greeting = QLabel(objectName="Greeting", alignment=_CENTER)
        self._update_greeting()
        v.addWidget(self._greeting)
        ideas = QHBoxLayout()
        ideas.setSpacing(10)
        ideas.addStretch()
        self._starters = []
        for text, glyph in [
            ("Summarize my screen", "screen"),
            ("Open my Downloads", "folder"),
            ("Start a note", "note"),
        ]:
            btn = button(text, "Idea")
            btn.setFixedHeight(40)
            btn.clicked.connect(lambda checked=False, prompt=text: self._stage(prompt))
            ideas.addWidget(btn)
            self._starters.append((btn, glyph))
        ideas.addStretch()
        self._ideas = QWidget()
        self._ideas.setLayout(ideas)
        v.addWidget(self._ideas)
        return intro

    def _update_greeting(self):
        hour = datetime.now().hour
        self._greeting.setText("Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening")

    def _stage(self, prompt):
        self._input.setText(prompt)
        self._input.setFocus()

    def _create_live_row(self):
        row_host = QWidget()
        row_host.setFixedHeight(30)
        row = QHBoxLayout(row_host)
        row.setContentsMargins(4, 0, 4, 4)
        row.setSpacing(7)
        self._live_figure = QLabel()
        self._live_figure.setFixedSize(16, 16)
        row.addWidget(self._live_figure)
        self._live_status = QLabel(objectName="AccentText")
        self._live_status.setTextFormat(_PLAIN)
        self._live_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        row.addWidget(self._live_status, 1)
        row_host.hide()
        return row_host

    def _create_composer(self):
        frame = QFrame(objectName="Composer")
        frame.setFixedHeight(50)
        self._shadow = QGraphicsDropShadowEffect(frame)
        self._shadow.setBlurRadius(30)
        self._shadow.setOffset(0, 8)
        frame.setGraphicsEffect(self._shadow)
        row = QHBoxLayout(frame)
        row.setContentsMargins(18, 0, 8, 0)
        row.setSpacing(4)
        self._input = QLineEdit(objectName="PromptInput", placeholderText="Ask anything, or describe a task…")
        self._input.setMinimumWidth(40)
        self._input.installEventFilter(self)
        self._input.returnPressed.connect(self._on_submit)
        row.addWidget(self._input, 1)
        self._ptt_btn = button("Hold to talk", "Voice", tip="Press and hold to talk")
        self._ptt_btn.pressed.connect(self.voice_hold_started.emit)
        self._ptt_btn.released.connect(self.voice_hold_finished.emit)
        row.addWidget(self._ptt_btn)
        # The model chip: "◎ ChatGPT ▾", as in OpenAgent's composer.
        self._model = button("", "Chip", tip="Choose a model provider")
        self._model.setFixedHeight(30)
        self._model.clicked.connect(self.provider_requested.emit)
        chip = QHBoxLayout(self._model)
        chip.setContentsMargins(8, 0, 8, 0)
        chip.setSpacing(6)
        self._cube, self._down = QLabel(), QLabel()
        self._subtitle = _ModelLabel(self._summary, objectName="Model")
        self._subtitle.setTextFormat(_PLAIN)
        for label in (self._cube, self._subtitle, self._down):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            chip.addWidget(label)
        row.addWidget(self._model)
        self._send_btn = IconButton("Send", 34)
        self._send_btn.clicked.connect(self._on_action_btn)
        row.addWidget(self._send_btn)
        return frame

    def _create_panel(self):
        panel = QFrame(objectName="RightPanel")
        panel.setFixedWidth(_PANEL_W)
        v = QVBoxLayout(panel)
        v.setContentsMargins(16, 18, 16, 16)
        v.setSpacing(6)
        v.addWidget(QLabel("Status", objectName="PanelName"))
        v.addSpacing(6)

        def group(title, rows):
            v.addWidget(QLabel(title, objectName="GroupLabel"))
            card = QFrame(objectName="OverviewCard")
            col = QVBoxLayout(card)
            col.setContentsMargins(12, 10, 12, 10)
            col.setSpacing(4)
            for widget in rows:
                col.addWidget(widget)
            v.addWidget(card)
            v.addSpacing(8)

        self._panel_model = QLabel(objectName="RowTitle")
        self._panel_model.setTextFormat(_PLAIN)
        self._panel_model.setWordWrap(True)
        change = button("Change model", "Chip")
        change.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        change.clicked.connect(self.provider_requested.emit)
        group("Model", [self._panel_model, change])
        self._panel_voice = QLabel(objectName="RowTitle")
        self._panel_voice_hint = QLabel("Hold to talk, or turn on Hands-free.", objectName="RowSub")
        self._panel_voice_hint.setWordWrap(True)
        group("Voice", [self._panel_voice, self._panel_voice_hint])
        hotkey = env("OPENDIVE_HOTKEY", "Ctrl+Shift+Space").title().replace("+", " ")
        keys = QLabel(f"Quick bar   {hotkey}\nStop anything   Esc\nPause   move the mouse", objectName="RowSub")
        group("Shortcuts", [keys])
        v.addStretch()
        panel.hide()
        return panel

    # ----- appearance -----------------------------------------------------------------------

    def _apply_palette(self):
        dark = self._dark
        t = TOKENS[dark]
        self.setStyleSheet(theme_qss(dark))
        self._shadow.setColor(QColor(0, 0, 0, 110) if dark else QColor(0, 0, 0, 30))
        self._dim = t["muted"]
        ink = t["ink"]
        self._hide_btn.set_action("Hide sidebar (Ctrl+B)", "panel", self._dim)
        self._show_btn.set_action("Show sidebar (Ctrl+B)", "panel", self._dim)
        self._new_btn.set_action("New chat", "plus", ink)
        self._search_btn.set_action("Search chats", "search", ink)
        self._panel_btn.set_action("Toggle right sidebar", "sidepanel", ink)
        self._theme_btn.set_action("Light mode" if dark else "Dark mode", "sun" if dark else "moon", self._dim)
        self._provider_btn.setIcon(icon("sliders", ink, gap=7))
        self._ptt_btn.setIcon(icon("mic", self._dim))
        self._cube.setPixmap(icon("model", self._dim, 15).pixmap(15, 15))
        self._down.setPixmap(icon("down", ink, 13).pixmap(13, 13))
        self._live_figure.setPixmap(icon("pulse", t["accent"], 16).pixmap(16, 16))
        for btn, glyph in self._starters:
            btn.setIcon(icon(glyph, t["accent"], gap=6))
        self._hf_btn.dark = dark
        self._hf_btn.update()
        self.set_muted(self._mute_btn.isChecked())
        self._update_send()

    def _set_sidebar(self, visible):
        self._sidebar.setVisible(visible)
        self._show_btn.setVisible(not visible)
        self._adapt()

    def _toggle_sidebar(self):
        self._collapsed = not self._sidebar.isHidden()
        self._set_sidebar(not self._collapsed)

    def _toggle_panel(self):
        self._panel_open = not self._panel_open
        self._adapt()

    def _adapt(self):
        sidebar = 0 if self._sidebar.isHidden() else _SIDEBAR_W
        room_for_panel = self.width() - sidebar >= 520 + _PANEL_W
        self._panel.setVisible(self._panel_open and room_for_panel)
        blocked = self._panel_btn.blockSignals(True)
        self._panel_btn.setChecked(self._panel.isVisible())
        self._panel_btn.blockSignals(blocked)
        available = self.width() - sidebar - (_PANEL_W if self._panel.isVisible() else 0)
        compact = available < 520
        self._ptt_btn.setText("" if compact else "Hold to talk")
        self._subtitle.setVisible(available >= 440)
        self._down.setVisible(available >= 440)
        space = max(52, min(170, available - 360))
        self._subtitle.setFixedWidth(min(space, self._subtitle.fontMetrics().horizontalAdvance(self._subtitle.text()) + 4))
        self._model.layout().invalidate()
        self._model.setFixedWidth(self._model.layout().sizeHint().width())
        self._hf_btn.setVisible(available >= 470)
        self._ideas.setVisible(available >= 520 and self.height() >= 560)
        self._input.setPlaceholderText("Ask OpenDive…" if compact else "Ask anything, or describe a task…")
        self._body.setContentsMargins(12 if compact else 34, 0, 12 if compact else 34, 14)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._set_sidebar(not self._collapsed and self.width() >= 780)

    def showEvent(self, event):
        super().showEvent(event)
        apply_window_theme(self, self._dark)
        self._update_greeting()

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

    # ----- chats ----------------------------------------------------------------------------

    def _find_chat(self):
        if not self._search.isHidden() and not self._sidebar.isHidden() and self.sender() is self._search_btn:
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

    def _add_row(self, key, title, subtitle):
        item = QListWidgetItem(self._list)
        item.setData(Qt.ItemDataRole.UserRole, key)
        item.setSizeHint(QSize(0, 52))
        item.setToolTip(f"<p>{escape(title[:180])}</p>")
        row = _ChatRow(title, subtitle, TOKENS[self._dark]["accent"] if key == self.chat_id else self._dim)
        row.set_selected(key == self.chat_id)
        self._list.setItemWidget(item, row)
        self._rows[key] = row
        if key == self.chat_id:
            self._list.setCurrentItem(item)

    def _refresh_chats(self):
        query = self._search.text().casefold().strip()
        self._list.clear()
        self._rows.clear()
        for key, messages in reversed(self._chats.items()):
            if query and not any(query in text.casefold() for _, text in messages):
                continue
            title = " ".join(messages[0][1].split())
            last = " ".join(messages[-1][1].split()) if len(messages) > 1 else "Waiting for a reply…"
            self._add_row(key, title[:100], last[:140])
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
            self._refresh_chats()
            return
        self._drafts[self.chat_id] = self._input.text()
        self.chat_id = key
        self._input.setText(self._drafts.pop(key, ""))
        self._live_row.hide()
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
        self._intro.setVisible(not active)
        self._scroll.setVisible(active)
        self._body.setStretch(1, 0 if active else 1)
        self._body.setStretch(3, 0 if active else 1)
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
        bubble = _Bubble(text, user)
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

    # ----- state from the app ---------------------------------------------------------------

    def set_dark_mode(self, dark: bool):
        self._dark = bool(dark)
        self._apply_palette()
        self._refresh_chats()
        self._adapt()
        apply_window_theme(self, self._dark)

    def set_provider_summary(self, summary: str, tooltip: str = "", *, connected: bool = True):
        self._provider_btn.setText("Model settings" if connected else "Add provider")
        self._provider_btn.setAccessibleName(self._provider_btn.text())
        # The chip names the provider ("ChatGPT"); the panel gives the full summary.
        chip = summary.split("·")[-1].strip() if connected and "·" in summary else summary
        self._subtitle.setText(chip if connected else "Choose a model")
        self._subtitle.setAccessibleName(summary if connected else "Choose a model")
        self._panel_model.setText(summary if connected else "No model connected")
        self._summary = summary
        self._adapt()
        self._model.setToolTip(tooltip or summary)
        self._model.setAccessibleName(summary if connected else "Choose a model")
        self._provider_btn.setToolTip(tooltip or summary)

    def set_hands_free(self, enabled: bool):
        blocked = self._hf_btn.blockSignals(True)
        self._hf_btn.setChecked(bool(enabled))
        self._hf_btn.blockSignals(blocked)
        self._hf_btn.update()
        self._update_voice_card()

    def set_muted(self, muted: bool):
        blocked = self._mute_btn.blockSignals(True)
        self._mute_btn.setChecked(bool(muted))
        self._mute_btn.blockSignals(blocked)
        self._mute_btn.set_action("Unmute" if muted else "Mute", "mute" if muted else "speaker", TOKENS[self._dark]["ink"])
        self._hf_btn.setEnabled(not muted)
        self._ptt_btn.setEnabled(not muted and not self._busy)
        self._update_voice_card()

    def _update_voice_card(self):
        if not hasattr(self, "_panel_voice"):
            return
        if self._mute_btn.isChecked():
            text = "Microphone muted"
        elif self._hf_btn.isChecked():
            text = "Hands-free · listening"
        else:
            text = "Hold to talk"
        self._panel_voice.setText(text)

    def _update_send(self):
        if self._busy:
            self._send_btn.set_action("Stop (Esc)", "stop", "#ffffff")
        else:
            self._send_btn.set_action("Send", "up", TOKENS[self._dark]["ink"])
        self._send_btn.setObjectName("Stop" if self._busy else "Send")
        self._send_btn.style().polish(self._send_btn)

    def _clear_notice(self):
        if not self._busy:
            self._live_row.hide()

    def set_state(self, state: str, status_text: str = ""):
        self._notice_timer.stop()
        self._busy = state == "thinking"
        self._new_btn.setEnabled(not self._busy)
        self._ptt_btn.setEnabled(not self._busy and not self._mute_btn.isChecked())
        self._update_send()
        messages = self._chats.get(self.chat_id, [])
        if messages and messages[-1][1] == status_text:
            status_text = ""
        text = status_text or {"thinking": "Working…", "listening": "Listening…", "speaking": "Speaking…"}.get(
            state, ""
        )
        self._live_row.setVisible(bool(text))
        if text:
            self._live_status.setToolTip(f"<p>{escape(text)}</p>")
            self._live_status.setText(
                self._live_status.fontMetrics().elidedText(
                    " ".join(text.split()), Qt.TextElideMode.ElideRight, max(100, self._composer.width() - 40)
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
