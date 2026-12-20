# OpenDive for Windows

The OpenDive source and build scripts are available at https://github.com/valenciana-nc/OpenDive.
Third-party components retain their respective licenses.

- Python 3.12.10 includes its license in runtime/LICENSE.txt. Source is available at https://www.python.org/downloads/release/python-31210/.
- The exact Python package versions are listed in windows-x64.txt. Package metadata, copyright notices and bundled licenses are under runtime/Lib/site-packages. Source distributions and project links can be found by package name and version at https://pypi.org/.
- PyQt6 source is available at https://pypi.org/project/PyQt6/6.12.1/. The dynamically loaded Qt libraries come from PyQt6-Qt6. Qt source is available at https://download.qt.io/archive/qt/6.12/6.12.1/.
- The default local speech model is Moonshine v2 Medium for English (MIT) from https://github.com/moonshine-ai/moonshine, downloaded from https://download.moonshine.ai/model/medium-streaming-en/quantized_26_11_02/ and run by the moonshine-voice package.
- The voice activity model is silero_vad_v6.onnx from https://github.com/snakers4/silero-vad, downloaded from the copy in https://github.com/SYSTRAN/faster-whisper at commit 65882eee9f5cdbeeb2d877f1131d48cf241b327d.
