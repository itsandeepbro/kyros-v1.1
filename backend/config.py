"""Runtime configuration, secret storage, and security boundaries for KYROS V1."""

from __future__ import annotations

import json
import os
import re
import secrets
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
DATA_DIR = Path(os.environ.get("KYROS_DATA_DIR", str(PROJECT_ROOT / "data"))).expanduser().resolve()
DB_PATH = Path(os.environ.get("KYROS_DB_PATH", str(DATA_DIR / "kyros_v1.db"))).expanduser().resolve()
SECRETS_PATH = DATA_DIR / "secrets.json"
BRIDGE_TOKEN_PATH = DATA_DIR / ".bridge_token"

BIND_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("KYROS_PORT", "8765") or "8765")

_SECRET_RE = re.compile(
    r"(AIza[0-9A-Za-z_-]{20,}|"
    r"sk-ant-[0-9A-Za-z_-]{16,}|"
    r"sk-or-[0-9A-Za-z_-]{16,}|"
    r"sk-[0-9A-Za-z_-]{16,}|"
    r"gsk_[0-9A-Za-z_-]{16,}|"
    r"ghp_[0-9A-Za-z]{20,}|"
    r"github_pat_[0-9A-Za-z_]{20,}|"
    r"Bearer\s+[0-9A-Za-z._~+/=-]{12,}|"
    r"([?&](?:key|api_key)=)[^&\s]+)",
    re.IGNORECASE,
)

SENSITIVE_NAME_RE = re.compile(
    r"(^|/)\.env(\.|$)|"
    r"(^|/)\.ssh(/|$)|"
    r"(^|/)id_(rsa|ed25519|ecdsa)|"
    r"(^|/)\.git/config$|"
    r"(^|/)secrets\.json$|"
    r"(^|/)\.bridge_token$|"
    r"\.(keystore|jks|pem|p12|key)$|"
    r"(^|/)kyros_v1\.db(-wal|-shm)?$",
    re.IGNORECASE,
)


def ensure_data_dir(data_dir: Path = DATA_DIR) -> None:
    """Create private data directory with owner-only permissions."""
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(data_dir, 0o700)
    except OSError:
        pass


def redact_secrets(text: str) -> str:
    """Strip known API key / token patterns before logging or displaying output."""
    if not text:
        return ""
    return _SECRET_RE.sub(lambda m: f"{m.group(2)}[REDACTED]" if m.group(2) else "[REDACTED]", text)


