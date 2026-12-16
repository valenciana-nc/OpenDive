"""Qt UI and CLI tests for OpenDive orb, aura overlay, ghost cursor, and entrypoint."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication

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
            self.assertIn("#141417", win.styleSheet())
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
