"""Voice-first continuous VAD listener, push-to-talk, layered STT, and instant barge-in TTS."""
from __future__ import annotations

import io
import logging
import sys
import threading
import time
import wave
from collections import deque
from typing import Callable

import numpy as np
import requests

from . import env, setup_voice
from .client import OPENAI_BASE

log = logging.getLogger("opendive.voice")

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 512  # 32ms frames at 16 kHz
MAX_PTT_FRAMES = 60 * SAMPLE_RATE // BLOCK_SAMPLES
MIC_SILENT_S = 2.0  # a working microphone delivers a block every 32 ms, however quiet the room is


def _openai_api_key() -> str:
    """Return OPENAI_API_KEY only when targeting OpenAI (never leak third-party provider keys)."""
    key = env("OPENAI_API_KEY")
    if not key:
        return ""
    base = env("OPENDIVE_API_BASE_URL").rstrip("/")
    if base and base != OPENAI_BASE:
        return ""
    return key


def _decode_pcm_float32(frames: bytes, sampwidth: int, channels: int) -> np.ndarray:
    if not frames:
        return np.zeros(0, dtype=np.float32)
    if sampwidth == 1:
        arr = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 2:
        arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 3:
        raw = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3)
        padded = np.zeros((raw.shape[0], 4), dtype=np.uint8)
        padded[:, 1:4] = raw
        arr = (padded.view("<i4").ravel() >> 8).astype(np.float32) / 8388608.0
    elif sampwidth == 4:
        arr = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return arr

try:
    import sounddevice as sd
except (ImportError, OSError):
    sd = None

_moonshine_model = None
_vad_session = None
_moonshine_lock = threading.Lock()


def pcm16_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def _load_local_moonshine():
    global _moonshine_model
    with _moonshine_lock:
        if _moonshine_model is not None:
            return _moonshine_model
        from moonshine_voice import ModelArch, Transcriber
        setup_voice.install()
        _moonshine_model = Transcriber(str(setup_voice.MOONSHINE_ENGLISH), ModelArch.MEDIUM_STREAMING)
        return _moonshine_model


def _transcribe_moonshine(audio: np.ndarray) -> str:
    model = _load_local_moonshine()
    with _moonshine_lock:  # one native transcriber handle; calls are serialized
        transcript = model.transcribe_without_streaming(audio.tolist(), SAMPLE_RATE)
    return " ".join(line.text.strip() for line in transcript.lines if line.text.strip())


def local_engine_ready() -> bool:
    """True when the offline engine is loaded."""
    return _moonshine_model is not None


def _load_vad_session():
    import onnxruntime

    if not setup_voice.VAD_MODEL.is_file():
        setup_voice.install()
    opts = onnxruntime.SessionOptions()
    opts.inter_op_num_threads = opts.intra_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.log_severity_level = 4
    return onnxruntime.InferenceSession(str(setup_voice.VAD_MODEL), sess_options=opts,
                                        providers=["CPUExecutionProvider"])


def warm_up_voice() -> None:
    """Load installed weights in the background, without opening the microphone."""
    global _vad_session
    try:
        session = _load_vad_session()
        if {i.name for i in session.get_inputs()} == {"input", "h", "c"}:
            _vad_session = session
    except Exception as exc:
        log.warning("Using energy-based speech detection: %s", exc)
    # Preload the model too, so the first command is not slowed by loading it.
    try:
        _load_local_moonshine()
    except Exception as exc:
        log.warning("Could not preload offline speech recognition: %s", exc)


def _transcribe_windows_sapi(wav_bytes: bytes) -> str:
    """Offline Windows speech recognition fallback when no local engine or API key works."""
    if sys.platform != "win32":
        return ""
    import subprocess
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(wav_bytes)
        wav_path = Path(tmp.name)
    try:
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$e = New-Object System.Speech.Recognition.SpeechRecognitionEngine; "
            "$e.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
            f"$e.SetInputToWaveFile('{str(wav_path).replace(chr(39), chr(39)*2)}'); "
            "$out = @(); while ($r = $e.Recognize()) { $out += $r.Text }; "
            "$out -join ' '"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=15,
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
        )
        return (res.stdout or "").strip() if res.returncode == 0 else ""
    except Exception as exc:
        log.debug("Windows Speech fallback unavailable: %s", exc)
        return ""
    finally:
        wav_path.unlink(missing_ok=True)


