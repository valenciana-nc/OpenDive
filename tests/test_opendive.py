"""Unit and integration tests for OpenDive core modules."""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from opendive import DEFAULT_MODEL, auth, capture, safety, save_env, voice, win32_input
from opendive.agent import SkydiveAgent, quick_launch
from opendive.client import (
    STEP_SCHEMA, CancelledError, ClientError, CodexClient, _parse_step, _read_sse_text,
    discover_local_models, is_local_base_url,
)


def _fake_jwt(payload: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJub25lIn0.{body}.sig"


class AuthTests(unittest.TestCase):
    def test_load_codex_cli_tokens_extracts_account_and_email(self) -> None:
        id_tok = _fake_jwt({"email": "dev@example.com", "https://api.openai.com/auth": {"chatgpt_account_id": "acct_123"}})
        acc_tok = _fake_jwt({"exp": time.time() + 7200})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "auth.json"
            path.write_text(json.dumps({"tokens": {"access_token": acc_tok, "refresh_token": "ref", "id_token": id_tok}}))
            tokens = auth._load_codex_cli_tokens(path)
            assert tokens is not None
            self.assertEqual(tokens.account_id, "acct_123")
            self.assertEqual(tokens.refresh_token, "ref")
            with patch.object(auth, "load_tokens", return_value=tokens):
                self.assertEqual(auth.account_email(), "dev@example.com")

    def test_get_credentials_refreshes_expiring_token(self) -> None:
        old = auth.TokenSet("old", "ref1", "", time.time() + 10, "acct_1")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"access_token": "new_tok", "refresh_token": "ref2", "expires_in": 3600}
        saved = []
        with (
            patch.object(auth, "load_tokens", return_value=old),
            patch.object(auth, "save_tokens", side_effect=saved.append),
            patch("opendive.auth.requests.post", return_value=resp),
        ):
            tok, _acct = auth.get_credentials()
            self.assertEqual(tok, "new_tok")
            self.assertEqual(saved[0].refresh_token, "ref2")

    def test_get_credentials_raises_when_signed_out(self) -> None:
        with patch.object(auth, "load_tokens", return_value=None):
            with self.assertRaises(auth.NotSignedIn):
                auth.get_credentials()

    def test_refresh_401_clears_tokens(self) -> None:
        old = auth.TokenSet("old", "ref1", "", time.time() - 5, None)
        resp = MagicMock(status_code=401)
        with (
            patch.object(auth, "load_tokens", return_value=old),
            patch.object(auth, "sign_out") as logout,
            patch("opendive.auth.requests.post", return_value=resp),
        ):
            with self.assertRaises(auth.AuthError):
                auth.get_credentials()
            logout.assert_called_once()

    def test_large_token_bundle_roundtrips_with_dpapi_on_windows(self) -> None:
        if sys.platform != "win32":
            return
        big = auth.TokenSet("a" * 2000, "r" * 1000, "i" * 2000, time.time() + 3600, "acct_big")
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "auth.dpapi"
            with patch.object(auth, "TOKEN_STORE_PATH", store):
                auth.save_tokens(big)
                self.assertTrue(store.exists())
                # Ensure plaintext tokens are encrypted on disk
                self.assertNotIn(b"acct_big", store.read_bytes())
                loaded = auth.load_tokens()
                self.assertEqual(loaded, big)
                auth.sign_out()
                self.assertFalse(store.exists())

    def test_sign_out_blocks_codex_cli_fallback_until_next_login(self) -> None:
        id_tok = _fake_jwt({"email": "dev@example.com", "https://api.openai.com/auth": {"chatgpt_account_id": "acct_1"}})
        acc_tok = _fake_jwt({"exp": time.time() + 7200})
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "auth.dpapi"
            codex = Path(tmp) / "codex_auth.json"
            codex.write_text(json.dumps({"tokens": {"access_token": acc_tok, "refresh_token": "r", "id_token": id_tok}}))
            with (
                patch.object(auth, "TOKEN_STORE_PATH", store),
                patch.object(auth, "CODEX_AUTH_PATH", codex),
                patch.object(auth.keyring, "get_password", return_value=None),
                patch.object(auth.keyring, "delete_password"),
            ):
                self.assertIsNotNone(auth.load_tokens())
                auth.sign_out()
                self.assertIsNone(auth.load_tokens())
                self.assertFalse(auth.is_signed_in())
                auth.save_tokens(auth.TokenSet(acc_tok, "r", id_tok, time.time() + 7200, "acct_1"))
                self.assertTrue(auth.is_signed_in())

    def test_refresh_preserves_id_token_and_account_id_when_omitted(self) -> None:
        id_tok = _fake_jwt({"email": "keep@example.com", "https://api.openai.com/auth": {"chatgpt_account_id": "acct_keep"}})
        old = auth.TokenSet("old", "ref1", id_tok, time.time() - 10, "acct_keep")
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"access_token": "new_tok", "refresh_token": "ref2", "expires_in": 3600}
        saved = []
        with (
            patch.object(auth, "load_tokens", return_value=old),
            patch.object(auth, "save_tokens", side_effect=saved.append),
            patch("opendive.auth.requests.post", return_value=resp),
        ):
            tok, acct = auth.get_credentials()
        self.assertEqual(tok, "new_tok")
        self.assertEqual(acct, "acct_keep")
        self.assertEqual(saved[0].id_token, id_tok)
        self.assertEqual(saved[0].account_id, "acct_keep")

    def test_save_env_sanitizes_newlines_and_deduplicates_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("FOO=old1\nBAR=keep\nFOO=old2\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                save_env({"FOO": "new_val", "INJ": "line1\nEVIL=1\r"}, path=env_path)
            lines = env_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual([ln for ln in lines if ln.startswith("FOO=")], ["FOO=new_val"])
            self.assertIn("INJ=line1EVIL=1", lines)
            self.assertNotIn("EVIL=1", lines)
            with self.assertRaises(ValueError):
                save_env({"BAD=KEY": "1"}, path=env_path)


class CaptureTests(unittest.TestCase):
    def test_frame_to_screen_respects_origin_and_scale(self) -> None:
        probe = np.zeros((64, 96, 3), dtype=np.uint8)
        frame = capture.Frame(b"jpg", 1280, 720, origin_x=1920, origin_y=100, scale=0.5, probe=probe)
        self.assertEqual(frame.to_screen(500, 500), (1920 + 1280, 100 + 720))
        self.assertEqual(frame.to_screen(-50, 1500), (1920, 100 + 1440))

    def test_probe_from_bgra_and_diff(self) -> None:
        raw_black = bytes(4 * 200 * 100)
        raw_white = bytes([255] * (4 * 200 * 100))
        p0 = capture.probe_from_bgra(raw_black, 200, 100)
        p1 = capture.probe_from_bgra(raw_white, 200, 100)
        self.assertEqual(p0.shape, (64, 96, 3))
        self.assertEqual(capture.frame_diff(p0, p0), 0.0)
        self.assertAlmostEqual(capture.frame_diff(p0, p1), 1.0, places=3)

    def test_frame_to_screen_clamps_physical_bounds(self) -> None:
        probe = np.zeros((64, 96, 3), dtype=np.uint8)
        frame = capture.Frame(b"jpg", 1280, 720, origin_x=1920, origin_y=0, scale=1280 / 1920, probe=probe,
                              phys_width=1920, phys_height=1080)
        self.assertEqual(frame.to_screen(0, 0), (1920, 0))
        self.assertEqual(frame.to_screen(1000, 1000), (1920 + 1919, 1079))

    def test_pick_monitor_selects_second_display_or_virtual_fallback(self) -> None:
        mons = [
            {"left": 0, "top": 0, "width": 3840, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 1920, "top": 0, "width": 1920, "height": 1080},
        ]
        self.assertEqual(capture.pick_monitor(mons, (2100, 200))["left"], 1920)
        self.assertEqual(capture.pick_monitor([mons[0]], (10, 10))["width"], 3840)


class Win32InputAndSafetyTests(unittest.TestCase):
    def test_sendinput_struct_size_on_64bit_windows(self) -> None:
        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(win32_input._INPUT), 40)

    def test_user_moved_mouse_threshold(self) -> None:
        with patch.object(win32_input, "cursor_pos", return_value=(150, 150)):
            self.assertFalse(win32_input.user_moved_mouse((140, 145), threshold=24))
            self.assertTrue(win32_input.user_moved_mouse((100, 150), threshold=24))

    def test_launch_rejects_shell_metacharacters(self) -> None:
        for bad in ("notepad & calc", "cmd | whoami", "echo hi > out.txt", "calc\ncmd"):
            with self.assertRaises(ValueError):
                win32_input.launch(bad)

    def test_launch_executes_clean_app_without_shell(self) -> None:
        with patch("opendive.win32_input.subprocess.Popen") as popen:
            win32_input.launch("notepad")
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0], ["notepad"])
            self.assertFalse(popen.call_args.kwargs["shell"])

    def test_press_keys_does_not_inject_shift_for_ctrl_upper_a(self) -> None:
        if sys.platform != "win32":
            return
        sent = []
        with patch.object(win32_input, "_send", side_effect=lambda *ev: sent.extend(ev)):
            win32_input.press_keys(["ctrl", "A"])
        vks = [e.union.ki.wVk for e in sent]
        self.assertNotIn(0x10, vks)  # no unintended Shift
        self.assertEqual(vks, [0x11, 0x41, 0x41, 0x11])

    def test_type_text_generates_unicode_events_without_clipboard(self) -> None:
        if sys.platform != "win32":
            return
        sent = []
        with patch.object(win32_input, "_send", side_effect=lambda *ev: sent.extend(ev)):
            win32_input.type_text("Hi\n")
        # 'H' (down+up), 'i' (down+up), '\n' (VK_RETURN down+up) = 6 events
        self.assertEqual(len(sent), 6)
        self.assertEqual(sent[0].union.ki.wScan, ord("H"))
        self.assertEqual(sent[4].union.ki.wVk, 0x0D)

    def test_safety_policy_flags_risky_and_allows_benign(self) -> None:
        self.assertEqual(safety.check_action({"kind": "click", "label": "Submit search"}), "")
        self.assertEqual(safety.check_action({"kind": "type", "label": "delete draft", "text": "hello"}), "")
        self.assertTrue(safety.check_action({"kind": "click", "label": "Delete repository"}))
        self.assertTrue(safety.check_action({"kind": "key", "keys": ["enter"]}, "Windows PowerShell", level="balanced"))
        self.assertEqual(safety.check_action({"kind": "key", "keys": ["enter"]}, "Notepad", level="balanced"), "")
        self.assertTrue(safety.check_action({"kind": "key", "keys": ["delete"]}, "Explorer", level="balanced"))
        self.assertTrue(safety.check_action({"kind": "open", "text": "file:///C:/Windows"}))
        self.assertEqual(safety.check_action({"kind": "open", "text": "https://example.com"}), "")
        # Regression checks: terminal newline type bypass, shell/script/UNC open bypass
        self.assertTrue(safety.check_action({"kind": "type", "text": "dir\n", "label": "run"}, "Windows PowerShell", level="balanced"))
        self.assertEqual(safety.check_action({"kind": "type", "text": "dir\n", "label": "run"}, "Notepad", level="balanced"), "")
        self.assertTrue(safety.check_action({"kind": "open", "text": "powershell -EncodedCommand AAA"}))
        self.assertTrue(safety.check_action({"kind": "open", "text": "cmd /c whoami"}))
        self.assertTrue(safety.check_action({"kind": "open", "text": "setup.ps1"}))
        self.assertTrue(safety.check_action({"kind": "open", "text": r"\\server\share\run.exe"}))

    def test_launch_strips_quotes_and_resolves_app_paths(self) -> None:
        with patch("opendive.win32_input.subprocess.Popen") as popen:
            win32_input.launch('"C:\\Program Files\\App\\app.exe" --flag')
            self.assertEqual(popen.call_args.args[0], ["C:\\Program Files\\App\\app.exe", "--flag"])
        with (
            patch("opendive.win32_input.subprocess.Popen", side_effect=[FileNotFoundError(), MagicMock()]) as popen,
            patch.object(win32_input, "_resolve_app_path", return_value=r"C:\Program Files\Chrome\chrome.exe"),
        ):
            win32_input.launch("chrome")
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(popen.call_args_list[1].args[0], [r"C:\Program Files\Chrome\chrome.exe"])

    def test_scroll_zero_sends_no_wheel_and_extended_keys_set_flag(self) -> None:
        if sys.platform != "win32":
            return
        sent = []
        with patch.object(win32_input, "_send", side_effect=lambda *ev: sent.extend(ev)):
            win32_input.scroll(10, 20, 0)
        # Only move event, no wheel event
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].union.mi.mouseData, 0)

        sent.clear()
        with patch.object(win32_input, "_send", side_effect=lambda *ev: sent.extend(ev)):
            win32_input.press_keys(["ctrl", "plus"])
            win32_input.press_keys(["left"])
        # 'left' arrow (0x25) must carry KEYEVENTF_EXTENDEDKEY
        left_events = [e for e in sent if e.union.ki.wVk == 0x25]
        self.assertEqual(len(left_events), 2)
        self.assertTrue(left_events[0].union.ki.dwFlags & win32_input._KEYEVENTF_EXTENDEDKEY)
        self.assertTrue(left_events[1].union.ki.dwFlags & win32_input._KEYEVENTF_EXTENDEDKEY)


