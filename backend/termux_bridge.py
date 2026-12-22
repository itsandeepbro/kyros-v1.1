"""Termux-native device telemetry, Termux:API wrappers, and allowlisted command runner."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import platform
import queue
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import wave
from collections import OrderedDict
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import is_sensitive_path, redact_secrets, resolve_safe_path

MAX_OUTPUT_CHARS = 16000


def _run_argv(
    argv: List[str],
    cwd: Optional[Path] = None,
    timeout: float = 8.0,
    stdin_text: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute an explicit argv list with shell=False and capture stdout, stderr, and exit_code."""
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        duration_ms = round((time.monotonic() - started) * 1000)
        stdout = redact_secrets(proc.stdout or "")
        stderr = redact_secrets(proc.stderr or "")
        truncated = len(stdout) > MAX_OUTPUT_CHARS or len(stderr) > MAX_OUTPUT_CHARS
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "timed_out": False,
            "duration_ms": duration_ms,
            "stdout": stdout[:MAX_OUTPUT_CHARS],
            "stderr": stderr[:MAX_OUTPUT_CHARS],
            "truncated": truncated,
            "argv": argv,
        }
    except subprocess.TimeoutExpired as exc:
        duration_ms = round((time.monotonic() - started) * 1000)
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        err = exc.stderr if isinstance(exc.stderr, str) else ""
        return {
            "ok": False,
            "exit_code": -1,
            "timed_out": True,
            "duration_ms": duration_ms,
            "stdout": redact_secrets(out)[:MAX_OUTPUT_CHARS],
            "stderr": redact_secrets(err or f"Command timed out after {timeout}s.")[:MAX_OUTPUT_CHARS],
            "truncated": False,
            "argv": argv,
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "exit_code": 127,
            "timed_out": False,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "stdout": "",
            "stderr": f"Executable not found: {argv[0]}",
            "truncated": False,
            "argv": argv,
        }
    except OSError as exc:
        return {
            "ok": False,
            "exit_code": -1,
            "timed_out": False,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "stdout": "",
            "stderr": redact_secrets(str(exc)),
            "truncated": False,
            "argv": argv,
        }


