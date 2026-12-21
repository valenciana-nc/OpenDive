"""Prepare the portable Windows runtime used by OpenDive.cmd."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _same_executable(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--setup-only", action="store_true", help="Install and check voice without opening the app")
    args, extra = parser.parse_known_args(argv)
    python = Path(sys.executable)
    runtime = ROOT / "data" / "python-3.12.10"
    expected_python = runtime / "tools" / "python.exe"
    if not _same_executable(python, expected_python):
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

    from opendive.setup_voice import install

    repaired = install()
    if changed or repaired or args.setup_only:
        from opendive import voice

        voice.warm_up_voice()
        if voice._vad_session is None or not voice.local_engine_ready():
            raise SystemExit("Could not load the local voice engine. See the error above.")
        print("Local English speech recognition and voice detection are ready.")
    if changed:
        marker.write_text(fingerprint, encoding="ascii")
    if not args.setup_only:
        if extra:
            res = subprocess.run([str(python), "-E", "-s", str(ROOT / "main.py"), *extra], cwd=ROOT)
            raise SystemExit(res.returncode)
        subprocess.Popen([str(python.with_name("pythonw.exe")), "-E", "-s", str(ROOT / "main.py")], cwd=ROOT)


if __name__ == "__main__":
    main()
