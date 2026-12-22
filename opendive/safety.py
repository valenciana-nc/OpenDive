"""Zero-latency inline safety policy with configurable restriction levels for desktop action batches."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

LEVELS: tuple[str, ...] = ("restricted", "balanced", "trusted", "unrestricted")
DEFAULT_LEVEL = "trusted"
APPROVE_TASK = "task"

LEVEL_LABELS: dict[str, str] = {
    "restricted": "Restricted",
    "balanced": "Balanced",
    "trusted": "Trusted",
    "unrestricted": "Unrestricted",
}

LEVEL_DESCRIPTIONS: dict[str, str] = {
    "restricted": (
        "Blocks shells, terminals, scripts, non-web protocols, and system tools. "
        "Asks for approval before every click, key press, typed input, or app launch."
    ),
    "balanced": (
        "Normal browsing, clicking, and typing run automatically. Asks before sending messages, "
        "spending money, deleting, pressing Delete, pressing Enter in terminals or editors, or launching risky apps."
    ),
    "trusted": (
        "Routine UI, editor, Delete key, and non-destructive terminal work run automatically. "
        "Still asks before high-impact actions: sending messages, payments, deleting, destructive commands, "
        "or launching shells and system tools."
    ),
    "unrestricted": (
        "Skips all confirmation dialogs so OpenDive runs hands-free. "
        "Esc, moving your mouse, step and time caps, and OS security boundaries still stay active."
    ),
}

_PROMPT_GUIDANCE: dict[str, str] = {
    "restricted": (
        "Safety level is RESTRICTED: shells, terminals, scripts, non-web protocols, and system/admin tools are blocked "
        "— do not attempt them. Every mouse, keyboard, and open action requires user confirmation."
    ),
    "balanced": (
        "Safety level is BALANCED: set confirm=true on destructive/consequential actions (send, pay, delete, install). "
        "Terminal/editor Enter, Delete key, messaging Enter, and non-plain launches also ask for confirmation."
    ),
    "trusted": (
        "Safety level is TRUSTED: routine UI, editor, and non-destructive terminal actions run automatically. "
        "Set confirm=true on high-impact actions (send messages/posts, pay/buy, delete/format/uninstall, system changes)."
    ),
    "unrestricted": (
        "Safety level is UNRESTRICTED: confirmation dialogs are turned off. "
        "Act carefully and use kind='ask' whenever the user's intent is ambiguous."
    ),
}


@dataclass(frozen=True)
class Decision:
    """Result of evaluating one action against the active safety level."""

    verdict: str  # "allow" | "confirm" | "block"
    reason: str = ""

    @property
    def blocked(self) -> bool:
        return self.verdict == "block"

    @property
    def needs_confirm(self) -> bool:
        return self.verdict == "confirm"


def normalize_level(value: str | None) -> str:
    """Return a valid safety level name, defaulting to DEFAULT_LEVEL ('trusted')."""
    raw = (value or "").strip().casefold()
    return raw if raw in LEVELS else DEFAULT_LEVEL


def prompt_guidance(level: str | None = None) -> str:
    """Short safety-level summary included in the model prompt so it knows what is restricted."""
    return _PROMPT_GUIDANCE[normalize_level(level)]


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
# Destructive shell/database commands caught inside terminals even in Trusted mode.
DESTRUCTIVE_TERMINAL = re.compile(
    r"(?:"
    r"\b(?:remove-item|clear-content|clear-recyclebin|format-volume|diskpart|bcdedit|vssadmin|"
    r"stop-computer|restart-computer|shutdown)\b"
    r"|"
    r"(?:^|[;&|\r\n]\s*|\b(?:cmd|powershell|pwsh|bash|sh)\s+(?:/c|-c|-command)\s+[\"']?)"
    r"(?:sudo\s+|&\s*)?"
    r"(?:"
    r"rm|del|erase|rmdir|rd|format|cipher|icacls|cacls|takeown|reboot|taskkill|stop-process|"
    r"reg\s+delete|sc\s+delete|net\s+(?:user|localgroup)|"
    r"(?:winget|choco|scoop|pip|npm|uv)\s+uninstall|"
    r"git\s+(?:reset\s+--hard|push\s+[^\r\n]*(?:-f|--force)\b|clean\s+-[a-z]*f)|"
    r"drop\s+(?:table|database|schema)|truncate\s+table"
    r")\b"
    r")",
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


def evaluate_launch(command: str, *, level: str = DEFAULT_LEVEL) -> Decision:
    """Evaluate an `open` target under the active safety level."""
    lvl = normalize_level(level)
    if lvl == "unrestricted":
        return Decision("allow")
    text = command.strip()
    if not text:
        return Decision("allow")
    hard = "block" if lvl == "restricted" else "confirm"
    if text.startswith(("\\\\", "//")):
        return Decision(hard, "Launches a network share path.")
    try:
        scheme = urlsplit(text).scheme
    except ValueError:
        return Decision(hard, "Opens an address that cannot be read.")
    if scheme:
        if scheme.casefold() in {"http", "https", "ms-settings"}:
            if lvl == "restricted":
                return Decision("confirm", f"Opens {text[:120]}.")
            return Decision("allow")
        return Decision(hard, f"Launches a non-web protocol ({scheme}:).")
    try:
        argv = [_strip_quotes(t) for t in shlex.split(text, posix=False)]
    except ValueError:
        argv = text.split()
    program = argv[0]
    if _program_names(program) & DANGEROUS_APPS or PureWindowsPath(program).suffix.casefold() in DANGEROUS_EXTS:
        return Decision(hard, f"Launches a shell or system command ({program}).")
    if not all(_is_plain_argument(arg) for arg in argv[1:]):
        if lvl in {"restricted", "balanced"}:
            return Decision("confirm", f"Launches a program with extra options ({text[:200]}).")
        return Decision("allow")
    if lvl == "restricted":
        return Decision("confirm", f"Opens {program}.")
    return Decision("allow")


def check_launch(command: str, *, level: str = DEFAULT_LEVEL) -> str:
    """Return a reason when a launch needs approval or is blocked, or '' when allowed."""
    return evaluate_launch(command, level=level).reason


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


def follow_terminal(action: dict, typed: str | None) -> str | None:
    """Track command text typed before pressing Enter in a terminal or editor."""
    kind = action.get("kind")
    if kind == "type":
        if _submits(action):
            return None
        text = str(action.get("text") or "")
        return text if action.get("clear_first") else (typed or "") + text
    if kind == "key":
        keys = _keys(action)
        if _submits(action) or keys & {"esc", "escape"} or keys == {"ctrl", "c"}:
            return None
        if keys <= {"backspace", "bs"} and typed:
            return typed[:-1]
        return typed
    if kind in {"wait", "scroll"}:
        return typed
    return None


def _evaluate_launcher(typed: str, *, level: str = DEFAULT_LEVEL) -> Decision:
    lvl = normalize_level(level)
    if lvl == "unrestricted":
        return Decision("allow")
    text = typed.strip()
    hard = "block" if lvl == "restricted" else "confirm"
    if _UNREADABLE in text:
        return Decision(hard, "Runs a command from the Run box or Windows search.")
    if TERMINALS.search(text) or re.search(r"\bregistry\b", text, re.I):
        return Decision(hard, f"Launches a shell or system command ({text[:200]}).")
    return evaluate_launch(text, level=lvl)


def evaluate_action(
    action: dict,
    window_title: str = "",
    process: str = "",
    window_class: str = "",
    *,
    typed: str | None = None,
    terminal_typed: str | None = None,
    level: str = DEFAULT_LEVEL,
) -> Decision:
    """Evaluate a single action against the active safety level.

    typed is what follow_launcher() has seen typed into the Run box or Windows search.
    terminal_typed is what follow_terminal() has seen typed in the current terminal/editor.
    """
    lvl = normalize_level(level)
    if lvl == "unrestricted":
        return Decision("allow")

    kind = action.get("kind", "")
    label = str(action.get("label") or "")
    keys = _keys(action) if kind == "key" else set()
    submits = _submits(action)
    place = command_place(window_title, process, window_class)

    # 1. Hard blocks in Restricted mode take priority over confirmations.
    if lvl == "restricted":
        if kind == "open":
            launch_dec = evaluate_launch(str(action.get("text") or ""), level=lvl)
            if launch_dec.blocked:
                return launch_dec
        if kind == "key" and keys & _WIN_KEYS and "x" in keys:
            return Decision("block", "Opens the Windows system menu.")
        if submits:
            if typed is not None:
                text = str(action.get("text") or "") if kind == "type" else ""
                launcher_dec = _evaluate_launcher(text if action.get("clear_first") else typed + text, level=lvl)
                if launcher_dec.blocked:
                    return launcher_dec
            elif place in {"a terminal window", "a Windows dialog or the Run box"}:
                return Decision("block", f"Commits input inside {place}.")
        elif kind == "type" and place == "a terminal window":
            return Decision("block", "Types inside a terminal window.")

    # 2. Confirmation rules shared across restricted, balanced, and trusted.
    if action.get("confirm"):
        return Decision("confirm", f"Action requested confirmation: {label or kind}")

    # Typing alone commits nothing, and opening, scrolling and waiting have no button to press.
    if submits if kind == "type" else kind not in {"open", "scroll", "wait"}:
        commits = {m.group().casefold() for m in COMMIT_WORDS.finditer(label)}
        if commits and not (commits == {"submit"} and label.strip().casefold() in BENIGN_SEARCH):
            return Decision("confirm", f"May send, publish, spend, install, or delete ({label}).")

    if submits:
        if typed is not None:
            text = str(action.get("text") or "") if kind == "type" else ""
            launcher_dec = _evaluate_launcher(text if action.get("clear_first") else typed + text, level=lvl)
            if launcher_dec.verdict != "allow":
                return launcher_dec
        else:
            if place == "a terminal window":
                if lvl == "balanced":
                    return Decision("confirm", f"Commits input inside {place}.")
                if lvl == "trusted":
                    text = str(action.get("text") or "") if kind == "type" else ""
                    cmd = text if action.get("clear_first") else (terminal_typed or "") + text
                    if DESTRUCTIVE_TERMINAL.search(cmd):
                        return Decision("confirm", "Runs a destructive command inside a terminal window.")
            elif place == "an editor that has a terminal":
                if lvl == "balanced":
                    return Decision("confirm", f"Commits input inside {place}.")
                if lvl == "trusted":
                    text = str(action.get("text") or "") if kind == "type" else ""
                    cmd = text if action.get("clear_first") else (terminal_typed or "") + text
                    if DESTRUCTIVE_TERMINAL.search(cmd):
                        return Decision("confirm", "Runs a destructive command inside an editor terminal.")
            elif place == "a Windows dialog or the Run box":
                return Decision("confirm", f"Commits input inside {place}.")
            elif process in SEARCH_PROCESSES and lvl == "balanced":
                return Decision("confirm", "Commits input inside Windows search.")
            if process in MESSAGING_PROCESSES or MESSAGING_TITLES.search(window_title):
                return Decision("confirm", "May send a message.")

    if kind == "key":
        if keys & _WIN_KEYS and "x" in keys:
            return Decision("confirm", "Opens the Windows system menu.")
        if keys & {"delete", "del"} and lvl in {"restricted", "balanced"}:
            return Decision("confirm", "Presses Delete on the current selection.")

    if kind == "open":
        return evaluate_launch(str(action.get("text") or ""), level=lvl)

    # 3. Restricted mode confirms every remaining mutating action (only scroll and wait run freely).
    if lvl == "restricted" and kind not in {"scroll", "wait"}:
        return Decision("confirm", f"Restricted mode requires approval ({describe(action)}).")

    return Decision("allow")


def check_action(
    action: dict,
    window_title: str = "",
    process: str = "",
    window_class: str = "",
    *,
    typed: str | None = None,
    terminal_typed: str | None = None,
    level: str = DEFAULT_LEVEL,
) -> str:
    """Return a user-facing reason if risky or blocked, or '' if safe to run immediately."""
    return evaluate_action(
        action, window_title, process, window_class, typed=typed, terminal_typed=terminal_typed, level=level,
    ).reason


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


def batch_decisions(
    actions: list[dict],
    window_title: str = "",
    process: str = "",
    window_class: str = "",
    *,
    typed: str | None = None,
    terminal_typed: str | None = None,
    level: str = DEFAULT_LEVEL,
) -> list[Decision]:
    """One Decision per action in the batch."""
    decisions: list[Decision] = []
    for action in actions:
        decisions.append(
            evaluate_action(
                action, window_title, process, window_class, typed=typed, terminal_typed=terminal_typed, level=level,
            )
        )
        typed = follow_launcher(action, typed)
        terminal_typed = follow_terminal(action, terminal_typed)
    return decisions


def batch_reasons(
    actions: list[dict],
    window_title: str = "",
    process: str = "",
    window_class: str = "",
    *,
    typed: str | None = None,
    terminal_typed: str | None = None,
    level: str = DEFAULT_LEVEL,
) -> list[str]:
    """One entry per action: why it needs approval or is blocked, or ''."""
    return [
        d.reason
        for d in batch_decisions(
            actions, window_title, process, window_class, typed=typed, terminal_typed=terminal_typed, level=level,
        )
    ]


def check_batch(
    actions: list[dict],
    window_title: str = "",
    process: str = "",
    window_class: str = "",
    *,
    typed: str | None = None,
    terminal_typed: str | None = None,
    level: str = DEFAULT_LEVEL,
) -> str:
    """Every distinct reason in the batch, one per line, or '' when nothing needs approval."""
    return "\n".join(
        dict.fromkeys(
            filter(
                None,
                batch_reasons(
                    actions, window_title, process, window_class,
                    typed=typed, terminal_typed=terminal_typed, level=level,
                ),
            )
        )
    )
