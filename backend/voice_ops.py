"""Voice operations: pronunciation dictionary, presence guard, and latency telemetry.

Stdlib-only Phase 4 support module.  Everything persists in SQLite via
``KyrosDatabase.connect()`` so edits survive restarts and never touch the
secret vault or paid APIs.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DEFAULT_PRONUNCIATIONS: List[Dict[str, Any]] = [
    # Core persona / brands
    {"id": "dict_itachi", "term": "ITACHI", "replacement": "ee TAA chee", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_kyros", "term": "KYROS", "replacement": "KYE ross", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_gemini", "term": "GEMINI", "replacement": "JEM in eye", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_whatsapp", "term": "WhatsApp", "replacement": "WOT saap", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_youtube", "term": "YouTube", "replacement": "YOU tube", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_android", "term": "Android", "replacement": "AN droid", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_chatgpt", "term": "ChatGPT", "replacement": "chat G P T", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_openai", "term": "OpenAI", "replacement": "open A I", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_github", "term": "GitHub", "replacement": "git hub", "category": "brand", "language": "en", "case_sensitive": False},
    {"id": "dict_sqlite", "term": "SQLite", "replacement": "sequel lite", "category": "technical", "language": "en", "case_sensitive": False},
    {"id": "dict_postgres", "term": "PostgreSQL", "replacement": "post gres Q L", "category": "technical", "language": "en", "case_sensitive": False},
    {"id": "dict_json", "term": "JSON", "replacement": "jay son", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_yaml", "term": "YAML", "replacement": "yah mel", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_api", "term": "API", "replacement": "A P I", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_apis", "term": "APIs", "replacement": "A P Is", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_llm", "term": "LLM", "replacement": "L L M", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_ai", "term": "AI", "replacement": "A I", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_inr", "term": "INR", "replacement": "I N R", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_url", "term": "URL", "replacement": "U R L", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_http", "term": "HTTP", "replacement": "H T T P", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_https", "term": "HTTPS", "replacement": "H T T P S", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_gpu", "term": "GPU", "replacement": "G P U", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_cpu", "term": "CPU", "replacement": "C P U", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_cli", "term": "CLI", "replacement": "C L I", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_tts", "term": "TTS", "replacement": "T T S", "category": "acronym", "language": "en", "case_sensitive": True},
    {"id": "dict_stt", "term": "STT", "replacement": "S T T", "category": "acronym", "language": "en", "case_sensitive": True},
    # Hinglish / Hindi-English code-switching normalization to Piper-friendly Roman forms
    {"id": "dict_hinglish_kya", "term": "क्या", "replacement": "kyaa", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_kaise", "term": "कैसे", "replacement": "kaise", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_hai", "term": "है", "replacement": "hai", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_main", "term": "मैं", "replacement": "main", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_aap", "term": "आप", "replacement": "aap", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_namaste", "term": "नमस्ते", "replacement": "namaste", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_theek", "term": "ठीक", "replacement": "theek", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_karo", "term": "करो", "replacement": "karoh", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_nahi", "term": "नहीं", "replacement": "nahee", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_haan", "term": "हाँ", "replacement": "haan", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_bhai", "term": "भाई", "replacement": "bhaai", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_kya_roman", "term": "kya", "replacement": "kyaa", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_kyu", "term": "kyu", "replacement": "kyoon", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_nahi_roman", "term": "nahi", "replacement": "nahee", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_accha", "term": "accha", "replacement": "achha", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_karo_roman", "term": "karo", "replacement": "karoh", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_karna", "term": "karna", "replacement": "karnaa", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_bhai_roman", "term": "bhai", "replacement": "bhaai", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_abhi", "term": "abhi", "replacement": "abhee", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_chalo", "term": "chalo", "replacement": "chaloh", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
    {"id": "dict_hinglish_paisa", "term": "paisa", "replacement": "paisaa", "category": "hinglish", "language": "hi-en", "case_sensitive": False},
]

_GUARD_FIELDS = (
    "call_active",
    "mic_recording",
    "screen_recording",
    "dnd",
    "fullscreen_gaming",
)

_GUARD_ALIASES = {
    "call": "call_active",
    "in_call": "call_active",
    "active_call": "call_active",
    "on_call": "call_active",
    "recording": "mic_recording",
    "recording_active": "mic_recording",
    "mic": "mic_recording",
    "microphone_recording": "mic_recording",
    "screen_record": "screen_recording",
    "screen_recording_active": "screen_recording",
    "media_projection": "screen_recording",
    "do_not_disturb": "dnd",
    "interruption_filter_none": "dnd",
    "fullscreen_game": "fullscreen_gaming",
    "gaming": "fullscreen_gaming",
    "game_fullscreen": "fullscreen_gaming",
}

_STAGE_FIELDS = ("stt_ms", "route_ms", "first_token_ms", "first_audio_ms", "total_ms")

_ACTIVE_OPS: Optional["VoiceOps"] = None
_ACTIVE_OPS_LOCK = threading.RLock()


def configure_pronunciation_store(ops: Optional["VoiceOps"]) -> None:
    """Register the active VoiceOps instance used by synthesize_piper_wav normalization."""
    global _ACTIVE_OPS
    with _ACTIVE_OPS_LOCK:
        _ACTIVE_OPS = ops


def get_active_pronunciation_store() -> Optional["VoiceOps"]:
    with _ACTIVE_OPS_LOCK:
        return _ACTIVE_OPS


def normalize_for_tts(text: str) -> str:
    """Normalize text using the active dictionary store (or built-in defaults)."""
    ops = get_active_pronunciation_store()
    if ops is not None:
        try:
            return ops.normalize_text(text)
        except Exception:
            pass
    return apply_pronunciations(text, DEFAULT_PRONUNCIATIONS)[0]


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "active", "paused", "enabled")


def _compile_entries(entries: Iterable[Dict[str, Any]]) -> Tuple[Optional[re.Pattern], List[Tuple[str, str]]]:
    rules: List[Dict[str, Any]] = []
    seen = set()
    for raw in entries:
        if not raw.get("enabled", True):
            continue
        term = str(raw.get("term") or "").strip()
        if not term:
            continue
        case_sensitive = bool(raw.get("case_sensitive", False))
        dedupe = (term if case_sensitive else term.lower(), case_sensitive)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        replacement = str(raw.get("replacement") if raw.get("replacement") is not None else "")
        pattern = re.escape(term)
        if re.match(r"^\w", term):
            pattern = r"(?<!\w)" + pattern
        if re.search(r"\w$", term):
            pattern = pattern + r"(?!\w)"
        if not case_sensitive:
            pattern = "(?i:" + pattern + ")"
        else:
            pattern = "(?-i:" + pattern + ")"
        rules.append({"term": term, "replacement": replacement, "pattern": pattern, "length": len(term)})
    if not rules:
        return None, []
    rules.sort(key=lambda r: (-r["length"], r["term"]))
    combined = "|".join(f"({r['pattern']})" for r in rules)
    regex = re.compile(combined)
    mapping = [(r["term"], r["replacement"]) for r in rules]
    return regex, mapping


def apply_pronunciations(text: str, entries: Iterable[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """Single-pass safe pronunciation substitution; replacements are never re-scanned."""
    source = str(text or "")
    regex, mapping = _compile_entries(entries)
    if regex is None:
        return source, []
    applied: List[str] = []

    def _replace(match: re.Match) -> str:
        idx = (match.lastindex or 1) - 1
        if idx < 0 or idx >= len(mapping):
            return match.group(0)
        term, replacement = mapping[idx]
        if term not in applied:
            applied.append(term)
        return replacement

    return regex.sub(_replace, source), applied


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, int(math.ceil((pct / 100.0) * len(ordered))))
    idx = min(len(ordered) - 1, rank - 1)
    return float(ordered[idx])


class VoiceOps:
    """SQLite-backed pronunciation dictionary, presence guard, and voice telemetry."""

    def __init__(self, db: Any):
        self.db = db
        self._lock = threading.RLock()
        self._dict_cache: Optional[List[Dict[str, Any]]] = None
        self._ensure_schema()
        self._seed_defaults()

    # ------------------------------------------------------------------ schema
    def _ensure_schema(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS voice_dictionary (
                    id TEXT PRIMARY KEY,
                    term TEXT NOT NULL,
                    replacement TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'custom',
                    language TEXT NOT NULL DEFAULT 'en',
                    case_sensitive INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    notes TEXT NOT NULL DEFAULT '',
                    is_default INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_voice_dictionary_term ON voice_dictionary(term);

                CREATE TABLE IF NOT EXISTS voice_guard_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    call_active INTEGER NOT NULL DEFAULT 0,
                    mic_recording INTEGER NOT NULL DEFAULT 0,
                    screen_recording INTEGER NOT NULL DEFAULT 0,
                    dnd INTEGER NOT NULL DEFAULT 0,
                    fullscreen_gaming INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS voice_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    path TEXT NOT NULL DEFAULT '',
                    ok INTEGER NOT NULL DEFAULT 1,
                    stt_ms REAL,
                    route_ms REAL,
                    first_token_ms REAL,
                    first_audio_ms REAL,
                    total_ms REAL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_voice_metrics_time ON voice_metrics(created_at);
                """
            )
            ts = _now_iso()
            conn.execute(
                """
                INSERT OR IGNORE INTO voice_guard_state(
                    id, call_active, mic_recording, screen_recording, dnd, fullscreen_gaming, source, updated_at
                ) VALUES(1, 0, 0, 0, 0, 0, 'init', ?)
                """,
                (ts,),
            )

    def _seed_defaults(self) -> None:
        ts = _now_iso()
        with self.db.connect() as conn:
            existing = {r["id"] for r in conn.execute("SELECT id FROM voice_dictionary").fetchall()}
            for item in DEFAULT_PRONUNCIATIONS:
                if item["id"] in existing:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO voice_dictionary(
                        id, term, replacement, category, language, case_sensitive, enabled, notes, is_default, created_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, 1, '', 1, ?, ?)
                    """,
                    (
                        item["id"],
                        item["term"],
                        item["replacement"],
                        item.get("category", "custom"),
                        item.get("language", "en"),
                        1 if item.get("case_sensitive") else 0,
                        ts,
                        ts,
                    ),
                )
        self._dict_cache = None

    @staticmethod
    def _row_to_entry(row: Any) -> Dict[str, Any]:
        d = dict(row)
        d["case_sensitive"] = bool(d.get("case_sensitive"))
        d["enabled"] = bool(d.get("enabled"))
        d["is_default"] = bool(d.get("is_default"))
        return d

    # -------------------------------------------------------------- dictionary
    def list_dictionary(
        self,
        query: str = "",
        category: str = "",
        include_disabled: bool = True,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            q = str(query or "").strip().lower()
            cat = str(category or "").strip().lower()
            with self.db.connect() as conn:
                rows = conn.execute("SELECT * FROM voice_dictionary ORDER BY category, term COLLATE NOCASE").fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                ent = self._row_to_entry(r)
                if not include_disabled and not ent["enabled"]:
                    continue
                if cat and str(ent.get("category") or "").lower() != cat:
                    continue
                if q and q not in str(ent.get("term") or "").lower() and q not in str(ent.get("replacement") or "").lower():
                    continue
                out.append(ent)
            return out

    def _active_entries(self) -> List[Dict[str, Any]]:
        with self._lock:
            if self._dict_cache is None:
                with self.db.connect() as conn:
                    rows = conn.execute("SELECT * FROM voice_dictionary WHERE enabled = 1").fetchall()
                self._dict_cache = [self._row_to_entry(r) for r in rows]
            return list(self._dict_cache)

    def get_entry(self, entry_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM voice_dictionary WHERE id = ?", (str(entry_id),)).fetchone()
        return self._row_to_entry(row) if row else None

    def save_entry(self, payload: Dict[str, Any], entry_id: str = "") -> Dict[str, Any]:
        term = str(payload.get("term") or "").strip()
        if not term:
            raise ValueError("term is required.")
        if len(term) > 80:
            raise ValueError("term must be <= 80 characters.")
        if "replacement" not in payload:
            raise ValueError("replacement is required.")
        replacement = str(payload.get("replacement") if payload.get("replacement") is not None else "").strip()
        if len(replacement) > 160:
            raise ValueError("replacement must be <= 160 characters.")
        category = str(payload.get("category") or "custom").strip()[:32] or "custom"
        language = str(payload.get("language") or "en").strip()[:24] or "en"
        case_sensitive = 1 if _bool_value(payload.get("case_sensitive", False)) else 0
        enabled = 1 if _bool_value(payload.get("enabled", True)) else 0
        notes = str(payload.get("notes") or "").strip()[:240]
        ts = _now_iso()
        with self._lock:
            with self.db.connect() as conn:
                existing = None
                if entry_id:
                    existing = conn.execute("SELECT * FROM voice_dictionary WHERE id = ?", (entry_id,)).fetchone()
                elif payload.get("id"):
                    existing = conn.execute("SELECT * FROM voice_dictionary WHERE id = ?", (str(payload["id"]),)).fetchone()
                if existing is not None:
                    eid = existing["id"]
                    conn.execute(
                        """
                        UPDATE voice_dictionary
                        SET term = ?, replacement = ?, category = ?, language = ?,
                            case_sensitive = ?, enabled = ?, notes = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (term, replacement, category, language, case_sensitive, enabled, notes, ts, eid),
                    )
                    created = False
                else:
                    eid = entry_id or str(payload.get("id") or f"dict_{uuid.uuid4().hex[:10]}")
                    conn.execute(
                        """
                        INSERT INTO voice_dictionary(
                            id, term, replacement, category, language, case_sensitive, enabled, notes, is_default, created_at, updated_at
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (eid, term, replacement, category, language, case_sensitive, enabled, notes, ts, ts),
                    )
                    created = True
            self._dict_cache = None
        out = self.get_entry(eid) or {}
        out["_created"] = created
        return out

    def patch_entry(self, entry_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        current = self.get_entry(entry_id)
        if not current:
            return None
        merged = dict(current)
        for key in ("term", "replacement", "category", "language", "case_sensitive", "enabled", "notes"):
            if key in patch:
                merged[key] = patch[key]
        return self.save_entry(merged, entry_id=entry_id)

    def delete_entry(self, entry_id: str) -> bool:
        with self._lock:
            with self.db.connect() as conn:
                cur = conn.execute("DELETE FROM voice_dictionary WHERE id = ?", (str(entry_id),))
                deleted = cur.rowcount > 0
            self._dict_cache = None
        return deleted

    def normalize_text(self, text: str) -> str:
        return apply_pronunciations(text, self._active_entries())[0]

    def preview(self, text: str) -> Dict[str, Any]:
        source = str(text or "")
        normalized, applied = apply_pronunciations(source, self._active_entries())
        return {"original": source, "normalized": normalized, "applied": applied}

    # ------------------------------------------------------------------- guard
    def _guard_row(self) -> Dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM voice_guard_state WHERE id = 1").fetchone()
        if not row:
            return {
                "call_active": False,
                "mic_recording": False,
                "screen_recording": False,
                "dnd": False,
                "fullscreen_gaming": False,
                "source": "",
                "updated_at": "",
            }
        d = dict(row)
        for key in _GUARD_FIELDS:
            d[key] = bool(d.get(key))
        d.pop("id", None)
        return d

    def guard_state(self) -> Dict[str, Any]:
        with self._lock:
            state = self._guard_row()
        reasons = [k for k in _GUARD_FIELDS if state.get(k)]
        state["active_reasons"] = reasons
        state["should_speak"] = not reasons
        state["deferred"] = bool(reasons)
        return state

    def update_guard(self, patch: Dict[str, Any], source: str = "") -> Dict[str, Any]:
        updates: Dict[str, int] = {}
        for raw_key, raw_val in (patch or {}).items():
            key = str(raw_key or "").strip().lower()
            key = _GUARD_ALIASES.get(key, key)
            if key in _GUARD_FIELDS:
                updates[key] = 1 if _bool_value(raw_val) else 0
        src = str(source or (patch or {}).get("source") or "").strip()[:64]
        with self._lock:
            current = self._guard_row()
            for key in _GUARD_FIELDS:
                if key in updates:
                    current[key] = bool(updates[key])
            ts = _now_iso()
            with self.db.connect() as conn:
                conn.execute(
                    """
                    UPDATE voice_guard_state
                    SET call_active = ?, mic_recording = ?, screen_recording = ?,
                        dnd = ?, fullscreen_gaming = ?, source = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        1 if current["call_active"] else 0,
                        1 if current["mic_recording"] else 0,
                        1 if current["screen_recording"] else 0,
                        1 if current["dnd"] else 0,
                        1 if current["fullscreen_gaming"] else 0,
                        src or str(current.get("source") or ""),
                        ts,
                    ),
                )
        return self.guard_state()

    def guard_decision(self, utterance: str = "") -> Dict[str, Any]:
        state = self.guard_state()
        reasons = list(state.get("active_reasons") or [])
        should_speak = not reasons
        return {
            "speak": should_speak,
            "action": "speak" if should_speak else "defer",
            "deferred": not should_speak,
            "silent": not should_speak,
            "reasons": reasons,
            "reason": "" if should_speak else "Silent defer: " + ", ".join(reasons),
            "utterance_preview": str(utterance or "")[:120],
            "state": state,
        }

    # ----------------------------------------------------------------- metrics
    def record_metrics(self, sample: Dict[str, Any], source: str = "") -> Dict[str, Any]:
        values: Dict[str, Optional[float]] = {}
        for field in _STAGE_FIELDS:
            raw = sample.get(field)
            if raw is None or raw == "":
                values[field] = None
            else:
                try:
                    values[field] = max(0.0, round(float(raw), 3))
                except (TypeError, ValueError):
                    raise ValueError(f"{field} must be a number.")
        meta = sample.get("meta") if isinstance(sample.get("meta"), dict) else {}
        ts = _now_iso()
        with self.db.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO voice_metrics(
                    session_id, source, path, ok, stt_ms, route_ms, first_token_ms,
                    first_audio_ms, total_ms, meta_json, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(sample.get("session_id") or "")[:120],
                    str(source or sample.get("source") or "")[:64],
                    str(sample.get("path") or "")[:64],
                    1 if _bool_value(sample.get("ok", True)) else 0,
                    values["stt_ms"],
                    values["route_ms"],
                    values["first_token_ms"],
                    values["first_audio_ms"],
                    values["total_ms"],
                    json.dumps(meta, ensure_ascii=False, default=str)[:4000],
                    ts,
                ),
            )
            row_id = cur.lastrowid
        return self.get_metric(int(row_id)) or {}

    @staticmethod
    def _row_to_metric(row: Any) -> Dict[str, Any]:
        d = dict(row)
        d["ok"] = bool(d.get("ok"))
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except ValueError:
            d["meta"] = {}
        return d

    def get_metric(self, row_id: int) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM voice_metrics WHERE id = ?", (int(row_id),)).fetchone()
        return self._row_to_metric(row) if row else None

    def list_metrics(self, limit: int = 100, source: str = "") -> List[Dict[str, Any]]:
        lim = max(1, min(1000, int(limit or 100)))
        src = str(source or "").strip()
        with self.db.connect() as conn:
            if src:
                rows = conn.execute(
                    "SELECT * FROM voice_metrics WHERE source = ? ORDER BY id DESC LIMIT ?",
                    (src, lim),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM voice_metrics ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        return [self._row_to_metric(r) for r in rows]

    def metrics_summary(self, limit: int = 500, source: str = "") -> Dict[str, Any]:
        rows = self.list_metrics(limit=limit, source=source)
        stages: Dict[str, Dict[str, Any]] = {}
        p50: Dict[str, float] = {}
        p95: Dict[str, float] = {}
        for field in _STAGE_FIELDS:
            vals = [float(r[field]) for r in rows if r.get(field) is not None]
            if vals:
                p50_val = _percentile(vals, 50)
                p95_val = _percentile(vals, 95)
                stages[field] = {
                    "count": len(vals),
                    "p50": round(p50_val, 2),
                    "p95": round(p95_val, 2),
                    "avg": round(sum(vals) / len(vals), 2),
                    "min": round(min(vals), 2),
                    "max": round(max(vals), 2),
                }
                p50[field] = round(p50_val, 2)
                p95[field] = round(p95_val, 2)
            else:
                stages[field] = {"count": 0, "p50": 0.0, "p95": 0.0, "avg": 0.0, "min": 0.0, "max": 0.0}
        return {
            "count": len(rows),
            "window": max(1, min(5000, int(limit or 500))),
            "source": str(source or ""),
            "p50": p50,
            "p95": p95,
            "stages": stages,
            "latest": rows[0] if rows else None,
        }

    def clear_metrics(self) -> int:
        with self.db.connect() as conn:
            cur = conn.execute("DELETE FROM voice_metrics")
            return int(cur.rowcount or 0)

    def overview(self) -> Dict[str, Any]:
        entries = self.list_dictionary()
        guard = self.guard_state()
        with self.db.connect() as conn:
            metric_count = int(conn.execute("SELECT COUNT(*) AS c FROM voice_metrics").fetchone()["c"])
        return {
            "dictionary_count": len(entries),
            "dictionary_enabled": sum(1 for e in entries if e.get("enabled")),
            "guard": guard,
            "metrics_count": metric_count,
        }
