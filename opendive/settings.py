"""OpenDive settings popup: model provider, appearance and voice.

The floating orb is the whole app; this window is the only place to change how it works.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from . import DEFAULT_MODEL, env
from .client import validate_base_url
from .lava import ORB_COLORS, tint
from .style import TOKENS, theme_qss
from .win32_input import apply_window_theme

SECTIONS = ("Provider", "Appearance", "Voice")


def _card(title: str, desc: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame(objectName="Card")
    col = QVBoxLayout(card)
    col.setContentsMargins(16, 14, 16, 14)
    col.setSpacing(8)
    heading = QLabel(title, objectName="Section")
    heading.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
    col.addWidget(heading)
    if desc:
        text = QLabel(desc, objectName="MutedText")
        text.setWordWrap(True)
        col.addWidget(text)
    return card, col


def _btn(text: str, kind: str = "") -> QPushButton:
    btn = QPushButton(text, objectName=kind) if kind else QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


class SettingsDialog(QDialog):
    """Settings for the orb: ChatGPT or API-key provider, theme, orb color and voice options."""

    chatgpt_login_requested = pyqtSignal()
    chatgpt_use_requested = pyqtSignal()
    chatgpt_logout_requested = pyqtSignal()
    api_key_saved = pyqtSignal(str, str, str)  # api_key, base_url, model
    dark_mode_toggled = pyqtSignal(bool)
    orb_color_changed = pyqtSignal(str)
    speak_replies_toggled = pyqtSignal(bool)
    listen_on_start_toggled = pyqtSignal(bool)

    def __init__(
        self, *, email: str | None, model: str, provider_summary: str = "", dark: bool = False,
        orb_color: str = "purple", speak_replies: bool = False, listen_on_start: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dark = bool(dark)
        self._login_pending = False
        self.setWindowTitle("OpenDive settings")
        self.setFixedWidth(520)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 22)
        root.setSpacing(14)
        root.addWidget(QLabel("Settings", objectName="Heading"))
        self._active = QLabel("", objectName="MutedText")
        self._active.setTextFormat(Qt.TextFormat.PlainText)
        self._active.setWordWrap(True)
        root.addWidget(self._active)

        nav = QHBoxLayout()
        nav.setSpacing(6)
        self._nav = QButtonGroup(self)
        self._pages = QStackedWidget()
        for i, (name, page) in enumerate(zip(SECTIONS, (self._provider_page(model), self._appearance_page(),
                                                         self._voice_page()))):
            tab = _btn(name, "Tab")
            tab.setCheckable(True)
            self._nav.addButton(tab, i)
            nav.addWidget(tab)
            self._pages.addWidget(page)
        nav.addStretch()
        self._nav.idClicked.connect(self.show_section)
        root.addLayout(nav)
        root.addWidget(self._pages)

        foot = QHBoxLayout()
        foot.addStretch()
        close = _btn("Close")
        close.clicked.connect(self.reject)
        foot.addWidget(close)
        root.addLayout(foot)

        self.set_chatgpt_account(email)
        self.set_provider_summary(provider_summary)
        self.set_orb_color(orb_color)
        self._speak.setChecked(bool(speak_replies))
        self._listen.setChecked(bool(listen_on_start))
        self._apply_theme()
        self.show_section(0)

    # ----- pages ------------------------------------------------------------------------------

    def _provider_page(self, model: str) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        cg, cg_col = _card("ChatGPT", "Use your ChatGPT subscription without an API key.")
        self._cg_status = QLabel("", objectName="MutedText")
        self._cg_status.setTextFormat(Qt.TextFormat.PlainText)
        self._cg_status.setWordWrap(True)
        cg_col.addWidget(self._cg_status)
        row = QHBoxLayout()
        row.setSpacing(8)
        self._cg_login_btn = _btn("Sign in with ChatGPT", "PrimaryBtn")
        self._cg_login_btn.clicked.connect(self._on_chatgpt_login)
        self._cg_use_btn = _btn("Use ChatGPT")
        self._cg_use_btn.clicked.connect(self._on_use_chatgpt)
        self._cg_logout_btn = _btn("Sign out")
        self._cg_logout_btn.clicked.connect(self.chatgpt_logout_requested.emit)
        for btn in (self._cg_login_btn, self._cg_use_btn, self._cg_logout_btn):
            row.addWidget(btn)
        row.addStretch()
        cg_col.addLayout(row)
        col.addWidget(cg)

        ak, ak_col = _card("API key", "Connect OpenAI or a compatible service such as OpenRouter.")
        form = QFormLayout()
        form.setSpacing(8)
        self._key_input = QLineEdit(env("OPENAI_API_KEY"))
        self._key_input.setPlaceholderText("sk-...")
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self._key_input, 1)
        self._show_btn = _btn("Show")
        self._show_btn.setCheckable(True)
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
        self._api_msg.setWordWrap(True)
        self._api_msg.hide()
        ak_col.addWidget(self._api_msg)
        save_row = QHBoxLayout()
        save_row.addStretch()
        save = _btn("Save and connect", "PrimaryBtn")
        save.clicked.connect(self._on_save_api)
        save_row.addWidget(save)
        ak_col.addLayout(save_row)
        col.addWidget(ak)
        col.addStretch()
        return page

    def _appearance_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        theme, theme_col = _card("Theme", "Colors for the orb's bubble, menus and this window.")
        row = QHBoxLayout()
        row.setSpacing(6)
        self._theme = QButtonGroup(self)
        for i, name in enumerate(("Light", "Dark")):
            btn = _btn(name, "Tab")
            btn.setCheckable(True)
            self._theme.addButton(btn, i)
            row.addWidget(btn)
        row.addStretch()
        self._theme.idClicked.connect(lambda i: self.dark_mode_toggled.emit(i == 1))
        theme_col.addLayout(row)
        col.addWidget(theme)

        orb, orb_col = _card("Orb color", "Pick the color of the liquid inside the orb.")
        swatches = QHBoxLayout()
        swatches.setSpacing(10)
        self._colors = QButtonGroup(self)
        self._swatches: dict[str, QPushButton] = {}
        for name in ORB_COLORS:
            sw = QPushButton(name.title(), objectName="Swatch")
            sw.setProperty("color", name)
            sw.setCheckable(True)
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.setToolTip(name.title())
            sw.setAccessibleName(f"{name.title()} orb")
            sw.setFixedSize(34, 34)
            self._colors.addButton(sw)
            self._swatches[name] = sw
            sw.clicked.connect(lambda _=False, n=name: self.orb_color_changed.emit(n))
            swatches.addWidget(sw)
        swatches.addStretch()
        orb_col.addLayout(swatches)
        self._color_name = QLabel("", objectName="MutedText")
        orb_col.addWidget(self._color_name)
        col.addWidget(orb)
        col.addStretch()
        return page

    def _voice_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        voice, voice_col = _card("Voice", "Hold the orb to talk at any time. These options change what happens around it.")
        self._listen = QCheckBox("Start hands-free listening when OpenDive opens")
        self._listen.toggled.connect(self.listen_on_start_toggled.emit)
        self._speak = QCheckBox("Speak replies aloud")
        self._speak.toggled.connect(self.speak_replies_toggled.emit)
        voice_col.addWidget(self._listen)
        voice_col.addWidget(self._speak)
        col.addWidget(voice)

        hotkey = env("OPENDIVE_HOTKEY", "ctrl+shift+space").title()
        keys, keys_col = _card("Shortcuts")
        text = QLabel(f"Quick bar: {hotkey}\nStop anything: Esc, or move the mouse\n"
                      "Orb menu: right-click the orb", objectName="MutedText")
        keys_col.addWidget(text)
        col.addWidget(keys)
        col.addStretch()
        return page

    # ----- state ------------------------------------------------------------------------------

    def show_section(self, index: int) -> None:
        self._pages.setCurrentIndex(index)
        self._nav.button(index).setChecked(True)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_window_theme(self, self._dark)

    def _apply_theme(self) -> None:
        t = TOKENS[self._dark]
        swatch_css = "".join(
            f"QPushButton#Swatch[color=\"{n}\"] {{ background: {tint(142, 76, 240, name=n).name()}; }}"
            for n in ORB_COLORS
        )
        self.setStyleSheet(theme_qss(self._dark) + f"""
            QPushButton#Tab {{ background: transparent; color: {t["muted"]}; padding: 6px 14px; border-radius: 15px; }}
            QPushButton#Tab:hover {{ background: {t["hover"]}; }}
            QPushButton#Tab:checked {{ background: {t["selected"]}; color: {t["ink"]}; }}
            QPushButton#Swatch {{ color: transparent; border-radius: 17px; padding: 0; border: 2px solid transparent; }}
            QPushButton#Swatch:checked {{ border: 3px solid {t["ink"]}; }}
            QCheckBox {{ spacing: 8px; padding: 3px 0; }}
            {swatch_css}
        """)
        self._theme.button(1 if self._dark else 0).setChecked(True)
        self._api_msg.setStyleSheet(f"color: {'#e1caff' if self._dark else '#622099'}; font-size: 8.5pt;")
        if self.isVisible():
            apply_window_theme(self, self._dark)

    def set_dark_mode(self, dark: bool) -> None:
        self._dark = bool(dark)
        self._apply_theme()

    def set_orb_color(self, name: str) -> None:
        name = name if name in ORB_COLORS else "purple"
        self._swatches[name].setChecked(True)
        self._color_name.setText(name.title())

    def set_provider_summary(self, summary: str) -> None:
        self._active.setText(f"Active provider: {summary}" if summary else "No provider yet. Local shortcuts still work.")

    def _status_color(self, kind: str) -> str:
        if self._dark:
            return {"ok": "#d5b0ff", "accent": "#c4a1ff", "err": "#e1caff"}.get(kind, "#9898a8")
        return {"ok": "#6d37aa", "accent": "#7c3aed", "err": "#622099"}.get(kind, "#666676")

    def set_chatgpt_account(self, email: str | None) -> None:
        signed_in = bool(email)
        if not self._login_pending:
            self._cg_status.setStyleSheet(f"color: {self._status_color('ok' if signed_in else 'muted')}; font-size: 9pt;")
            self._cg_status.setText(f"✓ Signed in as {email}" if signed_in else "")
            self._cg_status.setVisible(signed_in)
            self._cg_login_btn.setText("Re-authenticate" if signed_in else "Sign in with ChatGPT")
            self._cg_login_btn.setEnabled(True)
        self._cg_use_btn.setVisible(signed_in)
        self._cg_logout_btn.setVisible(signed_in)

    def on_login_result(self, ok: bool, message: str, email: str | None = None) -> None:
        self._login_pending = False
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
        self._login_pending = True
        self._cg_status.show()
        self._cg_login_btn.setEnabled(False)
        self._cg_status.setStyleSheet(f"color: {self._status_color('accent')}; font-size: 9pt;")
        self._cg_status.setText("Waiting for ChatGPT sign-in in your browser…")
        self.chatgpt_login_requested.emit()

    def _on_use_chatgpt(self) -> None:
        self.chatgpt_use_requested.emit()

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
        if not key.isascii() or any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
            self._api_msg.setText("API key must contain only standard ASCII characters.")
            self._api_msg.show()
            return
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in model):
            self._api_msg.setText("Model name contains invalid control characters.")
            self._api_msg.show()
            return
        err = validate_base_url(base)
        if err:
            self._api_msg.setText(err)
            self._api_msg.show()
            return
        self._api_msg.setText("Saved. This API provider is now active.")
        self._api_msg.show()
        self.api_key_saved.emit(key, base, model)