def load_or_create_bridge_token(token_path: Path = BRIDGE_TOKEN_PATH) -> str:
    """Return persistent high-entropy loopback auth token stored with 0600 permissions."""
    env_tok = (os.environ.get("KYROS_ACCESS_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    ensure_data_dir(token_path.parent)
    if token_path.is_file():
        existing = token_path.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            return existing
    token = secrets.token_urlsafe(32)
    tmp = token_path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    os.replace(tmp, token_path)
    return token


def generate_pairing_code() -> str:
    """Generate an unambiguous 8-character pairing code (XXXX-XXXX) for Termux browser unlock."""
    env_code = (os.environ.get("KYROS_PAIR_CODE") or "").strip().upper()
    if env_code:
        return env_code
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    raw = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


class SecretStore:
    """Backend-only API key & token store (env vars + private 0600 JSON). Never exposed to JS."""

    ALLOWED_KEYS = ("gemini_api_key", "openai_api_key", "search_api_key", "youtube_api_key")
    DYNAMIC_KEY_RE = re.compile(r"^(?:provider|mcp):[A-Za-z0-9_.-]{1,64}$")
    ALIASES = {
        "provider:gemini": "gemini_api_key",
        "provider:openai": "openai_api_key",
    }
    ENV_MAP = {
        "gemini_api_key": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "openai_api_key": ("KYROS_OPENAI_API_KEY", "OPENAI_API_KEY"),
        "provider:anthropic": ("ANTHROPIC_API_KEY",),
        "provider:openrouter": ("OPENROUTER_API_KEY",),
        "provider:groq": ("GROQ_API_KEY",),
        "search_api_key": ("KYROS_SEARCH_API_KEY", "BRAVE_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY"),
        "youtube_api_key": ("KYROS_YOUTUBE_API_KEY", "YOUTUBE_API_KEY"),
    }

    def __init__(self, path: Path = SECRETS_PATH):
        self.path = Path(path)

    def _canon_key(self, name: str) -> str:
        clean = (name or "").strip()
        return self.ALIASES.get(clean, clean)

    def is_allowed_key(self, name: str) -> bool:
        canon = self._canon_key(name)
        return canon in self.ALLOWED_KEYS or bool(self.DYNAMIC_KEY_RE.match(canon))

    def _read_file(self) -> Dict[str, str]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {}
            out: Dict[str, str] = {}
            for k, v in data.items():
                canon = self._canon_key(str(k))
                if self.is_allowed_key(canon) and isinstance(v, str) and v.strip():
                    out[canon] = v.strip()
            return out
        except (OSError, ValueError):
            return {}

    def _write_file(self, payload: Dict[str, str]) -> None:
        ensure_data_dir(self.path.parent)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, self.path)

    def get_key(self, name: str) -> str:
        canon = self._canon_key(name)
        if not self.is_allowed_key(canon):
            return ""
        stored = self._read_file().get(canon, "")
        if stored:
            return stored
        for env_name in self.ENV_MAP.get(canon, ()):
            val = (os.environ.get(env_name) or "").strip()
            if val:
                return val
        return ""

    def set_key(self, name: str, value: str) -> None:
        canon = self._canon_key(name)
        if not self.is_allowed_key(canon):
            raise ValueError(f"Unsupported secret key: {name}")
        data = self._read_file()
        clean = (value or "").strip()
        if clean:
            data[canon] = clean
        else:
            data.pop(canon, None)
        self._write_file(data)

    def get_provider_key(self, provider_id: str) -> str:
        return self.get_key(f"provider:{provider_id}")

    def set_provider_key(self, provider_id: str, value: str) -> None:
        self.set_key(f"provider:{provider_id}", value)

    def get_mcp_token(self, server_id: str) -> str:
        return self.get_key(f"mcp:{server_id}")

    def set_mcp_token(self, server_id: str, value: str) -> None:
        self.set_key(f"mcp:{server_id}", value)

    def status_for(self, name: str) -> Dict[str, Any]:
        canon = self._canon_key(name)
        file_map = self._read_file()
        val = self.get_key(canon)
        source = "none"
        if file_map.get(canon):
            source = "vault"
        elif val:
            source = "env"
        return {
            "configured": bool(val),
            "source": source,
            "hint": f"...{val[-4:]}" if len(val) >= 8 else ("set" if val else ""),
        }

    def public_status(self, extra_keys: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
        """Return safe configured booleans and last-4 hints without ever exposing full secrets."""
        keys = list(self.ALLOWED_KEYS)
        for k in list(self._read_file().keys()) + list(self.ENV_MAP.keys()) + list(extra_keys or []):
            canon = self._canon_key(k)
            if self.is_allowed_key(canon) and canon not in keys:
                keys.append(canon)
        return {k: self.status_for(k) for k in keys}


def validate_endpoint_url(raw_url: str, allow_tcp_loopback: bool = False) -> str:
    """Allow remote HTTPS URLs or HTTP (and optional TCP) strictly on loopback hosts."""
    cleaned = (raw_url or "").strip()
    parsed = urllib.parse.urlparse(cleaned)
    allowed_schemes = ("http", "https", "tcp") if allow_tcp_loopback else ("http", "https")
    if parsed.scheme not in allowed_schemes:
        raise ValueError(f"Endpoint URL must start with {'/'.join(s + '://' for s in allowed_schemes)}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Endpoint URL must contain a valid hostname.")
    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    if parsed.scheme in ("http", "tcp") and not is_loopback:
        raise ValueError("Remote endpoints must use HTTPS; plain HTTP/TCP is restricted to 127.0.0.1/localhost.")
    return cleaned.rstrip("/")


def parse_workspace_roots(
    extra_roots: Optional[List[str]] = None,
    primary_root: Optional[Path] = None,
) -> List[Path]:
    """Build canonical list of approved workspace roots for Termux file/git operations."""
    candidates: List[str] = [str(primary_root or PROJECT_ROOT)]
    env_roots = (os.environ.get("KYROS_WORKSPACES") or "").strip()
    if env_roots:
        for part in env_roots.replace(",", os.pathsep).split(os.pathsep):
            if part.strip():
                candidates.append(part.strip())
    for item in extra_roots or []:
        if item and item.strip():
            candidates.append(item.strip())

    resolved: List[Path] = []
    seen = set()
    for raw in candidates:
        try:
            p = Path(os.path.expanduser(raw)).resolve()
        except OSError:
            continue
        if p.exists() and p.is_dir():
            s = str(p)
            if s not in seen and not is_sensitive_path(p):
                seen.add(s)
                resolved.append(p)
    return resolved


def is_sensitive_path(path: Path) -> bool:
    """Return True if path points to credentials, SSH keys, env files, or KYROS secrets."""
    norm = str(path.resolve()).replace("\\", "/")
    return bool(SENSITIVE_NAME_RE.search(norm))


def resolve_safe_path(raw_path: str, roots: List[Path]) -> Path:
    """Resolve raw_path strictly within approved roots while blocking sensitive dotfiles."""
    if not raw_path or "\x00" in raw_path:
        raise ValueError("Invalid path.")
    candidate = Path(os.path.expanduser(raw_path.strip()))
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    resolved = candidate.resolve()
    if is_sensitive_path(resolved):
        raise PermissionError("Access to credential, secret, or database internals is blocked.")
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return resolved
        except ValueError:
            continue
    raise PermissionError("Path is outside approved KYROS workspace roots.")


@dataclass
class RuntimeConfig:
    project_root: Path = PROJECT_ROOT
    web_dir: Path = WEB_DIR
    data_dir: Path = DATA_DIR
    db_path: Path = DB_PATH
    host: str = BIND_HOST
    port: int = DEFAULT_PORT
    default_gemini_model: str = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    default_openai_base_url: str = (
        os.environ.get("KYROS_OPENAI_BASE_URL") or "http://127.0.0.1:11434/v1"
    ).strip().rstrip("/")
    default_openai_model: str = (os.environ.get("KYROS_OPENAI_MODEL") or "chat-gpt 6").strip()


# ---------------------------------------------------------------------------
# Central validated configuration (KYROS x ITACHI v2)
# ---------------------------------------------------------------------------
CENTRAL_CONFIG_DEFAULTS: Dict[str, Any] = {
    "OWNER_TIMEZONE": "Asia/Kolkata",
    "PERSONAL_TIME": "13:00-15:00",
    "WORK_PREPARATION_TIME": "14:50",
    "WORK_START": "15:00",
    "FOCUS_REVIEW_TIME": "15:10",
    "UPLOAD_CADENCE_DAYS": 3,
    "ADDITIONAL_SPENDING_LIMIT_INR": 0,
    "AUTONOMY_MODE": "Observer",
    "DISCIPLINE_MODE": "Disabled",
    "RESOURCE_PROFILE": "Balanced",
    "EXECUTION_PROFILE": "Interactive",
    "SHUTDOWN_AFTER_OVERNIGHT": False,
    "UI_MODE": "kyros",
}

CENTRAL_CONFIG_CHOICES: Dict[str, List[str]] = {
    "AUTONOMY_MODE": ["Observer", "Balanced", "Autonomous"],
    "DISCIPLINE_MODE": ["Disabled", "Gentle", "Contextual", "Authorized Enforcement"],
    "RESOURCE_PROFILE": ["Eco", "Balanced", "Performance", "Gaming", "Recording", "Heavy AI"],
    "EXECUTION_PROFILE": ["Interactive", "Overnight"],
    "UI_MODE": ["kyros", "itachi"],
}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def validate_central_config(candidate: Dict[str, Any], base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Merge ``candidate`` over ``base`` (defaults) and validate every central config key.

    Raises ValueError for invalid values; returns the complete validated mapping.
    """
    merged: Dict[str, Any] = dict(CENTRAL_CONFIG_DEFAULTS)
    for src in (base or {}, candidate or {}):
        for k, v in src.items():
            if k in merged:
                merged[k] = v

    tz = str(merged.get("OWNER_TIMEZONE") or "").strip()
    if not tz or "/" not in tz and tz.upper() != "UTC":
        raise ValueError("OWNER_TIMEZONE must be an IANA timezone like Asia/Kolkata.")
    merged["OWNER_TIMEZONE"] = tz

    for key in ("PERSONAL_TIME",):
        val = str(merged.get(key) or "").strip()
        parts = val.split("-")
        if len(parts) != 2 or not all(_HHMM_RE.match(p.strip()) for p in parts):
            raise ValueError(f"{key} must be a HH:MM-HH:MM range.")
        merged[key] = "-".join(p.strip() for p in parts)

    for key in ("WORK_PREPARATION_TIME", "WORK_START", "FOCUS_REVIEW_TIME"):
        val = str(merged.get(key) or "").strip()
        if not _HHMM_RE.match(val):
            raise ValueError(f"{key} must be HH:MM (24h).")
        merged[key] = val

    try:
        cadence = int(merged.get("UPLOAD_CADENCE_DAYS"))
    except (TypeError, ValueError):
        raise ValueError("UPLOAD_CADENCE_DAYS must be an integer between 1 and 30.")
    if not (1 <= cadence <= 30):
        raise ValueError("UPLOAD_CADENCE_DAYS must be between 1 and 30.")
    merged["UPLOAD_CADENCE_DAYS"] = cadence

    limit = merged.get("ADDITIONAL_SPENDING_LIMIT_INR", 0)
    try:
        limit_f = float(limit)
    except (TypeError, ValueError):
        raise ValueError("ADDITIONAL_SPENDING_LIMIT_INR must be a number.")
    if limit_f < 0:
        raise ValueError("ADDITIONAL_SPENDING_LIMIT_INR cannot be negative.")
    merged["ADDITIONAL_SPENDING_LIMIT_INR"] = int(limit_f) if limit_f == int(limit_f) else limit_f

    for key, choices in CENTRAL_CONFIG_CHOICES.items():
        val = str(merged.get(key) or "").strip()
        match = next((c for c in choices if c.lower() == val.lower()), None)
        if not match:
            raise ValueError(f"{key} must be one of: {', '.join(choices)}.")
        merged[key] = match

    merged["SHUTDOWN_AFTER_OVERNIGHT"] = bool(merged.get("SHUTDOWN_AFTER_OVERNIGHT"))
    return merged


def get_central_config(db: Any) -> Dict[str, Any]:
    """Read the central config from DB settings, validated against defaults."""
    settings = db.get_all_settings() if db is not None else {}
    try:
        return validate_central_config(settings)
    except ValueError:
        # never let one bad stored value break the runtime: fall back per-key
        out = dict(CENTRAL_CONFIG_DEFAULTS)
        for k in CENTRAL_CONFIG_DEFAULTS:
            if k in settings:
                try:
                    out.update(validate_central_config({k: settings[k]}, out))
                except ValueError:
                    pass
        return out
