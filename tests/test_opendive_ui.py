"""Qt UI and CLI tests for OpenDive orb, aura overlay, ghost cursor, and entrypoint."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QStyleOptionButton

import main as app_main
from opendive.agent import RunReport
from opendive import lava
from opendive.ui import ComputerUseOverlay, FloatingOrb, GhostCursor, SettingsDialog, StatusPill, paint_orb


class OpenDiveUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_floating_orb_chat_submit_and_paint(self) -> None:
        orb = FloatingOrb(account_label=lambda: "user@example.com")
        submitted = []
        hf_events = []
        orb.chat_submitted.connect(submitted.append)
        orb.hands_free_toggled.connect(hf_events.append)
        try:
            orb.toggle_chat(True)
            self.assertEqual(orb.width(), FloatingOrb.W_OPEN)
            orb._input.setText("Open Notepad")
            orb._submit()
            self.assertEqual(submitted, ["Open Notepad"])
            self.assertEqual(orb.width(), FloatingOrb.W_CLOSED)

            # Bottom OpenDive bubble hit zone + play/stop listening toggle + orb touches bubble
            self.assertGreaterEqual(FloatingOrb.ORB_Y + FloatingOrb.ORB_R, FloatingOrb.BUBBLE_RECT.top())
            self.assertEqual(orb._hit_zone(FloatingOrb.PLAY_BTN_CENTER), "bubble")
            orb.toggle_listening()
            orb.set_hands_free(True)
            orb.toggle_listening()
            self.assertEqual(hf_events, [True, False])

            # Paint both orb and bottom OpenDive bubble
            orb.set_hands_free(False)
            img = orb.grab().toImage()
            self.assertGreater(img.pixelColor(int(FloatingOrb.PLAY_BTN_CENTER.x()), int(FloatingOrb.PLAY_BTN_CENTER.y())).alpha(), 200)
            orb.set_hands_free(True)
            img_listening = orb.grab().toImage()
            self.assertGreater(img_listening.pixelColor(int(FloatingOrb.PLAY_BTN_CENTER.x()), int(FloatingOrb.PLAY_BTN_CENTER.y())).alpha(), 200)

            p_img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
            p_img.fill(Qt.GlobalColor.transparent)
            p = QPainter(p_img)
            paint_orb(p, p_img.rect().toRectF(), 1.2, energy=0.5)
            p.end()
            center_col = p_img.pixelColor(32, 32)
            self.assertGreater(center_col.alpha(), 200)
            self.assertGreater(center_col.red(), 235)
            self.assertGreater(center_col.green(), 235)
            self.assertGreater(center_col.blue(), 235)
        finally:
            orb.close()
            orb.deleteLater()

    def test_floating_orb_live_thought_bubble(self) -> None:
        orb = FloatingOrb()
        orb.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        orb.show()
        try:
            orb.move(300, 12)
            center_before = orb.x() + orb.width() // 2
            orb.set_state(FloatingOrb.THINKING)
            orb.set_status_text("Opening YouTube")
            self.assertEqual(orb._status_text, "Opening YouTube")
            self.assertGreaterEqual(orb.width(), FloatingOrb.W_CLOSED)
            self.assertLessEqual(abs((orb.x() + orb.width() // 2) - center_before), 1)
            self.assertEqual(orb._hit_zone(orb._play_btn_center()), "bubble")
            img = orb.grab().toImage()
            bc = orb._play_btn_center()
            self.assertGreater(img.pixelColor(int(bc.x()), int(bc.y())).alpha(), 200)

            orb.set_state(FloatingOrb.IDLE)
            orb.set_status_text("")
            self.assertEqual(orb.width(), FloatingOrb.W_CLOSED)
            self.assertEqual(orb.x() + orb.width() // 2, center_before)
        finally:
            orb.close()
            orb.deleteLater()

    def test_orb_pill_follows_state_and_holds_still_on_hover(self) -> None:
        orb = FloatingOrb()
        orb.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        orb.show()
        try:
            self.assertEqual(orb._pill_spec()["text"], "OpenDive")
            self.assertEqual(orb._pill_spec("orb")["text"], "Click · Hold to talk")
            width = orb.width()
            orb._set_hover("bubble")
            self.assertEqual(orb._pill_spec(orb._hover)["bead"], "play")
            self.assertEqual(orb.width(), width)
            orb._set_hover(None)

            orb.set_muted(True)
            self.assertEqual(orb._pill_spec()["text"], "Muted")
            self.assertEqual(orb._pill_spec("bubble")["bead"], "unmute")
            orb.set_muted(False)

            orb.set_state(FloatingOrb.THINKING)
            orb.set_attention(True)
            self.assertEqual(orb._pill_spec()["text"], "Needs your OK")
            orb.set_attention(False)
            self.assertEqual(orb._pill_spec()["bead"], "stop")

            orb.set_state(FloatingOrb.IDLE)
            orb.set_status_text("Opened YouTube")
            orb.flash_done(True)
            self.assertEqual(orb._pill_spec()["lead"], "check")
            orb.set_status_text("")
            self.assertIsNone(orb._pill_spec().get("lead"))

            for state in (FloatingOrb.LISTENING, FloatingOrb.THINKING, FloatingOrb.SPEAKING, FloatingOrb.IDLE):
                orb.set_state(state)
                self.assertGreater(orb.grab().toImage().pixelColor(orb._pill_rect().center().toPoint()).alpha(), 200)
        finally:
            orb.close()
            orb.deleteLater()

    def test_muted_orb_is_grey(self) -> None:
        img = QImage(96, 96, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        paint_orb(painter, img.rect().toRectF(), 1.0, muted=True)
        painter.end()
        col = img.pixelColor(22, 60)
        self.assertGreater(col.alpha(), 200)
        self.assertLess(max(col.red(), col.green(), col.blue()) - min(col.red(), col.green(), col.blue()), 16)

    def test_orb_menu_offers_quit(self) -> None:
        orb = FloatingOrb()
        quits = []
        orb.quit_requested.connect(lambda: quits.append(True))
        try:
            menu = orb.build_menu()
            actions = {a.text(): a for a in menu.actions() if a.text()}
            self.assertIn("Quit OpenDive", actions)
            self.assertIn("Hide orb", actions)
            self.assertNotIn("Open OpenDive", actions)
            settings = []
            orb.settings_requested.connect(lambda: settings.append(True))
            actions["Settings…"].trigger()
            self.assertEqual(settings, [True])
            actions["Quit OpenDive"].trigger()
            self.assertEqual(quits, [True])
            menu.deleteLater()
        finally:
            orb.close()
            orb.deleteLater()

    def test_lava_moves_and_loops(self) -> None:
        def render(t):
            img = QImage(96, 96, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            painter = QPainter(img)
            paint_orb(painter, img.rect().toRectF(), t)
            painter.end()
            return img

        self.assertNotEqual(render(0), render(2))
        self.assertEqual(render(0), render(12))

    def test_quick_bar_at_right_edge_restores_orb_and_keeps_draft(self) -> None:
        orb = FloatingOrb()
        orb.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        orb.show()
        try:
            bounds = orb.screen().availableGeometry()
            orb.move(bounds.right() - orb.width(), bounds.top() + 20)
            original = orb.pos()
            orb.toggle_chat(True)
            self.assertLessEqual(orb.frameGeometry().right(), bounds.right())
            self.assertTrue(orb._listen.isVisible())
            orb._input.setText("draft")
            orb.toggle_chat(False)
            self.assertEqual(orb.pos(), original)
            orb.toggle_chat(True)
            self.assertEqual(orb._input.text(), "draft")
            messages = []
            orb.chat_submitted.connect(messages.append)
            orb._send.click()
            self.assertEqual(messages, ["draft"])
        finally:
            orb.close()
            orb.deleteLater()

    def test_orb_color_presets_recolor_the_liquid(self) -> None:
        def render():
            img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            painter = QPainter(img)
            paint_orb(painter, img.rect().toRectF(), 0.7)
            painter.end()
            return img

        try:
            self.assertEqual(lava.set_orb_color("nope"), "purple")
            purple = render()
            self.assertEqual(lava.set_orb_color("teal"), "teal")
            teal = render()
            self.assertNotEqual(purple, teal)
            c = teal.pixelColor(20, 44)
            self.assertGreater(c.green(), c.red())
            self.assertEqual(lava.tint(10, 20, 30, name="purple").getRgb()[:3], (10, 20, 30))
        finally:
            lava.set_orb_color("purple")

    def test_status_pill_updates_and_hides_on_empty(self) -> None:
        orb = FloatingOrb()
        pill = StatusPill()
        try:
            orb.move(200, 12)
            pill.set_text("Working on it…", orb)
            self.assertTrue(pill.isVisible())
            self.assertGreaterEqual(pill.y(), orb.frameGeometry().bottom())
            pill.reanchor(orb)
            pill.set_text("")
            self.assertFalse(pill.isVisible())
        finally:
            pill.close()
            pill.deleteLater()
            orb.close()
            orb.deleteLater()

    def test_overlay_and_ghost_cursor_lifecycle_releases_windows(self) -> None:
        overlay = ComputerUseOverlay(self.app)
        cursor = GhostCursor(self.app)
        try:
            overlay.set_active(True)
            self.assertTrue(overlay._active)
            cursor.move_to(200, 200)
            cursor.move_to(350, 260)
            cursor.clear()
        finally:
            overlay.close()
            cursor.close()
        self.assertEqual(overlay._windows, [])
        self.assertEqual(cursor._windows, [])

    def test_settings_provider_validates_and_emits_api_key_or_chatgpt(self) -> None:
        dlg = SettingsDialog(email="dev@example.com", model="gpt-6.1-terra", provider_summary="ChatGPT")
        saved = []
        used_cg = []
        dlg.api_key_saved.connect(lambda k, b, m: saved.append((k, b, m)))
        dlg.chatgpt_use_requested.connect(lambda: used_cg.append(True))
        try:
            self.assertIn("ChatGPT", dlg._active.text())
            self.assertIn("dev@example.com", dlg._cg_status.text())
            dlg._key_input.setText("")
            dlg._on_save_api()
            self.assertEqual(saved, [])

            dlg._key_input.setText("sk-test-123")
            dlg._base_input.setText("http://insecure.example/v1")
            dlg._on_save_api()
            self.assertEqual(saved, [])

            dlg._base_input.setText("https://openrouter.ai/api/v1")
            dlg._model_input.setText("openai/gpt-6.1-terra")
            dlg._on_save_api()
            self.assertEqual(saved, [("sk-test-123", "https://openrouter.ai/api/v1", "openai/gpt-6.1-terra")])

            dlg._on_use_chatgpt()
            self.assertEqual(used_cg, [True])

            dlg._on_chatgpt_login()
            self.assertFalse(dlg._cg_login_btn.isEnabled())
            dlg.on_login_result(False, "Sign-in failed: port busy")
            self.assertTrue(dlg._cg_login_btn.isEnabled())
            self.assertIn("port busy", dlg._cg_status.text())

            dlg.on_login_result(True, "Signed in as dev@example.com — ChatGPT is active.", "dev@example.com")
            self.assertTrue(dlg._cg_login_btn.isEnabled())
            self.assertIn("✓", dlg._cg_status.text())
        finally:
            dlg.deleteLater()

    def test_settings_appearance_and_voice_options(self) -> None:
        dlg = SettingsDialog(email=None, model="m", orb_color="pink", speak_replies=True)
        events = []
        dlg.dark_mode_toggled.connect(lambda v: events.append(("dark", v)))
        dlg.orb_color_changed.connect(lambda v: events.append(("color", v)))
        dlg.speak_replies_toggled.connect(lambda v: events.append(("speak", v)))
        dlg.listen_on_start_toggled.connect(lambda v: events.append(("listen", v)))
        try:
            self.assertIn("No provider", dlg._active.text())
            self.assertTrue(dlg._swatches["pink"].isChecked())
            self.assertTrue(dlg._speak.isChecked())
            self.assertFalse(dlg._listen.isChecked())
            dlg.show_section(1)
            self.assertEqual(dlg._pages.currentIndex(), 1)
            self.assertTrue(dlg._theme.button(0).isChecked())
            dlg._theme.button(1).click()
            dlg._swatches["blue"].click()
            dlg._speak.click()
            dlg._listen.click()
            self.assertEqual(events, [("dark", True), ("color", "blue"), ("speak", False), ("listen", True)])
            dlg.set_dark_mode(True)
            self.assertIn("#181818", dlg.styleSheet())
            self.assertTrue(dlg._theme.button(1).isChecked())
            dlg.set_orb_color("teal")
            self.assertTrue(dlg._swatches["teal"].isChecked())

            texts = [label.text() for label in dlg.findChildren(QLabel)]
            texts.extend(edit.placeholderText() for edit in dlg.findChildren(QLineEdit))
            for btn in dlg.findChildren(QPushButton):
                option = QStyleOptionButton()
                btn.initStyleOption(option)
                texts.append(option.text)
            for text in texts:
                self.assertNotRegex(text, r"[\u00c2\u00c3\u00e2\ufffd]")
        finally:
            dlg.deleteLater()

    def test_cli_mode_executes_agent_and_returns_exit_code(self) -> None:
        report = RunReport(True, "done", "Opened Notepad.", steps=1, actions=1, elapsed_s=0.4)
        with patch("main.SkydiveAgent.run", return_value=report):
            code = app_main.main(["Open", "Notepad"])
        self.assertEqual(code, 0)

    def test_cli_logout_clears_credentials(self) -> None:
        with patch("main.auth.sign_out") as logout:
            code = app_main.main(["--logout"])
        self.assertEqual(code, 0)
        logout.assert_called_once()

    def test_orb_edge_shift_restores_when_status_clears_while_chat_open(self) -> None:
        orb = FloatingOrb()
        orb.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        orb.show()
        try:
            bounds = orb.screen().availableGeometry()
            orb.move(bounds.right() - orb.width(), bounds.top() + 20)
            orig_x = orb.x()
            orb.set_status_text("This is a very long status message that widens the pill")
            orb.toggle_chat(True)
            orb.set_status_text("")  # auto-hide fires while quick chat is open
            orb.toggle_chat(False)
            self.assertEqual(orb.x(), orig_x)
            self.assertEqual(orb._bubble_shift, 0)
            self.assertEqual(orb._bar_shift, 0)
        finally:
            orb.close()
            orb.deleteLater()

    def test_orb_cancels_hold_on_hide_and_lava_survives_missing_mark(self) -> None:
        orb = FloatingOrb()
        orb.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        ended = []
        orb.voice_hold_finished.connect(lambda: ended.append(True))
        orb.show()
        try:
            orb._hold_active = True
            orb.hide()
            self.assertFalse(orb._hold_active)
            self.assertEqual(ended, [True])
        finally:
            orb.close()
            orb.deleteLater()

        from PyQt6.QtGui import QPixmap
        lava._mark.cache_clear()
        lava._mark_shadow.cache_clear()
        with patch.object(lava, "_mark", return_value=QPixmap()):
            img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            paint_orb(p, img.rect().toRectF(), 0.5)
            p.end()
            self.assertGreater(img.pixelColor(32, 32).alpha(), 200)
        lava._mark.cache_clear()
        lava._mark_shadow.cache_clear()

    def test_settings_rejects_non_ascii_key_and_preserves_login_pending(self) -> None:
        dlg = SettingsDialog(email=None, model="gpt-6.1-terra")
        saved = []
        dlg.api_key_saved.connect(lambda k, b, m: saved.append((k, b, m)))
        try:
            dlg._key_input.setText("sk-bad-\u2014-key")
            dlg._on_save_api()
            self.assertEqual(saved, [])
            self.assertIn("ASCII", dlg._api_msg.text())

            dlg._on_chatgpt_login()
            self.assertFalse(dlg._cg_login_btn.isEnabled())
            # Account refresh while browser login is still open must not re-enable the button
            dlg.set_chatgpt_account(None)
            self.assertFalse(dlg._cg_login_btn.isEnabled())
            dlg.on_login_result(False, "Timed out")
            self.assertTrue(dlg._cg_login_btn.isEnabled())
        finally:
            dlg.deleteLater()

    def test_settings_local_model_card_validates_detects_and_emits(self) -> None:
        dlg = SettingsDialog(email=None, model="gpt-6.1-terra")
        local_saved = []
        dlg.local_provider_saved.connect(lambda b, m: local_saved.append((b, m)))
        try:
            # Rejects non-localhost server URL
            dlg._local_base_input.setText("https://example.com/v1")
            dlg._local_model_combo.setCurrentText("qwen2.5vl:7b")
            dlg._on_save_local()
            self.assertEqual(local_saved, [])
            self.assertIn("localhost", dlg._local_msg.text())

            # Rejects empty model
            dlg._local_base_input.setText("http://localhost:11434/v1")
            dlg._local_model_combo.setCurrentText("")
            dlg._on_save_local()
            self.assertEqual(local_saved, [])

            # Simulated detection populates combo box and saves cleanly without an API key
            dlg._on_local_models_ready(["gemma3:12b", "qwen2.5vl:7b"], "")
            self.assertEqual(dlg._local_model_combo.count(), 2)
            dlg._local_model_combo.setCurrentText("qwen2.5vl:7b")
            dlg._on_save_local()
            self.assertEqual(local_saved, [("http://localhost:11434/v1", "qwen2.5vl:7b")])
        finally:
            dlg.deleteLater()

    def test_settings_unified_provider_tabs_for_claude_gemini_and_grok(self) -> None:
        dlg = SettingsDialog(email=None, model="gpt-6.1-terra", active_provider="gemini")
        cli_saved = []
        preset_saved = []
        dlg.claude_cli_saved.connect(cli_saved.append)
        dlg.provider_api_saved.connect(lambda p, k, m: preset_saved.append((p, k, m)))
        try:
            self.assertEqual(dlg._provider_ids, ["chatgpt", "claude", "gemini", "grok", "local", "api"])
            self.assertEqual(dlg._provider_pages.currentIndex(), dlg._provider_ids.index("gemini"))

            # Claude CLI requires installed claude binary
            with patch("opendive.settings.find_claude_cli", return_value=None):
                dlg._on_save_claude_cli()
                self.assertEqual(cli_saved, [])
            with patch("opendive.settings.find_claude_cli", return_value="C:/bin/claude.exe"):
                dlg._claude_cli_model.setCurrentText("claude-sonnet-4-6")
                dlg._on_save_claude_cli()
                self.assertEqual(cli_saved, ["claude-sonnet-4-6"])

            # Gemini & Grok preset API cards validate and emit cleanly
            for prov, key, model in (
                ("claude", "sk-ant-123", "claude-opus-4-6"),
                ("gemini", "AIza-test", "gemini-2.5-flash"),
                ("grok", "xai-test", "grok-4"),
            ):
                inp, combo, _msg = dlg._preset_inputs[prov]
                inp.setText("")
                dlg._on_save_preset_api(prov)
                inp.setText(key)
                combo.setCurrentText(model)
                dlg._on_save_preset_api(prov)
            self.assertEqual(
                preset_saved,
                [
                    ("claude", "sk-ant-123", "claude-opus-4-6"),
                    ("gemini", "AIza-test", "gemini-2.5-flash"),
                    ("grok", "xai-test", "grok-4"),
                ],
            )
        finally:
            dlg.deleteLater()

    def test_pointer_window_secondary_monitor_mixed_dpi_mapping(self) -> None:
        from unittest.mock import MagicMock
        from PyQt6.QtCore import QRect
        from opendive.ui import _PointerWindow

        fake_screen = MagicMock()
        # Secondary monitor at physical x=1920, 150% DPI -> logical size 1280x720 (physical 1920x1080)
        fake_screen.geometry.return_value = QRect(1920, 0, 1280, 720)
        fake_screen.devicePixelRatio.return_value = 1.5
        win = _PointerWindow(fake_screen)
        try:
            win.show_physical(2070.0, 150.0)
            self.assertIsNotNone(win._pt)
            self.assertAlmostEqual(win._pt.x(), 100.0, places=3)
            self.assertAlmostEqual(win._pt.y(), 100.0, places=3)
        finally:
            win.close()
            win.deleteLater()


if __name__ == "__main__":
    unittest.main()
