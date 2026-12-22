# Security Policy

## Supported Versions

This project is pre-release. Security fixes apply to the current `main` branch.

## Reporting a Vulnerability

Please report vulnerabilities through GitHub private vulnerability reporting if it is enabled for this repository. Do not open a public issue for credential leaks, remote code execution, token handling bugs, or screen/input-control bypasses.

## Privacy and desktop control

- OpenDive can capture your screen, type, click and launch programs. Safety levels (**Restricted**, **Balanced**, **Trusted** [default], and **Unrestricted**) control what is hard-blocked vs. what asks for confirmation. **Trusted** lets routine UI, editor, and non-destructive terminal actions run immediately while still confirming high-impact actions (messages, purchases, deletes, destructive terminal commands, and launching shells/scripts/system tools). **Restricted** hard-blocks terminals, shells, scripts, non-web protocols, and system commands and asks before every mutating action. **Unrestricted** skips confirmation dialogs after an explicit opt-in warning (with an optional session-only reset to Trusted on restart) and displays a persistent warning indicator on the orb and computer-use banner. Physical kill switches (**Esc** and mouse takeover), step/time budgets, `shell=False` injection guards, and Windows administrator (UIPI) boundaries stay enforced at every level. Supervise tasks and press **Esc** to stop an active run.
- For tasks outside the supported local shortcuts, OpenDive sends screenshots, active window titles, prompts and recent chat context to the configured model provider. Move private information off screen first.
- Hands-free mode keeps the microphone open while enabled. Local Moonshine transcribes audio on the device. When an OpenAI API key is configured, the speech fallback can send audio to OpenAI, and spoken replies can send reply text to OpenAI. This also applies when using a custom model endpoint.
- The provider dialog saves API keys in the local `.env` file. OAuth credentials may come from the local Windows credential store or an existing Codex sign-in. Keep credentials, local logs, screenshots and model files out of commits and issue reports.

## Supervised live test mode

Use `--live-window` only with a disposable test application. Verify the target and API provider at
each permission prompt. Anything inside the approved client area, including private data shown there
later, can reach OpenAI. Changed JPEGs, the goal and step context are sent to one Realtime conversation
per task. Frames stay in memory locally. Provider handling is subject to your API account's data controls.
The live session sends no desktop crop, unrelated chat history or microphone stream. Existing speech
settings and local launch shortcuts remain separate.

The capture worker uses [PrintWindow with PW_CLIENTONLY](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-printwindow)
and keeps one latest sample. It polls at up to 8 Hz between explicit checks. Before upload it checks
the full client pixel digest, focus and a 350 ms age limit. A run ID, frame version and response ID bind
each completed decision. Before input, OpenDive rechecks a fresh capture, the four-second decision
deadline, foreground window, process, thread, bounds, focused control and click recipient. It pauses
sampling during action confirmations. An unchanged view times out after four seconds.

These checks reduce risk but cannot make global Windows input atomic with window inspection. An app may
paint a stale image, change in the final interval or open a different window in response to a click.
Always supervise the task. Escape, mouse takeover, loss of focus and cancellation stop the loop and
close the connection. Cancellation cannot retract data already sent or undo an input already delivered.
