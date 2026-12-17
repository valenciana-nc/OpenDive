"""Voice-first continuous VAD listener, push-to-talk, layered STT, and instant barge-in TTS."""
from __future__ import annotations

import io
import logging
import os
import sys
import threading
import time
import wave
from collections import deque
from typing import Callable

import numpy as np
import requests

from . import env, setup_voice

log = logging.getLogger("opendive.voice")

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 512  # 32ms frames at 16 kHz

try:
    import sounddevice as sd
except (ImportError, OSError):
    sd = None

_whisper_model = None
_vad_session = None
_whisper_lock = threading.Lock()


def pcm16_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def _load_local_whisper():
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is not None:
            return _whisper_model
        from faster_whisper import WhisperModel
        model = env("OPENDIVE_WHISPER_MODEL")
        if not model:
            setup_voice.install()
            model = str(setup_voice.LOCAL_ENGLISH)
        threads = max(4, min(12, (os.cpu_count() or 4) - 2))
        _whisper_model = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
        return _whisper_model


def warm_up_voice() -> None:
    """Load installed weights in the background, without opening the microphone."""
    global _vad_session
    try:
        from faster_whisper.vad import get_vad_model
        session = get_vad_model().session
        if {i.name for i in session.get_inputs()} == {"input", "h", "c"}:
            _vad_session = session
    except ImportError:
        return
    except Exception as exc:
        log.warning("Using energy-based speech detection: %s", exc)
    # Preload a configured model too, so the first command is not slowed by loading it.
    try:
        _load_local_whisper()
    except ImportError:
        pass
    except Exception as exc:
        log.warning("Could not preload offline speech recognition: %s", exc)


def _transcribe_windows_sapi(wav_bytes: bytes) -> str:
    """Offline Windows speech recognition fallback when no API key or faster-whisper is installed."""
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
    """Transcribe 16 kHz mono WAV via faster-whisper -> OpenAI Whisper -> Windows SAPI."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        pcm = wav.readframes(wav.getnframes())
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if audio.size < SAMPLE_RATE // 10 or np.max(np.abs(audio)) < .003:
        log.info("Transcription skipped: recording too short or too quiet (peak %.4f)",
                 float(np.max(np.abs(audio))) if audio.size else 0.0)
        return ""
    try:
        model = _load_local_whisper()
        # Bias spellings only. A complete command as a prompt can be hallucinated on noise.
        vocabulary = ("YouTube, YT, ChatGPT, GitHub, Google, Gmail, Notepad, Chrome, Downloads."
                      if not model.model.is_multilingual else None)
        started = time.perf_counter()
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
        segments, _ = model.transcribe(
            audio, beam_size=1, temperature=0.0, without_timestamps=True,
            condition_on_previous_text=False, initial_prompt=vocabulary,
            max_new_tokens=96,  # spoken commands are short; stops runaway repetition
        )
        text = "".join(seg.text for seg in segments if seg.no_speech_prob < .6 and seg.avg_logprob > -1.0)
        log.info("Offline transcription %.0f ms", (time.perf_counter() - started) * 1000)
        return text.strip()
    except ImportError:
        pass
    except Exception as exc:
        log.warning("Local faster-whisper failed, falling back: %s", exc)

    # 2. OpenAI cloud Whisper if OPENAI_API_KEY is configured
    api_key = env("OPENAI_API_KEY")
    if api_key:
        resp = requests.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            data={"model": env("OPENDIVE_STT_MODEL", "whisper-1"), "response_format": "text"},
            timeout=30,
        )
        if resp.status_code == 200:
            return (resp.text or "").strip()
        raise RuntimeError(f"OpenAI transcription failed (HTTP {resp.status_code}).")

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

    def _sync_stream(self) -> None:
        if sd is None:
            return
        # PortAudio stop waits for the callback. Never hold the callback lock here.
        with self._device_lock:
            with self._lock:
                need = self._hands_free or self._ptt_active
            stream = self._stream
            if need and stream is None:
                s = sd.InputStream(
                    samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                    blocksize=BLOCK_SAMPLES, callback=self._on_audio,
                )
                try:
                    s.start()
                except Exception:
                    s.close()
                    raise
                self._stream = s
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
            if self._ptt_active:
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
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._voice = None

    def speak(self, text: str, *, on_done: Callable[[], None] | None = None) -> None:
        msg = " ".join((text or "").split())
        if not msg:
            if on_done:
                on_done()
            return
        self.stop()
        self._stop.clear()
        threading.Thread(target=self._run, args=(msg, on_done), name="opendive-tts", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if sd is not None:
            try:
                sd.stop()
            except Exception:
                pass
        with self._lock:
            voice = self._voice
        if voice is not None:
            try:
                voice.Speak("", 3)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
            except Exception:
                pass

    def _run(self, text: str, on_done: Callable[[], None] | None) -> None:
        try:
            api_key = env("OPENAI_API_KEY")
            if api_key and sd is not None:
                try:
                    self._speak_openai(text, api_key)
                    return
                except Exception as exc:
                    log.warning("OpenAI TTS failed, falling back to Windows voice: %s", exc)
            self._speak_sapi(text)
        finally:
            if on_done:
                on_done()

    def _speak_openai(self, text: str, api_key: str) -> None:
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
        if resp.status_code != 200 or self._stop.is_set():
            return
        with wave.open(io.BytesIO(resp.content), "rb") as wav:
            rate, ch, sw = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
            frames = wav.readframes(wav.getnframes())
        dtype = {1: np.int8, 2: np.int16, 4: np.int32}[sw]
        arr = np.frombuffer(frames, dtype=dtype).astype(np.float32) / float(2 ** (8 * sw - 1))
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        if self._stop.is_set() or arr.size == 0:
            return
        sd.play(arr, rate)
        end = time.monotonic() + len(arr) / rate + 0.3
        while time.monotonic() < end and not self._stop.is_set():
            time.sleep(0.05)
        if self._stop.is_set():
            sd.stop()

    def _speak_sapi(self, text: str) -> None:
        if sys.platform != "win32":
            return
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            try:
                voice = comtypes.client.CreateObject("SAPI.SpVoice")
                with self._lock:
                    self._voice = voice
                if not self._stop.is_set():
                    voice.Speak(text, 3)  # async + purge
                    voice.WaitUntilDone(30_000)
            finally:
                with self._lock:
                    self._voice = None
                comtypes.CoUninitialize()
        except Exception as exc:
            log.debug("Windows SAPI TTS unavailable: %s", exc)
