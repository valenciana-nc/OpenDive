"""Zero-latency inline safety policy for desktop action batches."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

COMMIT_WORDS = re.compile(
    r"\b(send|submit|purchase|buy|pay|delete|remove|erase|uninstall|publish|transfer|shutdown|install|format)\b",
    re.I,
)
TERMINALS = re.compile(r"\b(powershell|terminal|cmd\.exe|command prompt|bash|wsl)\b", re.I)
BENIGN_SEARCH = frozenset({"search", "search youtube", "search google", "submit search", "search button", "find"})


def check_action(action: dict, window_title: str = "") -> str:
    """Return a user-facing confirmation reason if risky, or '' if safe to run immediately."""
    kind = action.get("kind", "")
    label = str(action.get("label") or "")
    if action.get("confirm"):
        return f"Action requested confirmation: {label or kind}"
    if kind != "type":
        commits = {m.group().casefold() for m in COMMIT_WORDS.finditer(label)}
        if commits and not (commits == {"submit"} and label.strip().casefold() in BENIGN_SEARCH):
            return f"May send, publish, spend, install, or delete ({label or kind})."
    if kind == "key":
        keys = {str(k).casefold() for k in (action.get("keys") or ())}
        if keys & {"enter", "return", "delete", "del"} and TERMINALS.search(window_title):
            return "Commits input inside a terminal window."
        if keys & {"delete", "del"}:
            return "Presses Delete on the current selection."
    if kind == "open":
        text = str(action.get("text") or "").strip()
        try:
            parsed = urlsplit(text)
        except ValueError:
            return ""
        if parsed.scheme and parsed.scheme.casefold() not in {"http", "https", "ms-settings"}:
            return f"Launches a non-web protocol ({parsed.scheme}:)."
    return ""


def check_batch(actions: list[dict], window_title: str = "") -> str:
    for action in actions:
        reason = check_action(action, window_title)
        if reason:
            return reason
    return ""
