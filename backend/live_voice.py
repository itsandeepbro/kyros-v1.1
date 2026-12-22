"""Gated Gemini Live WebSocket adapter with strict local fallback.

Phase 4: stdlib-only WebSocket client (ssl + socket) for Gemini Live
BidiGenerateContent at 16 kHz PCM up / 24 kHz PCM down.  Live voice is strictly
gated on an empirical probe, the GUARDIAN quota ledger, and the presence guard.
Whenever Live is offline, throttled, gated, or fails its handshake, callers get
a clean fallback descriptor to local ``whisper-server :8086`` + Piper.

The handshake client below is intentionally minimal and bounded: idle sessions
and clients that stop sending audio are auto-closed so no quota can leak.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

GEMINI_WS_HOST = "generativelanguage.googleapis.com"
GEMINI_WS_PATH = "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
GEMINI_WS_URL = f"wss://{GEMINI_WS_HOST}{GEMINI_WS_PATH}"

LIVE_MODELS: Tuple[str, ...] = (
    "gemini-2.5-flash-native-audio-latest",
    "gemini-3.1-flash-live-preview",
)
DEFAULT_LIVE_MODEL = LIVE_MODELS[0]

INPUT_SAMPLE_RATE_HZ = 16000
OUTPUT_SAMPLE_RATE_HZ = 24000
DEFAULT_IDLE_TIMEOUT_S = 15.0
DEFAULT_MAX_SESSION_S = 120.0
DEFAULT_PROBE_TTL_S = 300.0

DEFAULT_WHISPER_SERVER_URL = "http://127.0.0.1:8086"
LOCAL_FALLBACK_TTS_VOICE = "en_GB-alan-medium"

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def pcm16_to_wav(pcm16_le: bytes, sample_rate: int = OUTPUT_SAMPLE_RATE_HZ) -> bytes:
    """Wrap raw signed 16-bit little-endian mono PCM in a valid RIFF/WAVE container."""
    pcm = bytes(pcm16_le or b"")
    if len(pcm) % 2:
        pcm = pcm[:-1]
    data_len = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_len,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        int(sample_rate),
        int(sample_rate) * 2,
        2,
        16,
        b"data",
        data_len,
    )
    return header + pcm


def wav_to_pcm16k(wav_bytes: bytes, target_rate: int = INPUT_SAMPLE_RATE_HZ) -> bytes:
    """Decode a WAV blob, downmix to mono, resample to 16 kHz, and return PCM16 LE."""
    raw_in = bytes(wav_bytes or b"")
    if not raw_in:
        raise ValueError("Empty WAV payload.")
    with wave.open(io.BytesIO(raw_in), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.getnframes()
        if rate <= 0 or frames <= 0:
            raise ValueError("WAV contains no audio frames.")
        if (frames / float(rate)) > 30.0:
            raise ValueError("WAV exceeds 30 second limit.")
        raw = wf.readframes(frames)
    if width == 1:
        samples = [(b - 128) / 128.0 for b in raw]
    elif width == 2:
        samples = [v[0] / 32768.0 for v in struct.iter_unpack("<h", raw[: (len(raw) // 2) * 2])]
    elif width == 3:
        samples = []
        for i in range(0, len(raw) - 2, 3):
            samples.append(int.from_bytes(raw[i:i + 3], "little", signed=True) / 8388608.0)
    elif width == 4:
        samples = [v[0] / 2147483648.0 for v in struct.iter_unpack("<i", raw[: (len(raw) // 4) * 4])]
    else:
        raise ValueError(f"Unsupported WAV sample width: {width}")
    if channels > 1:
        mono = []
        for i in range(0, len(samples) - channels + 1, channels):
            mono.append(sum(samples[i:i + channels]) / channels)
        samples = mono
    if rate == target_rate:
        out = samples
    elif rate > target_rate:
        ratio = rate / float(target_rate)
        out_len = max(1, int(len(samples) / ratio))
        out = []
        for i in range(out_len):
            start = int(i * ratio)
            end = max(start + 1, min(len(samples), int((i + 1) * ratio)))
            block = samples[start:end]
            out.append(sum(block) / len(block) if block else 0.0)
    else:
        ratio = rate / float(target_rate)
        out_len = max(1, int(len(samples) / ratio))
        out = []
        for i in range(out_len):
            pos = i * ratio
            idx = int(pos)
            frac = pos - idx
            a = samples[idx] if idx < len(samples) else 0.0
            b = samples[idx + 1] if idx + 1 < len(samples) else a
            out.append(a + (b - a) * frac)
    buf = bytearray(len(out) * 2)
    for i, sample in enumerate(out):
        val = max(-32768, min(32767, int(round(sample * 32767.0))))
        struct.pack_into("<h", buf, i * 2, val)
    return bytes(buf)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _redact(text: str, secret: str = "") -> str:
    out = str(text or "")
    if secret:
        out = out.replace(secret, "[redacted]")
    # Strip accidental key query params from any surfaced error text.
    if "key=" in out:
        parts = []
        for token in out.split():
            if "key=" in token:
                token = token.split("key=", 1)[0] + "key=[redacted]"
            parts.append(token)
        out = " ".join(parts)
    return out[:400]


class LiveUnavailable(RuntimeError):
    """Raised when a Live session cannot be opened; carries local fallback info."""

    def __init__(self, reason: str, fallback: Optional[Dict[str, Any]] = None):
        super().__init__(reason)
        self.reason = reason
        self.fallback = fallback or {}


class _RawWebSocket:
    """Minimal RFC6455 client over ``ssl`` + ``socket`` (stdlib only)."""

    def __init__(self, sock: socket.socket, initial: bytes = b""):
        self._sock = sock
        self._buf = bytearray(initial)
        self._send_lock = threading.Lock()
        self.closed = False

    @classmethod
    def connect(cls, url: str, timeout: float = 8.0) -> "_RawWebSocket":
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "wss":
            raise ValueError("Only wss:// Gemini Live endpoints are supported.")
        host = parsed.hostname or GEMINI_WS_HOST
        port = parsed.port or 443
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        raw_sock.settimeout(timeout)
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            request = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "User-Agent: KYROS-V1/Phase4\r\n"
                "\r\n"
            )
            sock.sendall(request.encode("ascii"))
            header = bytearray()
            while b"\r\n\r\n" not in header:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("WebSocket handshake closed before response headers.")
                header.extend(chunk)
                if len(header) > 16384:
                    raise ConnectionError("WebSocket handshake headers too large.")
            head_bytes, rest = bytes(header).split(b"\r\n\r\n", 1)
            status_line = head_bytes.split(b"\r\n", 1)[0].decode("latin1", "replace")
            parts = status_line.split(" ", 2)
            status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            if status != 101:
                raise ConnectionError(f"WebSocket handshake failed: {status_line[:160]}")
            accept = ""
            for line in head_bytes.decode("latin1", "replace").split("\r\n")[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip().lower() == "sec-websocket-accept":
                        accept = v.strip()
            expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            if accept and accept != expected:
                raise ConnectionError("WebSocket handshake accept mismatch.")
            return cls(sock, rest)
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise ConnectionError("WebSocket is closed.")
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def send_json(self, obj: Dict[str, Any]) -> None:
        self.send_text(json.dumps(obj, separators=(",", ":")))

    def _read_exact(self, n: int, timeout: Optional[float]) -> bytes:
        if timeout is not None:
            self._sock.settimeout(max(0.05, timeout))
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("WebSocket closed while reading.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_frame(self, timeout: Optional[float] = 5.0) -> Tuple[int, bytes]:
        header = self._read_exact(2, timeout)
        b0, b1 = header[0], header[1]
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2, timeout))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8, timeout))[0]
        if length > 8 * 1024 * 1024:
            raise ConnectionError("WebSocket frame too large.")
        mask = self._read_exact(4, timeout) if masked else b""
        payload = self._read_exact(length, timeout) if length else b""
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x9:  # ping -> pong
            try:
                self._send_frame(0xA, payload)
            except Exception:
                pass
            return self.recv_frame(timeout)
        if opcode == 0xA:
            return self.recv_frame(timeout)
        return opcode, payload

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self._send_frame(0x8, struct.pack("!H", 1000))
        except Exception:
            pass
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


def _probe_one_model(api_key: str, model: str, timeout: float, connect_timeout: float) -> Dict[str, Any]:
    """Bounded read-only BidiGenerateContent handshake + setup probe for one model."""
    result: Dict[str, Any] = {
        "model": model,
        "ok": False,
        "latency_ms": None,
        "http_status": None,
        "setup_complete": False,
        "error": "",
    }
    url = f"{GEMINI_WS_URL}?key={urllib.parse.quote(api_key, safe='')}"
    started = time.monotonic()
    ws: Optional[_RawWebSocket] = None
    try:
        ws = _RawWebSocket.connect(url, timeout=connect_timeout)
        result["http_status"] = 101
        result["handshake_ms"] = round((time.monotonic() - started) * 1000.0, 1)
        ws.send_json({
            "setup": {
                "model": f"models/{model}",
                "generationConfig": {"responseModalities": ["AUDIO"]},
            }
        })
        deadline = started + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            opcode, payload = ws.recv_frame(timeout=remaining)
            if opcode == 0x8:
                result["error"] = "Server closed during setup."
                break
            if opcode not in (0x1, 0x2):
                continue
            try:
                msg = json.loads(payload.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("setupComplete") is not None:
                result["ok"] = True
                result["setup_complete"] = True
                result["latency_ms"] = round((time.monotonic() - started) * 1000.0, 1)
                break
            if isinstance(msg, dict) and msg.get("error"):
                err = msg["error"]
                if isinstance(err, dict):
                    code = err.get("code")
                    if code is not None:
                        result["http_status"] = code
                    msg_txt = str(err.get("message") or err.get("status") or "")
                else:
                    msg_txt = str(err)
                result["error"] = _redact(msg_txt, api_key)
                if "429" in msg_txt or "quota" in msg_txt.lower() or "resource_exhausted" in msg_txt.lower():
                    result["quota_exhausted"] = True
                break
        if not result["ok"] and not result["error"]:
            result["error"] = "Timed out waiting for setupComplete."
    except socket.timeout:
        result["error"] = "Probe timed out."
    except Exception as exc:  # noqa: BLE001
        msg = _redact(str(exc), api_key)
        result["error"] = msg
        if "429" in msg or "quota" in msg.lower():
            result["quota_exhausted"] = True
    finally:
        if result["latency_ms"] is None:
            result["latency_ms"] = round((time.monotonic() - started) * 1000.0, 1)
        if ws is not None:
            ws.close()
    return result


def probe_gemini_live(
    api_key: str,
    models: Optional[Tuple[str, ...]] = None,
    timeout: float = 6.0,
    connect_timeout: float = 4.0,
) -> Dict[str, Any]:
    """ONE bounded read-only probe of Gemini Live BidiGenerateContent eligibility/latency."""
    clean_key = str(api_key or "").strip()
    target_models = tuple(models or LIVE_MODELS)
    out: Dict[str, Any] = {
        "ok": False,
        "configured": bool(clean_key),
        "probed_at": _now_iso(),
        "endpoint": f"wss://{GEMINI_WS_HOST}{GEMINI_WS_PATH}",
        "models_requested": list(target_models),
        "results": [],
        "free_tier": "unverified",
        "error": "",
    }
    if not clean_key:
        out["error"] = "Gemini API key not configured."
        return out
    all_results: List[Dict[str, Any]] = []
    for model in target_models:
        res = _probe_one_model(clean_key, model, timeout=timeout, connect_timeout=connect_timeout)
        all_results.append(res)
        if res.get("ok"):
            break
        if res.get("quota_exhausted"):
            break
    out["results"] = all_results
    winner = next((r for r in all_results if r.get("ok")), None)
    if winner:
        out["ok"] = True
        out["model"] = winner["model"]
        out["latency_ms"] = winner.get("latency_ms")
        out["http_status"] = winner.get("http_status")
        out["free_tier"] = "handshake_ok_quota_not_assumed"
    else:
        first = all_results[0] if all_results else {}
        out["error"] = first.get("error") or "Gemini Live handshake failed."
        out["http_status"] = first.get("http_status")
        if any(r.get("quota_exhausted") for r in all_results):
            out["free_tier"] = "quota_or_rate_limited"
        else:
            out["free_tier"] = "gate_unavailable"
    return out


class LiveSession:
    """One bounded Gemini Live session (16 kHz in / 24 kHz out) with auto-close."""

    INPUT_RATE_HZ = INPUT_SAMPLE_RATE_HZ
    OUTPUT_RATE_HZ = OUTPUT_SAMPLE_RATE_HZ

    def __init__(
        self,
        ws: Any,
        model: str,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT_S,
        max_duration: float = DEFAULT_MAX_SESSION_S,
        clock=time.monotonic,
    ):
        self.ws = ws
        self.model = model
        self.idle_timeout = max(1.0, float(idle_timeout))
        self.max_duration = max(5.0, float(max_duration))
        self._clock = clock
        self.opened_at = clock()
        self.last_activity = self.opened_at
        self.closed = False
        self.close_reason = ""
        self.interrupted = False
        self.audio_bytes_sent = 0
        self.audio_bytes_received = 0

    def _ensure_open(self) -> None:
        if self.closed:
            raise ConnectionError(f"Live session closed ({self.close_reason or 'closed'}).")
        self.tick()

    def touch(self) -> None:
        self.last_activity = self._clock()

    def tick(self, now: Optional[float] = None) -> bool:
        """Strict idle/max-duration auto-close. Returns True when it closed now."""
        if self.closed:
            return False
        now = self._clock() if now is None else float(now)
        if (now - self.opened_at) >= self.max_duration:
            self.close("max_duration")
            return True
        if (now - self.last_activity) >= self.idle_timeout:
            self.close("idle_timeout")
            return True
        return False

    def send_audio_pcm(self, pcm16_le: bytes, chunk_ms: int = 100) -> int:
        """Stream 16 kHz mono int16 PCM up as base64 realtimeInput chunks."""
        self._ensure_open()
        pcm = bytes(pcm16_le or b"")
        if not pcm:
            return 0
        bytes_per_ms = self.INPUT_RATE_HZ * 2 // 1000
        chunk_size = max(bytes_per_ms, int(bytes_per_ms * max(20, int(chunk_ms))))
        sent = 0
        for off in range(0, len(pcm), chunk_size):
            piece = pcm[off:off + chunk_size]
            if len(piece) % 2:
                piece = piece[:-1]
            if not piece:
                continue
            self.ws.send_json({
                "realtimeInput": {
                    "mediaChunks": [{
                        "mimeType": f"audio/pcm;rate={self.INPUT_RATE_HZ}",
                        "data": base64.b64encode(piece).decode("ascii"),
                    }]
                }
            })
            self.audio_bytes_sent += len(piece)
            sent += 1
        self.touch()
        return sent

    def send_text(self, text: str) -> None:
        """Send one text user turn over the Live session."""
        self._ensure_open()
        self.ws.send_json({
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": str(text or "")}]}],
                "turnComplete": True,
            }
        })
        self.touch()

    def interrupt(self) -> Dict[str, Any]:
        """Barge-in: stop model playback immediately by completing the client turn."""
        self._ensure_open()
        payload = {"clientContent": {"turnComplete": True}}
        self.ws.send_json(payload)
        self.interrupted = True
        self.touch()
        return payload

    def send_goodbye(self) -> None:
        """Explicit goodbye turn before closing the socket."""
        if self.closed:
            return
        try:
            self.ws.send_json({"clientContent": {"turnComplete": True}})
        except Exception:
            pass

    def close(self, reason: str = "client_close") -> None:
        if self.closed:
            return
        self.close_reason = reason
        self.closed = True
        try:
            self.ws.close()
        except Exception:
            pass

    def __enter__(self) -> "LiveSession":
        return self

    def __exit__(self, *args: Any) -> None:
        self.send_goodbye()
        self.close("context_exit")

    def receive_event(self, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
        if self.closed:
            return None
        if self.tick():
            return None
        try:
            opcode, payload = self.ws.recv_frame(timeout=max(0.05, float(timeout)))
        except Exception:
            return None
        if opcode == 0x8:
            self.close("server_close")
            return None
        if opcode not in (0x1, 0x2):
            return None
        self.touch()
        try:
            msg = json.loads(payload.decode("utf-8", "replace"))
        except ValueError:
            return None
        if isinstance(msg, dict):
            self._handle_server_message(msg)
            return msg
        return None

    def _handle_server_message(self, msg: Dict[str, Any]) -> None:
        sc = msg.get("serverContent")
        if not isinstance(sc, dict):
            if msg.get("goAway"):
                self.close("server_go_away")
            return
        if sc.get("interrupted"):
            self.interrupted = True
        parts = ((sc.get("modelTurn") or {}).get("parts") or []) if isinstance(sc.get("modelTurn"), dict) else []
        for part in parts:
            inline = part.get("inlineData") if isinstance(part, dict) else None
            if isinstance(inline, dict) and "data" in inline:
                try:
                    self.audio_bytes_received += len(base64.b64decode(inline["data"]))
                except Exception:
                    pass
        if sc.get("turnComplete") or sc.get("generationComplete"):
            self.touch()

    def receive_turn(self, timeout: float = 3.0, max_events: int = 24) -> Dict[str, Any]:
        """Collect downlink 24 kHz PCM chunks/events until turnComplete or timeout."""
        deadline = self._clock() + max(0.1, float(timeout))
        audio_chunks: List[bytes] = []
        text_parts: List[str] = []
        input_text_parts: List[str] = []
        interrupted = False
        turn_complete = False
        events = 0
        while events < max_events and not turn_complete:
            remaining = deadline - self._clock()
            if remaining <= 0.02:
                break
            msg = self.receive_event(timeout=remaining)
            if msg is None:
                break
            events += 1
            sc = msg.get("serverContent") if isinstance(msg, dict) else None
            if isinstance(sc, dict):
                if sc.get("interrupted"):
                    interrupted = True
                    break
                inp = sc.get("inputTranscription")
                if isinstance(inp, dict) and inp.get("text"):
                    input_text_parts.append(str(inp.get("text")))
                out_tr = sc.get("outputTranscription")
                if isinstance(out_tr, dict) and out_tr.get("text"):
                    text_parts.append(str(out_tr.get("text")))
                parts = ((sc.get("modelTurn") or {}).get("parts") or []) if isinstance(sc.get("modelTurn"), dict) else []
                for part in parts:
                    if not isinstance(part, dict):
                        continue
                    if part.get("text"):
                        text_parts.append(str(part.get("text")))
                    inline = part.get("inlineData")
                    if isinstance(inline, dict) and inline.get("data"):
                        mime = str(inline.get("mimeType") or "")
                        if "audio" in mime or "pcm" in mime:
                            try:
                                audio_chunks.append(base64.b64decode(inline["data"]))
                            except Exception:
                                pass
                if sc.get("turnComplete") or sc.get("generationComplete"):
                    turn_complete = True
        return {
            "ok": bool(audio_chunks) or bool(" ".join(text_parts).strip()) or turn_complete,
            "model": self.model,
            "output_rate_hz": self.OUTPUT_RATE_HZ,
            "audio_pcm": b"".join(audio_chunks),
            "text": " ".join(" ".join(text_parts).split()).strip(),
            "input_text": " ".join(" ".join(input_text_parts).split()).strip(),
            "events": events,
            "interrupted": interrupted,
            "turn_complete": turn_complete,
            "closed": self.closed,
        }

    def status(self) -> Dict[str, Any]:
        return {
            "model": self.model,
            "closed": self.closed,
            "close_reason": self.close_reason,
            "interrupted": self.interrupted,
            "input_rate_hz": self.INPUT_RATE_HZ,
            "output_rate_hz": self.OUTPUT_RATE_HZ,
            "idle_timeout_s": self.idle_timeout,
            "max_duration_s": self.max_duration,
            "audio_bytes_sent": self.audio_bytes_sent,
            "audio_bytes_received": self.audio_bytes_received,
        }


class LiveVoiceBridge:
    """Gate + session factory around Gemini Live with deterministic local fallback."""

    def __init__(
        self,
        guardian: Any = None,
        secret_store: Any = None,
        voice_ops: Any = None,
        model: str = DEFAULT_LIVE_MODEL,
        probe_ttl: float = DEFAULT_PROBE_TTL_S,
        whisper_url: Optional[str] = None,
        db: Any = None,
        chat_fn: Any = None,
        lfm_url: Optional[str] = None,
    ):
        self.guardian = guardian
        self.secret_store = secret_store
        self.voice_ops = voice_ops
        self.db = db
        self.chat_fn = chat_fn
        self.model = str(model or DEFAULT_LIVE_MODEL)
        self.probe_ttl = max(30.0, float(probe_ttl))
        self.whisper_url = (whisper_url or os.environ.get("KYROS_WHISPER_SERVER_URL") or DEFAULT_WHISPER_SERVER_URL).rstrip("/")
        self.lfm_url = (lfm_url or os.environ.get("KYROS_LFM_BASE_URL") or "http://127.0.0.1:8080/v1").rstrip("/")
        self._lock = threading.RLock()
        self._last_probe: Optional[Dict[str, Any]] = None

    def api_key(self) -> str:
        if self.secret_store is None:
            return ""
        try:
            return str(self.secret_store.get_key("gemini_api_key") or "")
        except Exception:
            return ""

    def quota_gate(self) -> Dict[str, Any]:
        if self.guardian is None:
            return {"allowed": True, "reason": "unchecked"}
        try:
            allowed, reason = self.guardian.check_provider_allowed("gemini")
            return {"allowed": bool(allowed), "reason": str(reason)}
        except Exception as exc:  # noqa: BLE001
            return {"allowed": False, "reason": f"guardian_error: {exc}"}

    def local_fallback(self, reason: str = "") -> Dict[str, Any]:
        return {
            "path": "local",
            "degraded": True,
            "reason": str(reason or ""),
            "stt": {
                "engine": "whisper-server",
                "url": self.whisper_url,
                "inference_endpoint": f"{self.whisper_url}/inference",
                "sample_rate_hz": INPUT_SAMPLE_RATE_HZ,
            },
            "tts": {
                "engine": "piper",
                "voice": LOCAL_FALLBACK_TTS_VOICE,
            },
            "fallback_chain": ["gemini-live", "whisper-server:8086", "piper"],
        }

    def status(self) -> Dict[str, Any]:
        configured = bool(self.api_key())
        gate = self.quota_gate()
        guard_state: Dict[str, Any] = {}
        if self.voice_ops is not None:
            try:
                guard_state = self.voice_ops.guard_state()
            except Exception:
                guard_state = {}
        with self._lock:
            probe = dict(self._last_probe) if self._last_probe else None
        probe_ok = bool(probe and probe.get("ok"))
        available = configured and gate.get("allowed", False) and probe_ok
        if not configured:
            reason = "gemini_key_missing"
        elif not gate.get("allowed", False):
            reason = "guardian_throttled"
        elif not probe:
            reason = "probe_required"
        elif not probe_ok:
            reason = "probe_failed"
        else:
            reason = "ok"
        return {
            "ok": True,
            "enabled": available,
            "configured": configured,
            "available": available,
            "gated": not available,
            "gate_reason": reason,
            "quota_gate": gate,
            "model": self.model,
            "models": list(LIVE_MODELS),
            "input_rate_hz": INPUT_SAMPLE_RATE_HZ,
            "output_rate_hz": OUTPUT_SAMPLE_RATE_HZ,
            "idle_timeout_s": DEFAULT_IDLE_TIMEOUT_S,
            "max_duration_s": DEFAULT_MAX_SESSION_S,
            "guard": guard_state,
            "last_probe": probe,
            "fallback": self.local_fallback(reason),
        }

    def probe(self, force: bool = False, probe_fn: Any = None) -> Dict[str, Any]:
        """Run or return the cached bounded read-only Gemini Live probe."""
        with self._lock:
            if (not force) and self._last_probe is not None:
                try:
                    probed_at = str(self._last_probe.get("probed_at") or "")
                    if probed_at:
                        age = time.time() - datetime.fromisoformat(probed_at).timestamp()
                        if age < self.probe_ttl:
                            cached = dict(self._last_probe)
                            cached["cached"] = True
                            return cached
                except Exception:
                    pass
        gate = self.quota_gate()
        if not gate.get("allowed", False):
            res = {
                "ok": False,
                "configured": bool(self.api_key()),
                "probed_at": _now_iso(),
                "error": f"GUARDIAN quota gate: {gate.get('reason')}",
                "quota_gate": gate,
                "free_tier": "gated",
                "results": [],
            }
            with self._lock:
                self._last_probe = res
            return res
        key = self.api_key()
        runner = probe_fn or probe_gemini_live
        result = runner(key) if runner is probe_gemini_live else runner(key, models=LIVE_MODELS)
        if not isinstance(result, dict):
            result = {"ok": False, "error": "Probe returned invalid result."}
        result["cached"] = False
        result["quota_gate"] = gate
        with self._lock:
            self._last_probe = result
        return result

    def last_probe(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return dict(self._last_probe) if self._last_probe else None

    def start(
        self,
        utterance: str = "",
        language: str = "en-IN",
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT_S,
        max_duration: float = DEFAULT_MAX_SESSION_S,
        connect_timeout: float = 6.0,
    ) -> Dict[str, Any]:
        """Open a gated Live session or return a clean local fallback descriptor."""
        if self.voice_ops is not None:
            try:
                decision = self.voice_ops.guard_decision(utterance)
                if not decision.get("speak"):
                    return {
                        "ok": False,
                        "deferred": True,
                        "silent": True,
                        "guard": decision,
                        "fallback": self.local_fallback("guard_defer:" + ",".join(decision.get("reasons") or [])),
                    }
            except Exception:
                pass
        gate = self.quota_gate()
        if not gate.get("allowed", False):
            return {
                "ok": False,
                "deferred": False,
                "reason": "guardian_throttled",
                "error": str(gate.get("reason") or "throttled"),
                "fallback": self.local_fallback("guardian_throttled"),
            }
        key = self.api_key()
        if not key:
            return {
                "ok": False,
                "deferred": False,
                "reason": "gemini_key_missing",
                "error": "Gemini API key not configured.",
                "fallback": self.local_fallback("gemini_key_missing"),
            }
        with self._lock:
            probe = dict(self._last_probe) if self._last_probe else None
        if probe is not None and not probe.get("ok"):
            # Cached failed probe -> degrade immediately without wasting latency.
            try:
                age = time.time() - datetime.fromisoformat(str(probe.get("probed_at") or "")).timestamp()
            except Exception:
                age = self.probe_ttl
            if age < self.probe_ttl:
                return {
                    "ok": False,
                    "deferred": False,
                    "reason": "probe_failed",
                    "error": str(probe.get("error") or "Gemini Live probe failed."),
                    "fallback": self.local_fallback("probe_failed"),
                }
        url = f"{GEMINI_WS_URL}?key={urllib.parse.quote(key, safe='')}"
        ws: Optional[_RawWebSocket] = None
        try:
            ws = _RawWebSocket.connect(url, timeout=connect_timeout)
            ws.send_json({
                "setup": {
                    "model": f"models/{self.model}",
                    "generationConfig": {"responseModalities": ["AUDIO"]},
                    "inputAudioTranscription": {},
                    "outputAudioTranscription": {},
                    "systemInstruction": {
                        "parts": [{"text": "You are KYROS, a concise voice assistant. Reply in the user's language."}]
                    },
                }
            })
            deadline = time.monotonic() + connect_timeout
            ready = False
            last_err = ""
            while time.monotonic() < deadline:
                remaining = max(0.05, deadline - time.monotonic())
                opcode, payload = ws.recv_frame(timeout=remaining)
                if opcode == 0x8:
                    last_err = "Server closed during Live setup."
                    break
                if opcode not in (0x1, 0x2):
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("setupComplete") is not None:
                    ready = True
                    break
                if isinstance(msg, dict) and msg.get("error"):
                    err = msg["error"]
                    last_err = _redact(str(err.get("message") if isinstance(err, dict) else err), key)
                    break
            if not ready:
                raise ConnectionError(last_err or "Gemini Live setup timed out.")
            session = LiveSession(ws, self.model, idle_timeout=idle_timeout, max_duration=max_duration)
            ws = None  # ownership transferred to session
            return {
                "ok": True,
                "session": session,
                "model": self.model,
                "language": str(language or "en-IN"),
                "input_rate_hz": INPUT_SAMPLE_RATE_HZ,
                "output_rate_hz": OUTPUT_SAMPLE_RATE_HZ,
                "fallback": self.local_fallback(""),
            }
        except Exception as exc:  # noqa: BLE001
            if ws is not None:
                ws.close()
            reason = _redact(str(exc), key)
            return {
                "ok": False,
                "deferred": False,
                "reason": "live_handshake_failed",
                "error": reason,
                "fallback": self.local_fallback("live_handshake_failed"),
            }

    def open_session(self, utterance: str = "", **kwargs: Any) -> LiveSession:
        """Raise LiveUnavailable(with .fallback) unless a Live session opens cleanly."""
        res = self.start(utterance, **kwargs)
        if res.get("ok") and isinstance(res.get("session"), LiveSession):
            return res["session"]
        raise LiveUnavailable(str(res.get("reason") or "live_unavailable"), dict(res.get("fallback") or {}))

    def transcribe_local(self, audio_bytes: bytes, filename: str = "audio.wav", timeout: float = 8.0) -> Dict[str, Any]:
        """Fallback STT through local whisper-server :8086 /inference."""
        boundary = f"----kyros{uuid.uuid4().hex}"
        body = bytearray()
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode()
        )
        body.extend(b"Content-Type: audio/wav\r\n\r\n")
        body.extend(bytes(audio_bytes or b""))
        body.extend(f"\r\n--{boundary}\r\n".encode())
        body.extend(b'Content-Disposition: form-data; name="response_format"\r\n\r\njson\r\n')
        body.extend(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"{self.whisper_url}/inference",
            data=bytes(body),
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=max(0.5, float(timeout))) as resp:
                raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw)
            text = str(data.get("text") or "").strip()
            return {"ok": bool(text), "text": text, "engine": "whisper-server", "degraded": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "text": "", "engine": "whisper-server", "degraded": True, "error": str(exc)}

    def synthesize_local(self, text: str, jarvis_fx: bool = True) -> Dict[str, Any]:
        """Fallback TTS through local Piper (normalized via voice_ops inside termux_bridge)."""
        try:
            from .termux_bridge import synthesize_piper_tts

            res = synthesize_piper_tts(text, jarvis_fx=jarvis_fx)
            if isinstance(res, dict):
                res.setdefault("degraded", True)
            return res
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "engine": "piper", "degraded": True, "error": str(exc)}

    def _record_live_metric(self, sample: Dict[str, Any]) -> None:
        if self.voice_ops is None:
            return
        try:
            self.voice_ops.record_metrics(sample, source="live_turn")
        except Exception:
            pass

    def _save_chat_turn(
        self,
        user_text: str,
        assistant_text: str,
        model_used: str = "gemini-live",
        meta: Optional[Dict[str, Any]] = None,
    ) -> str:
        if self.db is None:
            return ""
        try:
            conv_id = ""
            convs = self.db.list_conversations() or []
            existing = next((c for c in convs if c.get("title") == "Voice & HUD"), None)
            if existing:
                conv_id = str(existing.get("id") or "")
            else:
                created = self.db.create_conversation(
                    title="Voice & HUD", agent_id="maya", model_id="lfm2.5-230m"
                )
                conv_id = str(created.get("id") or "")
            if conv_id:
                if user_text:
                    self.db.add_message(conv_id, "user", user_text, meta={"source": "gemini_live"})
                if assistant_text:
                    self.db.add_message(conv_id, "assistant", assistant_text, model_used=model_used, meta=meta or {})
            return conv_id
        except Exception:
            return ""

    def _local_chat(self, user_text: str, timeout: float = 6.0, language: str = "en-IN") -> Dict[str, Any]:
        """Normal local chat/LFM fallback when Live is unavailable."""
        if callable(self.chat_fn):
            try:
                out = self.chat_fn(user_text, language)
                if isinstance(out, dict):
                    return out
                return {"ok": bool(out), "text": str(out or ""), "engine": "chat_fn"}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "text": "", "engine": "chat_fn", "error": str(exc)}
        url = f"{self.lfm_url}/chat/completions"
        payload = {
            "model": "LFM2.5-230M-Q4_K_M.gguf",
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are KYROS (Kairos), an offline-capable J.A.R.V.I.S.-style personal AI assistant. "
                        "Be calm, concise, loyal, and context-aware. Never fabricate tool executions."
                    ),
                },
                {"role": "user", "content": user_text},
            ],
            "max_tokens": 192,
            "temperature": 0.4,
            "stream": False,
        }
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=max(0.5, float(timeout))) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
            choices = body.get("choices") or []
            text = ""
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                text = str(msg.get("content") or "").strip()
            return {"ok": bool(text), "text": text, "engine": "lfm-local", "endpoint": url}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "text": "", "engine": "lfm-local", "endpoint": url, "error": str(exc)}

    def _degraded_turn(
        self,
        pcm: bytes,
        user_text: str,
        language: str,
        timeout: float,
        fallback_reason: str,
        started: float,
        fallback: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        stt_res: Optional[Dict[str, Any]] = None
        stt_started = time.monotonic()
        if not user_text and pcm:
            wav = pcm16_to_wav(pcm, INPUT_SAMPLE_RATE_HZ)
            stt_res = self.transcribe_local(wav, timeout=min(8.0, max(1.0, float(timeout))))
            user_text = str((stt_res or {}).get("text") or "").strip()
        stt_ms = round((time.monotonic() - stt_started) * 1000.0, 2) if stt_res is not None else 0.0
        if not user_text:
            total_ms = round((time.monotonic() - started) * 1000.0, 2)
            self._record_live_metric({
                "path": "live_turn",
                "ok": False,
                "stt_ms": stt_ms or None,
                "route_ms": 0,
                "first_token_ms": 0,
                "first_audio_ms": 0,
                "total_ms": total_ms,
                "meta": {"engine": "local-fallback", "degraded": True, "fallback_reason": fallback_reason},
            })
            return {
                "ok": False,
                "degraded": True,
                "fallback_reason": fallback_reason,
                "error": (stt_res or {}).get("error") or "Could not transcribe audio.",
                "text": "",
                "user_text": "",
                "engine": "local-fallback",
                "fallback": fallback or self.local_fallback(fallback_reason),
            }
        chat_started = time.monotonic()
        chat_res = self._local_chat(user_text, timeout=min(6.0, max(1.0, float(timeout))), language=language)
        route_ms = round((time.monotonic() - chat_started) * 1000.0, 2)
        reply_text = str((chat_res or {}).get("text") or "").strip()
        if not reply_text:
            reply_text = "Local fallback is active, but the local chat model did not respond."
        tts_res = self.synthesize_local(reply_text)
        total_ms = round((time.monotonic() - started) * 1000.0, 2)
        audio_b64 = str((tts_res or {}).get("audio_base64") or "")
        conv_id = self._save_chat_turn(
            user_text,
            reply_text,
            model_used=str((chat_res or {}).get("engine") or "local-fallback"),
            meta={"source": "gemini_live_fallback", "fallback_reason": fallback_reason},
        )
        self._record_live_metric({
            "path": "live_turn",
            "ok": True,
            "stt_ms": stt_ms or None,
            "route_ms": route_ms,
            "first_token_ms": route_ms,
            "first_audio_ms": total_ms,
            "total_ms": total_ms,
            "meta": {
                "engine": "local-fallback",
                "degraded": True,
                "fallback_reason": fallback_reason,
                "stt_engine": (stt_res or {}).get("engine"),
                "tts_ok": bool((tts_res or {}).get("ok")),
            },
        })
        return {
            "ok": True,
            "degraded": True,
            "fallback_reason": str(fallback_reason or "live_unavailable"),
            "text": reply_text,
            "user_text": user_text,
            "audio_base64": audio_b64,
            "mime_type": str((tts_res or {}).get("mime_type") or "audio/wav"),
            "engine": "local-fallback",
            "stt": stt_res or {},
            "tts": tts_res or {},
            "conversation_id": conv_id,
            "language": str(language or "en-IN"),
            "latency_ms": {"stt_ms": stt_ms, "route_ms": route_ms, "total_ms": total_ms},
            "fallback": fallback or self.local_fallback(fallback_reason),
        }

    def run_turn(
        self,
        audio_pcm16: bytes = b"",
        text: str = "",
        language: str = "en-IN",
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        """Run one Gemini Live turn with guard + quota gating and clean local fallback."""
        started = time.monotonic()
        pcm = bytes(audio_pcm16 or b"")
        user_text = str(text or "").strip()
        if self.voice_ops is not None:
            try:
                decision = self.voice_ops.guard_decision(user_text)
                if not decision.get("speak"):
                    return {
                        "ok": True,
                        "speak": False,
                        "silent": True,
                        "deferred": True,
                        "engine": "guard-defer",
                        "guard": decision,
                        "decision": decision,
                        "degraded": False,
                        "fallback_reason": "guard_defer",
                    }
            except Exception:
                pass
        if not pcm and not user_text:
            return {"ok": False, "degraded": False, "error": "Either audio_pcm16 or text is required."}
        session: Optional[LiveSession] = None
        try:
            opened = self.start(
                user_text,
                language=language,
                idle_timeout=max(2.0, min(float(timeout), 15.0)),
                max_duration=max(5.0, float(timeout) + 2.0),
                connect_timeout=min(6.0, max(1.0, float(timeout))),
            )
            if opened.get("deferred") or opened.get("silent"):
                return opened
            if not opened.get("ok") or not isinstance(opened.get("session"), LiveSession):
                raise LiveUnavailable(
                    str(opened.get("reason") or "live_unavailable"),
                    dict(opened.get("fallback") or {}),
                )
            session = opened["session"]
            if pcm:
                session.send_audio_pcm(pcm)
                try:
                    session.ws.send_json({"realtimeInput": {"audioStreamEnd": True}})
                except Exception:
                    pass
            else:
                session.send_text(user_text)
            turn = session.receive_turn(timeout=max(1.0, float(timeout)))
            reply_text = str(turn.get("text") or "").strip()
            if not user_text:
                user_text = str(turn.get("input_text") or "").strip()
            out_pcm = bytes(turn.get("audio_pcm") or b"")
            if not reply_text and out_pcm:
                tr = self.transcribe_local(
                    pcm16_to_wav(out_pcm, OUTPUT_SAMPLE_RATE_HZ),
                    timeout=min(4.0, max(1.0, float(timeout))),
                )
                reply_text = str((tr or {}).get("text") or "").strip()
            if not reply_text and not out_pcm:
                raise LiveUnavailable("live_empty_response", self.local_fallback("live_empty_response"))
            wav_bytes = pcm16_to_wav(out_pcm, OUTPUT_SAMPLE_RATE_HZ) if out_pcm else b""
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            conv_id = self._save_chat_turn(
                user_text or "(voice input)",
                reply_text or "(voice reply)",
                model_used="gemini-live",
                meta={"source": "gemini_live"},
            )
            self._record_live_metric({
                "path": "live_turn",
                "ok": True,
                "route_ms": elapsed_ms,
                "first_token_ms": elapsed_ms,
                "first_audio_ms": elapsed_ms,
                "total_ms": elapsed_ms,
                "meta": {"engine": "gemini-live", "model": self.model, "degraded": False},
            })
            return {
                "ok": True,
                "degraded": False,
                "fallback_reason": "",
                "text": reply_text,
                "user_text": user_text,
                "audio_base64": base64.b64encode(wav_bytes).decode("ascii") if wav_bytes else "",
                "mime_type": "audio/wav",
                "audio_rate_hz": OUTPUT_SAMPLE_RATE_HZ,
                "engine": "gemini-live",
                "model": self.model,
                "language": str(language or "en-IN"),
                "conversation_id": conv_id,
                "latency_ms": {"total_ms": elapsed_ms},
                "session": session.status(),
            }
        except LiveUnavailable as exc:
            return self._degraded_turn(pcm, user_text, language, timeout, exc.reason, started, exc.fallback)
        except Exception as exc:  # noqa: BLE001
            return self._degraded_turn(
                pcm, user_text, language, timeout, f"live_error:{_redact(str(exc))}", started, {}
            )
        finally:
            if session is not None:
                try:
                    session.send_goodbye()
                except Exception:
                    pass
                try:
                    session.close("turn_complete")
                except Exception:
                    pass
