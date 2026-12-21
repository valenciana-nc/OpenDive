"""Build the offline Windows x64 installer from a clean source checkout."""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PYTHON_URL = "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg"
PYTHON_SHA = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"


def prepare_runtime(temp: Path, dest: Path, cache: Path) -> None:
    archive = cache / "python-3.12.10/python.zip"
    if not archive.is_file():
        archive = temp / "python.zip"
        with urllib.request.urlopen(PYTHON_URL, timeout=60) as resp, archive.open("wb") as out:
            shutil.copyfileobj(resp, out)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != PYTHON_SHA:
        raise ValueError("Python checksum mismatch")
    with zipfile.ZipFile(archive) as package:
        package.extractall(temp, [name for name in package.namelist() if name.startswith("tools/")])
    runtime = dest / "runtime"
    (temp / "tools").rename(runtime)
    python = runtime / "python.exe"
    subprocess.run([python, "-I", "-m", "ensurepip"], check=True)
    subprocess.run([
        python, "-I", "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
        "--no-compile", "--only-binary=:all:", "--no-warn-script-location",
        "-r", ROOT / "requirements.txt", "-c", HERE / "windows-x64.txt",
    ], check=True)
    subprocess.run([python, "-I", "-m", "pip", "check"], check=True)
    # Keep native speech dependencies available before Qt is imported.
    packages = runtime / "Lib/site-packages"
    for pattern in ("msvcp140*.dll", "vcruntime140*.dll", "concrt140.dll"):
        for dll in (packages / "PyQt6/Qt6/bin").glob(pattern):
            shutil.copy2(dll, runtime)
    # Generated console scripts embed absolute build paths. Keep wheel license metadata.
    for path in (runtime / "Scripts", runtime / "Lib/ensurepip", packages / "pip", *packages.glob("pip-*.dist-info")):
        if path.exists():
            shutil.rmtree(path)

    models = {
        "moonshine/medium-streaming-en": (
            "adapter.ort", "cross_kv.ort", "decoder_kv.ort", "encoder.ort", "frontend.model.ort",
            "frontend.weights.ort", "streaming_config.json", "tokenizer.bin"),
        "silero-vad": ("silero_vad_v6.onnx",),
    }
    for folder, names in models.items():
        model = dest / "data" / folder
        model.mkdir(parents=True)
        for name in names:
            source = cache / folder / name
            if source.is_file():
                shutil.copy2(source, model)
    # setup_voice checks the pinned digests even when using cached model files.
    subprocess.run([python, "-E", "-s", "-B", "-m", "opendive.setup_voice"], cwd=dest, check=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", help="Three numeric components, e.g. 0.1.0")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--cache", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        parser.error("Expected a version like 0.1.0")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    iscc = shutil.which("ISCC.exe") or Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe"
    with tempfile.TemporaryDirectory(prefix="od-") as directory:
        temp = Path(directory)
        dest = temp / "app"
        (dest / "assets").mkdir(parents=True)
        (dest / "opendive").mkdir()
        for path in ["main.py", "LICENSE", "SECURITY.md", "requirements.txt", "assets/opendive_logo.ico",
                     "assets/opendive_logo.png", "assets/opendive_mark_white.png"]:
            shutil.copy2(ROOT / path, dest / path)
        for source in (ROOT / "opendive").glob("*.py"):
            shutil.copy2(source, dest / "opendive")
        shutil.copy2(HERE / "windows-x64.txt", dest)
        shutil.copy2(HERE / "THIRD-PARTY.md", dest)
        subprocess.run([
            csc, "/nologo", "/target:winexe", "/platform:x64", "/reference:System.Windows.Forms.dll",
            f"/win32icon:{dest / 'assets/opendive_logo.ico'}", f"/out:{dest / 'OpenDive.exe'}", HERE / "OpenDive.cs",
        ], check=True)
        prepare_runtime(temp, dest, args.cache.resolve())
        subprocess.run([iscc, "/Q", f"/DVersion={args.version}", f"/DPayload={dest}", f"/O{out}",
                        HERE / "OpenDive.iss"], check=True)
    exe = out / "OpenDiveSetup-x64.exe"
    with exe.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    exe.with_suffix(".exe.sha256").write_text(f"{digest}  {exe.name}\n", encoding="ascii")
    print(exe, digest)


if __name__ == "__main__":
    main()
