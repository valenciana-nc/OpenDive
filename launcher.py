"""Prepare the portable Windows runtime used by OpenDive.cmd."""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--setup-only", action="store_true", help="Install and check voice without opening the app")
    args = parser.parse_args()
    python = Path(sys.executable)
    runtime = ROOT / "data" / "python-3.12.10"
    if python != runtime / "tools" / "python.exe":
        raise SystemExit("Use OpenDive.cmd to start the portable installation.")

    requirements = ROOT / "requirements.txt"
    fingerprint = hashlib.sha256(requirements.read_bytes()).hexdigest()
    marker = runtime / "requirements.sha256"
    changed = not marker.exists() or marker.read_text(encoding="ascii") != fingerprint
    if changed:
        print("Installing OpenDive and offline voice dependencies...", flush=True)
        subprocess.run(
            [
                str(python),
                "-I",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-warn-script-location",
                "--only-binary=:all:",
                "-r",
                str(requirements),
            ],
            cwd=ROOT,
            check=True,
        )

    from opendive import env
    from opendive.setup_voice import install

    if not env("OPENDIVE_WHISPER_MODEL"):
        repaired = install()
        if changed or repaired or args.setup_only:
            from opendive import voice

            voice.warm_up_voice()
            if voice._vad_session is None or voice._whisper_model is None:
                raise SystemExit("Could not load the local voice engine. See the error above.")
            print("Local English speech recognition and voice detection are ready.")
    if changed:
        marker.write_text(fingerprint, encoding="ascii")
    if not args.setup_only:
        subprocess.Popen([str(python.with_name("pythonw.exe")), "-E", "-s", str(ROOT / "main.py")], cwd=ROOT)


if __name__ == "__main__":
    main()
