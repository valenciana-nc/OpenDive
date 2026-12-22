"""OpenDive settings popup: model provider, appearance and voice.

The floating orb is the whole app; this window is the only place to change how it works.
"""
from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from . import DEFAULT_MODEL, env, safety
from .client import (
    CLAUDE_MODELS, GEMINI_MODELS, GROK_MODELS, LOCAL_PRESETS,
    discover_local_models, find_claude_cli, is_local_base_url, validate_base_url,
)
from .lava import ORB_COLORS, tint
from .style import TOKENS, theme_qss
from .win32_input import apply_window_theme

SECTIONS = ("Provider", "Appearance", "Voice", "Safety")
PROVIDER_TABS: tuple[tuple[str, str], ...] = (
    ("chatgpt", "ChatGPT"),
    ("claude", "Claude"),
    ("gemini", "Gemini"),
    ("grok", "Grok"),
    ("local", "Local"),
    ("api", "Custom API"),
)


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
    """Settings for the orb: ChatGPT, local model or API-key provider, theme, orb color and voice options."""

    chatgpt_login_requested = pyqtSignal()
    chatgpt_use_requested = pyqtSignal()
    chatgpt_logout_requested = pyqtSignal()
    claude_cli_saved = pyqtSignal(str)  # model
    provider_api_saved = pyqtSignal(str, str, str)  # provider, api_key, model
    local_provider_saved = pyqtSignal(str, str)  # base_url, model
    api_key_saved = pyqtSignal(str, str, str)  # api_key, base_url, model
    dark_mode_toggled = pyqtSignal(bool)
    orb_color_changed = pyqtSignal(str)
    speak_replies_toggled = pyqtSignal(bool)
    listen_on_start_toggled = pyqtSignal(bool)
    barge_in_toggled = pyqtSignal(bool)
    safety_level_changed = pyqtSignal(str, bool)  # level, session_only
    _local_models_ready = pyqtSignal(object, str)

    def __init__(
        self, *, email: str | None, model: str, provider_summary: str = "", active_provider: str = "chatgpt",
        dark: bool = False, orb_color: str = "purple", speak_replies: bool = False, listen_on_start: bool = False,
        barge_in: bool = False, safety_level: str = safety.DEFAULT_LEVEL, safety_session_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dark = bool(dark)
        self._login_pending = False
        self._detecting_local = False
        self._active_provider = "claude" if active_provider == "claude_cli" else active_provider
        self._safety_level = safety.normalize_level(safety_level)
        self._safety_session_only = bool(safety_session_only) if self._safety_level == "unrestricted" else False
        self._pending_unrestricted = False
        self.setWindowTitle("OpenDive settings")
        self.setFixedWidth(560)
        self._local_models_ready.connect(self._on_local_models_ready)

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
                                                         self._voice_page(), self._safety_page()))):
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
        self._barge.setChecked(bool(barge_in))
        self._sync_safety_ui()
        self._apply_theme()
        self.show_section(0)

    # ----- pages ------------------------------------------------------------------------------

    def _provider_page(self, model: str) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)

        pnav = QHBoxLayout()
        pnav.setSpacing(4)
        self._provider_nav = QButtonGroup(self)
        self._provider_pages = QStackedWidget()
        self._provider_ids = [pid for pid, _ in PROVIDER_TABS]
        cards = {
            "chatgpt": self._build_chatgpt_card(),
            "claude": self._build_claude_card(model),
            "gemini": self._build_preset_api_card(
                provider="gemini",
                title="Google Gemini",
                desc="Use a Google AI Studio API key (free tier or paid). Direct consumer Google OAuth is restricted by Google for third-party apps.",
                env_key="GEMINI_API_KEY",
                placeholder="AIza...",
                models=GEMINI_MODELS,
                current_model=model if self._active_provider == "gemini" else "",
                button_text="Use Gemini",
            ),
            "grok": self._build_preset_api_card(
                provider="grok",
                title="xAI Grok",
                desc="Connect xAI's official API (https://api.x.ai/v1) with vision-capable Grok models.",
                env_key="XAI_API_KEY",
                placeholder="xai-...",
                models=GROK_MODELS,
                current_model=model if self._active_provider == "grok" else "",
                button_text="Use Grok",
            ),
            "local": self._build_local_card(model),
            "api": self._build_custom_api_card(model),
        }
        for i, (pid, label) in enumerate(PROVIDER_TABS):
            btn = _btn(label, "Tab")
            btn.setCheckable(True)
            self._provider_nav.addButton(btn, i)
            pnav.addWidget(btn)
            self._provider_pages.addWidget(cards[pid])
        pnav.addStretch()
        self._provider_nav.idClicked.connect(self.show_provider)
        col.addLayout(pnav)
        col.addWidget(self._provider_pages)
        col.addStretch()
        initial_idx = self._provider_ids.index(self._active_provider) if self._active_provider in self._provider_ids else 0
        self.show_provider(initial_idx)
        return page

    def _build_chatgpt_card(self) -> QWidget:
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
        return cg

    def _build_claude_card(self, model: str) -> QWidget:
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)

        cli_card, cli_col = _card(
            "Claude subscription (via Claude Code CLI)",
            "Uses your locally installed, signed-in `claude` CLI against your Claude Pro, Max, or Ultra plan.",
        )
        detected = find_claude_cli()
        self._claude_cli_status = QLabel(
            f"✓ Found Claude CLI: {detected}" if detected
            else "Claude CLI (`claude`) not found on PATH. Install Claude Code and run `claude` to sign in.",
            objectName="MutedText",
        )
        self._claude_cli_status.setTextFormat(Qt.TextFormat.PlainText)
        self._claude_cli_status.setWordWrap(True)
        cli_col.addWidget(self._claude_cli_status)

        cform = QFormLayout()
        cform.setSpacing(8)
        self._claude_cli_model = QComboBox()
        self._claude_cli_model.setEditable(True)
        self._claude_cli_model.addItems(CLAUDE_MODELS)
        if self._active_provider == "claude" and model:
            self._claude_cli_model.setCurrentText(model)
        cform.addRow("Model", self._claude_cli_model)
        cli_col.addLayout(cform)

        self._claude_cli_msg = QLabel("")
        self._claude_cli_msg.setTextFormat(Qt.TextFormat.PlainText)
        self._claude_cli_msg.setWordWrap(True)
        self._claude_cli_msg.hide()
        cli_col.addWidget(self._claude_cli_msg)

        cli_row = QHBoxLayout()
        cli_row.addStretch()
        self._claude_cli_btn = _btn("Use Claude subscription", "PrimaryBtn")
        self._claude_cli_btn.clicked.connect(self._on_save_claude_cli)
        cli_row.addWidget(self._claude_cli_btn)
        cli_col.addLayout(cli_row)
        col.addWidget(cli_card)

        api_card = self._build_preset_api_card(
            provider="claude",
            title="Claude API key",
            desc="Use an Anthropic Console API key (or monthly API credits included with Max/Ultra plans).",
            env_key="ANTHROPIC_API_KEY",
            placeholder="sk-ant-...",
            models=CLAUDE_MODELS,
            current_model=model if self._active_provider == "claude" else "",
            button_text="Use Claude API",
        )
        col.addWidget(api_card)
        return wrap

    def _build_preset_api_card(
        self, *, provider: str, title: str, desc: str, env_key: str, placeholder: str,
        models: tuple[str, ...], current_model: str, button_text: str,
    ) -> QWidget:
        card, col = _card(title, desc)
        form = QFormLayout()
        form.setSpacing(8)
        key_input = QLineEdit(env(env_key))
        key_input.setPlaceholderText(placeholder)
        key_input.setEchoMode(QLineEdit.EchoMode.Password)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(key_input, 1)
        show_btn = _btn("Show")
        show_btn.setCheckable(True)
        show_btn.toggled.connect(
            lambda vis, inp=key_input, btn=show_btn: (
                inp.setEchoMode(QLineEdit.EchoMode.Normal if vis else QLineEdit.EchoMode.Password),
                btn.setText("Hide" if vis else "Show"),
            )
        )
        key_row.addWidget(show_btn)
        form.addRow("API key", key_row)

        model_combo = QComboBox()
        model_combo.setEditable(True)
        model_combo.addItems(models)
        if current_model:
            model_combo.setCurrentText(current_model)
        form.addRow("Model", model_combo)
        col.addLayout(form)

        msg = QLabel("")
        msg.setTextFormat(Qt.TextFormat.PlainText)
        msg.setWordWrap(True)
        msg.hide()
        col.addWidget(msg)

        save_row = QHBoxLayout()
        save_row.addStretch()
        save_btn = _btn(button_text, "PrimaryBtn")
        save_btn.clicked.connect(lambda _=False, p=provider: self._on_save_preset_api(p))
        save_row.addWidget(save_btn)
        col.addLayout(save_row)

        if not hasattr(self, "_preset_inputs"):
            self._preset_inputs: dict[str, tuple[QLineEdit, QComboBox, QLabel]] = {}
        self._preset_inputs[provider] = (key_input, model_combo, msg)
        return card

    def _build_local_card(self, model: str) -> QWidget:
        loc, loc_col = _card(
            "Local model",
            "Run offline with Ollama, LM Studio, or llama.cpp using a vision-capable model (no API key needed).",
        )
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self._local_preset_btns: dict[str, QPushButton] = {}
        for pname, purl in LOCAL_PRESETS:
            pbtn = _btn(pname, "Tab")
            pbtn.clicked.connect(lambda _=False, u=purl: self._select_local_preset(u))
            self._local_preset_btns[pname] = pbtn
            preset_row.addWidget(pbtn)
        preset_row.addStretch()
        loc_col.addLayout(preset_row)

        existing_base = env("OPENDIVE_API_BASE_URL")
        local_default_url = existing_base if is_local_base_url(existing_base) else LOCAL_PRESETS[0][1]
        local_default_model = model if is_local_base_url(existing_base) else ""
        lform = QFormLayout()
        lform.setSpacing(8)
        self._local_base_input = QLineEdit(local_default_url)
        self._local_base_input.setPlaceholderText("http://localhost:11434/v1")
        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        url_row.addWidget(self._local_base_input, 1)
        self._detect_btn = _btn("Detect")
        self._detect_btn.clicked.connect(self._on_detect_local_models)
        url_row.addWidget(self._detect_btn)
        lform.addRow("Server URL", url_row)

        self._local_model_combo = QComboBox()
        self._local_model_combo.setEditable(True)
        self._local_model_combo.lineEdit().setPlaceholderText("e.g. qwen2.5vl:7b, gemma3:12b, llama3.2-vision")
        if local_default_model:
            self._local_model_combo.addItem(local_default_model)
            self._local_model_combo.setCurrentText(local_default_model)
        lform.addRow("Model", self._local_model_combo)
        loc_col.addLayout(lform)

        self._local_msg = QLabel("")
        self._local_msg.setTextFormat(Qt.TextFormat.PlainText)
        self._local_msg.setWordWrap(True)
        self._local_msg.hide()
        loc_col.addWidget(self._local_msg)

        local_save_row = QHBoxLayout()
        local_save_row.addStretch()
        local_save = _btn("Use local model", "PrimaryBtn")
        local_save.clicked.connect(self._on_save_local)
        local_save_row.addWidget(local_save)
        loc_col.addLayout(local_save_row)
        return loc

    def _build_custom_api_card(self, model: str) -> QWidget:
        existing_base = env("OPENDIVE_API_BASE_URL")
        ak, ak_col = _card("Custom API", "Connect OpenAI, OpenRouter, or any OpenAI/Anthropic-compatible endpoint.")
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
        self._base_input = QLineEdit("" if is_local_base_url(existing_base) else existing_base)
        self._base_input.setPlaceholderText("https://api.openai.com/v1 (optional)")
        form.addRow("Base URL", self._base_input)
        in_use = "api" in (self._active_provider, env("OPENDIVE_PROVIDER").lower()) and not is_local_base_url(existing_base)
        self._model_input = QLineEdit((model if in_use else "") or DEFAULT_MODEL)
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
        return ak

    def show_provider(self, index: int) -> None:
        self._provider_pages.setCurrentIndex(index)
        btn = self._provider_nav.button(index)
        if btn is not None:
            btn.setChecked(True)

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
        self._barge = QCheckBox("Let me interrupt spoken replies by talking (use headphones)")
        self._barge.setToolTip("With loudspeakers, OpenDive would hear its own voice and interrupt itself.")
        self._barge.toggled.connect(self.barge_in_toggled.emit)
        voice_col.addWidget(self._listen)
        voice_col.addWidget(self._speak)
        voice_col.addWidget(self._barge)
        col.addWidget(voice)

        hotkey = env("OPENDIVE_HOTKEY", "ctrl+shift+space").title()
        keys, keys_col = _card("Shortcuts")
        text = QLabel(f"Quick bar: {hotkey}\nStop anything: Esc, or move the mouse\n"
                      "Orb menu: right-click the orb", objectName="MutedText")
        keys_col.addWidget(text)
        col.addWidget(keys)
        col.addStretch()
        return page

    def _safety_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        card, card_col = _card(
            "Safety level",
            "Choose how much freedom OpenDive has before asking for your confirmation.",
        )
        row = QHBoxLayout()
        row.setSpacing(6)
        self._safety_group = QButtonGroup(self)
        self._safety_btns: dict[str, QPushButton] = {}
        for i, lvl in enumerate(safety.LEVELS):
            btn = _btn(safety.LEVEL_LABELS[lvl], "Tab")
            btn.setCheckable(True)
            self._safety_group.addButton(btn, i)
            self._safety_btns[lvl] = btn
            btn.clicked.connect(lambda _=False, name=lvl: self._on_safety_clicked(name))
            row.addWidget(btn)
        row.addStretch()
        card_col.addLayout(row)

        self._safety_desc = QLabel("", objectName="MutedText")
        self._safety_desc.setTextFormat(Qt.TextFormat.PlainText)
        self._safety_desc.setWordWrap(True)
        card_col.addWidget(self._safety_desc)

        self._unrestricted_box = QFrame(objectName="WarnCard")
        ucol = QVBoxLayout(self._unrestricted_box)
        ucol.setContentsMargins(12, 12, 12, 12)
        ucol.setSpacing(8)
        self._unrestricted_warn = QLabel("", objectName="WarnText")
        self._unrestricted_warn.setTextFormat(Qt.TextFormat.PlainText)
        self._unrestricted_warn.setWordWrap(True)
        ucol.addWidget(self._unrestricted_warn)

        self._session_only_cb = QCheckBox("Reset to Trusted when OpenDive restarts (this session only)")
        self._session_only_cb.toggled.connect(self._on_session_only_toggled)
        ucol.addWidget(self._session_only_cb)

        self._unrestricted_actions = QWidget()
        arow = QHBoxLayout(self._unrestricted_actions)
        arow.setContentsMargins(0, 4, 0, 0)
        arow.setSpacing(8)
        arow.addStretch()
        self._unrestricted_cancel = _btn("Cancel")
        self._unrestricted_cancel.clicked.connect(self._cancel_unrestricted)
        self._unrestricted_confirm = _btn("Enable Unrestricted", "DangerBtn")
        self._unrestricted_confirm.clicked.connect(self._confirm_unrestricted)
        arow.addWidget(self._unrestricted_cancel)
        arow.addWidget(self._unrestricted_confirm)
        ucol.addWidget(self._unrestricted_actions)
        self._unrestricted_box.hide()
        card_col.addWidget(self._unrestricted_box)
        col.addWidget(card)

        always, always_col = _card("Always protected")
        guard_text = QLabel(
            "Esc and moving your mouse always stop OpenDive immediately. "
            "Step limits, time budgets, Windows administrator boundaries, and shell-injection guards stay active at every level.",
            objectName="MutedText",
        )
        guard_text.setTextFormat(Qt.TextFormat.PlainText)
        guard_text.setWordWrap(True)
        always_col.addWidget(guard_text)
        col.addWidget(always)
        col.addStretch()
        return page

    def _sync_safety_ui(self) -> None:
        shown = "unrestricted" if self._pending_unrestricted else self._safety_level
        self._safety_btns[shown].setChecked(True)
        self._safety_desc.setText(safety.LEVEL_DESCRIPTIONS[shown])
        if self._pending_unrestricted:
            self._unrestricted_warn.setText(
                "Unrestricted mode turns off all confirmation dialogs. OpenDive can send messages, "
                "delete files, and run commands automatically. Press Esc or move your mouse at any time to stop."
            )
            self._session_only_cb.blockSignals(True)
            self._session_only_cb.setChecked(True)
            self._session_only_cb.blockSignals(False)
            self._unrestricted_actions.show()
            self._unrestricted_box.show()
        elif self._safety_level == "unrestricted":
            self._unrestricted_warn.setText(
                "Unrestricted mode is active — confirmation dialogs are turned off."
            )
            self._session_only_cb.blockSignals(True)
            self._session_only_cb.setChecked(self._safety_session_only)
            self._session_only_cb.blockSignals(False)
            self._unrestricted_actions.hide()
            self._unrestricted_box.show()
        else:
            self._unrestricted_box.hide()

    def _on_safety_clicked(self, name: str) -> None:
        lvl = safety.normalize_level(name)
        if lvl == "unrestricted":
            if self._safety_level == "unrestricted":
                self._pending_unrestricted = False
                self._sync_safety_ui()
                return
            self._pending_unrestricted = True
            self._sync_safety_ui()
            return
        self._pending_unrestricted = False
        self._safety_level = lvl
        self._safety_session_only = False
        self._sync_safety_ui()
        self.safety_level_changed.emit(lvl, False)

    def _cancel_unrestricted(self) -> None:
        self._pending_unrestricted = False
        self._sync_safety_ui()

    def _confirm_unrestricted(self) -> None:
        self._pending_unrestricted = False
        self._safety_level = "unrestricted"
        self._safety_session_only = self._session_only_cb.isChecked()
        self._sync_safety_ui()
        self.safety_level_changed.emit("unrestricted", self._safety_session_only)

    def _on_session_only_toggled(self, checked: bool) -> None:
        if self._safety_level == "unrestricted" and not self._pending_unrestricted:
            self._safety_session_only = bool(checked)
            self.safety_level_changed.emit("unrestricted", self._safety_session_only)

    def set_safety_level(self, level: str, *, session_only: bool = False) -> None:
        self._pending_unrestricted = False
        self._safety_level = safety.normalize_level(level)
        self._safety_session_only = bool(session_only) if self._safety_level == "unrestricted" else False
        self._sync_safety_ui()

    def prompt_unrestricted(self) -> None:
        self.show_section(SECTIONS.index("Safety"))
        if self._safety_level != "unrestricted":
            self._on_safety_clicked("unrestricted")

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
        warn_bg = "rgba(243,145,159,0.12)" if self._dark else "rgba(187,59,82,0.08)"
        danger_ink = "#181818" if self._dark else "#ffffff"
        self.setStyleSheet(theme_qss(self._dark) + f"""
            QPushButton#Tab {{ background: transparent; color: {t["muted"]}; padding: 6px 14px; border-radius: 15px; }}
            QPushButton#Tab:hover {{ background: {t["hover"]}; }}
            QPushButton#Tab:checked {{ background: {t["selected"]}; color: {t["ink"]}; }}
            QPushButton#Swatch {{ color: transparent; border-radius: 17px; padding: 0; border: 2px solid transparent; }}
            QPushButton#Swatch:checked {{ border: 3px solid {t["ink"]}; }}
            QFrame#WarnCard {{ background: {warn_bg}; border: 1px solid {t["danger"]}; border-radius: 10px; }}
            QLabel#WarnText {{ color: {t["danger"]}; font-size: 13px; font-weight: 500; }}
            QPushButton#DangerBtn {{ background: {t["danger"]}; color: {danger_ink}; font-weight: 600; }}
            QPushButton#DangerBtn:hover {{ background: {t["danger"]}; }}
            QCheckBox {{ spacing: 8px; padding: 3px 0; }}
            QComboBox {{ background: {t["raised"]}; border: 1px solid {t["line"]}; border-radius: 10px;
                padding: 6px 10px; color: {t["ink"]}; }}
            QComboBox:focus {{ border-color: {t["muted"]}; }}
            QComboBox::drop-down {{ border: none; width: 22px; }}
            QComboBox QAbstractItemView {{ background: {t["raised"]}; color: {t["ink"]};
                border: 1px solid {t["line"]}; selection-background-color: {t["selected"]}; }}
            QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
            {swatch_css}
        """)
        self._theme.button(1 if self._dark else 0).setChecked(True)
        msg_css = f"color: {'#e1caff' if self._dark else '#622099'}; font-size: 8.5pt;"
        self._api_msg.setStyleSheet(msg_css)
        self._local_msg.setStyleSheet(msg_css)
        self._claude_cli_msg.setStyleSheet(msg_css)
        for _inp, _combo, lbl in self._preset_inputs.values():
            lbl.setStyleSheet(msg_css)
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

    def _select_local_preset(self, url: str) -> None:
        self._local_base_input.setText(url)
        self._on_detect_local_models()

    def _on_detect_local_models(self) -> None:
        if self._detecting_local:
            return
        base = self._local_base_input.text().strip().rstrip("/")
        if not is_local_base_url(base):
            self._local_msg.setText("Server URL must point to localhost (e.g. http://localhost:11434/v1).")
            self._local_msg.show()
            return
        err = validate_base_url(base)
        if err:
            self._local_msg.setText(err)
            self._local_msg.show()
            return
        self._detecting_local = True
        self._detect_btn.setEnabled(False)
        self._local_msg.setText(f"Detecting models at {base}…")
        self._local_msg.show()

        def _probe() -> None:
            models, error = [], ""
            try:
                models = discover_local_models(base)
            except Exception as exc:
                error = str(exc)
            try:
                self._local_models_ready.emit(models, error)
            except RuntimeError:
                pass  # Settings was closed in the meantime

        threading.Thread(target=_probe, name="opendive-local-detect", daemon=True).start()

    def _on_local_models_ready(self, models: list[str], error: str) -> None:
        self._detecting_local = False
        self._detect_btn.setEnabled(True)
        if error:
            self._local_msg.setText(error)
            self._local_msg.show()
            return
        current = self._local_model_combo.currentText().strip()
        self._local_model_combo.clear()
        if models:
            self._local_model_combo.addItems(models)
            if current in models:
                self._local_model_combo.setCurrentText(current)
            else:
                self._local_model_combo.setCurrentIndex(0)
            self._local_msg.setText(f"Found {len(models)} local model{'s' if len(models) != 1 else ''}. Pick a vision-capable model.")
        else:
            if current:
                self._local_model_combo.setCurrentText(current)
            self._local_msg.setText("Connected, but no models are loaded yet. Pull or load a vision model first.")
        self._local_msg.show()

    def _on_save_local(self) -> None:
        base = self._local_base_input.text().strip().rstrip("/")
        model = self._local_model_combo.currentText().strip()
        if not is_local_base_url(base):
            self._local_msg.setText("Server URL must point to localhost (e.g. http://localhost:11434/v1).")
            self._local_msg.show()
            return
        err = validate_base_url(base)
        if err:
            self._local_msg.setText(err)
            self._local_msg.show()
            return
        if not model:
            self._local_msg.setText("Select or enter a local model name first.")
            self._local_msg.show()
            return
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in model):
            self._local_msg.setText("Model name contains invalid control characters.")
            self._local_msg.show()
            return
        self._local_msg.setText(f"Saved. Local model {model} is now active.")
        self._local_msg.show()
        self.local_provider_saved.emit(base, model)

    def _on_save_claude_cli(self) -> None:
        model = self._claude_cli_model.currentText().strip() or CLAUDE_MODELS[0]
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in model):
            self._claude_cli_msg.setText("Model name contains invalid control characters.")
            self._claude_cli_msg.show()
            return
        if not find_claude_cli():
            self._claude_cli_msg.setText("Claude CLI (`claude`) was not found on PATH. Install Claude Code and run `claude` first.")
            self._claude_cli_msg.show()
            return
        self._claude_cli_msg.setText(f"Saved. Claude subscription ({model}) is now active.")
        self._claude_cli_msg.show()
        self.claude_cli_saved.emit(model)

    def _on_save_preset_api(self, provider: str) -> None:
        key_input, model_combo, msg = self._preset_inputs[provider]
        key = key_input.text().strip()
        model = model_combo.currentText().strip()
        if not key:
            msg.setText("Enter an API key first.")
            msg.show()
            return
        if not key.isascii() or any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
            msg.setText("API key must contain only standard ASCII characters.")
            msg.show()
            return
        if not model:
            msg.setText("Select or enter a model name first.")
            msg.show()
            return
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in model):
            msg.setText("Model name contains invalid control characters.")
            msg.show()
            return
        label = {"claude": "Claude API", "gemini": "Gemini", "grok": "Grok"}.get(provider, provider.title())
        msg.setText(f"Saved. {label} ({model}) is now active.")
        msg.show()
        self.provider_api_saved.emit(provider, key, model)

    def _on_save_api(self) -> None:
        key = self._key_input.text().strip()
        base = self._base_input.text().strip().rstrip("/")
        model = self._model_input.text().strip() or DEFAULT_MODEL
        if not key and not is_local_base_url(base):
            self._api_msg.setText("Enter an API key first.")
            self._api_msg.show()
            return
        if key and (not key.isascii() or any(ord(ch) < 32 or ord(ch) == 127 for ch in key)):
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
