"""Zero-latency inline safety policy for desktop action batches."""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from urllib.parse import urlsplit

COMMIT_WORDS = re.compile(
    r"\b(send|submit|purchase|buy|pay|delete|remove|erase|uninstall|publish|transfer|shutdown|install|format)\b",
    re.I,
)
TERMINALS = re.compile(r"\b(powershell|terminal|cmd\.exe|command prompt|bash|wsl)\b", re.I)
BENIGN_SEARCH = frozenset({"search", "search youtube", "search google", "submit search", "search button", "find"})
DANGEROUS_APPS = frozenset({
    "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "wt", "wt.exe",
    "bash", "bash.exe", "wsl", "wsl.exe", "wscript", "wscript.exe", "cscript", "cscript.exe",
    "mshta", "mshta.exe", "reg", "reg.exe", "regedit", "regedit.exe", "rundll32", "rundll32.exe",
    "schtasks", "schtasks.exe", "net", "net.exe", "sc", "sc.exe", "diskpart", "diskpart.exe",
    "format", "format.com", "shutdown", "shutdown.exe", "certutil", "certutil.exe",
    "bitsadmin", "bitsadmin.exe", "msiexec", "msiexec.exe",
})
DANGEROUS_EXTS = frozenset({".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".hta", ".scr", ".pif", ".reg", ".msi"})


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    return token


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
    elif TERMINALS.search(window_title):
        typed = str(action.get("text") or "")
        if "\n" in typed or "\r" in typed:
            return "Commits input inside a terminal window."
    if kind == "key":
        keys = {str(k).casefold() for k in (action.get("keys") or ())}
        if keys & {"enter", "return", "delete", "del"} and TERMINALS.search(window_title):
            return "Commits input inside a terminal window."
        if keys & {"delete", "del"}:
            return "Presses Delete on the current selection."
    if kind == "open":
        text = str(action.get("text") or "").strip()
        if text.startswith(("\\\\", "//")):
            return "Launches a network share path."
        try:
            parsed = urlsplit(text)
        except ValueError:
            return ""
        if parsed.scheme and parsed.scheme.casefold() not in {"http", "https", "ms-settings"}:
            return f"Launches a non-web protocol ({parsed.scheme}:)."
        if not parsed.scheme and text:
            try:
                argv = [_strip_quotes(t) for t in shlex.split(text, posix=False)]
            except ValueError:
                argv = [text.split()[0]]
            if argv:
                exe = Path(argv[0]).name.casefold()
                ext = Path(argv[0]).suffix.casefold()
                if exe in DANGEROUS_APPS or ext in DANGEROUS_EXTS:
                    return f"Launches a shell or system command ({argv[0]})."
    return ""


def check_batch(actions: list[dict], window_title: str = "") -> str:
    for action in actions:
        reason = check_action(action, window_title)
        if reason:
            return reason
    return ""
