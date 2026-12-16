# OpenDive

OpenDive is a Windows desktop assistant you can talk to or type to. Click the floating purple orb to ask a question, hold it to speak, or open the dashboard to switch conversations. The orb stays available when you close the dashboard.

![OpenDive dashboard with a chat sidebar, keyboard shortcuts and voice controls](assets/readme/dashboard.png)

## How it works

- **Local shortcuts** open supported websites such as YouTube directly in your default browser.
- **Screen-aware tasks** send your request, a screenshot, the active window title and recent conversation context to the selected model. The agent can then use the mouse and keyboard or open an app. Press **Esc** to stop it.
- **Voice input** supports local English transcription, Windows dictation and optional cloud transcription. Hands-free listening and spoken replies are off by default.

OpenDive can act on your desktop. Review [the privacy and safety notes](SECURITY.md) before using it with sensitive information.

## Quick start

Use Windows with Python 3.12 and Git. Run these commands in PowerShell.


```powershell
git clone https://github.com/valenciana-nc/OpenDive.git
Set-Location OpenDive
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Start the desktop app
.\.venv\Scripts\pythonw.exe main.py
```

Use **Add provider** to connect ChatGPT or configure an OpenAI-compatible API. OpenDive can also use existing Codex credentials. Model availability depends on your provider.

### Optional command-line use

```powershell
# Sign in via the browser
.\.venv\Scripts\python.exe main.py --login

# One-shot CLI task
.\.venv\Scripts\python.exe main.py "Open Notepad and type hello"
```

## Fast local voice

For English speech, install the optional CPU recognizer and its verified model once in this checkout.

```powershell
.\.venv\Scripts\python.exe -m pip install faster-whisper==1.2.1
.\.venv\Scripts\python.exe -m opendive.setup_voice
```

Restart OpenDive after installation. The app preloads the English model and Silero speech detector without turning on the microphone. Set `OPENDIVE_WHISPER_MODEL` to select a different model, such as multilingual `base`. Without the optional package, the existing API key or Windows dictation fallback still works.

Simple requests such as “Open my YT” launch the known website in your default browser without sending a screenshot to the model. This also works for YouTube Music, Google, Gmail, Google Maps, Google Drive, GitHub and ChatGPT. Multi-step tasks still use the regular agent.

## Controls

- **Hold the orb** or the **Hold to talk** button to speak. Turn on **Hands-free** to listen continuously.
- **New chat** (`Ctrl+N`) starts a separate conversation. **Search chats** (`Ctrl+K`) searches the current session. Chats and drafts stay in memory until you quit OpenDive.
- **Toggle the sidebar** with `Ctrl+B`. Use the moon or sun at the bottom to change the theme.
- **Click the orb** (or tap `Ctrl+Shift+Space`) to type a command.
- **Move your mouse** or press **`Esc`** at any time to immediately take back control.
- **Right-click the orb** to sign in, toggle hands-free voice, mute, or quit. Closing the dashboard keeps the orb running.

## Verification

```powershell
.\.venv\Scripts\python.exe -m ruff check .
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest tests -q
```

## License

OpenDive is released under the [MIT License](LICENSE).
