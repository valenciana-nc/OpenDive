"""One regression test (or more) per bug from the December 2026 audit."""
from __future__ import annotations

import pytest

from opendive import safety


@pytest.mark.parametrize("command", [
    'python -c "import os"', "node -e 1", "regsvr32 /s x.dll", "conhost cmd /c dir", "forfiles /c calc", "powershell_ise",
    "curl -o a.exe http://x", "taskkill /im x", "winget install x", "ssh host", "CMD.EXE", "cmd/c calc", "powershell.",
    "chrome --load-extension=C:/x", "notepad C:/secret.txt", "http://[broken",
])
def test_01_programs_that_can_run_code_need_approval(command):
    assert safety.check_action({"kind": "open", "text": command, "label": "Open calculator"})


@pytest.mark.parametrize("command", [
    "notepad", "calc", "Spotify", "chrome https://example.com/?a=1&b=2", "visual studio code", "https://example.com",
    "ms-settings:display",
])
def test_01_ordinary_apps_and_pages_still_open_directly(command):
    assert safety.check_action({"kind": "open", "text": command}) == ""
