"""Qt UI and CLI tests for OpenDive orb, aura overlay, ghost cursor, and entrypoint."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QPushButton, QStyleOptionButton, QLabel, QLineEdit

import main as app_main
from opendive.agent import RunReport
from opendive.ui import ComputerUseOverlay, FloatingOrb, GhostCursor, OpenDiveWindow, ProviderDialog, StatusPill, paint_orb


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

    def test_chat_search_drafts_and_busy_state(self) -> None:
        win = OpenDiveWindow(model_name="test")
        try:
            win.add_message("user", "Make a note")
            win.add_message("assistant", "Opened Notepad")
            win._input.setText("unfinished")
            win.new_chat()
            self.assertEqual(win._input.text(), "")
            self.assertIsNotNone(win._welcome)
            win.add_message("user", "Second task")
            win.set_state("thinking")
            win.new_chat()
            self.assertEqual(win.chat_id, 1)
            win.set_state("idle")
            win._find_chat()
            win._search.setText("NOTEPAD")
            self.assertEqual(win._list.count(), 1)
            win._open_first_result()
            self.assertEqual(win.chat_id, 0)
            self.assertEqual(win._input.text(), "unfinished")
            self.assertEqual(win._list.count(), 2)
            self.assertIsNone(win._welcome)
        finally:
            win.deleteLater()

    def test_dashboard_text_and_no_embedded_orb(self) -> None:
        win = OpenDiveWindow(model_name="test")
        try:
            self.assertFalse(any(type(w).__name__ == "MiniOrb" for w in win.findChildren(QObject)))
            for dark in (False, True):
                win.set_dark_mode(dark)
                texts = [label.text() for label in win.findChildren(QLabel)]
                texts.extend(edit.placeholderText() for edit in win.findChildren(QLineEdit))
                for btn in win.findChildren(QPushButton):
                    option = QStyleOptionButton()
                    btn.initStyleOption(option)
                    self.assertEqual(option.text, btn.text())
                    texts.append(option.text)
                self.assertIn("New chat", texts)
                self.assertIn("Hold to talk", texts)
                for text in texts:
                    self.assertNotRegex(text, r"[\u00c2\u00c3\u00e2\ufffd]")
        finally:
            win.deleteLater()

    def test_long_reply_wraps_in_compact_layout(self) -> None:
        win = OpenDiveWindow(model_name="test")
        win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.resize(540, 440)
        win.show()
        try:
            self.assertTrue(win._sidebar.isHidden())
            win._toggle_sidebar()
            win.add_message("assistant", "longfilename" * 80)
            for _ in range(4):
                self.app.processEvents()
            self.assertLessEqual(win._feed_host.width(), win._scroll.viewport().width())
            self.assertGreater(win._scroll.verticalScrollBar().maximum(), 0)
            self.assertTrue(win._intro.isHidden())
        finally:
            win.hide()
            win.deleteLater()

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

    def test_desktop_window_messages_controls_and_close_to_orb(self) -> None:
        win = OpenDiveWindow(model_name="gpt-6.1-terra")
        goals = []
        provider_clicks = []
        theme_events = []
        win.goal_submitted.connect(goals.append)
        win.provider_requested.connect(lambda: provider_clicks.append(True))
        win.dark_mode_toggled.connect(theme_events.append)
        try:
            self.assertFalse(win._dark)
            self.assertEqual(win._theme_btn.text(), "Dark mode")
            self.assertIn("#ffffff", win.styleSheet())
            win._theme_btn.click()
            self.assertEqual(theme_events, [True])
            win.set_dark_mode(True)
            self.assertEqual(win._theme_btn.text(), "Light mode")
            self.assertIn("#181818", win.styleSheet())
            win.set_dark_mode(False)
            self.assertEqual(win._theme_btn.text(), "Dark mode")

            self.assertEqual(win._provider_btn.text(), "Add provider")
            win._provider_btn.click()
            self.assertEqual(provider_clicks, [True])
            win.set_provider_summary("gpt-6.1-terra · ChatGPT")
            self.assertIn("ChatGPT", win._subtitle.text())
            win.set_hands_free(True)
            self.assertTrue(win._hf_btn.isChecked())
            win._input.setText("Open Notepad")
            win._on_submit()
            self.assertEqual(goals, ["Open Notepad"])
            win.add_message("user", "Open Notepad")
            win.add_message("assistant", "Opened Notepad.")
            self.assertIsNone(win._welcome)
            win.set_state("thinking", "Working…")
            self.assertEqual(win._send_btn.text(), "Stop (Esc)")
            win.set_state("idle")
            self.assertEqual(win._send_btn.text(), "Send")
            win.show()
            win.close()  # hides to orb instead of quitting
            self.assertFalse(win.isVisible())
        finally:
            win.deleteLater()

    def test_provider_dialog_validates_and_emits_api_key_or_chatgpt(self) -> None:
        dlg = ProviderDialog(email="dev@example.com", model="gpt-6.1-terra")
        saved = []
        used_cg = []
        dlg.api_key_saved.connect(lambda k, b, m: saved.append((k, b, m)))
        dlg.chatgpt_use_requested.connect(lambda: used_cg.append(True))
        try:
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


if __name__ == "__main__":
    unittest.main()