def transcribe_wav(wav_bytes: bytes) -> str:
    """Transcribe 16 kHz mono WAV via Moonshine -> OpenAI Whisper -> Windows SAPI."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        channels, sampwidth, rate = wav.getnchannels(), wav.getsampwidth(), wav.getframerate()
        pcm = wav.readframes(wav.getnframes())
    if rate != SAMPLE_RATE:
        log.warning("Unexpected WAV sample rate %d Hz (expected %d Hz)", rate, SAMPLE_RATE)
    audio = _decode_pcm_float32(pcm, sampwidth, channels)
    if audio.size < SAMPLE_RATE // 10 or np.max(np.abs(audio)) < .003:
        log.info("Transcription skipped: recording too short or too quiet (peak %.4f)",
                 float(np.max(np.abs(audio))) if audio.size else 0.0)
        return ""
    if _vad_session is not None:
        # Push-to-talk can contain only a key click or background sound.
        detector = _SpeechDetector()
        for start in range(0, len(audio) - BLOCK_SAMPLES + 1, BLOCK_SAMPLES):
            prob = detector.probability(audio[start:start + BLOCK_SAMPLES])
            if prob is None or prob > .40:
                break
        else:
            log.info("Transcription skipped: speech detector heard no speech")
            return ""

    # 1. Moonshine v2 Medium, local and offline
    try:
        started = time.perf_counter()
        text = _transcribe_moonshine(audio)
        log.info("Offline transcription %.0f ms", (time.perf_counter() - started) * 1000)
        return text
    except Exception as exc:
        log.warning("Local Moonshine failed, falling back: %s", exc)

    # 2. OpenAI cloud Whisper only when an OpenAI key (not a third-party base URL) is configured
    api_key = _openai_api_key()
    if api_key:
        try:
            resp = requests.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": ("speech.wav", wav_bytes, "audio/wav")},
                data={"model": env("OPENDIVE_STT_MODEL", "whisper-1"), "response_format": "text"},
                timeout=30,
            )
            if resp.status_code == 200:
                return (resp.text or "").strip()
            log.warning("OpenAI transcription failed (HTTP %d), falling back to Windows speech.", resp.status_code)
        except Exception as exc:
            log.warning("OpenAI transcription error, falling back to Windows speech: %s", exc)

    # 3. Native Windows SAPI offline dictation (zero API key required)
    text = _transcribe_windows_sapi(wav_bytes)
    if text:
        return text
    raise RuntimeError("No speech recognized. Try speaking again or rerun OpenDive.cmd to check local voice.")


class _SpeechDetector:
    """Run one Silero v6 frame at a time, sharing weights but never recurrent state."""

    def __init__(self):
        self.reset()

    def reset(self):
        self._h = self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._input = np.zeros((1, 64 + BLOCK_SAMPLES), dtype=np.float32)

    def probability(self, samples: np.ndarray) -> float | None:
        global _vad_session
        if _vad_session is None or samples.size != BLOCK_SAMPLES:
            return None
        self._input[0, 64:] = samples.ravel()
        try:
            scores, self._h, self._c = _vad_session.run(
                None, {"input": self._input, "h": self._h, "c": self._c}
            )
        except Exception:
            # Keep the microphone usable if the installed VAD model is incompatible.
            _vad_session = None
            return None
        self._input[0, :64] = self._input[0, -64:]
        return float(scores.item())


class VoiceListener:
    """Continuous hands-free VAD + push-to-talk microphone listener."""

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        *,
        on_speech_start: Callable[[], None] | None = None,
        threshold: float | None = None,
        silence_s: float = 0.256,
        min_speech_s: float = 0.128,
    ) -> None:
        self._on_utterance = on_utterance
        self._on_speech_start = on_speech_start or (lambda: None)
        self.threshold = threshold
        self._detector = _SpeechDetector()
        self._noise = .002
        self._voiced = 0
        self.silence_frames = max(1, round(silence_s * SAMPLE_RATE / BLOCK_SAMPLES))
        self.min_frames = max(1, round(min_speech_s * SAMPLE_RATE / BLOCK_SAMPLES))
        self._lock = threading.Lock()
        self._device_lock = threading.Lock()
        self._stream = None
        self._heard_at = 0.0  # when the microphone last delivered audio
        self._reopened = False  # and nothing was heard since
        self._hands_free = False
        self._paused = False
        self._ptt_active = False
        self._ptt_buf: list[bytes] = []
        self._pre_roll: deque[bytes] = deque(maxlen=8)
        self._vad_buf: list[bytes] = []
        self._speaking = False
        self._quiet_count = 0

    def available(self) -> bool:
        return sd is not None

    def _reset_detection(self) -> None:
        self._detector.reset()
        self._pre_roll.clear()
        self._vad_buf.clear()
        self._speaking = False
        self._quiet_count = self._voiced = 0

    def set_hands_free(self, enabled: bool) -> bool:
        if sd is None:
            return False
        with self._lock:
            self._hands_free = bool(enabled)
            self._reset_detection()
        try:
            self._sync_stream()
        except Exception:
            with self._lock:
                self._hands_free = False
            raise
        return self._hands_free

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)
            self._reset_detection()

    def start_ptt(self) -> bool:
        if sd is None:
            return False
        with self._lock:
            self._ptt_active = True
            self._ptt_buf.clear()
            self._reset_detection()
        try:
            self._sync_stream()
        except Exception:
            with self._lock:
                self._ptt_active = False
            raise
        return True

    def stop_ptt(self) -> bytes | None:
        with self._lock:
            if not self._ptt_active:
                return None
            self._ptt_active = False
            chunks = list(self._ptt_buf)
            self._ptt_buf.clear()
        self._sync_stream()
        pcm = b"".join(chunks)
        peak = int(np.max(np.abs(np.frombuffer(pcm, dtype="<i2")))) if pcm else 0
        log.info("Push-to-talk: %.1f s recorded, peak level %d/32767", len(pcm) / 2 / SAMPLE_RATE, peak)
        return pcm16_to_wav(pcm) if len(pcm) >= self.min_frames * BLOCK_SAMPLES * 2 else None

    def cancel_ptt(self) -> None:
        with self._lock:
            self._ptt_active = False
            self._ptt_buf.clear()
        self._sync_stream()

    def close(self) -> None:
        with self._lock:
            self._hands_free = False
            self._ptt_active = False
            self._ptt_buf.clear()
            self._reset_detection()
        self._sync_stream()

    def check(self) -> bool:
        """Reopen the microphone after it was unplugged or the PC slept. False once it is gone for good."""
        with self._lock:
            silent = time.monotonic() - self._heard_at
            if self._stream is None or not (self._hands_free or self._ptt_active) or silent < MIC_SILENT_S:
                return True
            gave_up = self._reopened
            self._reopened = True
        if not gave_up:
            log.warning("The microphone stopped delivering audio. Opening it again.")
            try:
                self._sync_stream(restart=True)
                return True
            except Exception as exc:
                log.warning("Could not open the microphone again: %s", exc)
        try:
            self.close()
        except Exception as exc:
            log.debug("Closing the lost microphone: %s", exc)
        return False

    @staticmethod
    def _open_stream(callback):
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK_SAMPLES, callback=callback,
        )
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        return stream

    def _sync_stream(self, *, restart: bool = False) -> None:
        if sd is None:
            return
        # PortAudio stop waits for the callback. Never hold the callback lock here.
        with self._device_lock:
            with self._lock:
                need = self._hands_free or self._ptt_active
            stream = self._stream
            if restart and stream is not None:
                self._stream = None
                try:
                    stream.abort()
                    stream.close()
                except Exception as exc:
                    log.debug("Closing the lost microphone: %s", exc)
                stream = None
                sd._terminate()
                sd._initialize()
            if need and stream is None:
                self._heard_at = time.monotonic()
                if not restart:
                    self._reopened = False
                try:
                    self._stream = self._open_stream(self._on_audio)
                except Exception:
                    # PortAudio lists the devices only once, so it misses one that was plugged in later.
                    sd._terminate()
                    sd._initialize()
                    self._stream = self._open_stream(self._on_audio)
            elif not need and stream is not None:
                self._stream = None
                try:
                    stream.stop()
                finally:
                    stream.close()

    def _on_audio(self, indata: np.ndarray, _frames, _time_info, _status) -> None:
        raw = indata.tobytes()
        samples = indata.astype(np.float32) / 32768.0
        emit_wav: bytes | None = None
        started_speech = False
        with self._lock:
            self._heard_at, self._reopened = time.monotonic(), False
            if self._ptt_active:
                if len(self._ptt_buf) < MAX_PTT_FRAMES:
                    self._ptt_buf.append(raw)
                return
            if not self._hands_free or self._paused:
                return
            # Adapt to the room during quiet frames. Keep soft final consonants
            # once the speaker has crossed the higher onset threshold.
            score = self._detector.probability(samples) if self.threshold is None else None
            if score is not None:
                voiced = score >= (.22 if self._speaking else .45)
            else:
                rms = float(np.sqrt(np.mean(samples ** 2)))
                onset = self.threshold if self.threshold is not None else max(.004, self._noise * 3)
                voiced = rms >= (onset * .60 if self._speaking else onset)
                if not self._speaking and not voiced:
                    self._noise = .94 * self._noise + .06 * rms
            if not self._speaking:
                self._pre_roll.append(raw)
                if not voiced:
                    return
                self._speaking = True
                self._vad_buf = list(self._pre_roll)
                self._pre_roll.clear()
            else:
                self._vad_buf.append(raw)

            if voiced:
                self._voiced += 1
                started_speech = self._voiced == self.min_frames
                self._quiet_count = 0
            else:
                self._quiet_count += 1
            if self._quiet_count >= self.silence_frames or len(self._vad_buf) >= 30 * SAMPLE_RATE // BLOCK_SAMPLES:
                # Count only voiced frames, not pre-roll or trailing silence.
                if self._voiced >= self.min_frames:
                    emit_wav = pcm16_to_wav(b"".join(self._vad_buf))
                    log.info("Hands-free: heard %.1f s of speech", len(self._vad_buf) * BLOCK_SAMPLES / SAMPLE_RATE)
                else:
                    log.info("Hands-free: ignored a %d ms sound (too short for speech)",
                             self._voiced * BLOCK_SAMPLES * 1000 // SAMPLE_RATE)
                self._reset_detection()
        if started_speech:
            self._on_speech_start()
        if emit_wav is not None:
            threading.Thread(target=self._on_utterance, args=(emit_wav,), name="opendive-stt", daemon=True).start()


class Speaker:
    """Instant barge-in TTS: OpenAI TTS if OPENAI_API_KEY is set, else native Windows SAPI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._gen = 0

    def speak(self, text: str, *, on_done: Callable[[], None] | None = None) -> None:
        msg = " ".join((text or "").split())
        if not msg:
            if on_done:
                on_done()
            return
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._stop.set()
            stop_ev = threading.Event()
            self._stop = stop_ev
        if sd is not None:
            try:
                sd.stop()
            except Exception:
                pass
        threading.Thread(target=self._run, args=(gen, stop_ev, msg, on_done), name="opendive-tts", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._stop.set()
        if sd is not None:
            try:
                sd.stop()
            except Exception:
                pass

    def _run(self, gen: int, stop_ev: threading.Event, text: str, on_done: Callable[[], None] | None) -> None:
        try:
            api_key = _openai_api_key()
            if api_key and sd is not None:
                try:
                    self._speak_openai(text, api_key, stop_ev)
                    return
                except Exception as exc:
                    if stop_ev.is_set():
                        return
                    log.warning("OpenAI TTS failed, falling back to Windows voice: %s", exc)
            if not stop_ev.is_set():
                self._speak_sapi(text, stop_ev)
        finally:
            if on_done:
                with self._lock:
                    current = self._gen == gen
                if current:
                    on_done()

    def _speak_openai(self, text: str, api_key: str, stop_ev: threading.Event) -> None:
        resp = requests.post(
            "https://api.openai.com/v1/audio/speech",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": env("OPENDIVE_TTS_MODEL", "gpt-4o-mini-tts"),
                "voice": env("OPENDIVE_TTS_VOICE", "alloy"),
                "input": text,
                "response_format": "wav",
            },
            timeout=30,
        )
        if stop_ev.is_set():
            return
        if resp.status_code != 200:
            raise RuntimeError(f"OpenAI TTS failed (HTTP {resp.status_code}).")
        with wave.open(io.BytesIO(resp.content), "rb") as wav:
            rate, ch, sw = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
            frames = wav.readframes(wav.getnframes())
        arr = _decode_pcm_float32(frames, sw, ch)
        if stop_ev.is_set() or arr.size == 0:
            return
        sd.play(arr, rate)
        end = time.monotonic() + len(arr) / rate + 0.3
        while time.monotonic() < end and not stop_ev.is_set():
            time.sleep(0.05)
        if stop_ev.is_set():
            try:
                sd.stop()
            except Exception:
                pass

    def _speak_sapi(self, text: str, stop_ev: threading.Event) -> None:
        if sys.platform != "win32":
            return
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            try:
                voice = comtypes.client.CreateObject("SAPI.SpVoice")
                if not stop_ev.is_set():
                    voice.Speak(text, 3)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
                    # Only a guard against a stuck audio device: even slow voices say about 5 characters a second.
                    deadline = time.monotonic() + 30.0 + len(text) / 4
                    while time.monotonic() < deadline:
                        if stop_ev.is_set():
                            # Purge on the owning STA thread to avoid cross-thread COM violations.
                            voice.Speak("", 3)
                            break
                        if voice.WaitUntilDone(40):
                            break
            finally:
                comtypes.CoUninitialize()
        except Exception as exc:
            log.debug("Windows SAPI TTS unavailable: %s", exc)
