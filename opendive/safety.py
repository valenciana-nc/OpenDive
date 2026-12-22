"""Zero-latency inline safety policy for desktop action batches."""
from __future__ import annotations

import re
import shlex
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

COMMIT_WORDS = re.compile(
    r"\b(send|submit|purchase|buy|pay|delete|remove|erase|uninstall|publish|transfer|shutdown|install|format)\b",
    re.I,
)
TERMINALS = re.compile(r"\b(powershell|terminal|cmd\.exe|command prompt|bash|wsl)\b", re.I)
BENIGN_SEARCH = frozenset({"search", "search youtube", "search google", "submit search", "search button", "find"})
# Names without .exe/.com. Anything that can run code, change the system or fetch files by itself.
DANGEROUS_APPS = frozenset({
    # Shells, terminals and script hosts
    "cmd", "command", "powershell", "powershell_ise", "pwsh", "wt", "windowsterminal", "conhost", "openconsole",
    "bash", "sh", "git-bash", "mintty", "wsl", "ubuntu", "debian", "wscript", "cscript", "mshta", "start",
    # Interpreters and build tools
    "python", "pythonw", "py", "pyw", "node", "deno", "bun", "ruby", "perl", "php", "java", "javaw", "dotnet",
    "msbuild", "csc", "installutil", "regasm", "regsvcs",
    # Package managers, downloads and remote access
    "winget", "choco", "scoop", "npm", "npx", "pip", "uv", "uvx", "msiexec", "curl", "wget", "certutil", "bitsadmin",
    "ssh", "scp", "sftp", "ftp", "tftp", "telnet", "git", "gh", "mstsc", "psexec", "runas",
    # System administration and indirect launchers
    "reg", "regedit", "regsvr32", "rundll32", "schtasks", "at", "net", "net1", "netsh", "sc", "wmic", "taskkill",
    "diskpart", "format", "shutdown", "bcdedit", "vssadmin", "cipher", "icacls", "cacls", "takeown", "attrib",
    "robocopy", "xcopy", "forfiles", "pcalua", "cmstp", "odbcconf", "hh", "mmc", "control",
})
DANGEROUS_EXTS = frozenset({".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".hta", ".scr", ".pif", ".reg", ".msi"})


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    return token


def _program_names(token: str) -> set[str]:
    """Every name in a program token, lower case and without .exe or .com."""
    names = set()
    for part in PureWindowsPath(token).parts:
        name = part.casefold().rstrip(". ")
        names.add(name.removesuffix(".exe").removesuffix(".com"))
    return names


def _is_plain_argument(arg: str) -> bool:
    """A word of an app name ("visual studio code") or a web address. Options, paths and code are not plain."""
    return arg.isalnum() or arg.casefold().startswith(("https://", "http://"))


def check_launch(command: str) -> str:
    """Return a confirmation reason unless this only opens a web page, a settings page or an ordinary app."""
    text = command.strip()
    if not text:
        return ""
    if text.startswith(("\\\\", "//")):
        return "Launches a network share path."
    try:
        scheme = urlsplit(text).scheme
    except ValueError:
        return "Opens an address that cannot be read."
    if scheme:
        return "" if scheme.casefold() in {"http", "https", "ms-settings"} else f"Launches a non-web protocol ({scheme}:)."
    try:
        argv = [_strip_quotes(t) for t in shlex.split(text, posix=False)]
    except ValueError:
        argv = text.split()
    program = argv[0]
    if _program_names(program) & DANGEROUS_APPS or PureWindowsPath(program).suffix.casefold() in DANGEROUS_EXTS:
        return f"Launches a shell or system command ({program})."
    if not all(_is_plain_argument(arg) for arg in argv[1:]):
        return f"Launches a program with extra options ({text[:200]})."
    return ""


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
        return check_launch(str(action.get("text") or ""))
    return ""


def check_batch(actions: list[dict], window_title: str = "") -> str:
    for action in actions:
        reason = check_action(action, window_title)
        if reason:
            return reason
    return ""
