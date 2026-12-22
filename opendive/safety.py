"""Zero-latency inline safety policy for desktop action batches."""
from __future__ import annotations

import re
import shlex
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

COMMIT_WORDS = re.compile(
    r"\b(?:"
    # Messages and posts
    r"send(?:s|ing)?|submit(?:s|ting)?|(?:re)?post(?:s|ing)?|publish(?:es|ing)?|tweet(?:s|ing)?|shar(?:e|es|ing)|reply(?:ing)?|"
    # Money and agreements
    r"purchas(?:e|es|ing)|buy(?:s|ing)?|pay(?:s|ing|ments?)?|(?:re)?order(?:s|ing)?|check(?:ing)?[ -]?out|donat(?:e|ing|ion)|"
    r"(?:un)?subscrib(?:e|ing)|transfer(?:s|ring)?|withdraw(?:s|ing|al)?|wir(?:e|ing)|accept(?:s|ing)?|agree(?:ing)?|"
    r"approv(?:e|ing)|authori[sz](?:e|ing)|confirm(?:s|ing)?|sign(?:ing)?(?![ -](?:in|up|out|on)\b)|"
    # Data and system
    r"delet(?:e|es|ing)|remov(?:e|es|ing)|eras(?:e|ing)|empty(?:ing)?|wip(?:e|ing)|discard(?:s|ing)?|reset(?:s|ting)?|"
    r"(?:un)?install(?:s|ing)?|format(?:ting)?|shut(?:ting)?[ -]?down|restart(?:s|ing)?|reboot(?:ing)?"
    r")\b",
    re.I,
)
# Enter sends the message in these programs and sites.
MESSAGING_PROCESSES = frozenset({
    "slack.exe", "discord.exe", "ms-teams.exe", "teams.exe", "whatsapp.exe", "whatsapp.root.exe", "telegram.exe",
    "signal.exe", "zoom.exe", "skype.exe", "messenger.exe", "outlook.exe", "olk.exe", "thunderbird.exe",
})
MESSAGING_TITLES = re.compile(
    r"\b(slack|discord|whatsapp|messenger|telegram|microsoft teams|google chat|gmail|outlook|linkedin|instagram)\b", re.I)
TERMINALS = re.compile(r"\b(powershell|pwsh|terminal|cmd|cmd\.exe|command prompt|bash|wsl)\b", re.I)
TERMINAL_PROCESSES = frozenset({
    "windowsterminal.exe", "openconsole.exe", "conhost.exe", "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe",
    "wsl.exe", "wslhost.exe", "ubuntu.exe", "debian.exe", "bash.exe", "mintty.exe", "alacritty.exe", "wezterm-gui.exe",
    "hyper.exe", "tabby.exe", "warp.exe", "putty.exe", "kitty.exe", "conemu.exe", "conemu64.exe", "mobaxterm.exe",
    "securecrt.exe", "termius.exe", "python.exe", "node.exe",
})
# These have a terminal inside the same window, so Enter may run a command.
EDITOR_PROCESSES = frozenset({
    "code.exe", "code - insiders.exe", "vscodium.exe", "cursor.exe", "windsurf.exe", "zed.exe", "devenv.exe",
    "idea64.exe", "pycharm64.exe", "webstorm64.exe", "clion64.exe", "goland64.exe", "rider64.exe", "phpstorm64.exe",
    "rubymine64.exe", "studio64.exe", "fleet.exe",
})
SEARCH_PROCESSES = frozenset({"searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe", "powertoys.powerlauncher.exe"})
_WIN_KEYS = frozenset({"win", "meta", "super", "cmd", "rwin"})
_ENTER_KEYS = frozenset({"enter", "return"})
_UNREADABLE = "\x00"  # Something other than plain typing changed the launcher text.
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


def _keys(action: dict) -> set[str]:
    return {str(k).strip().casefold() for k in (action.get("keys") or ())}


def _submits(action: dict) -> bool:
    """True when the action presses Enter, by key, by its Ctrl equivalents or inside typed text."""
    if action.get("kind") == "type":
        text = str(action.get("text") or "")
        return "\n" in text or "\r" in text
    keys = _keys(action)
    return action.get("kind") == "key" and bool(keys & _ENTER_KEYS or keys in ({"ctrl", "m"}, {"ctrl", "j"}))


def command_place(title: str, process: str = "", window_class: str = "") -> str:
    """Name the place where Enter runs commands, judged by program first and title second."""
    if process in TERMINAL_PROCESSES or window_class in {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}:
        return "a terminal window"
    if process in EDITOR_PROCESSES:
        return "an editor that has a terminal"
    if process == "explorer.exe" and window_class == "#32770":
        return "a Windows dialog or the Run box"
    # Without a known program (or in remote and unusual terminals) the title is the only hint.
    return "a terminal window" if TERMINALS.search(title) else ""


