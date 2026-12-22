<p align="center">
  <img src="assets/readme/desktop-orb.gif" alt="OpenDive desktop orb with its OpenDive listening button" width="240" height="192">
</p>

# OpenDive

Talk to your Windows desktop or type a request. OpenDive is just a floating orb: hold it to speak, click it to type, or use the **OpenDive** button beneath it to toggle hands-free listening. Right-click it for **Settings**.

## Install on Windows 10 or 11 (x64)

**[Download OpenDiveSetup-x64.exe](https://github.com/valenciana-nc/OpenDive/releases/latest/download/OpenDiveSetup-x64.exe)** · [Release notes and SHA-256](https://github.com/valenciana-nc/OpenDive/releases/latest)

1. Run the installer. It installs OpenDive for your Windows account and offers a desktop shortcut. This build is unsigned, so Windows may show a publisher warning.
2. Choose **Launch OpenDive** at the end of setup, or open **OpenDive** from the Start menu.
3. Hold the orb, say **“Open my YouTube”**, and release. This shortcut needs no account or API key. For screen-aware tasks, right-click the orb, choose **Settings…** and sign in with ChatGPT or add an OpenAI-compatible API key.

The installer includes Python, the app dependencies and the English speech model. Local English transcription works offline from the first launch. Websites and remote model requests still need a connection.

To update, quit OpenDive from the orb menu and run the latest installer. To uninstall, open **Settings → Apps** and select **OpenDive**.

## How it works

- **Local shortcuts** open supported websites such as YouTube directly in your default browser.
- **Screen-aware tasks** send your request, a screenshot, the active window title and recent conversation context to the selected model. The agent can then use the mouse and keyboard or open an app. Press **Esc** to stop it.
- **Voice input** supports local English transcription, Windows dictation and optional cloud transcription. Hands-free listening and spoken replies are off by default.

OpenDive can act on your desktop. Review [the privacy and safety notes](SECURITY.md) before using it with sensitive information.

## Voice and providers

The installer build verifies the Python 3.12.10 archive from NuGet, the eight [Moonshine v2 Medium](https://github.com/moonshine-ai/moonshine) model files and the [Silero](https://github.com/snakers4/silero-vad) speech detection model against pinned SHA-256 checksums. The app transcribes with Moonshine on the CPU. To repair missing files, quit OpenDive and run the installer again.

The default English model recognizes phrases such as “Open my YT”. YouTube Music, Google, Gmail, Google Maps, Google Drive, GitHub and ChatGPT also have local launch shortcuts. More complex requests use your configured provider. OpenDive can also use existing Codex credentials. Model availability depends on your account.

## Controls

- **Hold the orb** to speak. Turn on **Hands-free** to listen continuously.
- **Click the orb** (or tap `Ctrl+Shift+Space`) to type a command.
- **Move your mouse** or press **`Esc`** at any time to immediately take back control.
- **Right-click the orb** to open **Settings…**, toggle hands-free voice, mute, switch dark mode, hide the orb or quit. The tray icon can bring a hidden orb back.

## Settings

The Settings popup is the only window OpenDive has. It has four sections:

- **Provider**: sign in with ChatGPT, connect a **Local model** (Ollama, LM Studio, or llama.cpp with built-in model detection and no API key required), or save an OpenAI-compatible API key, base URL and model (OpenAI, OpenRouter, xAI, Gemini).
- **Appearance**: light or dark theme, and the orb color (purple, blue, teal, green, pink or orange).
- **Voice**: start hands-free listening at launch, speak replies aloud, and interrupt spoken replies by talking (with headphones).
- **Safety**: choose a restriction level — **Restricted** (blocks shells, terminals, scripts, and system tools; confirms every mutating action), **Balanced** (confirms commits, Delete, terminal/editor Enter, and risky launches), **Trusted** *(default)* (runs routine UI, editor, Delete key, and non-destructive terminal work automatically while still confirming high-impact actions like messages, payments, deletes, destructive commands, and system tools), or **Unrestricted** (skips confirmation dialogs after an explicit opt-in warning, with a session-only reset option and a visible indicator on the orb). Confirmation dialogs also offer **Allow for this task** to approve remaining confirmations for the current request only.

Choices are saved to `.env` and apply right away. You can also switch levels from the orb's right-click **Safety** menu or pass `--safety-level restricted|balanced|trusted|unrestricted` on the command line.

## Developer setup

For a portable source checkout, run `OpenDive.cmd` in the project folder with internet access. It downloads a private runtime and speech model on first use. Run `OpenDive.cmd --setup-only` to prepare or repair it without opening the app.

To build the installer from a clean checkout, install Python 3.12 and Inno Setup 6 (per-user or on PATH), then run `py -3.12 installer/build.py 0.1.0` in PowerShell. The executable and SHA-256 file are written to `dist`. See [third-party components](installer/THIRD-PARTY.md) for package sources.

For development, use Git and Python 3.12 on Windows. Run in PowerShell.

```powershell
git clone https://github.com/valenciana-nc/OpenDive.git
Set-Location OpenDive
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe main.py
```

The desktop app prepares the default speech models in the background. To prepare it ahead of time, run `.\.venv\Scripts\python.exe -m opendive.setup_voice`.

### Command line and tests

```powershell
.\.venv\Scripts\python.exe main.py --login
.\.venv\Scripts\python.exe main.py "Open YouTube"
.\.venv\Scripts\python.exe -m ruff check .
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest tests -q
```

### Optional live test window

The normal screenshot loop remains the default. For a supervised experiment, use an exact,
unique title of a visible disposable Windows test window. Live mode requires the OpenAI API key
provider with the standard endpoint and access to `gpt-realtime-2.1` (or pass
`--model gpt-realtime-2`). Select that provider in OpenDive, or set `OPENAI_API_KEY` and
`OPENDIVE_USE_API_KEY=1` in the environment. API charges may apply.

Run one task from an interactive terminal, or omit the goal to use the orb with typed or voice commands.

```powershell
.\.venv\Scripts\python.exe main.py --live-window "My Test Window" "Click the green square"
.\.venv\Scripts\python.exe main.py --live-window "My Test Window"
```

Check the title and process ID on the permission prompt. After approving, focus that window within
10 seconds, then leave the mouse alone. The capture indicator stays visible while the window is sampled.
Press Esc or move the mouse to cancel. Existing local website shortcuts still run before screen mode.
The voice pipeline is unchanged. The vision session receives the goal, action context and changing client images.

OpenDive uses one [OpenAI Realtime WebSocket](https://developers.openai.com/api/docs/guides/voice-websockets)
per goal with [image input and text decisions](https://developers.openai.com/api/docs/guides/realtime-conversations#image-inputs).
It supports a single left click or one basic navigation, digit, Space, Backspace, Delete or Enter key per
changed frame. Apps must render their client via Windows PrintWindow. Blank, unsupported, unfocused,
renamed, moved or resized windows stop the task. The experimental mode may stop on animations or a
slow response. See [safety limits](SECURITY.md) and the [offline Windows comparison](benchmarks/README.md).

ChatGPT sign-in, custom endpoints and ordinary Responses streaming use the screenshot path.
An unavailable live provider stops the task. To return to the default monitor capture, start again
without `--live-window`. Review the wider capture scope first.

## License

OpenDive is released under the [MIT License](LICENSE).
