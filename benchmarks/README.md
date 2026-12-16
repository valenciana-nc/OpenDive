# Windows live mode comparison

On 2026-12-16, the two loops each completed all 60 measured target changes on Windows 11 build
26300 with Python 3.12.10, Qt 6.12.0 and Pillow 12.3.0. **This was an offline test with a deterministic
color detector.** It measured local scheduling, image handling and decision execution. It cannot predict
how quickly or accurately a remote model will operate.

| Path | First click median (3 runs) | Correct subsequent clicks | Median | p95 | Maximum |
| --- | ---: | ---: | ---: | ---: | ---: |
| Existing screenshot loop | 20.6 ms | 60/60 | 93.2 ms | 95.4 ms | 97.2 ms |
| Live loop with simulated Realtime events | 440.0 ms | 60/60 | 42.7 ms | 48.7 ms | 51.6 ms |

The first click includes starting the live capture subprocess. The default loop waits for the screen to
settle between actions. The live worker schedules a new sample after input and also checks pixels before
sending and acting. These differences matter when inference time is negligible.

## Reproduce

From the checkout with development requirements installed, run the following in PowerShell.

```powershell
1..3 | ForEach-Object { .\.venv\Scripts\python.exe -B -m benchmarks.windows_live }
```

Each pair runs the baseline first. A 480 by 240 disposable Win32 window paints green squares at five
repeating positions. It runs on a private desktop that is never activated, with its own message thread.
A timer starts after each completed repaint and ends on a correct left-button release in that square.
Both loops see the same sequence, use PrintWindow for the same client and run the same JPEG color
detector. The live path uses the production worker and event parser with a simulated socket. The default
loop uses the same scoped capture in place of monitor capture. Both send window messages directly to
the benchmark's own handle. The benchmark substitutes private-window checks for foreground and physical
takeover checks. It uses no system-wide input, credentials, network or frame files.

Each path has one first click and 20 subsequent targets per run. The table pools subsequent latencies,
uses the median and nearest-rank p95, and counts successful targets against scheduled targets.
[Raw timings](windows-results.json) include all three final pairs. The app's separate
`capture_to_input_ms` timing starts at capture and ends after input dispatch. It cannot by itself establish
that the application received a correct click.

## What remains unmeasured

No OpenAI API key was configured in the Windows environment or original checkout. An equivalent model
available through both the baseline Responses route and the image-capable Realtime route was not
established. No billable calls were made. Real provider connection time, inference latency, same-model
screen-change-to-correct-click median and p95, and success rates remain unknown. A local Qt WebSocket
test verified two synthetic turns over one connection. Physical SendInput and active-desktop behavior
were deliberately excluded. A live provider comparison would require an authorized key, verified access
to the same model on both paths and a supervised isolated Windows test session.