def follow_launcher(action: dict, typed: str | None) -> str | None:
    """Track text typed into the Run box or Windows search. None means no launcher is open."""
    kind, keys = action.get("kind"), _keys(action)
    if kind == "key":
        win = keys & _WIN_KEYS
        if (win and keys - win <= {"r", "s", "q"}) or keys in ({"ctrl", "esc"}, {"ctrl", "escape"}):
            return ""
        if typed is None or _submits(action) or keys & {"esc", "escape"}:
            return None
        return _UNREADABLE
    if typed is None or kind in {"wait", "scroll"}:
        return typed
    if kind == "type" and not _submits(action):
        text = str(action.get("text") or "")
        return text if action.get("clear_first") else typed + text
    return None


def _check_launcher(typed: str) -> str:
    text = typed.strip()
    if _UNREADABLE in text:
        return "Runs a command from the Run box or Windows search."
    if TERMINALS.search(text) or re.search(r"\bregistry\b", text, re.I):
        return f"Launches a shell or system command ({text[:200]})."
    return check_launch(text)


def check_action(
    action: dict, window_title: str = "", process: str = "", window_class: str = "", *, typed: str | None = None,
) -> str:
    """Return a user-facing confirmation reason if risky, or '' if safe to run immediately.

    typed is what follow_launcher() has seen typed into the Run box or Windows search.
    """
    kind = action.get("kind", "")
    label = str(action.get("label") or "")
    if action.get("confirm"):
        return f"Action requested confirmation: {label or kind}"
    # Typing alone commits nothing, and opening, scrolling and waiting have no button to press.
    if _submits(action) if kind == "type" else kind not in {"open", "scroll", "wait"}:
        commits = {m.group().casefold() for m in COMMIT_WORDS.finditer(label)}
        if commits and not (commits == {"submit"} and label.strip().casefold() in BENIGN_SEARCH):
            return f"May send, publish, spend, install, or delete ({label})."
    if _submits(action):
        if typed is not None:
            text = str(action.get("text") or "") if kind == "type" else ""
            reason = _check_launcher(text if action.get("clear_first") else typed + text)
            if reason:
                return reason
        else:
            place = command_place(window_title, process, window_class)
            if not place and process in SEARCH_PROCESSES:
                place = "Windows search"
            if place:
                return f"Commits input inside {place}."
            if process in MESSAGING_PROCESSES or MESSAGING_TITLES.search(window_title):
                return "May send a message."
    if kind == "key":
        keys = _keys(action)
        if keys & _WIN_KEYS and "x" in keys:
            return "Opens the Windows system menu."
        if keys & {"delete", "del"}:
            return "Presses Delete on the current selection."
    if kind == "open":
        return check_launch(str(action.get("text") or ""))
    return ""


def _visible(text: str, limit: int = 600) -> str:
    """Untrusted text made safe to read: line breaks and hidden characters show, and cuts are announced."""
    clean = "".join("\u23ce" if ch == "\n" else ch if ch.isprintable() else "\u00b7" for ch in text.replace("\r\n", "\n"))
    if len(clean) <= limit:
        return clean
    return f"{clean[:limit - 100]} [{len(clean) - limit} more characters] {clean[-100:]}"


def describe(action: dict) -> str:
    """Say what the action really does. The model's own label is quoted as its claim, never as the fact."""
    kind = str(action.get("kind") or "")
    label = _visible(str(action.get("label") or "").strip(), 200)
    if kind == "type":
        real = f'Type "{_visible(str(action.get("text") or ""))}"'
    elif kind == "key":
        real = "Press " + _visible("+".join(str(k).strip().title() for k in (action.get("keys") or ())), 80)
    elif kind == "open":
        real = f'Open "{_visible(str(action.get("text") or ""))}"'
    elif kind == "scroll":
        real = "Scroll"
    elif kind == "wait":
        real = "Wait"
    else:
        real = {"click": "Click", "double_click": "Double-click", "right_click": "Right-click", "drag": "Drag"}.get(kind, kind)
    return real + (f' - the AI calls this "{label}"' if label else "")


def describe_batch(actions: list[dict], window_title: str = "", process: str = "") -> str:
    where = _visible(window_title, 120) + (f" ({process})" if process else "")
    lines = [f"{i}. {describe(a)}" for i, a in enumerate(actions, 1)] if len(actions) > 1 else [describe(a) for a in actions]
    return "\n".join(([f"In: {where}"] if where.strip() else []) + lines)


def batch_reasons(
    actions: list[dict], window_title: str = "", process: str = "", window_class: str = "", *, typed: str | None = None,
) -> list[str]:
    """One entry per action: why it needs approval, or ''."""
    reasons = []
    for action in actions:
        reasons.append(check_action(action, window_title, process, window_class, typed=typed))
        typed = follow_launcher(action, typed)
    return reasons


def check_batch(
    actions: list[dict], window_title: str = "", process: str = "", window_class: str = "", *, typed: str | None = None,
) -> str:
    """Every distinct reason in the batch, one per line, or '' when nothing needs approval."""
    return "\n".join(dict.fromkeys(filter(None, batch_reasons(actions, window_title, process, window_class, typed=typed))))
