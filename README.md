<div align="center">
  <img src="assets/readme/helper-orb-purple.png" alt="OpenDive purple orb" width="104" height="104" />
  <h1>OpenDive</h1>
  <p><strong>Voice-first, Skydive-speed open-source Windows computer use.</strong></p>
  <p>Powered by your ChatGPT subscription (<code>gpt-6.1-terra</code>) in ~1,000 lines of Python.</p>
</div>

## What makes it fast & reliable

- **Voice-first by default:** Continuous hands-free VAD listening + hold-to-talk orb + instant barge-in speech. Works out of the box with native Windows SAPI speech (no API key needed) and upgrades automatically to `faster-whisper` / OpenAI Whisper + TTS when available.
- **ChatGPT subscription OAuth:** Reuses `~/.codex/auth.json` or signs in with one click via browser PKCE OAuth (`gpt-6.1-terra`, `reasoning.effort="low"`, optional priority speed tier with automatic fallback).
- **Skydive-style execution:** Action batching (e.g., `click → type → enter` in one turn), persistent `mss` fast JPEG capture (~10ms), pixel-delta settling (no blind sleeps, no 800ms UIA crawl, no redundant verifier round-trips), and live SSE streaming.
- **Native Win32 `SendInput`:** Multi-DPI virtual-desktop coordinates, clipboard-free `KEYEVENTF_UNICODE` typing, reliable foreground focus, shell-free app/URL launching, and **instant physical mouse-takeover + `Esc` cancel**.
- **Lean desktop UX:** Floating purple lava orb, breathing purple computer-use screen aura + banner, smooth ghost pointer, and CLI mode.

## Quick start

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Desktop floating orb + voice
.\.venv\Scripts\pythonw.exe main.py

# Sign in via CLI (or right-click the orb / tray icon)
.\.venv\Scripts\python.exe main.py --login

# One-shot CLI task
.\.venv\Scripts\python.exe main.py "Open Notepad and type hello"
```

## Controls

- **Speak directly** (when hands-free listening is on) or **hold the purple orb / `Ctrl+Shift+Space`** to talk.
- **Click the orb** (or tap `Ctrl+Shift+Space`) to type a command.
- **Move your mouse** or press **`Esc`** at any time to immediately take back control.
- **Right-click the orb or tray icon** to sign in, toggle hands-free voice, mute, or quit.

## Verification

```powershell
.\.venv\Scripts\python.exe -m ruff check .
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest tests -q
```