def _read_meminfo() -> Dict[str, Optional[int]]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return {"total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}
    vals_kb: Dict[str, int] = {}
    try:
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if ":" not in line:
                continue
            k, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                vals_kb[k.strip()] = int(parts[0])
    except OSError:
        return {"total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}

    total_kb = vals_kb.get("MemTotal")
    avail_kb = vals_kb.get("MemAvailable", vals_kb.get("MemFree"))
    if total_kb is None or avail_kb is None or total_kb <= 0:
        return {"total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}
    total_b = total_kb * 1024
    avail_b = avail_kb * 1024
    used_b = max(0, total_b - avail_b)
    pct = round((used_b / total_b) * 100, 1)
    return {
        "total_bytes": total_b,
        "available_bytes": avail_b,
        "used_bytes": used_b,
        "percent_used": pct,
    }


def _read_storage(probe_path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path("/data") if Path("/data").exists() else (probe_path or Path.home())
    try:
        st = os.statvfs(str(target))
        total_b = st.f_frsize * st.f_blocks
        avail_b = st.f_frsize * st.f_bavail
        used_b = max(0, total_b - (st.f_frsize * st.f_bfree))
        pct = round((used_b / total_b) * 100, 1) if total_b > 0 else None
        return {
            "mount": str(target),
            "total_bytes": total_b,
            "available_bytes": avail_b,
            "used_bytes": used_b,
            "percent_used": pct,
        }
    except OSError:
        return {"mount": str(target), "total_bytes": None, "available_bytes": None, "used_bytes": None, "percent_used": None}


def _getprop(prop: str) -> str:
    gp = shutil.which("getprop")
    if not gp:
        return ""
    res = _run_argv([gp, prop], timeout=1.5)
    return res["stdout"].strip() if res["ok"] else ""


def get_termux_battery() -> Dict[str, Any]:
    """Query termux-battery-status with a short timeout so missing Termux:API never stalls."""
    bin_path = shutil.which("termux-battery-status")
    if not bin_path:
        return {"available": False, "source": "unavailable", "reason": "termux-battery-status binary not found"}
    res = _run_argv([bin_path], timeout=2.5)
    if not res["ok"]:
        reason = "Termux:API timed out (companion app may not be running)" if res["timed_out"] else (res["stderr"] or "Termux:API error")
        return {"available": False, "source": "termux-api", "reason": reason}
    try:
        data = json.loads(res["stdout"])
        status_val = data.get("status")
        if not status_val and "is_charging" in data:
            status_val = "CHARGING" if data.get("is_charging") else "DISCHARGING"
        return {
            "available": True,
            "source": "termux-api",
            "percentage": data.get("percentage"),
            "status": status_val,
            "plugged": data.get("plugged"),
            "health": data.get("health"),
            "temperature": data.get("temperature"),
        }
    except ValueError:
        return {"available": False, "source": "termux-api", "reason": "Invalid JSON from termux-battery-status"}


def get_device_telemetry(workspace_probe: Optional[Path] = None) -> Dict[str, Any]:
    """Gather genuine Termux/Android hardware, OS, RAM, storage, and battery statistics."""
    manufacturer = _getprop("ro.product.manufacturer")
    model = _getprop("ro.product.model")
    android_release = _getprop("ro.build.version.release")
    android_sdk = _getprop("ro.build.version.sdk")

    device_name = " ".join(part for part in (manufacturer, model) if part).strip()
    return {
        "ok": True,
        "source": "termux-backend",
        "ram": _read_meminfo(),
        "storage": _read_storage(workspace_probe),
        "device": {
            "model": device_name or None,
            "manufacturer": manufacturer or None,
            "android_version": android_release or None,
            "sdk": android_sdk or None,
            "platform": platform.platform(),
            "arch": platform.machine(),
            "python_version": platform.python_version(),
        },
        "battery": get_termux_battery(),
    }


TERMUX_API_BINARIES = {
    "battery": "termux-battery-status",
    "info": "termux-info",
    "notify": "termux-notification",
    "notification_list": "termux-notification-list",
    "toast": "termux-toast",
    "clipboard_get": "termux-clipboard-get",
    "clipboard_set": "termux-clipboard-set",
    "tts_speak": "termux-tts-speak",
    "tts_engines": "termux-tts-engines",
    "speech_to_text": "termux-speech-to-text",
    "torch": "termux-torch",
    "open_url": "termux-open-url",
    "brightness": "termux-brightness",
    "volume": "termux-volume",
}


def get_tts_engines() -> Dict[str, Any]:
    """Query offline/installed Android TTS engines via termux-tts-engines."""
    exe = shutil.which("termux-tts-engines")
    if not exe:
        return {"ok": False, "engines": [], "error": "termux-tts-engines is not installed in PATH."}
    res = _run_argv([exe], timeout=3.0)
    if not res["ok"]:
        return {"ok": False, "engines": [], "error": res.get("stderr") or "Failed querying TTS engines."}
    try:
        raw = json.loads(res["stdout"]) if res["stdout"].strip() else []
        return {"ok": True, "engines": raw if isinstance(raw, list) else []}
    except ValueError:
        return {"ok": False, "engines": [], "error": "Invalid JSON from termux-tts-engines."}


def run_termux_speech_to_text(timeout: float = 12.0) -> Dict[str, Any]:
    """Invoke Android Termux SpeechRecognizer (`termux-speech-to-text`) for offline voice capture."""
    exe = shutil.which("termux-speech-to-text")
    if not exe:
        return {
            "ok": False,
            "text": "",
            "error": "termux-speech-to-text is not installed in PATH. Install termux-api package and Termux:API Android app.",
        }
    res = _run_argv([exe], timeout=timeout)
    if not res["ok"]:
        if res.get("timed_out"):
            err = "termux-speech-to-text timed out. Ensure Termux:API Android app is installed with Microphone permission."
        else:
            err = res.get("stderr") or "termux-speech-to-text failed. Check Termux:API app & Microphone permission."
        return {"ok": False, "text": "", "error": err}
    recognized = (res.get("stdout") or "").strip()
    if not recognized:
        return {
            "ok": False,
            "text": "",
            "error": "No speech captured by termux-speech-to-text. Speak clearly or check Termux:API Microphone permission.",
        }
    return {"ok": True, "text": recognized, "source": "termux-speech-to-text"}


def run_termux_tts_speak(text: str, engine: str = "", pitch: Optional[float] = None, rate: Optional[float] = None) -> Dict[str, Any]:
    """Speak text aloud via offline Android Termux:API (`termux-tts-speak`)."""
    clean = (text or "").strip()[:800]
    if not clean:
        return {"ok": False, "error": "Text is required for TTS."}
    exe = shutil.which("termux-tts-speak")
    if not exe:
        return {"ok": False, "error": "termux-tts-speak is not installed in PATH."}
    argv = [exe]
    if engine and re.match(r"^[A-Za-z0-9_.]+$", engine.strip()):
        argv.extend(["-e", engine.strip()])
    if pitch is not None:
        argv.extend(["-p", str(max(0.5, min(2.0, float(pitch))))])
    if rate is not None:
        argv.extend(["-r", str(max(0.5, min(2.0, float(rate))))])
    argv.append(clean)
    res = _run_argv(argv, timeout=20.0)
    return {"ok": res["ok"], "source": "termux-tts-speak", "stderr": res.get("stderr", ""), "exit_code": res["exit_code"]}


def _find_whisper_cli() -> Optional[str]:
    env_bin = os.environ.get("KYROS_WHISPER_CLI", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for cand in (
        Path.home() / "whisper.cpp" / "build" / "bin" / "whisper-cli",
        Path.home() / "whisper.cpp" / "bin" / "whisper-cli",
        Path.home() / "whisper.cpp" / "main",
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("whisper-cli")


def _find_whisper_model() -> Optional[Path]:
    env_m = os.environ.get("KYROS_WHISPER_MODEL", "").strip()
    if env_m and Path(env_m).is_file():
        return Path(env_m)
    models_root = Path.home() / "models"
    if models_root.is_dir():
        preferred = (
            "ggml-tiny.en-q5_1.bin",
            "ggml-tiny.en.bin",
            "ggml-base.en-q5_1.bin",
            "ggml-tiny.bin",
            "ggml-base.bin",
        )
        for name in preferred:
            cand = models_root / name
            if cand.is_file():
                return cand
        for child in sorted(models_root.glob("ggml-*.bin")):
            if child.is_file():
                return child
    return None


_WHISPER_PROMPT = "Kyros."

_WHISPER_HALLUCINATIONS = {
    "thanos",
    "take it",
    "take it, take it",
    "please welcome",
    "please welcome.",
    "you",
    "thank you",
    "thank you.",
    "thanks",
    "thanks for watching",
    "thank you for watching",
    "bye",
    "bye.",
    "hmm",
    "uh",
    "um",
    "now",
    "i",
    "the",
    "a",
    "okay",
    "ok",
    "so",
    "yes",
    "no",
    "yeah",
    "huh",
    "ah",
    "oh",
    "please subscribe",
    "subscribe",
    "silence",
    "music",
    "blank_audio",
}

_WHISPER_REPEAT_RE = re.compile(r"\b(.{3,80}?)((?:\s+\1\b){1,})", re.IGNORECASE)


def _clean_whisper_transcript(raw: str) -> str:
    txt = str(raw or "")
    # Strip Whisper non-speech marker tags, brackets, and timestamps
    txt = re.sub(r"\[[^\]]*\]|\([^)]*\)|<\|[^|]*\|>", " ", txt)
    txt = " ".join(txt.split()).strip()
    if not txt:
        return ""
    norm = txt.lower().strip(" .,!?:;\"'")
    if norm in _WHISPER_HALLUCINATIONS:
        # Idle noise / boilerplate hallucination from whisper on near-silence
        return ""
    # Collapse looped hallucinations like "open app open app open app"
    prev = None
    while prev != txt:
        prev = txt
        txt = _WHISPER_REPEAT_RE.sub(r"\1", txt)
    txt = " ".join(txt.split()).strip()
    if txt.lower().strip(" .,!?:;\"'") in _WHISPER_HALLUCINATIONS:
        return ""
    return txt


def stop_audio_playback() -> None:
    """Stop any active Piper/paplay/legacy Termux TTS playback so replies never overlap or repeat."""
    for pat in ("paplay", "play", "piper", "termux-tts-speak"):
        try:
            subprocess.run(
                ["pkill", "-x", pat],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
        except Exception:
            pass
    # Termux TTS wrapper may run as a script/process with a longer cmdline
    try:
        subprocess.run(
            ["pkill", "-f", "termux-tts-speak"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
    except Exception:
        pass


def transcribe_wav_whisper(wav_path: Path, timeout: float = 12.0) -> Dict[str, Any]:
    """Transcribe a 16kHz WAV file offline using whisper-server (:8086) or whisper-cli."""
    if not wav_path.is_file():
        return {"ok": False, "text": "", "error": "WAV audio file not found."}

    whisper_url = os.environ.get("KYROS_WHISPER_SERVER_URL", "http://127.0.0.1:8086/inference")
    # 1. Try resident whisper-server for sub-second latency
    try:
        parsed = urllib.request.urlparse(whisper_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8086
        with socket.create_connection((host, port), timeout=0.4):
            pass
        boundary = f"----KyrosWhisper{uuid.uuid4().hex}"
        wav_bytes = wav_path.read_bytes()
        parts: List[bytes] = []
        # Greedy, deterministic decoding with tiny.en: no temperature fallback,
        # no timestamps, non-speech suppression, and a short domain prompt.
        for k, v in (
            ("language", "en"),
            ("temperature", "0.0"),
            ("temperature_inc", "0.0"),
            ("no_timestamps", "true"),
            ("suppress_non_speech", "true"),
            ("prompt", _WHISPER_PROMPT),
            ("response_format", "json"),
        ):
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
            )
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{wav_path.name}\"\r\nContent-Type: audio/wav\r\n\r\n".encode("utf-8")
            + wav_bytes
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        payload = b"".join(parts)
        req = urllib.request.Request(
            whisper_url,
            data=payload,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", "replace"))
        txt = _clean_whisper_transcript(obj.get("text") or "")
        if txt:
            return {"ok": True, "text": txt, "source": "whisper.cpp"}
        return {"ok": False, "text": "", "error": "Whisper heard no speech."}
    except Exception:
        pass

    # 2. Fallback to whisper-cli subprocess
    cli = _find_whisper_cli()
    model = _find_whisper_model()
    if cli and model:
        res = _run_argv(
            [
                cli, "-m", str(model), "-f", str(wav_path),
                "-nt", "-np", "-t", "4", "-l", "en",
                "-nf", "-sns", "-bs", "2", "-bo", "2",
                "--prompt", _WHISPER_PROMPT,
            ],
            timeout=max(12.0, timeout),
        )
        if res.get("ok"):
            txt = _clean_whisper_transcript(res.get("stdout") or "")
            if txt:
                return {"ok": True, "text": txt, "source": "whisper.cpp-cli"}
            return {"ok": False, "text": "", "error": "Whisper CLI heard no speech."}
        return {"ok": False, "text": "", "error": res.get("stderr") or "whisper-cli failed."}

    return {"ok": False, "text": "", "error": "whisper.cpp server/CLI or ggml model not installed."}


def _find_vosk_model_dir() -> Optional[Path]:
    env_dir = os.environ.get("KYROS_VOSK_MODEL", "").strip()
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    models_root = Path.home() / "models"
    if models_root.is_dir():
        preferred = models_root / "vosk-model-small-en-in-0.4"
        if preferred.is_dir():
            return preferred
        for child in sorted(models_root.iterdir()):
            if child.is_dir() and "vosk" in child.name.lower():
                return child
    return None


def _transcribe_vosk_bounded(wav_path: Path, model_dir: Path, timeout: float = 5.0) -> Dict[str, Any]:
    """Optional bounded Indian-English Vosk fallback with a fast WAV sanity check."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            rate = wf.getframerate()
            frames = wf.getnframes()
            if channels != 1 or width != 2 or rate <= 0 or frames <= 0 or (frames / float(rate)) > 30.0:
                return {"ok": False, "text": "", "error": "WAV not suitable for bounded Vosk fallback."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": "", "error": f"Invalid WAV for Vosk: {exc}"}
    try:
        import importlib.util

        if importlib.util.find_spec("vosk") is None:
            return {"ok": False, "text": "", "error": "vosk module not installed."}
    except Exception:
        return {"ok": False, "text": "", "error": "vosk module not available."}

    box: Dict[str, Any] = {}

    def _work() -> None:
        try:
            import vosk  # type: ignore

            with wave.open(str(wav_path), "rb") as wf:
                model = vosk.Model(str(model_dir))
                rec = vosk.KaldiRecognizer(model, wf.getframerate())
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    rec.AcceptWaveform(data)
                final_obj = json.loads(rec.FinalResult() or "{}")
                txt = str(final_obj.get("text") or "").strip()
                if txt:
                    box["res"] = {"ok": True, "text": txt, "source": "vosk-en-in", "engine": "vosk"}
                else:
                    box["res"] = {"ok": False, "text": "", "error": "Vosk heard no recognizable speech."}
        except Exception as exc:  # noqa: BLE001
            box["res"] = {"ok": False, "text": "", "error": f"Vosk failed: {exc}"}

    worker = threading.Thread(target=_work, daemon=True)
    worker.start()
    worker.join(max(0.5, float(timeout)))
    if worker.is_alive() or "res" not in box:
        return {"ok": False, "text": "", "error": "Vosk transcription timed out."}
    return box["res"]


def transcribe_audio_blob(audio_bytes: bytes, mime_type: str = "audio/wav") -> Dict[str, Any]:
    """Transcribe an uploaded audio blob locally using whisper.cpp first, then Vosk fallback."""
    if not audio_bytes:
        return {"ok": False, "text": "", "error": "Empty audio payload."}

    low_mime = (mime_type or "").lower()
    ext = ".wav" if "wav" in low_mime else (".ogg" if "ogg" in low_mime else ".webm")
    if ext != ".wav" and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        ext = ".wav"

    with tempfile.TemporaryDirectory(prefix="kyros_stt_") as tmpdir:
        in_path = Path(tmpdir) / f"input{ext}"
        in_path.write_bytes(audio_bytes)
        wav_path = in_path
        if ext != ".wav":
            sox_exe = shutil.which("sox")
            ffmpeg_exe = shutil.which("ffmpeg")
            converted = Path(tmpdir) / "input.wav"
            if ffmpeg_exe:
                conv_res = _run_argv([ffmpeg_exe, "-y", "-i", str(in_path), "-ar", "16000", "-ac", "1", str(converted)], timeout=12.0)
                if conv_res["ok"] and converted.is_file():
                    wav_path = converted
            elif sox_exe and ext == ".ogg":
                conv_res = _run_argv([sox_exe, str(in_path), "-r", "16000", "-c", "1", "-b", "16", str(converted)], timeout=10.0)
                if conv_res["ok"] and converted.is_file():
                    wav_path = converted
            if wav_path != converted:
                return {
                    "ok": False,
                    "text": "",
                    "error": f"Audio format {ext} requires WAV input or ffmpeg installed for conversion.",
                }

        w_res = transcribe_wav_whisper(wav_path)
        if w_res.get("ok"):
            return w_res

        # Optional Indian-English Vosk fallback on empty/garbled whisper output.
        vmodel_dir = _find_vosk_model_dir()
        if vmodel_dir:
            v_res = _transcribe_vosk_bounded(wav_path, vmodel_dir)
            if v_res.get("ok"):
                return v_res
        return w_res


def _find_piper_setup() -> Tuple[Optional[str], Optional[Path], Optional[Path]]:
    piper_bin = shutil.which("piper")
    voices_dir = Path(os.environ.get("PIPER_VOICE_PATH") or (Path.home() / "piper-voices"))
    model_path: Optional[Path] = None
    if voices_dir.is_dir():
        for name in ("en_GB-alan-medium.onnx", "en_GB-northern_english_male-medium.onnx", "en_US-ryan-medium.onnx"):
            cand = voices_dir / name
            if cand.is_file():
                model_path = cand
                break
        if model_path is None:
            for cand in sorted(voices_dir.glob("*.onnx")):
                if cand.is_file():
                    model_path = cand
                    break
    return piper_bin, (voices_dir if voices_dir.is_dir() else None), model_path


def ensure_scifi_sfx(sfx_dir: Optional[Path] = None) -> Dict[str, Path]:
    """Generate clean procedural Sci-Fi J.A.R.V.I.S. SFX WAVs via SoX if not cached yet."""
    target_dir = sfx_dir or (Path.home() / ".kyros-wake" / "sfx")
    target_dir.mkdir(parents=True, exist_ok=True)
    sox_exe = shutil.which("sox")
    specs: Dict[str, List[List[str]]] = {
        "wake": [
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P1__", "synth", "0.08", "sine", "880", "fade", "q", "0.008", "0.08", "0.02", "gain", "-11"],
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P2__", "synth", "0.14", "sine", "1318.5", "fade", "q", "0.008", "0.14", "0.045", "gain", "-10"],
        ],
        "thinking": [
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P1__", "synth", "0.06", "sine", "1046.5", "fade", "q", "0.005", "0.06", "0.02", "gain", "-13"],
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P2__", "synth", "0.07", "sine", "1567.9", "fade", "q", "0.005", "0.07", "0.025", "gain", "-13"],
        ],
        "done": [
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P1__", "synth", "0.07", "sine", "783.99", "fade", "q", "0.005", "0.07", "0.02", "gain", "-13"],
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P2__", "synth", "0.12", "sine", "1174.66", "fade", "q", "0.008", "0.12", "0.045", "gain", "-12"],
        ],
        "error": [
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P1__", "synth", "0.09", "sine", "349.2", "fade", "q", "0.005", "0.09", "0.02", "gain", "-11"],
            ["-n", "-r", "22050", "-c", "1", "-b", "16", "__P2__", "synth", "0.12", "sine", "261.6", "fade", "q", "0.005", "0.12", "0.04", "gain", "-11"],
        ],
    }
    out_paths: Dict[str, Path] = {}
    for kind, parts in specs.items():
        final_wav = target_dir / f"{kind}.wav"
        out_paths[kind] = final_wav
        if final_wav.is_file() and final_wav.stat().st_size > 1000:
            continue
        if not sox_exe:
            continue
        with tempfile.TemporaryDirectory(prefix="kyros_sfx_") as tmp:
            t1 = Path(tmp) / "p1.wav"
            t2 = Path(tmp) / "p2.wav"
            a1 = [x.replace("__P1__", str(t1)) for x in parts[0]]
            a2 = [x.replace("__P2__", str(t2)) for x in parts[1]]
            r1 = _run_argv([sox_exe, *a1], timeout=4.0)
            r2 = _run_argv([sox_exe, *a2], timeout=4.0)
            if r1["ok"] and r2["ok"] and t1.is_file() and t2.is_file():
                _run_argv([sox_exe, str(t1), str(t2), str(final_wav)], timeout=4.0)
    return out_paths


_PIPER_CACHE_LOCK = threading.RLock()
_PIPER_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_PIPER_CACHE_MAX = 48
_PIPER_STATS = {"hits_memory": 0, "hits_disk": 0, "misses": 0}
_PIPER_CACHE_DIR = Path(os.environ.get("KYROS_PIPER_CACHE_DIR") or (Path(tempfile.gettempdir()) / "kyros_piper_cache"))


def _piper_cache_dir() -> Path:
    _PIPER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _PIPER_CACHE_DIR


def _piper_cache_key(text: str, jarvis_fx: bool, model_stem: str) -> str:
    raw = f"{model_stem}|{'fx' if jarvis_fx else 'plain'}|{text}".encode("utf-8", "replace")
    return hashlib.sha256(raw).hexdigest()


def _piper_cache_get(key: str) -> Optional[bytes]:
    with _PIPER_CACHE_LOCK:
        mem = _PIPER_CACHE.get(key)
        if mem is not None:
            _PIPER_CACHE.move_to_end(key)
            _PIPER_STATS["hits_memory"] += 1
            return mem
    disk = _piper_cache_dir() / f"{key}.wav"
    try:
        if disk.is_file() and disk.stat().st_size > 44:
            data = disk.read_bytes()
            with _PIPER_CACHE_LOCK:
                _PIPER_CACHE[key] = data
                _PIPER_CACHE.move_to_end(key)
                while len(_PIPER_CACHE) > _PIPER_CACHE_MAX:
                    _PIPER_CACHE.popitem(last=False)
                _PIPER_STATS["hits_disk"] += 1
            return data
    except OSError:
        pass
    return None


def _piper_cache_put(key: str, wav_bytes: bytes) -> None:
    with _PIPER_CACHE_LOCK:
        _PIPER_CACHE[key] = wav_bytes
        _PIPER_CACHE.move_to_end(key)
        while len(_PIPER_CACHE) > _PIPER_CACHE_MAX:
            _PIPER_CACHE.popitem(last=False)
    try:
        target = _piper_cache_dir() / f"{key}.wav"
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(wav_bytes)
        os.replace(tmp, target)
        with _PIPER_CACHE_LOCK:
            files = sorted(_piper_cache_dir().glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[_PIPER_CACHE_MAX:]:
                try:
                    old.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def piper_cache_stats() -> Dict[str, Any]:
    with _PIPER_CACHE_LOCK:
        return {
            "entries_memory": len(_PIPER_CACHE),
            "cache_dir": str(_PIPER_CACHE_DIR),
            **dict(_PIPER_STATS),
        }


def clear_piper_cache() -> None:
    with _PIPER_CACHE_LOCK:
        _PIPER_CACHE.clear()
        for key in list(_PIPER_STATS.keys()):
            _PIPER_STATS[key] = 0
    try:
        for f in _piper_cache_dir().glob("*.wav"):
            try:
                f.unlink()
            except OSError:
                pass
    except OSError:
        pass


_HINGLISH_DEVANAGARI = {
    "क्या": "kyaa", "कैसे": "kaise", "कहाँ": "kahaan", "कहां": "kahaan",
    "है": "hai", "हैं": "hain", "था": "tha", "थी": "thee", "हूँ": "hoon", "हूं": "hoon",
    "मैं": "main", "आप": "aap", "तुम": "tum", "मेरा": "mera", "मेरी": "meri",
    "नमस्ते": "namaste", "ठीक": "theek", "करो": "karoh", "करना": "karnaa",
    "नहीं": "nahee", "हाँ": "haan", "हां": "haan", "भाई": "bhaai",
    "हाल": "haal", "आज": "aaj", "कल": "kal", "अभी": "abhee", "चलो": "chaloh",
    "पैसा": "paisaa", "बताओ": "batao", "सुनो": "suno", "कृपया": "kripya",
    "धन्यवाद": "dhanyavaad", "शुक्रिया": "shukriya", "क्यों": "kyon", "क्या ": "kyaa ",
}

_ROMAN_HINGLISH_POLISH = {
    "kya": "kyaa", "kyu": "kyoon", "kyun": "kyoon", "nahi": "nahee",
    "haan": "haan", "accha": "achha", "achha": "achha", "theek": "theek",
    "karo": "karoh", "karna": "karnaa", "bhai": "bhaai", "abhi": "abhee",
    "chalo": "chaloh", "paisa": "paisaa", "matlab": "matlab", "yaar": "yaar",
    "mujhe": "mujhe", "tumhe": "tumhe", "humein": "humein", "kripya": "kripya",
}


def _normalize_hinglish_tts(text: str) -> str:
    """Translate leftover Devanagari + polish common Roman Hinglish for Piper's en_GB voice."""
    out = str(text or "")
    # Longest-first so compounds (e.g. "क्या हाल") win over partial tokens.
    for src, dst in sorted(_HINGLISH_DEVANAGARI.items(), key=lambda kv: -len(kv[0])):
        if src in out:
            out = out.replace(src, dst)
    def _roman_repl(match: re.Match) -> str:
        token = match.group(0)
        repl = _ROMAN_HINGLISH_POLISH.get(token.lower())
        if not repl:
            return token
        if token.isupper():
            return repl.upper()
        if token[:1].isupper():
            return repl[:1].upper() + repl[1:]
        return repl
    out = re.sub(r"[A-Za-z]+", _roman_repl, out)
    # Collapse duplicate whitespace introduced by transliteration and normalize punctuation spacing.
    out = re.sub(r"\s+", " ", out)
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    return out.strip()


def normalize_tts_text(text: str) -> str:
    """Sanitize + pronunciation-dictionary normalize + Hinglish code-switch normalization."""
    clean = re.sub(r"```[\s\S]*?```", " code block omitted. ", text or "")
    clean = re.sub(r"https?://\S+", "", clean)
    clean = " ".join(re.sub(r"[`*_#>~|•◈⚡★↗]", " ", clean).split()).strip()
    if not clean:
        return ""
    try:
        from .voice_ops import normalize_for_tts

        clean = normalize_for_tts(clean)
    except Exception:
        pass
    clean = _normalize_hinglish_tts(clean)
    return clean[:750].strip()


def _split_sentence_chunks(text: str, max_chars: int = 240) -> List[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+", str(text or "").strip()) if p.strip()]
    if not parts:
        return []
    chunks: List[str] = []
    buf = ""
    for part in parts:
        while len(part) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(part[:max_chars])
            part = part[max_chars:]
        cand = f"{buf} {part}".strip() if buf else part
        if len(cand) <= max_chars:
            buf = cand
        else:
            if buf:
                chunks.append(buf)
            buf = part
    if buf:
        chunks.append(buf)
    return chunks


def _piper_setup(sample_rate: int = 22050) -> Dict[str, Any]:
    piper_bin, voices_dir, model_path = _find_piper_setup()
    if not piper_bin or not voices_dir or not model_path:
        return {"ok": False, "error": "Piper binary or en_GB-alan-medium.onnx not found in ~/piper-voices."}
    model_stem = model_path.stem
    cfg_json = Path(str(model_path) + ".json")
    if cfg_json.is_file():
        try:
            sample_rate = int((json.loads(cfg_json.read_text(encoding="utf-8")).get("audio") or {}).get("sample_rate") or 22050)
        except Exception:
            sample_rate = 22050
    env = dict(os.environ)
    env["PIPER_VOICE_PATH"] = str(voices_dir)
    return {
        "ok": True,
        "piper_bin": piper_bin,
        "voices_dir": voices_dir,
        "model_path": model_path,
        "model_stem": model_stem,
        "sample_rate": sample_rate,
        "env": env,
        "sox_exe": shutil.which("sox"),
    }


def _float32_to_wav_bytes(raw_bytes: bytes, sample_rate: int) -> bytes:
    n_samples = len(raw_bytes) // 4
    if n_samples <= 0:
        return b""
    floats = struct.unpack(f"<{n_samples}f", raw_bytes[: n_samples * 4])
    pcm16 = struct.pack(
        f"<{n_samples}h",
        *(max(-32767, min(32767, int(f * 28000))) for f in floats),
    )
    with tempfile.TemporaryDirectory(prefix="kyros_piper_wav_") as tmp:
        wav_path = Path(tmp) / "speech.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm16)
        return wav_path.read_bytes()


def _piper_synth_bytes_blocking(clean: str, jarvis_fx: bool) -> Dict[str, Any]:
    started = time.monotonic()
    setup = _piper_setup()
    if not setup.get("ok"):
        return setup
    model_stem = setup["model_stem"]
    sample_rate = int(setup["sample_rate"])
    cache_key = _piper_cache_key(clean, jarvis_fx, model_stem)
    cached = _piper_cache_get(cache_key)
    if cached is not None:
        return {
            "ok": True,
            "engine": "piper",
            "voice": model_stem,
            "wav_bytes": cached,
            "cached": True,
            "cache_key": cache_key,
            "synthesis_ms": round((time.monotonic() - started) * 1000.0, 1),
        }
    with _PIPER_CACHE_LOCK:
        _PIPER_STATS["misses"] += 1
    chunks = _split_sentence_chunks(clean)
    if not chunks:
        return {"ok": False, "error": "Text is required for Piper TTS."}
    # Piper's CLI reads newline-delimited sentences from stdin in warm model-load order.
    piper_text = "\n".join(chunks)
    try:
        with subprocess.Popen(
            [setup["piper_bin"], "-m", model_stem, "--output-raw", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=setup["env"],
        ) as proc:
            out_raw, err_raw = proc.communicate(piper_text.encode("utf-8"), timeout=20.0)
            rc = proc.returncode
        if rc != 0 or not out_raw:
            err_txt = (err_raw or b"").decode("utf-8", "replace").strip()
            return {"ok": False, "error": err_txt or "Piper produced empty audio."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Piper synthesis timed out after 20s."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"Piper synthesis failed: {exc}"}

    wav_bytes = b""
    sox_exe = setup.get("sox_exe")
    if sox_exe:
        fx_args = (
            ["gain", "-7", "highpass", "90", "compand", "0.02,0.12", "-60,-60,-22,-10,0,-3", "treble", "+2.5", "tempo", "1.06", "pitch", "-35", "reverb", "10", "40", "30", "0", "norm", "-2"]
            if jarvis_fx
            else ["gain", "-5", "norm", "-2"]
        )
        try:
            with tempfile.TemporaryDirectory(prefix="kyros_piper_fx_") as tmp:
                out_wav = Path(tmp) / "fx.wav"
                with subprocess.Popen(
                    [
                        sox_exe, "-t", "raw", "-r", str(sample_rate), "-e", "floating-point",
                        "-b", "32", "-c", "1", "-", "-e", "signed-integer", "-b", "16",
                        "-c", "1", str(out_wav), *fx_args,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                ) as fx:
                    _, fx_err = fx.communicate(out_raw, timeout=12.0)
                    fx_rc = fx.returncode
                if fx_rc == 0 and out_wav.is_file() and out_wav.stat().st_size > 44:
                    wav_bytes = out_wav.read_bytes()
        except Exception:
            wav_bytes = b""
    if not wav_bytes:
        wav_bytes = _float32_to_wav_bytes(out_raw, sample_rate)
    if not wav_bytes:
        return {"ok": False, "error": "Piper audio conversion produced empty WAV."}
    _piper_cache_put(cache_key, wav_bytes)
    return {
        "ok": True,
        "engine": "piper",
        "voice": model_stem,
        "wav_bytes": wav_bytes,
        "cached": False,
        "cache_key": cache_key,
        "chunks": len(chunks),
        "synthesis_ms": round((time.monotonic() - started) * 1000.0, 1),
    }


class _PiperWorker:
    """Persistent single background worker + sentence-chunk queue (no per-call thread churn)."""

    def __init__(self) -> None:
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._start_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def _ensure_started(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="kyros-piper-worker", daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        while True:
            job = self._queue.get()
            try:
                holder = job["holder"]
                try:
                    holder["result"] = _piper_synth_bytes_blocking(job["text"], job["jarvis_fx"])
                except Exception as exc:  # noqa: BLE001
                    holder["result"] = {"ok": False, "error": f"Piper worker failed: {exc}"}
                finally:
                    job["event"].set()
            finally:
                self._queue.task_done()

    def submit(self, text: str, jarvis_fx: bool) -> Dict[str, Any]:
        self._ensure_started()
        event = threading.Event()
        holder: Dict[str, Any] = {}
        self._queue.put({"text": text, "jarvis_fx": jarvis_fx, "event": event, "holder": holder})
        if not event.wait(timeout=32.0):
            return {"ok": False, "error": "Piper worker queue timed out."}
        return holder.get("result") or {"ok": False, "error": "Piper worker returned no result."}


_PIPER_WORKER = _PiperWorker()


def synthesize_piper_wav(text: str, out_wav: Path, jarvis_fx: bool = True) -> Dict[str, Any]:
    """Synthesize offline J.A.R.V.I.S.-style speech via persistent Piper worker + WAV cache."""
    clean = normalize_tts_text(text)
    if not clean:
        return {"ok": False, "error": "Text is required for Piper TTS."}
    res = _PIPER_WORKER.submit(clean, bool(jarvis_fx))
    if not res.get("ok"):
        return res
    try:
        out_wav = Path(out_wav)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        out_wav.write_bytes(res["wav_bytes"])
    except OSError as exc:
        return {"ok": False, "error": f"Could not write Piper WAV: {exc}"}
    return {
        "ok": True,
        "engine": "piper",
        "voice": res.get("voice", "en_GB-alan-medium"),
        "wav_path": str(out_wav),
        "cached": bool(res.get("cached")),
        "synthesis_ms": res.get("synthesis_ms"),
        "normalized_text": clean,
    }


def synthesize_piper_tts(text: str, jarvis_fx: bool = True) -> Dict[str, Any]:
    """Synthesize J.A.R.V.I.S.-style Piper WAV audio as base64 for /api/tts."""
    clean = normalize_tts_text(text)
    if not clean:
        return {"ok": False, "error": "Text is required for Piper TTS."}
    res = _PIPER_WORKER.submit(clean, bool(jarvis_fx))
    if not res.get("ok"):
        return res
    return {
        "ok": True,
        "engine": "piper",
        "voice": res.get("voice", "en_GB-alan-medium"),
        "mime_type": "audio/wav",
        "audio_base64": base64.b64encode(res["wav_bytes"]).decode("ascii"),
        "cached": bool(res.get("cached")),
        "synthesis_ms": res.get("synthesis_ms"),
        "normalized_text": clean,
    }


def play_wav_sync(wav_path: Path, timeout: float = 25.0) -> bool:
    """Play a WAV file cleanly via PulseAudio OpenSL_ES_sink (blocking until playback completes)."""
    if not wav_path.is_file() or wav_path.stat().st_size <= 44:
        return False
    subprocess.run(["pulseaudio", "--start", "--exit-idle-time=-1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stop_audio_playback()
    paplay = shutil.which("paplay")
    play_bin = shutil.which("play")
    if paplay:
        cmd = [paplay, "--device=OpenSL_ES_sink", "--client-name=kyros-tts", str(wav_path)]
    elif play_bin:
        cmd = [play_bin, "-q", str(wav_path)]
    else:
        return False
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        return res.returncode == 0
    except Exception:
        return False


def get_voice_capabilities() -> Dict[str, Any]:
    piper_bin, _, piper_model = _find_piper_setup()
    return {
        "whisper_cli": bool(_find_whisper_cli()),
        "whisper_model": str(_find_whisper_model() or ""),
        "piper_bin": bool(piper_bin),
        "piper_model": str(piper_model or ""),
        "vosk_model": str(_find_vosk_model_dir() or ""),
        "sox": bool(shutil.which("sox")),
    }


def synthesize_edge_tts(text: str, voice: str = "en-IN-PrabhatNeural") -> Dict[str, Any]:
    """Synthesize natural neural speech via edge-tts when online and installed."""
    clean = (text or "").strip()[:800]
    if not clean:
        return {"ok": False, "error": "Text is required for TTS."}
    selected_voice = voice if re.match(r"^[A-Za-z0-9_-]+$", voice or "") else "en-IN-PrabhatNeural"
    try:
        import edge_tts  # type: ignore

        async def _synth() -> bytes:
            comm = edge_tts.Communicate(clean, selected_voice)
            chunks: List[bytes] = []
            async for item in comm.stream():
                if item.get("type") == "audio" and item.get("data"):
                    chunks.append(item["data"])
            return b"".join(chunks)

        audio_bytes = asyncio.run(_synth())
        if audio_bytes:
            return {
                "ok": True,
                "engine": "edge-tts",
                "voice": selected_voice,
                "mime_type": "audio/mpeg",
                "audio_base64": base64.b64encode(audio_bytes).decode("ascii"),
            }
        return {"ok": False, "error": "edge-tts returned empty audio."}
    except ImportError:
        return {"ok": False, "error": "edge-tts is not installed."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"edge-tts failed: {exc}"}


def probe_termux_api() -> Dict[str, Dict[str, Any]]:
    """Report which Termux:API CLI binaries exist in PATH."""
    out: Dict[str, Dict[str, Any]] = {}
    for action, binary in TERMUX_API_BINARIES.items():
        path = shutil.which(binary)
        out[action] = {
            "binary": binary,
            "installed": bool(path),
            "requires_approval": action in ("brightness", "volume"),
        }
    return out


def termux_api_requires_approval(action: str) -> Optional[Tuple[str, str]]:
    if action == "brightness":
        return ("Change screen brightness via Termux:API", "Modifies Android display brightness setting.")
    if action == "volume":
        return ("Change device audio volume via Termux:API", "Modifies Android audio stream volume.")
    return None


def run_termux_api(action: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Execute an allowlisted Termux:API command cleanly with shell=False."""
    if action not in TERMUX_API_BINARIES:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": f"Unsupported Termux:API action: {action}"}
    binary = TERMUX_API_BINARIES[action]
    exe = shutil.which(binary)
    if not exe:
        return {"ok": False, "exit_code": 127, "stdout": "", "stderr": f"{binary} is not installed in PATH."}

    if action == "battery":
        return _run_argv([exe], timeout=3.0)
    if action == "info":
        return _run_argv([exe], timeout=4.0)
    if action == "clipboard_get":
        return _run_argv([exe], timeout=3.0)
    if action == "clipboard_set":
        text = str(params.get("text") or "")
        return _run_argv([exe], timeout=3.0, stdin_text=text)
    if action == "toast":
        text = str(params.get("text") or "KYROS update").strip()[:160]
        return _run_argv([exe, text], timeout=3.0)
    if action == "notify":
        title = str(params.get("title") or "KYROS Study Reminder").strip()[:100]
        content = str(params.get("content") or "").strip()[:300]
        nid = str(params.get("id") or "kyros_reminder").strip()[:40]
        return _run_argv([exe, "--id", nid, "--title", title, "--content", content], timeout=3.5)
    if action == "tts_speak":
        text = str(params.get("text") or "").strip()[:500]
        if not text:
            return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "Text is required for speech."}
        return _run_argv([exe, text], timeout=6.0)
    if action == "brightness":
        level = max(0, min(255, int(params.get("level", 128))))
        return _run_argv([exe, str(level)], timeout=3.0)
    if action == "volume":
        stream = str(params.get("stream") or "music")
        if stream not in ("alarm", "call", "music", "notification", "ring", "system"):
            return {"ok": False, "exit_code": 1, "stdout": "", "stderr": f"Invalid audio stream: {stream}"}
        vol = max(0, min(15, int(params.get("volume", 5))))
        return _run_argv([exe, stream, str(vol)], timeout=3.0)
    return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "Unhandled Termux:API action."}


# ---------------------------------------------------------------------------
# Strict Allowlisted Termux & Workspace Command Execution
# ---------------------------------------------------------------------------
READ_ONLY_ACTIONS = {
    "pwd",
    "ls_dir",
    "read_file",
    "git_status",
    "git_log",
    "git_diff_stat",
    "git_branch",
    "disk_usage",
    "system_info",
}

APPROVAL_REQUIRED_ACTIONS = {
    "write_file",
    "delete_file",
    "make_dir",
    "run_tests",
}


def inspect_command_plan(
    action: str, params: Dict[str, Any], roots: List[Path]
) -> Dict[str, Any]:
    """Validate an allowlisted command action and classify whether approval is required."""
    if action not in READ_ONLY_ACTIONS and action not in APPROVAL_REQUIRED_ACTIONS:
        raise PermissionError(
            f"Action '{action}' is not in the KYROS command allowlist. Unrestricted shell execution is blocked."
        )

    target_raw = str(params.get("path") or ".")
    resolved = resolve_safe_path(target_raw, roots)

    if action in READ_ONLY_ACTIONS:
        return {
            "action": action,
            "requires_approval": False,
            "resolved_path": str(resolved),
            "summary": f"Run safe read-only action '{action}'",
            "consequence": "Read-only inspection inside approved workspace.",
        }

    if action == "delete_file":
        if not resolved.exists():
            raise FileNotFoundError(f"File not found: {resolved}")
        if resolved.is_dir():
            raise PermissionError("Recursive directory deletion is blocked. Only single workspace files can be deleted.")
        return {
            "action": action,
            "requires_approval": True,
            "resolved_path": str(resolved),
            "summary": f"Delete file {resolved.name}",
            "consequence": f"Permanently deletes {resolved} inside workspace.",
        }

    if action == "write_file":
        exists = resolved.exists()
        byte_count = len(str(params.get("content") or "").encode("utf-8"))
        return {
            "action": action,
            "requires_approval": True,
            "resolved_path": str(resolved),
            "summary": f"{'Overwrite' if exists else 'Create'} file {resolved.name}",
            "consequence": f"{'Overwrites existing' if exists else 'Creates new'} file at {resolved} ({byte_count} bytes).",
        }

    if action == "make_dir":
        return {
            "action": action,
            "requires_approval": True,
            "resolved_path": str(resolved),
            "summary": f"Create directory {resolved.name}",
            "consequence": f"Creates folder at {resolved}.",
        }

    return {
        "action": action,
        "requires_approval": True,
        "resolved_path": str(resolved),
        "summary": "Run Python unit tests inside workspace",
        "consequence": f"Executes `python3 -m unittest` inside {resolved}.",
    }


def execute_allowlisted_command(
    action: str, params: Dict[str, Any], roots: List[Path]
) -> Dict[str, Any]:
    """Execute a previously validated allowlisted action with shell=False and path containment."""
    plan = inspect_command_plan(action, params, roots)
    target = Path(plan["resolved_path"])

    if action == "pwd":
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 1,
            "stdout": "\n".join(str(r) for r in roots),
            "stderr": "",
            "argv": ["pwd"],
        }

    if action == "ls_dir":
        if not target.is_dir():
            return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": f"Not a directory: {target}", "argv": ["ls"]}
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:120]:
            if is_sensitive_path(child):
                continue
            kind = "DIR " if child.is_dir() else "FILE"
            size = "-" if child.is_dir() else f"{child.stat().st_size}B"
            entries.append(f"{kind}  {size:>8}  {child.name}")
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": "\n".join(entries) or "(empty directory)",
            "stderr": "",
            "argv": ["ls", str(target)],
        }

    if action == "read_file":
        if not target.is_file():
            return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": f"File not found: {target}", "argv": ["cat"]}
        raw = target.read_bytes()
        text = redact_secrets(raw[:32768].decode("utf-8", "replace"))
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": text,
            "stderr": "" if len(raw) <= 32768 else "(truncated at 32 KB)",
            "truncated": len(raw) > 32768,
            "argv": ["cat", str(target)],
        }

    if action == "git_status":
        repo_dir = target if target.is_dir() else target.parent
        return _run_argv(["git", "-C", str(repo_dir), "status", "--short", "--branch"], timeout=6.0)

    if action == "git_log":
        repo_dir = target if target.is_dir() else target.parent
        limit = max(1, min(20, int(params.get("limit", 8))))
        return _run_argv(["git", "-C", str(repo_dir), "log", f"-n{limit}", "--oneline"], timeout=6.0)

    if action == "git_diff_stat":
        repo_dir = target if target.is_dir() else target.parent
        return _run_argv(["git", "-C", str(repo_dir), "diff", "--stat"], timeout=6.0)

    if action == "git_branch":
        repo_dir = target if target.is_dir() else target.parent
        return _run_argv(["git", "-C", str(repo_dir), "branch", "--list"], timeout=6.0)

    if action == "disk_usage":
        probe = "/data" if Path("/data").exists() else str(roots[0])
        return _run_argv(["df", "-h", probe], timeout=4.0)

    if action == "system_info":
        u = _run_argv(["uname", "-a"], timeout=3.0)
        py = _run_argv(["python3", "--version"], timeout=3.0)
        return {
            "ok": u["ok"] and py["ok"],
            "exit_code": 0 if (u["ok"] and py["ok"]) else 1,
            "duration_ms": u["duration_ms"] + py["duration_ms"],
            "stdout": f"{u['stdout'].strip()}\n{py['stdout'].strip()}",
            "stderr": (u["stderr"] + "\n" + py["stderr"]).strip(),
            "argv": ["uname -a", "python3 --version"],
        }

    if action == "write_file":
        content = str(params.get("content") or "")
        if len(content.encode("utf-8")) > 256_000:
            return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": "File write limited to 256 KB.", "argv": ["write_file"]}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": f"Wrote {len(content.encode('utf-8'))} bytes to {target}",
            "stderr": "",
            "argv": ["write_file", str(target)],
        }

    if action == "delete_file":
        target.unlink()
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": f"Deleted {target}",
            "stderr": "",
            "argv": ["unlink", str(target)],
        }

    if action == "make_dir":
        target.mkdir(parents=True, exist_ok=True)
        return {
            "ok": True,
            "exit_code": 0,
            "duration_ms": 2,
            "stdout": f"Directory ready: {target}",
            "stderr": "",
            "argv": ["mkdir", str(target)],
        }

    if action == "run_tests":
        cwd = target if target.is_dir() else target.parent
        return _run_argv(["python3", "-m", "unittest", "discover", "-s", "tests"], cwd=cwd, timeout=30.0)

    return {"ok": False, "exit_code": 1, "duration_ms": 1, "stdout": "", "stderr": "Unsupported action.", "argv": []}
