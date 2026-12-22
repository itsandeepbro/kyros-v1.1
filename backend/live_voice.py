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
                parts = ((sc.get("modelTurn") or {}).get("parts") or []) if isinstance(sc.get("modelTurn"), dict) else []
                for part in parts:
                    inline = part.get("inlineData") if isinstance(part, dict) else None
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
            "ok": bool(audio_chunks) or turn_complete,
            "model": self.model,
            "output_rate_hz": self.OUTPUT_RATE_HZ,
            "audio_pcm": b"".join(audio_chunks),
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
    ):
        self.guardian = guardian
        self.secret_store = secret_store
        self.voice_ops = voice_ops
        self.model = str(model or DEFAULT_LIVE_MODEL)
        self.probe_ttl = max(30.0, float(probe_ttl))
        self.whisper_url = (whisper_url or os.environ.get("KYROS_WHISPER_SERVER_URL") or DEFAULT_WHISPER_SERVER_URL).rstrip("/")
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
