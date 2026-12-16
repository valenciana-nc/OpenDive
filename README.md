<p align="center">
  <img src="assets/readme/desktop-orb.gif" alt="OpenDive desktop orb with its OpenDive listening button" width="240" height="192">
</p>

# OpenDive

Talk to your Windows desktop or type a request. Hold the purple orb to speak, click it to type, or use the **OpenDive** button beneath it to toggle hands-free listening.

## Install on Windows 10 or 11 (x64)

**[Download OpenDiveSetup-x64.exe](https://github.com/valenciana-nc/OpenDive/releases/latest/download/OpenDiveSetup-x64.exe)** · [Release notes and SHA-256](https://github.com/valenciana-nc/OpenDive/releases/latest)

1. Run the installer. It installs OpenDive for your Windows account and offers a desktop shortcut. This build is unsigned, so Windows may show a publisher warning.
2. Choose **Launch OpenDive** at the end of setup, or open **OpenDive** from the Start menu.
3. Hold the orb, say **“Open my YouTube”**, and release. This shortcut needs no account or API key. For screen-aware tasks, choose **Add provider** to sign in with ChatGPT or use an OpenAI-compatible API.

The installer includes Python, the app dependencies and the English speech model. Local English transcription works offline from the first launch. Websites and remote model requests still need a connection.

To update, quit OpenDive from the orb menu and run the latest installer. To uninstall, open **Settings → Apps** and select **OpenDive**.

## How it works

- **Local shortcuts** open supported websites such as YouTube directly in your default browser.
- **Screen-aware tasks** send your request, a screenshot, the active window title and recent conversation context to the selected model. The agent can then use the mouse and keyboard or open an app. Press **Esc** to stop it.
- **Voice input** supports local English transcription, Windows dictation and optional cloud transcription. Hands-free listening and spoken replies are off by default.

OpenDive can act on your desktop. Review [the privacy and safety notes](SECURITY.md) before using it with sensitive information.

## Voice and providers

The installer build verifies the Python 3.12.10 archive from NuGet and the four [Whisper tiny.en model files](https://huggingface.co/Systran/faster-whisper-tiny.en) against pinned SHA-256 checksums. The app uses faster-whisper on the CPU and Silero for speech detection. To repair missing files, quit OpenDive and run the installer again.

The default English model recognizes phrases such as “Open my YT”. YouTube Music, Google, Gmail, Google Maps, Google Drive, GitHub and ChatGPT also have local launch shortcuts. More complex requests use your configured provider. OpenDive can also use existing Codex credentials. Model availability depends on your account.

To select a different speech model, set `OPENDIVE_WHISPER_MODEL` in `.env`. Named models such as multilingual `base` may download on first use.

## Controls

- **Hold the orb** or the **Hold to talk** button to speak. Turn on **Hands-free** to listen continuously.
- **New chat** (`Ctrl+N`) starts a separate conversation. **Search chats** (`Ctrl+K`) searches the current session. Chats and drafts stay in memory until you quit OpenDive.
- **Toggle the sidebar** with `Ctrl+B`. Use the moon or sun at the bottom to change the theme.
- **Click the orb** (or tap `Ctrl+Shift+Space`) to type a command.
- **Move your mouse** or press **`Esc`** at any time to immediately take back control.
- **Right-click the orb** to sign in, toggle hands-free voice, mute, or quit. Closing the dashboard keeps the orb running.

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

The desktop app prepares the default speech model in the background. To prepare it ahead of time, run `.\.venv\Scripts\python.exe -m opendive.setup_voice`.

### Command line and tests

```powershell
.\.venv\Scripts\python.exe main.py --login
.\.venv\Scripts\python.exe main.py "Open YouTube"
.\.venv\Scripts\python.exe -m ruff check .
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest tests -q
```

## License

OpenDive is released under the [MIT License](LICENSE).
