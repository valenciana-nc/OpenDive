# Security Policy

## Supported Versions

This project is pre-release. Security fixes apply to the current `main` branch.

## Reporting a Vulnerability

Please report vulnerabilities through GitHub private vulnerability reporting if it is enabled for this repository. Do not open a public issue for credential leaks, remote code execution, token handling bugs, or screen/input-control bypasses.

## Privacy and desktop control

- OpenDive can capture your screen, type, click and launch programs. It asks for confirmation for some actions, but most input runs immediately. Supervise tasks and press **Esc** to stop an active run.
- For tasks outside the supported local shortcuts, OpenDive sends screenshots, active window titles, prompts and recent chat context to the configured model provider. Move private information off screen first.
- Hands-free mode keeps the microphone open while enabled. Local Whisper can transcribe audio on the device. When an OpenAI API key is configured, the speech fallback can send audio to OpenAI, and spoken replies can send reply text to OpenAI. This also applies when using a custom model endpoint.
- The provider dialog saves API keys in the local `.env` file. OAuth credentials may come from the local Windows credential store or an existing Codex sign-in. Keep credentials, local logs, screenshots and model files out of commits and issue reports.