class ClientTests(unittest.TestCase):
    def test_default_model_is_gpt_6_1_terra_and_schema_valid(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            client = CodexClient()
            self.assertEqual(client.model, DEFAULT_MODEL)
            self.assertEqual(client.model, "gpt-6.1-terra")
            self.assertEqual(client.effort, "low")
        keys_schema = STEP_SCHEMA["properties"]["actions"]["items"]["properties"]["keys"]
        self.assertEqual(keys_schema["maxItems"], 5)
        self.assertNotIn("maxLength", keys_schema)

    def test_sse_streaming_parses_deltas_and_honors_abort(self) -> None:
        payload = json.dumps({"kind": "answer", "say": "Four.", "actions": []})
        lines = [
            f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': payload[:12]})}".encode("utf-8"),
            f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': payload[12:]})}".encode("utf-8"),
            b"data: [DONE]",
        ]
        resp = MagicMock()
        resp.iter_lines.return_value = iter(lines)
        parsed = _parse_step(_read_sse_text(resp, lambda: False))
        self.assertEqual(parsed["kind"], "answer")
        self.assertEqual(parsed["say"], "Four.")

        resp.iter_lines.return_value = iter(lines)
        with self.assertRaises(CancelledError):
            _read_sse_text(resp, lambda: True)

    def test_client_falls_back_when_priority_service_tier_rejected(self) -> None:
        bad = MagicMock(status_code=400, text='{"error":"unsupported service_tier"}')
        bad.__enter__.return_value = bad
        ok = MagicMock(status_code=200)
        ok.__enter__.return_value = ok
        step = json.dumps({"kind": "done", "say": "All set.", "actions": []})
        ok.iter_lines.return_value = iter([f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': step})}"])

        session = MagicMock()
        session.post.side_effect = [bad, ok]
        client = CodexClient(fast=True, session=session)
        with patch.object(auth, "get_credentials", return_value=("tok", "acct")):
            res = client.decide("say hi", b"jpg")
        self.assertEqual(res["kind"], "done")
        self.assertFalse(client.fast)
        self.assertIn("service_tier", session.post.call_args_list[0].kwargs["json"])
        self.assertNotIn("service_tier", session.post.call_args_list[1].kwargs["json"])

    def test_client_retries_once_on_401_with_force_refresh(self) -> None:
        unauth = MagicMock(status_code=401, text="expired")
        unauth.__enter__.return_value = unauth
        ok = MagicMock(status_code=200)
        ok.__enter__.return_value = ok
        ok.iter_lines.return_value = iter([f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': json.dumps({'kind': 'answer', 'say': 'ok', 'actions': []})})}"])
        session = MagicMock()
        session.post.side_effect = [unauth, ok]
        client = CodexClient(fast=False, session=session)
        with patch.object(auth, "get_credentials", return_value=("tok", None)) as creds:
            res = client.decide("ping", b"jpg")
        self.assertEqual(res["say"], "ok")
        self.assertEqual([c.kwargs["force_refresh"] for c in creds.call_args_list], [False, True])

    def test_parse_step_rejects_bad_json(self) -> None:
        with self.assertRaises(ClientError):
            _parse_step("not json")

    def test_custom_api_key_endpoint_routes_to_chat_completions(self) -> None:
        ok = MagicMock(status_code=200)
        ok.__enter__.return_value = ok
        step = json.dumps({"kind": "answer", "say": "From custom API.", "actions": []})
        ok.iter_lines.return_value = iter([json.dumps({"choices": [{"message": {"content": step}}]})])
        session = MagicMock()
        session.post.return_value = ok
        env_patch = {
            "OPENAI_API_KEY": "sk-custom",
            "OPENDIVE_API_BASE_URL": "https://api.example.com/v1",
            "OPENDIVE_USE_API_KEY": "1",
            "OPENDIVE_MODEL": "custom-model",
        }
        with patch.dict("os.environ", env_patch, clear=True):
            client = CodexClient(session=session)
            res = client.decide("hello", b"jpg")
        self.assertEqual(res["say"], "From custom API.")
        self.assertEqual(session.post.call_args.args[0], "https://api.example.com/v1/chat/completions")

    def test_custom_api_handles_multiline_json_and_validates_base_url(self) -> None:
        ok = MagicMock(status_code=200)
        ok.__enter__.return_value = ok
        step = json.dumps({"kind": "answer", "say": "Pretty JSON.", "actions": []})
        pretty = json.dumps({"choices": [{"message": {"content": step}}]}, indent=2)
        ok.iter_lines.return_value = iter(pretty.splitlines())
        session = MagicMock()
        session.post.return_value = ok
        env_patch = {
            "OPENAI_API_KEY": "sk-custom",
            "OPENDIVE_API_BASE_URL": "https://api.example.com/v1/chat/completions",
            "OPENDIVE_USE_API_KEY": "1",
            "OPENDIVE_MODEL": "custom-model",
        }
        with patch.dict("os.environ", env_patch, clear=True):
            client = CodexClient(session=session)
            res = client.decide("hello", b"jpg")
        self.assertEqual(res["say"], "Pretty JSON.")
        self.assertEqual(session.post.call_args.args[0], "https://api.example.com/v1/chat/completions")

        bad_env = dict(env_patch, OPENDIVE_API_BASE_URL="http://insecure.example.com/v1")
        with patch.dict("os.environ", bad_env, clear=True):
            client = CodexClient(session=session)
            with self.assertRaises(ClientError):
                client.decide("hello", b"jpg")

    def test_client_survives_tier_and_reasoning_strip_plus_401_refresh(self) -> None:
        r1 = MagicMock(status_code=400, text='{"error":"unsupported service_tier"}')
        r1.__enter__.return_value = r1
        r2 = MagicMock(status_code=400, text='{"error":"unsupported reasoning"}')
        r2.__enter__.return_value = r2
        r3 = MagicMock(status_code=401, text="expired")
        r3.__enter__.return_value = r3
        r4 = MagicMock(status_code=200)
        r4.__enter__.return_value = r4
        step = json.dumps({"kind": "done", "say": "Recovered.", "actions": []})
        r4.iter_lines.return_value = iter([f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': step})}"])
        session = MagicMock()
        session.post.side_effect = [r1, r2, r3, r4]
        client = CodexClient(fast=True, session=session)
        with patch.object(auth, "get_credentials", return_value=("tok", None)):
            res = client.decide("hi", b"jpg")
        self.assertEqual(res["say"], "Recovered.")
        self.assertEqual(session.post.call_count, 4)

    def test_parse_step_strips_compact_code_fences_and_sse_error_surfaces(self) -> None:
        parsed = _parse_step('```json\n{"kind": "done", "say": "OK", "actions": []}```')
        self.assertEqual(parsed["kind"], "done")
        # Local reasoning models may emit <think> blocks or prose around the JSON object
        thinking = '<think>Checking screen...</think>\nSure, here is the action:\n{"kind": "answer", "say": "Hi.", "actions": []}\nDone.'
        self.assertEqual(_parse_step(thinking)["say"], "Hi.")
        resp = MagicMock()
        resp.iter_lines.return_value = iter([f"data: {json.dumps({'type': 'error', 'error': {'message': 'quota exceeded'}})}".encode()])
        with self.assertRaisesRegex(ClientError, "quota exceeded"):
            _read_sse_text(resp, lambda: False)

    def test_local_model_works_without_api_key_and_falls_back_from_response_format(self) -> None:
        self.assertTrue(is_local_base_url("http://localhost:11434/v1"))
        self.assertTrue(is_local_base_url("http://127.0.0.1:1234/v1"))
        self.assertFalse(is_local_base_url("https://api.openai.com/v1"))

        bad_fmt = MagicMock(status_code=400, text='{"error": "response_format json_object unsupported"}')
        bad_fmt.__enter__.return_value = bad_fmt
        ok = MagicMock(status_code=200)
        ok.__enter__.return_value = ok
        step = json.dumps({"kind": "answer", "say": "Local reply.", "actions": []})
        ok.iter_lines.return_value = iter([json.dumps({"choices": [{"message": {"content": step}}]})])

        session = MagicMock()
        session.post.side_effect = [bad_fmt, ok]
        local_env = {
            "OPENDIVE_USE_LOCAL": "1",
            "OPENDIVE_API_BASE_URL": "http://localhost:11434/v1",
            "OPENDIVE_MODEL": "qwen2.5vl:7b",
        }
        with patch.dict("os.environ", local_env, clear=True):
            client = CodexClient(session=session)
            self.assertEqual(client.provider_summary, "qwen2.5vl:7b · Local (localhost:11434)")
            res = client.decide("hello", b"jpg")
        self.assertEqual(res["say"], "Local reply.")
        # No Authorization header sent for keyless local mode
        self.assertNotIn("Authorization", session.post.call_args_list[0].kwargs["headers"])
        self.assertEqual(session.post.call_args_list[0].args[0], "http://localhost:11434/v1/chat/completions")
        self.assertIn("response_format", session.post.call_args_list[0].kwargs["json"])
        self.assertNotIn("response_format", session.post.call_args_list[1].kwargs["json"])
        self.assertEqual(session.post.call_args_list[0].kwargs["timeout"], (5, 180))

    def test_discover_local_models_uses_openai_and_ollama_fallback(self) -> None:
        resp_models = MagicMock(status_code=200)
        resp_models.json.return_value = {"data": [{"id": "qwen2.5vl:7b"}, {"id": "gemma3:12b"}]}
        with patch("opendive.client.requests.get", return_value=resp_models):
            self.assertEqual(discover_local_models("http://localhost:1234/v1"), ["gemma3:12b", "qwen2.5vl:7b"])

        # Fallback to Ollama /api/tags when /v1/models fails
        resp_empty = MagicMock(status_code=404)
        resp_tags = MagicMock(status_code=200)
        resp_tags.json.return_value = {"models": [{"name": "llama3.2-vision:latest"}]}
        with patch("opendive.client.requests.get", side_effect=[resp_empty, resp_tags]) as get:
            self.assertEqual(discover_local_models("http://localhost:11434/v1"), ["llama3.2-vision:latest"])
            self.assertEqual(get.call_args_list[1].args[0], "http://localhost:11434/api/tags")

        with self.assertRaises(ClientError):
            discover_local_models("https://api.openai.com/v1")

    def test_anthropic_api_provider_uses_native_messages_endpoint(self) -> None:
        ok = MagicMock(status_code=200)
        ok.__enter__.return_value = ok
        step = json.dumps({"kind": "answer", "say": "Hello from Claude.", "actions": []})
        ok.iter_lines.return_value = iter([json.dumps({"content": [{"type": "text", "text": step}]})])
        session = MagicMock()
        session.post.return_value = ok
        env_patch = {
            "OPENDIVE_PROVIDER": "claude",
            "ANTHROPIC_API_KEY": "sk-ant-test",
            "OPENDIVE_MODEL": "claude-sonnet-4-6",
        }
        with patch.dict("os.environ", env_patch, clear=True):
            client = CodexClient(session=session)
            self.assertEqual(client.provider_summary, "claude-sonnet-4-6 · Claude API")
            res = client.decide("hi", b"jpg")
        self.assertEqual(res["say"], "Hello from Claude.")
        call = session.post.call_args
        self.assertEqual(call.args[0], "https://api.anthropic.com/v1/messages")
        self.assertEqual(call.kwargs["headers"]["x-api-key"], "sk-ant-test")
        self.assertEqual(call.kwargs["headers"]["anthropic-version"], "2023-06-01")
        self.assertNotIn("Authorization", call.kwargs["headers"])
        content = call.kwargs["json"]["messages"][-1]["content"]
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["source"]["type"], "base64")

    def test_claude_cli_provider_invokes_subprocess_without_api_key(self) -> None:
        step = json.dumps({"kind": "done", "say": "From Claude CLI.", "actions": []})
        fake_proc = MagicMock()
        fake_proc.stdin = io.StringIO()
        fake_proc.stdout = iter([json.dumps({"type": "result", "result": step}) + "\n"])
        fake_proc.stderr = io.StringIO("")
        fake_proc.wait.return_value = 0
        fake_proc.poll.return_value = 0

        env_patch = {
            "OPENDIVE_PROVIDER": "claude_cli",
            "OPENDIVE_MODEL": "claude-sonnet-4-6",
            "ANTHROPIC_API_KEY": "should-not-leak",
        }
        with (
            patch.dict("os.environ", env_patch, clear=True),
            patch("opendive.client.find_claude_cli", return_value="/usr/bin/claude"),
            patch("opendive.client.subprocess.Popen", return_value=fake_proc) as popen,
        ):
            client = CodexClient()
            self.assertEqual(client.provider_summary, "claude-sonnet-4-6 · Claude (CLI)")
            res = client.decide("open calc", b"jpg")
        self.assertEqual(res["say"], "From Claude CLI.")
        popen_env = popen.call_args.kwargs["env"]
        self.assertNotIn("ANTHROPIC_API_KEY", popen_env)
        self.assertIn("--input-format", popen.call_args.args[0])

    def test_gemini_and_grok_builtin_presets_route_to_official_endpoints(self) -> None:
        for provider, key_var, model, expected_url, expected_summary in (
            ("gemini", "GEMINI_API_KEY", "gemini-2.5-flash",
             "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "gemini-2.5-flash · Gemini"),
            ("grok", "XAI_API_KEY", "grok-4",
             "https://api.x.ai/v1/chat/completions", "grok-4 · Grok"),
        ):
            ok = MagicMock(status_code=200)
            ok.__enter__.return_value = ok
            step = json.dumps({"kind": "answer", "say": f"Hi from {provider}.", "actions": []})
            ok.iter_lines.return_value = iter([json.dumps({"choices": [{"message": {"content": step}}]})])
            session = MagicMock()
            session.post.return_value = ok
            env_patch = {
                "OPENDIVE_PROVIDER": provider,
                key_var: f"key-{provider}",
                "OPENDIVE_MODEL": model,
            }
            with patch.dict("os.environ", env_patch, clear=True):
                client = CodexClient(session=session)
                self.assertEqual(client.provider_summary, expected_summary)
                res = client.decide("hi", b"jpg")
            self.assertEqual(res["say"], f"Hi from {provider}.")
            self.assertEqual(session.post.call_args.args[0], expected_url)
            self.assertEqual(session.post.call_args.kwargs["headers"]["Authorization"], f"Bearer key-{provider}")


class _FakeDriver:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.moved = False
        self.title = "Notepad"
        self.identity = ("notepad.exe", "Notepad")
        self.hwnd = 42

    def foreground_title(self) -> str:
        return self.title

    def foreground_hwnd(self) -> int:
        return self.hwnd

    def window_identity(self, _hwnd: int) -> tuple[str, str]:
        return self.identity

    def focus_hwnd(self, hwnd: int) -> bool:
        self.calls.append(("focus", hwnd))
        return True

    def cursor_pos(self) -> tuple[int, int]:
        return (100, 100)

    def user_moved_mouse(self, _expected) -> bool:
        return self.moved

    def click(self, x: int, y: int, *, button: str = "left", clicks: int = 1):
        self.calls.append(("click", x, y, button, clicks))
        return (x, y)

    def type_text(self, text: str) -> None:
        self.calls.append(("type", text))

    def press_keys(self, keys) -> None:
        self.calls.append(("key", list(keys)))

    def scroll(self, x: int, y: int, amount: int):
        self.calls.append(("scroll", x, y, amount))
        return (x, y)

    def drag(self, x1: int, y1: int, x2: int, y2: int, **_kw):
        self.calls.append(("drag", x1, y1, x2, y2))
        return (x2, y2)

    def launch(self, target: str) -> None:
        self.calls.append(("open", target))
        self.hwnd += 1


class _FakeCapture:
    def __init__(self, *, changing: bool = True) -> None:
        self.n = 0
        self.changing = changing

    def grab(self, _pt=None) -> capture.Frame:
        self.n += 1
        val = (self.n * 40) % 255 if self.changing else 0
        return capture.Frame(b"jpg", 1000, 1000, 0, 0, 1.0, np.full((64, 96, 3), val, dtype=np.uint8))

    def grab_probe(self, _pt=None) -> np.ndarray:
        return np.full((64, 96, 3), 200 if self.changing else 0, dtype=np.uint8)


class AgentTests(unittest.TestCase):
    def test_common_launch_skips_screen_and_model_and_keeps_history(self) -> None:
        driver, client, screen = _FakeDriver(), MagicMock(), MagicMock()
        agent = SkydiveAgent(client=client, capture=screen, driver=driver)
        events = []
        for phrase in ("open my yt", "Open YouTube.", "Open my Y T!", "Could you open YouTube please?",
                       "Hey OpenDive, open you tube", "go to youtube.com"):
            report = agent.run(phrase, on_event=lambda k, v: events.append((k, v)))
            self.assertTrue(report.ok)
            self.assertEqual(report.actions, 1)
        self.assertEqual(driver.calls, [("open", "https://www.youtube.com/")] * 6)
        self.assertIn(("status", "Opening YouTube…"), events)
        screen.grab.assert_not_called()
        client.decide.assert_not_called()
        client.decide.return_value = {"kind": "answer", "say": "OK", "actions": []}
        agent.run("What did you just open?")
        self.assertEqual(client.decide.call_args.kwargs["history"][-2]["content"][0]["text"], "go to youtube.com")

    def test_quick_launch_is_strict_and_cancellable(self) -> None:
        for phrase in ("Do not open YouTube", "Open YT and search for music", "open youtube.com.evil",
                       "Open YouTube; delete", "Why did you open YouTube?", "launch cmd.exe", "open my white tea"):
            self.assertIsNone(quick_launch(phrase))
        # Dictation often splits brand names into words.
        self.assertEqual(quick_launch("Open chat GPT.")[0], "ChatGPT")
        self.assertEqual(quick_launch("Open git hub")[0], "GitHub")
        self.assertEqual(quick_launch("Open G mail.")[0], "Gmail")
        driver = _FakeDriver()
        agent = SkydiveAgent(client=MagicMock(), capture=MagicMock(), driver=driver)
        self.assertEqual(agent.run("Open YouTube", should_abort=lambda: True).status, "cancelled")
        with patch.object(safety, "check_batch", return_value="Ask first"):
            self.assertEqual(agent.run("Open YouTube").status, "ask")
        self.assertEqual(driver.calls, [])

    def test_launch_error_never_claims_success(self) -> None:
        driver = MagicMock()
        driver.launch.side_effect = RuntimeError("Browser unavailable")
        agent = SkydiveAgent(client=MagicMock(), capture=MagicMock(), driver=driver)
        with self.assertLogs("opendive.agent", level="ERROR"):
            result = agent.run("Open YouTube")
        self.assertFalse(result.ok)
        self.assertIn("Browser unavailable", result.reply)

    def test_chat_histories_stay_separate(self) -> None:
        client = MagicMock()
        client.decide.return_value = {"kind": "answer", "say": "OK", "actions": []}
        agent = SkydiveAgent(client=client, capture=_FakeCapture(), driver=_FakeDriver())
        agent.run("First chat", chat_id=0)
        agent.run("Second chat", chat_id=1)
        self.assertEqual(client.decide.call_args.kwargs["history"], [])
        agent.run("Follow up", chat_id=0)
        context = client.decide.call_args.kwargs["history"]
        self.assertEqual([turn["content"][0]["text"] for turn in context], ["First chat", "OK"])

    def test_ordinary_question_answers_in_one_turn_with_no_actions(self) -> None:
        client = MagicMock()
        client.decide.return_value = {"kind": "answer", "say": "It is 4.", "actions": []}
        driver = _FakeDriver()
        agent = SkydiveAgent(client=client, capture=_FakeCapture(), driver=driver)
        report = agent.run("What is 2+2?")
        self.assertTrue(report.ok)
        self.assertEqual(report.status, "answer")
        self.assertEqual(report.actions, 0)
        self.assertEqual(driver.calls, [])

    def test_action_batch_executes_multiple_steps_in_one_model_turn(self) -> None:
        client = MagicMock()
        client.decide.side_effect = [
            {
                "kind": "act",
                "say": "Searching now.",
                "actions": [
                    {"kind": "type", "x": 500, "y": 100, "text": "lofi beats", "clear_first": True, "label": "Search box"},
                    {"kind": "key", "keys": ["enter"], "label": "Submit search"},
                ],
            },
            {"kind": "done", "say": "Playing results.", "actions": []},
        ]
        driver = _FakeDriver()
        events = []
        agent = SkydiveAgent(client=client, capture=_FakeCapture(), driver=driver)
        report = agent.run("Search lofi beats", on_event=lambda k, v: events.append((k, v)))
        self.assertTrue(report.ok)
        self.assertEqual(report.steps, 2)
        self.assertEqual(report.actions, 2)
        self.assertEqual(driver.calls[0], ("click", 500, 100, "left", 1))
        self.assertEqual(driver.calls[1], ("key", ["ctrl", "a"]))
        self.assertEqual(driver.calls[2], ("type", "lofi beats"))
        self.assertIn(("computer_use", True), events)
        self.assertIn(("computer_use", False), events)

    def test_physical_mouse_takeover_cancels_mid_batch(self) -> None:
        client = MagicMock()
        client.decide.return_value = {
            "kind": "act",
            "say": "Clicking twice.",
            "actions": [
                {"kind": "click", "x": 100, "y": 100, "label": "First"},
                {"kind": "click", "x": 200, "y": 200, "label": "Second"},
            ],
        }
        driver = _FakeDriver()
        orig_click = driver.click

        def click_then_move(*a, **kw):
            res = orig_click(*a, **kw)
            driver.moved = True
            return res

        driver.click = click_then_move
        agent = SkydiveAgent(client=client, capture=_FakeCapture(), driver=driver)
        report = agent.run("Do two clicks")
        self.assertEqual(report.status, "cancelled")
        self.assertIn("mouse", report.reply.lower())
        self.assertEqual(report.actions, 1)

    def test_risky_batch_blocked_when_confirmation_denied(self) -> None:
        client = MagicMock()
        client.decide.return_value = {
            "kind": "act",
            "say": "Deleting file.",
            "actions": [{"kind": "click", "x": 300, "y": 300, "label": "Delete permanently"}],
        }
        driver = _FakeDriver()
        agent = SkydiveAgent(client=client, capture=_FakeCapture(), driver=driver, confirm=lambda _r, _s: False)
        report = agent.run("Delete file")
        self.assertFalse(report.ok)
        self.assertEqual(report.status, "ask")
        self.assertEqual(driver.calls, [])

    def test_stuck_loop_stops_on_repeated_unchanged_batch(self) -> None:
        client = MagicMock()
        client.decide.return_value = {
            "kind": "act",
            "say": "Clicking button.",
            "actions": [{"kind": "click", "x": 100, "y": 100, "label": "Button"}],
        }
        agent = SkydiveAgent(client=client, capture=_FakeCapture(changing=False), driver=_FakeDriver(), max_steps=10)
        report = agent.run("Click broken button")
        self.assertEqual(report.status, "stopped")
        self.assertLessEqual(report.steps, 4)

    def test_exec_one_handles_null_coords_invalid_drag_and_scroll_signatures(self) -> None:
        client = MagicMock()
        client.decide.side_effect = [
            {"kind": "act", "say": "Scroll down", "actions": [{"kind": "scroll", "x": 500, "y": 500, "amount": 360}]},
            {"kind": "act", "say": "Scroll up", "actions": [{"kind": "scroll", "x": 500, "y": 500, "amount": -360}]},
            {"kind": "act", "say": "Bad coords", "actions": [
                {"kind": "click", "x": None, "y": None},
                {"kind": "drag", "x": 100, "y": 100, "x2": -1, "y2": -1},
                {"kind": "scroll", "x": 100, "y": 100, "amount": 0},
            ]},
            {"kind": "done", "say": "Finished.", "actions": []},
        ]
        driver = _FakeDriver()
        agent = SkydiveAgent(client=client, capture=_FakeCapture(changing=False), driver=driver, max_steps=10)
        report = agent.run("Test scrolls and invalid actions")
        self.assertTrue(report.ok)
        self.assertEqual(report.actions, 2)
        self.assertEqual(driver.calls, [("scroll", 500, 500, 360), ("scroll", 500, 500, -360)])

    def test_batch_updates_focus_hwnd_and_keeps_mouse_takeover_across_type(self) -> None:
        client = MagicMock()
        client.decide.side_effect = [
            {
                "kind": "act", "say": "Open and type",
                "actions": [
                    {"kind": "open", "text": "notepad", "label": "Open Notepad"},
                    {"kind": "type", "x": -1, "y": -1, "text": "hello", "label": "Type"},
                ],
            },
            {"kind": "done", "say": "Done.", "actions": []},
        ]
        driver = _FakeDriver()
        agent = SkydiveAgent(client=client, capture=_FakeCapture(), driver=driver)
        report = agent.run("Open notepad and type")
        self.assertTrue(report.ok)
        # After launch incremented hwnd from 42 to 43, focus_hwnd must target 43 (not stale 42)
        self.assertIn(("focus", 43), driver.calls)
        self.assertNotIn(("focus", 42), driver.calls)


class VoiceTests(unittest.TestCase):
    def test_silence_and_clicks_do_not_trigger_commands(self) -> None:
        quiet = np.zeros((voice.BLOCK_SAMPLES, 1), dtype=np.int16)
        with patch.object(voice, "_load_local_moonshine") as model:
            self.assertEqual(voice.transcribe_wav(voice.pcm16_to_wav(quiet.tobytes() * 20)), "")
            model.assert_not_called()
        received, began = MagicMock(), MagicMock()
        listener = voice.VoiceListener(received, on_speech_start=began, threshold=.01)
        listener._hands_free = True
        for frame in [quiet] * 10 + [quiet + 5000] + [quiet] * 10:
            listener._on_audio(frame, len(frame), None, None)
        received.assert_not_called()
        began.assert_not_called()
        self.assertFalse(listener._speaking)

    def test_moonshine_transcribes_and_failures_fall_back(self) -> None:
        speech = (np.sin(np.arange(voice.SAMPLE_RATE) / 8) * 8000).astype(np.int16)
        wav = voice.pcm16_to_wav(speech.tobytes())
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}), patch.object(voice, "_vad_session", None):
            with patch.object(voice, "_transcribe_moonshine", return_value="Open settings.") as moonshine, \
                    patch.object(voice, "_transcribe_windows_sapi") as sapi:
                self.assertEqual(voice.transcribe_wav(wav), "Open settings.")
                moonshine.assert_called_once()
                sapi.assert_not_called()
            with patch.object(voice, "_transcribe_moonshine", side_effect=OSError("moonshine.dll")), \
                    patch.object(voice, "_transcribe_windows_sapi", return_value="open settings") as sapi:
                self.assertEqual(voice.transcribe_wav(wav), "open settings")
                sapi.assert_called_once()

    def test_low_volume_speech_ends_after_eight_quiet_frames(self) -> None:
        done = threading.Event()
        listener = voice.VoiceListener(lambda wav: done.set())
        listener._hands_free = True
        quiet = np.zeros((voice.BLOCK_SAMPLES, 1), dtype=np.int16)
        with patch.object(voice, "_vad_session", None):
            for frame in [quiet] * 8 + [quiet + 340] * 9 + [quiet] * 7:
                listener._on_audio(frame, len(frame), None, None)
            self.assertTrue(listener._speaking)
            listener._on_audio(quiet, len(quiet), None, None)
        self.assertTrue(done.wait(1))
        self.assertFalse(listener._speaking)

    def test_ptt_shutdown_does_not_block_audio_callback(self) -> None:
        with patch.object(voice, "sd") as sd:
            listener = voice.VoiceListener(lambda wav: None)
            states = []
            sd.InputStream.return_value.stop.side_effect = lambda: states.append(listener._lock.locked())
            self.assertTrue(listener.start_ptt())
            loud = np.full((voice.BLOCK_SAMPLES, 1), 1000, dtype=np.int16)
            for _ in range(7):
                listener._on_audio(loud, len(loud), None, None)
            self.assertTrue(listener.stop_ptt().startswith(b"RIFF"))
            self.assertEqual(states, [False])
            sd.InputStream.return_value.start.side_effect = RuntimeError("Mic busy")
            with self.assertRaises(RuntimeError):
                listener.start_ptt()
            self.assertFalse(listener._ptt_active)

    def test_pcm16_to_wav_roundtrip(self) -> None:
        pcm = np.zeros(1600, dtype="<i2").tobytes()
        wav = voice.pcm16_to_wav(pcm)
        self.assertTrue(wav.startswith(b"RIFF"))
        import wave
        with wave.open(io.BytesIO(wav), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 16000))

    def test_hands_free_vad_triggers_barge_in_and_emits_utterance(self) -> None:
        emitted = []
        done = threading.Event()
        barged = []

        def on_utt(wav: bytes) -> None:
            emitted.append(wav)
            done.set()

        listener = voice.VoiceListener(on_utt, on_speech_start=lambda: barged.append(True), threshold=0.02, silence_s=0.064, min_speech_s=0.064)
        listener._hands_free = True
        quiet = np.zeros((voice.BLOCK_SAMPLES, 1), dtype=np.int16)
        loud = np.full((voice.BLOCK_SAMPLES, 1), 8000, dtype=np.int16)
        listener._on_audio(quiet, voice.BLOCK_SAMPLES, None, None)
        for _ in range(4):
            listener._on_audio(loud, voice.BLOCK_SAMPLES, None, None)
        for _ in range(3):
            listener._on_audio(quiet, voice.BLOCK_SAMPLES, None, None)
        self.assertTrue(done.wait(2.0))
        self.assertEqual(len(barged), 1)
        self.assertTrue(emitted[0].startswith(b"RIFF"))

    def test_speaker_calls_on_done_for_empty_text(self) -> None:
        called = []
        voice.Speaker().speak("   ", on_done=lambda: called.append(True))
        self.assertEqual(called, [True])

    def test_custom_provider_key_not_sent_to_openai_and_tts_falls_back_to_sapi(self) -> None:
        speech = (np.sin(np.arange(voice.SAMPLE_RATE) / 8) * 8000).astype(np.int16)
        wav = voice.pcm16_to_wav(speech.tobytes())
        custom_env = {"OPENAI_API_KEY": "sk-openrouter", "OPENDIVE_API_BASE_URL": "https://openrouter.ai/api/v1"}
        with (
            patch.dict(os.environ, custom_env, clear=False),
            patch.object(voice, "_vad_session", None),
            patch.object(voice, "_transcribe_moonshine", side_effect=OSError("missing")),
            patch.object(voice, "_transcribe_windows_sapi", return_value="local fallback") as sapi_stt,
            patch("opendive.voice.requests.post") as post,
        ):
            self.assertEqual(voice.transcribe_wav(wav), "local fallback")
            post.assert_not_called()
            sapi_stt.assert_called_once()

        # When OpenAI TTS returns 401 on an OpenAI key, Speaker must fall back to Windows SAPI
        sp = voice.Speaker()
        bad = MagicMock(status_code=401)
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "sk-openai", "OPENDIVE_API_BASE_URL": ""}, clear=False),
            patch.object(voice, "sd", MagicMock()),
            patch("opendive.voice.requests.post", return_value=bad),
            patch.object(sp, "_speak_sapi") as sapi_tts,
        ):
            sp._run(1, threading.Event(), "hello", None)
            sapi_tts.assert_called_once()

    def test_wav_decoder_handles_unsigned_8bit_and_24bit_pcm(self) -> None:
        # 8-bit unsigned silence is 128 -> 0.0
        arr8 = voice._decode_pcm_float32(bytes([128, 255, 0]), 1, 1)
        self.assertAlmostEqual(float(arr8[0]), 0.0, places=4)
        self.assertGreater(float(arr8[1]), 0.9)
        self.assertLess(float(arr8[2]), -0.9)
        # 24-bit signed zero and max positive
        arr24 = voice._decode_pcm_float32(b"\x00\x00\x00\xff\xff\x7f", 3, 1)
        self.assertAlmostEqual(float(arr24[0]), 0.0, places=4)
        self.assertGreater(float(arr24[1]), 0.99)


if __name__ == "__main__":
    unittest.main()
