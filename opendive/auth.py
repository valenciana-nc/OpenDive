"""ChatGPT/Codex subscription OAuth (PKCE) with keyring and ~/.codex/auth.json support."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import html
import json
import logging
import math
import os
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from ctypes import wintypes
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile

import keyring
import requests

log = logging.getLogger("opendive.auth")

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
AUTHORIZE_URL = "https://auth.openai.com/oauth/authorize"
TOKEN_URL = "https://auth.openai.com/oauth/token"
REDIRECT_HOST = "127.0.0.1"
REDIRECT_PORT = 1455
REDIRECT_PATH = "/auth/callback"
REDIRECT_URI = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}{REDIRECT_PATH}"
SCOPES = "openid profile email offline_access"
REFRESH_LEEWAY_SEC = 300
KEYRING_SERVICE = "Helper"
KEYRING_USER = "openai-codex"
CODEX_AUTH_PATH = Path.home() / ".codex" / "auth.json"
TOKEN_STORE_PATH = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".opendive")) / "OpenDive" / "auth.dpapi"

_lock = threading.RLock()


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _configure_dpapi() -> tuple:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_ptr = ctypes.POINTER(_DATA_BLOB)
    protect = crypt32.CryptProtectData
    protect.argtypes = [blob_ptr, wintypes.LPCWSTR, blob_ptr, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, blob_ptr]
    protect.restype = wintypes.BOOL
    unprotect = crypt32.CryptUnprotectData
    unprotect.argtypes = [blob_ptr, ctypes.POINTER(wintypes.LPWSTR), blob_ptr, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, blob_ptr]
    unprotect.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [wintypes.HLOCAL]
    local_free.restype = wintypes.HLOCAL
    return protect, unprotect, local_free


def _dpapi_protect(data: bytes) -> bytes:
    protect, _, local_free = _configure_dpapi()
    buf = ctypes.create_string_buffer(data, len(data))
    in_blob, out_blob = _DATA_BLOB(len(data), buf), _DATA_BLOB()
    if not protect(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        raise OSError("Windows DPAPI encryption failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            local_free(ctypes.cast(out_blob.pbData, wintypes.HLOCAL))


def _dpapi_unprotect(data: bytes) -> bytes:
    _, unprotect, local_free = _configure_dpapi()
    buf = ctypes.create_string_buffer(data, len(data))
    in_blob, out_blob = _DATA_BLOB(len(data), buf), _DATA_BLOB()
    if not unprotect(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        raise OSError("Windows DPAPI decryption failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            local_free(ctypes.cast(out_blob.pbData, wintypes.HLOCAL))


class AuthError(RuntimeError):
    pass


class NotSignedIn(AuthError):
    pass


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    id_token: str
    expires_at: float
    account_id: str | None = None
    borrowed: bool = False  # read from the Codex CLI's file, which only Codex may renew


def _decode_jwt(jwt: str) -> dict | None:
    try:
        _, payload, _ = jwt.split(".")
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return data if isinstance(data, dict) else None
    except (ValueError, json.JSONDecodeError):
        return None


def _account_id(id_token: str) -> str | None:
    claims = _decode_jwt(id_token) or {}
    auth_claim = claims.get("https://api.openai.com/auth")
    if isinstance(auth_claim, dict):
        val = auth_claim.get("chatgpt_account_id") or auth_claim.get("chatgpt_user_id")
        return val if isinstance(val, str) and val else None
    return None


def _signed_out_marker() -> Path:
    return TOKEN_STORE_PATH.with_name("signed_out")


def save_tokens(tokens: TokenSet) -> None:
    raw = json.dumps(asdict(tokens)).encode("utf-8")
    with _lock:
        try:
            _signed_out_marker().unlink(missing_ok=True)
        except OSError:
            pass
        if sys.platform == "win32":
            # Windows Credential Manager enforces a 2,560-byte blob cap, whereas OpenAI
            # JWT bundles are ~3.8 KB. Store encrypted with the current user's DPAPI key.
            encrypted = _dpapi_protect(raw)
            TOKEN_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=TOKEN_STORE_PATH.parent, delete=False, prefix="auth.", suffix=".tmp") as tmp:
                tmp.write(encrypted)
                tmp_path = Path(tmp.name)
            try:
                os.replace(tmp_path, TOKEN_STORE_PATH)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            return
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, raw.decode("utf-8"))


def load_tokens() -> TokenSet | None:
    if sys.platform == "win32" and TOKEN_STORE_PATH.exists():
        try:
            data = json.loads(_dpapi_unprotect(TOKEN_STORE_PATH.read_bytes()).decode("utf-8"))
            return TokenSet(**data)
        except Exception as exc:
            log.debug("DPAPI token unreadable: %s", exc)
    try:
        raw = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        if raw:
            return TokenSet(**json.loads(raw))
    except Exception as exc:
        log.debug("Keyring token unavailable: %s", exc)
    if _signed_out_marker().exists():
        return None
    return _load_codex_cli_tokens(CODEX_AUTH_PATH)


def _load_codex_cli_tokens(path: Path) -> TokenSet | None:
    if not path.exists():
        return None
    try:
        tokens = json.loads(path.read_text(encoding="utf-8")).get("tokens")
    except (OSError, ValueError):
        return None
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        return None
    access = str(tokens["access_token"])
    id_token = str(tokens.get("id_token") or "")
    exp = (_decode_jwt(access) or {}).get("exp")
    expires_at = float(exp) if isinstance(exp, (int, float)) else time.time() + 3600
    acct = tokens.get("account_id")
    if not isinstance(acct, str) or not acct:
        acct = _account_id(id_token)
    return TokenSet(access, str(tokens.get("refresh_token") or ""), id_token, expires_at, acct, borrowed=True)


def sign_out() -> None:
    with _lock:
        try:
            TOKEN_STORE_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
        except Exception:
            pass
        try:
            marker = _signed_out_marker()
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="ascii")
        except OSError:
            pass


def is_signed_in() -> bool:
    tokens = load_tokens()
    return tokens is not None and not (tokens.borrowed and tokens.expires_at <= time.time())


def account_email() -> str | None:
    tokens = load_tokens()
    claims = _decode_jwt(tokens.id_token) if tokens and tokens.id_token else None
    if isinstance(claims, dict):
        return claims.get("email") or claims.get("preferred_username")
    return None


def _post_token(data: dict[str, str], *, action: str, clear_on_auth_error: bool = False) -> TokenSet:
    try:
        resp = requests.post(TOKEN_URL, data=data, timeout=30)
    except requests.RequestException as exc:
        raise AuthError(f"{action} could not reach OpenAI auth: {exc}") from exc
    if resp.status_code != 200:
        if clear_on_auth_error and resp.status_code in {400, 401, 403}:
            sign_out()
            raise AuthError("Your ChatGPT sign-in expired. Please sign in again.")
        raise AuthError(f"{action} failed (HTTP {resp.status_code}).")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise AuthError(f"{action} returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise AuthError("Token response was not an object.")
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise AuthError("Token response missing access_token.")
    try:
        expires_in = float(payload.get("expires_in", 3600))
    except (TypeError, ValueError, OverflowError) as exc:
        raise AuthError("Invalid expires_in.") from exc
    if not math.isfinite(expires_in) or expires_in <= 0:
        raise AuthError("Invalid expires_in.")
    refresh = payload.get("refresh_token") if isinstance(payload.get("refresh_token"), str) else data.get("refresh_token", "")
    id_token = payload.get("id_token") if isinstance(payload.get("id_token"), str) else ""
    return TokenSet(access, refresh, id_token, time.time() + expires_in, _account_id(id_token) if id_token else None)


def get_credentials(*, force_refresh: bool = False) -> tuple[str, str | None]:
    tokens = load_tokens()
    if tokens is None:
        raise NotSignedIn("Not signed in. Right-click the orb or run `python main.py --login` to sign in with ChatGPT.")
    if not force_refresh and tokens.expires_at - time.time() >= (0 if tokens.borrowed else REFRESH_LEEWAY_SEC):
        return tokens.access_token, tokens.account_id
    if tokens.borrowed:
        # A refresh token works once. Spending Codex's would leave the Codex CLI with a dead one.
        raise NotSignedIn("Your Codex sign-in has expired. Sign in with ChatGPT in Settings, or run `codex` once to renew it.")
    with _lock:
        current = load_tokens() or tokens
        if not force_refresh and current.expires_at - time.time() >= REFRESH_LEEWAY_SEC:
            return current.access_token, current.account_id
        if not current.refresh_token:
            sign_out()
            raise AuthError("Your ChatGPT sign-in expired. Please sign in again.")
        refreshed = _post_token(
            {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": current.refresh_token, "scope": SCOPES},
            action="Token refresh",
            clear_on_auth_error=True,
        )
        # Standard OIDC refresh responses often omit id_token; preserve identity claims from current tokens.
        if not refreshed.id_token or refreshed.account_id is None:
            refreshed = TokenSet(
                access_token=refreshed.access_token,
                refresh_token=refreshed.refresh_token,
                id_token=refreshed.id_token or current.id_token,
                expires_at=refreshed.expires_at,
                account_id=refreshed.account_id or current.account_id,
            )
        save_tokens(refreshed)
        return refreshed.access_token, refreshed.account_id


def login(timeout: float = 180.0) -> TokenSet:
    verifier = secrets.token_urlsafe(64)[:128]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}
    cb_lock = threading.Lock()
    done = threading.Event()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != REDIRECT_PATH:
                self.send_response(404)
                self.end_headers()
                return
            params = dict(urllib.parse.parse_qsl(parsed.query))
            got_state = params.get("state", "")
            has_payload = bool(params.get("code") or params.get("error"))
            if not got_state or not secrets.compare_digest(got_state, state) or not has_payload:
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<h1>Invalid sign-in callback</h1><p>Please return to OpenDive and retry.</p>")
                return
            with cb_lock:
                if not done.is_set():
                    result.update(params)
                    done.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if "error" in params:
                msg = html.escape(str(params.get("error_description", params["error"])))
                body = f"<h1>Sign-in failed</h1><p>{msg}</p>"
            else:
                body = "<h1>Signed in to OpenDive</h1><p>You can close this tab.</p>"
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *_args):
            pass

    try:
        server = ThreadingHTTPServer((REDIRECT_HOST, REDIRECT_PORT), _Handler)
    except OSError as exc:
        raise AuthError(f"Port {REDIRECT_PORT} is busy; close any other sign-in window and retry.") from exc

    threading.Thread(target=server.serve_forever, name="opendive-oauth", daemon=True).start()
    try:
        url = f"{AUTHORIZE_URL}?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
            "scope": SCOPES, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "id_token_add_organizations": "true", "codex_cli_simplified_flow": "true",
        })
        if not webbrowser.open(url):
            raise AuthError("Could not open browser for ChatGPT sign-in.")
        if not done.wait(timeout):
            raise AuthError("Timed out waiting for browser sign-in.")
        with cb_lock:
            cb = dict(result)
        if "error" in cb:
            raise AuthError(f"OAuth error: {cb.get('error_description', cb['error'])}")
        if not secrets.compare_digest(cb.get("state", ""), state) or not cb.get("code"):
            raise AuthError("OAuth callback state/code mismatch.")
        tokens = _post_token(
            {"grant_type": "authorization_code", "client_id": CLIENT_ID, "code": cb["code"],
             "code_verifier": verifier, "redirect_uri": REDIRECT_URI},
            action="Token exchange",
        )
        save_tokens(tokens)
        return tokens
    finally:
        server.shutdown()
        server.server_close()
