"""Brand-new SQLite database layer for KYROS V1 (WAL mode, parameterized queries)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    workspace_path TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
    agent_id TEXT NOT NULL DEFAULT 'maya',
    model_id TEXT NOT NULL DEFAULT 'gemini-3.5-flash',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_project ON conversations(project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_pinned ON conversations(pinned, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    model_used TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, created_at ASC);

CREATE TABLE IF NOT EXISTS study_subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_level TEXT NOT NULL DEFAULT '10',
    name TEXT NOT NULL,
    icon TEXT NOT NULL DEFAULT '◎',
    meta TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'kyros-seed',
    created_at TEXT NOT NULL,
    UNIQUE(class_level, name)
);

CREATE TABLE IF NOT EXISTS study_chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL REFERENCES study_subjects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    key_topics TEXT NOT NULL DEFAULT '',
    important INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'not_started' CHECK(status IN ('not_started', 'in_progress', 'revised', 'mastered')),
    confidence INTEGER NOT NULL DEFAULT 0,
    revision_count INTEGER NOT NULL DEFAULT 0,
    next_revision_date TEXT NOT NULL DEFAULT '',
    last_studied_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(subject_id, title)
);
CREATE INDEX IF NOT EXISTS idx_chapters_subject ON study_chapters(subject_id);

CREATE TABLE IF NOT EXISTS study_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    chapter_id INTEGER REFERENCES study_chapters(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'study' CHECK(task_type IN ('study', 'revision', 'practice', 'reminder')),
    due_date TEXT NOT NULL DEFAULT '',
    due_time TEXT NOT NULL DEFAULT '',
    duration_minutes INTEGER NOT NULL DEFAULT 25,
    priority TEXT NOT NULL DEFAULT 'medium' CHECK(priority IN ('low', 'medium', 'high')),
    done INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON study_tasks(done, due_date);

CREATE TABLE IF NOT EXISTS study_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    chapter_id INTEGER REFERENCES study_chapters(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    score REAL NOT NULL,
    max_score REAL NOT NULL,
    test_date TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    chapter_id INTEGER REFERENCES study_chapters(id) ON DELETE SET NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unseen' CHECK(status IN ('unseen', 'review', 'mastered')),
    last_practiced_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    remind_at TEXT NOT NULL,
    subject_id INTEGER REFERENCES study_subjects(id) ON DELETE SET NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    termux_notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_approvals (
    id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    summary TEXT NOT NULL,
    consequence TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'denied', 'executed', 'expired')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    source_schema TEXT NOT NULL,
    imported_counts_json TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('gemini', 'openai_compat', 'anthropic')),
    base_url TEXT NOT NULL,
    models_path TEXT NOT NULL DEFAULT '/models',
    auth_header TEXT NOT NULL DEFAULT 'Authorization',
    auth_prefix TEXT NOT NULL DEFAULT 'Bearer ',
    enabled INTEGER NOT NULL DEFAULT 1,
    is_builtin INTEGER NOT NULL DEFAULT 0,
    last_fetched_at TEXT NOT NULL DEFAULT '',
    fetch_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_models (
    provider_id TEXT NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    label TEXT NOT NULL,
    supports_tools INTEGER NOT NULL DEFAULT 0,
    supports_search INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'builtin',
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(provider_id, model_id)
);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    transport TEXT NOT NULL CHECK(transport IN ('http', 'sse', 'raw_http', 'raw_stdio')),
    endpoint TEXT NOT NULL,
    headers_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    approved INTEGER NOT NULL DEFAULT 1,
    last_status TEXT NOT NULL DEFAULT 'untested',
    last_error TEXT NOT NULL DEFAULT '',
    tools_cache_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    badge TEXT NOT NULL DEFAULT 'AG',
    role TEXT NOT NULL DEFAULT 'Specialist Worker',
    system_prompt TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(name)
);
CREATE INDEX IF NOT EXISTS idx_contacts_name ON contacts(name);
"""


V2_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cortex_tasks (
    id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'user_request',
    owner TEXT NOT NULL DEFAULT 'owner',
    priority TEXT NOT NULL DEFAULT 'normal',
    path TEXT NOT NULL DEFAULT 'fast',
    state TEXT NOT NULL DEFAULT 'QUEUED' CHECK(state IN ('QUEUED','PLANNED','WAITING_FOR_APPROVAL','RUNNING','VERIFYING','SUCCEEDED','BLOCKED','FAILED','CANCELLED')),
    inputs_json TEXT NOT NULL DEFAULT '{}',
    preconditions_json TEXT NOT NULL DEFAULT '[]',
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',
    data_scope TEXT NOT NULL DEFAULT 'local',
    requires_approval INTEGER NOT NULL DEFAULT 0,
    idempotency_key TEXT NOT NULL DEFAULT '',
    timeout_sec INTEGER NOT NULL DEFAULT 60,
    retry_limit INTEGER NOT NULL DEFAULT 1,
    retry_count INTEGER NOT NULL DEFAULT 0,
    cost_estimate_inr REAL NOT NULL DEFAULT 0,
    verification_method TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    cancellation_state TEXT NOT NULL DEFAULT 'none',
    result_json TEXT NOT NULL DEFAULT '{}',
    errors_json TEXT NOT NULL DEFAULT '[]',
    recovery TEXT NOT NULL DEFAULT '',
    next_steps TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cortex_state ON cortex_tasks(state, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_cortex_idem ON cortex_tasks(idempotency_key);
CREATE INDEX IF NOT EXISTS idx_cortex_corr ON cortex_tasks(correlation_id);

CREATE TABLE IF NOT EXISTS cortex_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cortex_events_task ON cortex_events(task_id, id);

CREATE TABLE IF NOT EXISTS memory_entities (
    id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    name TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'owner',
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    confidence REAL NOT NULL DEFAULT 1.0,
    confirmation_status TEXT NOT NULL DEFAULT 'confirmed' CHECK(confirmation_status IN ('confirmed','extracted_suggestion','estimate')),
    supersedes_id TEXT NOT NULL DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mem_entity_type ON memory_entities(entity_type, deleted, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_mem_entity_name ON memory_entities(name);

CREATE TABLE IF NOT EXISTS memory_links (
    id TEXT PRIMARY KEY,
    from_id TEXT NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    to_id TEXT NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    relation TEXT NOT NULL,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'owner',
    confidence REAL NOT NULL DEFAULT 1.0,
    confirmation_status TEXT NOT NULL DEFAULT 'confirmed',
    deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mem_links_from ON memory_links(from_id, relation);
CREATE INDEX IF NOT EXISTS idx_mem_links_to ON memory_links(to_id, relation);

CREATE TABLE IF NOT EXISTS memory_commitments (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'commitment' CHECK(kind IN ('commitment','invoice','payment','deadline','deliverable','decision')),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','pending','done','cancelled','overdue')),
    amount_inr REAL NOT NULL DEFAULT 0,
    payment_status TEXT NOT NULL DEFAULT 'none' CHECK(payment_status IN ('none','invoiced','promised','expected','paid')),
    due_date TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    evidence_note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'owner',
    confirmation_status TEXT NOT NULL DEFAULT 'confirmed' CHECK(confirmation_status IN ('confirmed','extracted_suggestion','estimate')),
    supersedes_id TEXT NOT NULL DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mem_commit_due ON memory_commitments(due_date, status, deleted);

CREATE TABLE IF NOT EXISTS memory_corrections (
    id TEXT PRIMARY KEY,
    target_table TEXT NOT NULL,
    target_id TEXT NOT NULL,
    old_json TEXT NOT NULL DEFAULT '{}',
    new_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mem_corr_target ON memory_corrections(target_table, target_id, created_at);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    record_kind UNINDEXED,
    record_id UNINDEXED,
    content,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS provider_usage (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL DEFAULT '',
    day TEXT NOT NULL,
    created_at TEXT NOT NULL,
    prompt_chars INTEGER NOT NULL DEFAULT 0,
    response_chars INTEGER NOT NULL DEFAULT 0,
    estimated_cost_inr REAL NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_provider_usage_day ON provider_usage(day, provider_id);

CREATE TABLE IF NOT EXISTS guardian_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_guardian_events_time ON guardian_events(created_at);
"""

DEFAULT_SETTINGS: Dict[str, Any] = {
    "active_model": "gemini-3.5-flash-lite",
    "active_provider": "gemini",
    "active_agent": "maya",
    "openai_base_url": "http://127.0.0.1:11434/v1",
    "openai_model": "llama3.2",
    "theme_index": 0,
    "reduced_blur": False,
    "voice_response": False,
    "voice_engine_mode": "auto",
    "tts_engine": "",
    "wake_word_enabled": False,
    "research_mode": False,
    "search_provider": "auto",
    "search_base_url": "",
    "study_class": "10",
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
    "morning_routine": True,
    "focus_mode": False,
    "system_prompt": (
        "You are KYROS (Kairos), an offline-capable J.A.R.V.I.S.-style personal AI assistant "
        "created by Mr. Sandeep Kumar. Be calm, concise, loyal, and context-aware."
    ),
}

BUILTIN_PROVIDERS: List[Dict[str, Any]] = [
    {
        "id": "gemini",
        "name": "Google Gemini",
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "models_path": "/models",
        "auth_header": "x-goog-api-key",
        "auth_prefix": "",
        "models": [
            ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (Fast Free)", 1),
            ("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite (High RPM)", 1),
            ("gemini-3-flash-preview", "Gemini 3 Flash Preview", 1),
            ("gemini-4-helium", "Gemini 4 Helium (Free)", 1),
        ],
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "kind": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "models_path": "/models",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        "models": [
            ("gpt-4o-mini", "GPT-4o mini", 0),
            ("gpt-4o", "GPT-4o", 0),
        ],
    },
    {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "kind": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "models_path": "/models",
        "auth_header": "x-api-key",
        "auth_prefix": "",
        "models": [
            ("claude-sonnet-4-20250514", "Claude Sonnet 4", 0),
            ("claude-3-5-haiku-latest", "Claude 3.5 Haiku", 0),
        ],
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "kind": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "models_path": "/models",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        "models": [
            ("google/gemini-2.5-flash", "OpenRouter · Gemini 2.5 Flash", 0),
            ("anthropic/claude-sonnet-4", "OpenRouter · Claude Sonnet 4", 0),
        ],
    },
    {
        "id": "groq",
        "name": "Groq",
        "kind": "openai_compat",
        "base_url": "https://api.groq.com/openai/v1",
        "models_path": "/models",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        "models": [
            ("llama-3.3-70b-versatile", "Llama 3.3 70B Versatile", 0),
            ("llama-3.1-8b-instant", "Llama 3.1 8B Instant", 0),
        ],
    },
    {
        "id": "ollama",
        "name": "Ollama / Local Endpoint",
        "kind": "openai_compat",
        "base_url": "http://127.0.0.1:11434/v1",
        "models_path": "/models",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        "models": [
            ("llama3.2", "Ollama · Llama 3.2 (Local)", 0),
        ],
    },
    {
        "id": "local-lfm",
        "name": "Local LFM2.5-230M (llama.cpp)",
        "kind": "openai_compat",
        "base_url": "http://127.0.0.1:8080/v1",
        "models_path": "/models",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        "models": [
            ("LFM2.5-230M-Q4_K_M.gguf", "LFM2.5-230M (Offline llama.cpp)", 0),
        ],
    },
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_today_iso() -> str:
    return date.today().isoformat()


def make_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class KyrosDatabase:
    """Thread-safe per-call SQLite manager for KYROS V1."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=20.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 10000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._init_v2_schema(conn)
            ts = now_iso()
            for key, val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES(?, ?, ?)",
                    (key, json.dumps(val), ts),
                )
            for p in BUILTIN_PROVIDERS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO providers(
                        id, name, kind, base_url, models_path, auth_header, auth_prefix, enabled, is_builtin, created_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, 1, 1, ?)
                    """,
                    (p["id"], p["name"], p["kind"], p["base_url"], p["models_path"], p["auth_header"], p["auth_prefix"], ts),
                )
                for mid, label, supports_search in p["models"]:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO provider_models(
                            provider_id, model_id, label, supports_tools, supports_search, source, fetched_at
                        ) VALUES(?, ?, ?, 0, ?, 'builtin', ?)
                        """,
                        (p["id"], mid, label, supports_search, ts),
                    )
            # Upgrade legacy or unavailable models back to verified working free-tier chat default
            conn.execute(
                """
                UPDATE settings
                SET value = ?, updated_at = ?
                WHERE key = 'active_model'
                  AND (value IN (?, ?, ?) OR value LIKE '%-tts"' OR value LIKE '%-image"')
                """,
                (
                    json.dumps("gemini-3.5-flash-lite"),
                    ts,
                    json.dumps("gemini-2.5-flash"),
                    json.dumps("gemini-3.8-flash"),
                    json.dumps("gemini-4-hydrogen"),
                ),
            )
            conn.execute(
                """
                DELETE FROM provider_models
                WHERE provider_id = 'gemini'
                  AND (
                    model_id IN ('gemini-2.5-flash', 'gemini-2.5-flash-lite', 'gemini-2.0-flash', 'gemini-4-argon', 'gemini-4-hydrogen', 'gemini-3.8-flash')
                    OR model_id LIKE '%-tts%'
                    OR model_id LIKE '%-image%'
                    OR model_id LIKE 'antigravity-%'
                    OR model_id LIKE 'deep-research-%'
                    OR model_id LIKE 'lyria-%'
                    OR model_id LIKE 'genie-%'
                    OR model_id LIKE '%computer-use%'
                    OR model_id LIKE '%robotics%'
                    OR model_id LIKE '%transcribe%'
                    OR model_id LIKE 'gemini-live-%'
                  )
                """
            )

    def _init_v2_schema(self, conn: sqlite3.Connection) -> None:
        """Apply the v2 schema (cortex, memory graph, guardian, usage ledger) idempotently."""
        conn.executescript(V2_SCHEMA_SQL)

    # ------------------------------------------------------------------ settings
    def get_all_settings(self) -> Dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        out = dict(DEFAULT_SETTINGS)
        for row in rows:
            try:
                out[row["key"]] = json.loads(row["value"])
            except ValueError:
                out[row["key"]] = row["value"]
        # Hard guard: never store or return API keys inside settings table
        for forbidden in ("gemini_api_key", "openai_api_key", "search_api_key", "api_key"):
            out.pop(forbidden, None)
        return out

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        clean = {k: v for k, v in patch.items() if k in DEFAULT_SETTINGS}
        ts = now_iso()
        with self.connect() as conn:
            for key, val in clean.items():
                conn.execute(
                    """
                    INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(val), ts),
                )
            if "openai_base_url" in clean and str(clean["openai_base_url"] or "").strip():
                conn.execute(
                    "UPDATE providers SET base_url = ? WHERE id = 'ollama'",
                    (str(clean["openai_base_url"]).strip().rstrip("/"),),
                )
        return self.get_all_settings()

    def set_setting(self, key: str, value: Any) -> Dict[str, Any]:
        return self.update_settings({key: value})

    # ------------------------------------------------------------------ projects
    def list_projects(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.project_id = p.id) AS chat_count
                FROM projects p
                ORDER BY p.pinned DESC, p.updated_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def create_project(
        self, name: str, description: str = "", workspace_path: str = "", pinned: bool = False
    ) -> Dict[str, Any]:
        pid = make_id("proj")
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO projects(id, name, description, workspace_path, pinned, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, name.strip(), description.strip(), workspace_path.strip(), 1 if pinned else 0, ts, ts),
            )
            row = conn.execute("SELECT *, 0 AS chat_count FROM projects WHERE id = ?", (pid,)).fetchone()
        return dict(row)

    def update_project(self, project_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {}
        if "name" in patch and str(patch["name"]).strip():
            allowed["name"] = str(patch["name"]).strip()
        if "description" in patch:
            allowed["description"] = str(patch["description"]).strip()
        if "workspace_path" in patch:
            allowed["workspace_path"] = str(patch["workspace_path"]).strip()
        if "pinned" in patch:
            allowed["pinned"] = 1 if patch["pinned"] else 0
        if not allowed:
            return self.get_project(project_id)
        allowed["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in allowed)
        vals = list(allowed.values()) + [project_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE projects SET {cols} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM conversations c WHERE c.project_id = p.id) AS chat_count
                FROM projects p WHERE p.id = ?
                """,
                (project_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_project(self, project_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ conversations & messages
    def list_conversations(
        self,
        query: str = "",
        project_id: Optional[str] = None,
        general_only: bool = False,
        pinned_only: bool = False,
    ) -> List[Dict[str, Any]]:
        sql = """
            SELECT c.*,
                   p.name AS project_name,
                   (SELECT content FROM messages m WHERE m.conversation_id = c.id ORDER BY m.created_at DESC LIMIT 1) AS last_message,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
            FROM conversations c
            LEFT JOIN projects p ON p.id = c.project_id
            WHERE 1=1
        """
        params: List[Any] = []
        if general_only:
            sql += " AND c.project_id IS NULL"
        elif project_id:
            sql += " AND c.project_id = ?"
            params.append(project_id)
        if pinned_only:
            sql += " AND c.pinned = 1"
        if query.strip():
            like = f"%{query.strip()}%"
            sql += """
                AND (c.title LIKE ? OR EXISTS (
                    SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.content LIKE ?
                ))
            """
            params.extend([like, like])
        sql += " ORDER BY c.pinned DESC, c.updated_at DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def create_conversation(
        self,
        title: str = "New conversation",
        project_id: Optional[str] = None,
        agent_id: str = "maya",
        model_id: str = "gemini-3.5-flash-lite",
        pinned: bool = False,
    ) -> Dict[str, Any]:
        cid = make_id("conv")
        ts = now_iso()
        with self.connect() as conn:
            if project_id:
                proj = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
                if not proj:
                    project_id = None
            conn.execute(
                """
                INSERT INTO conversations(id, title, project_id, agent_id, model_id, pinned, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, title.strip() or "New conversation", project_id, agent_id, model_id, 1 if pinned else 0, ts, ts),
            )
        return self.get_conversation(cid) or {}

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT c.*, p.name AS project_name, p.workspace_path AS project_workspace
                FROM conversations c
                LEFT JOIN projects p ON p.id = c.project_id
                WHERE c.id = ?
                """,
                (conversation_id,),
            ).fetchone()
            if not row:
                return None
            msgs = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC, rowid ASC",
                (conversation_id,),
            ).fetchall()
        conv = dict(row)
        formatted_msgs = []
        for m in msgs:
            d = dict(m)
            try:
                d["meta"] = json.loads(d.pop("meta_json") or "{}")
            except ValueError:
                d["meta"] = {}
            formatted_msgs.append(d)
        conv["messages"] = formatted_msgs
        return conv

    def update_conversation(self, conversation_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed: Dict[str, Any] = {}
        if "title" in patch and str(patch["title"]).strip():
            allowed["title"] = str(patch["title"]).strip()[:120]
        if "pinned" in patch:
            allowed["pinned"] = 1 if patch["pinned"] else 0
        if "project_id" in patch:
            allowed["project_id"] = patch["project_id"] or None
        if "agent_id" in patch:
            allowed["agent_id"] = str(patch["agent_id"])
        if "model_id" in patch:
            allowed["model_id"] = str(patch["model_id"])
        if not allowed:
            return self.get_conversation(conversation_id)
        allowed["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in allowed)
        vals = list(allowed.values()) + [conversation_id]
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE conversations SET {cols} WHERE id = ?", vals)
            if cur.rowcount == 0:
                return None
        return self.get_conversation(conversation_id)

    def delete_conversation(self, conversation_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            return cur.rowcount > 0

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        model_used: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        mid = make_id("msg")
        ts = now_iso()
        meta_str = json.dumps(meta or {}, ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO messages(id, conversation_id, role, content, model_used, meta_json, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, conversation_id, role, content, model_used, meta_str, ts),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (ts, conversation_id))
            # Auto-title new conversations from first user message
            if role == "user":
                conv = conn.execute(
                    "SELECT title FROM conversations WHERE id = ?", (conversation_id,)
                ).fetchone()
                if conv and conv["title"] in ("New conversation", ""):
                    auto_title = " ".join(content.strip().split())[:52]
                    if auto_title:
                        conn.execute(
                            "UPDATE conversations SET title = ? WHERE id = ?",
                            (auto_title, conversation_id),
                        )
        return {
            "id": mid,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "model_used": model_used,
            "meta": meta or {},
            "created_at": ts,
        }

    # ------------------------------------------------------------------ study
    def get_study_overview(self, class_level: str = "10") -> Dict[str, Any]:
        with self.connect() as conn:
            subjects = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM study_subjects WHERE class_level = ? ORDER BY id ASC",
                    (class_level,),
                ).fetchall()
            ]
            for subj in subjects:
                subj["chapters"] = [
                    dict(c)
                    for c in conn.execute(
                        "SELECT * FROM study_chapters WHERE subject_id = ? ORDER BY id ASC",
                        (subj["id"],),
                    ).fetchall()
                ]
            tasks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.*, s.name AS subject_name
                    FROM study_tasks t
                    LEFT JOIN study_subjects s ON s.id = t.subject_id
                    ORDER BY t.done ASC, CASE t.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, t.due_date ASC, t.id DESC
                    """
                ).fetchall()
            ]
            tests = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT tt.*, s.name AS subject_name, c.title AS chapter_title
                    FROM study_tests tt
                    LEFT JOIN study_subjects s ON s.id = tt.subject_id
                    LEFT JOIN study_chapters c ON c.id = tt.chapter_id
                    ORDER BY tt.test_date DESC, tt.id DESC LIMIT 30
                    """
                ).fetchall()
            ]
            questions = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT q.*, s.name AS subject_name, c.title AS chapter_title
                    FROM study_questions q
                    LEFT JOIN study_subjects s ON s.id = q.subject_id
                    LEFT JOIN study_chapters c ON c.id = q.chapter_id
                    ORDER BY CASE q.status WHEN 'review' THEN 0 WHEN 'unseen' THEN 1 ELSE 2 END, q.id DESC LIMIT 50
                    """
                ).fetchall()
            ]
            reminders = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM study_reminders ORDER BY delivered ASC, remind_at ASC, id DESC LIMIT 40"
                ).fetchall()
            ]
            imports = [
                dict(r)
                for r in conn.execute("SELECT * FROM import_logs ORDER BY id DESC LIMIT 10").fetchall()
            ]

        all_chapters = [ch for s in subjects for ch in s["chapters"]]
        mastered_count = sum(1 for c in all_chapters if c["status"] in ("revised", "mastered"))
        total_chapters = len(all_chapters)
        today = local_today_iso()
        due_revisions = [
            ch
            for ch in all_chapters
            if ch["next_revision_date"] and ch["next_revision_date"] <= today
        ]
        return {
            "class_level": class_level,
            "subjects": subjects,
            "tasks": tasks,
            "tests": tests,
            "questions": questions,
            "reminders": reminders,
            "due_revisions": due_revisions,
            "imports": imports,
            "stats": {
                "total_chapters": total_chapters,
                "completed_chapters": mastered_count,
                "progress_percent": round((mastered_count / total_chapters) * 100) if total_chapters else 0,
                "open_tasks": sum(1 for t in tasks if not t["done"]),
                "done_tasks": sum(1 for t in tasks if t["done"]),
                "due_revisions": len(due_revisions),
                "tests_count": len(tests),
            },
        }

    def update_chapter(self, chapter_id: int, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        valid_statuses = ("not_started", "in_progress", "revised", "mastered")
        with self.connect() as conn:
            cur_row = conn.execute("SELECT * FROM study_chapters WHERE id = ?", (chapter_id,)).fetchone()
            if not cur_row:
                return None
            updates: Dict[str, Any] = {}
            if "status" in patch and patch["status"] in valid_statuses:
                updates["status"] = patch["status"]
            if "confidence" in patch:
                updates["confidence"] = max(0, min(100, int(patch["confidence"])))
            if "notes" in patch:
                updates["notes"] = str(patch["notes"])[:2000]
            if patch.get("mark_revised"):
                rev_count = int(cur_row["revision_count"]) + 1
                intervals = (1, 3, 7, 14, 30)
                days = intervals[min(rev_count - 1, len(intervals) - 1)]
                updates["revision_count"] = rev_count
                updates["last_studied_at"] = local_today_iso()
                updates["next_revision_date"] = (date.today() + timedelta(days=days)).isoformat()
                if cur_row["status"] == "not_started":
                    updates["status"] = "revised"
            if "next_revision_date" in patch:
                updates["next_revision_date"] = str(patch["next_revision_date"])[:20]
            if not updates:
                return dict(cur_row)
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE study_chapters SET {cols} WHERE id = ?",
                list(updates.values()) + [chapter_id],
            )
            row = conn.execute("SELECT * FROM study_chapters WHERE id = ?", (chapter_id,)).fetchone()
        return dict(row) if row else None

    def add_task(
        self,
        title: str,
        task_type: str = "study",
        due_date: str = "",
        due_time: str = "",
        duration_minutes: int = 25,
        priority: str = "medium",
        subject_id: Optional[int] = None,
        chapter_id: Optional[int] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        if task_type not in ("study", "revision", "practice", "reminder"):
            task_type = "study"
        if priority not in ("low", "medium", "high"):
            priority = "medium"
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_tasks(subject_id, chapter_id, title, task_type, due_date, due_time, duration_minutes, priority, done, notes, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    subject_id,
                    chapter_id,
                    title.strip(),
                    task_type,
                    due_date.strip(),
                    due_time.strip(),
                    max(5, min(240, int(duration_minutes or 25))),
                    priority,
                    notes.strip(),
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def toggle_task(self, task_id: int, done: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            new_done = (1 if done else 0) if done is not None else (0 if row["done"] else 1)
            completed_at = now_iso() if new_done else ""
            conn.execute(
                "UPDATE study_tasks SET done = ?, completed_at = ? WHERE id = ?",
                (new_done, completed_at, task_id),
            )
            updated = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(updated)

    def delete_task(self, task_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM study_tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    def add_test_record(
        self,
        title: str,
        score: float,
        max_score: float,
        test_date: str = "",
        subject_id: Optional[int] = None,
        chapter_id: Optional[int] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        ts = now_iso()
        tdate = test_date.strip() or local_today_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_tests(subject_id, chapter_id, title, score, max_score, test_date, notes, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (subject_id, chapter_id, title.strip(), float(score), max(1.0, float(max_score)), tdate, notes.strip(), ts),
            )
            row = conn.execute("SELECT * FROM study_tests WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def add_question(
        self,
        question: str,
        answer: str = "",
        subject_id: Optional[int] = None,
        chapter_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_questions(subject_id, chapter_id, question, answer, status, created_at)
                VALUES(?, ?, ?, ?, 'unseen', ?)
                """,
                (subject_id, chapter_id, question.strip(), answer.strip(), ts),
            )
            row = conn.execute("SELECT * FROM study_questions WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def update_question_status(self, question_id: int, status: str) -> Optional[Dict[str, Any]]:
        if status not in ("unseen", "review", "mastered"):
            return None
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE study_questions SET status = ?, last_practiced_at = ? WHERE id = ?",
                (status, now_iso(), question_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM study_questions WHERE id = ?", (question_id,)).fetchone()
        return dict(row) if row else None

    def add_reminder(self, title: str, remind_at: str, subject_id: Optional[int] = None) -> Dict[str, Any]:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_reminders(title, remind_at, subject_id, delivered, termux_notified, created_at)
                VALUES(?, ?, ?, 0, 0, ?)
                """,
                (title.strip(), remind_at.strip(), subject_id, ts),
            )
            row = conn.execute("SELECT * FROM study_reminders WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def delete_reminder(self, reminder_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM study_reminders WHERE id = ?", (reminder_id,))
            return cur.rowcount > 0

    def pop_due_reminders(self, now_local_str: str) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM study_reminders WHERE delivered = 0 AND remind_at != '' AND remind_at <= ?",
                (now_local_str,),
            ).fetchall()
            out = [dict(r) for r in rows]
            for r in out:
                conn.execute(
                    "UPDATE study_reminders SET delivered = 1 WHERE id = ?",
                    (r["id"],),
                )
        return out

    def mark_reminder_termux_notified(self, reminder_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE study_reminders SET termux_notified = 1 WHERE id = ?",
                (reminder_id,),
            )

    # ------------------------------------------------------------------ approvals & audit
    def create_approval(
        self, action: str, summary: str, consequence: str, payload: Dict[str, Any], ttl_seconds: int = 300
    ) -> Dict[str, Any]:
        aid = make_id("appr")
        now_dt = datetime.now(timezone.utc)
        exp_dt = now_dt + timedelta(seconds=ttl_seconds)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_approvals(id, action, summary, consequence, payload_json, status, created_at, expires_at)
                VALUES(?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    aid,
                    action,
                    summary,
                    consequence,
                    json.dumps(payload, ensure_ascii=False),
                    now_dt.isoformat(timespec="seconds"),
                    exp_dt.isoformat(timespec="seconds"),
                ),
            )
        return {
            "id": aid,
            "action": action,
            "summary": summary,
            "consequence": consequence,
            "payload": payload,
            "status": "pending",
            "expires_at": exp_dt.isoformat(timespec="seconds"),
        }

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        """Return a single approval record (any status) without consuming it."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pending_approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
        except ValueError:
            d["payload"] = {}
        return d

    def get_latest_pending_approval(self) -> Optional[Dict[str, Any]]:
        now = now_iso()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_approvals WHERE status = 'pending' AND expires_at >= ? ORDER BY created_at DESC LIMIT 1",
                (now,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        return d

    def consume_approval(self, approval_id: str, approve: bool) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pending_approvals WHERE id = ?", (approval_id,)).fetchone()
            if not row or row["status"] != "pending":
                return None
            if row["expires_at"] < now_iso():
                conn.execute("UPDATE pending_approvals SET status = 'expired' WHERE id = ?", (approval_id,))
                return None
            new_status = "executed" if approve else "denied"
            conn.execute("UPDATE pending_approvals SET status = ? WHERE id = ?", (new_status, approval_id))
            d = dict(row)
            d["status"] = new_status
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            return d

    def log_audit(self, category: str, action: str, target: str, status: str, detail: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs(category, action, target, status, detail, created_at)
                VALUES(?, ?, ?, ?, ?, ?)
                """,
                (category, action, target[:240], status, detail[:800], now_iso()),
            )

    def list_audit_logs(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (max(1, min(100, limit)),)
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ providers & models
    def list_providers(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM provider_models m WHERE m.provider_id = p.id) AS model_count
                FROM providers p
                ORDER BY p.is_builtin DESC, p.created_at ASC
                """
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["enabled"] = bool(d["enabled"])
            d["is_builtin"] = bool(d["is_builtin"])
            out.append(d)
        return out

    def get_provider(self, provider_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["is_builtin"] = bool(d["is_builtin"])
        return d

    def create_provider(
        self,
        name: str,
        kind: str,
        base_url: str,
        models_path: str = "/models",
        auth_header: str = "Authorization",
        auth_prefix: str = "Bearer ",
        initial_model: str = "",
        provider_id: str = "",
    ) -> Dict[str, Any]:
        pid = provider_id or make_id("prov")
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO providers(
                    id, name, kind, base_url, models_path, auth_header, auth_prefix, enabled, is_builtin, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, 1, 0, ?)
                """,
                (pid, name.strip(), kind, base_url.strip().rstrip("/"), models_path.strip() or "/models", auth_header.strip() or "Authorization", auth_prefix, ts),
            )
            if initial_model.strip():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO provider_models(provider_id, model_id, label, supports_tools, supports_search, source, fetched_at)
                    VALUES(?, ?, ?, 0, ?, 'manual', ?)
                    """,
                    (pid, initial_model.strip(), f"{name.strip()} · {initial_model.strip()}", 1 if kind == "gemini" else 0, ts),
                )
        return self.get_provider(pid)  # type: ignore[return-value]

    def update_provider(self, provider_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cur = self.get_provider(provider_id)
        if not cur:
            return None
        name = str(patch["name"]).strip() if "name" in patch and str(patch["name"]).strip() else cur["name"]
        kind = str(patch.get("kind") or cur["kind"])
        if kind not in ("gemini", "openai_compat", "anthropic"):
            kind = cur["kind"]
        base_url = str(patch["base_url"]).strip().rstrip("/") if "base_url" in patch and str(patch["base_url"]).strip() else cur["base_url"]
        models_path = str(patch.get("models_path") or cur["models_path"]).strip()
        auth_header = str(patch.get("auth_header") or cur["auth_header"]).strip()
        auth_prefix = str(patch["auth_prefix"]) if "auth_prefix" in patch else cur["auth_prefix"]
        enabled = int(bool(patch["enabled"])) if "enabled" in patch else int(cur["enabled"])
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE providers
                SET name=?, kind=?, base_url=?, models_path=?, auth_header=?, auth_prefix=?, enabled=?
                WHERE id=?
                """,
                (name, kind, base_url, models_path, auth_header, auth_prefix, enabled, provider_id),
            )
        return self.get_provider(provider_id)

    def delete_provider(self, provider_id: str) -> bool:
        cur = self.get_provider(provider_id)
        if not cur or cur["is_builtin"]:
            return False
        with self.connect() as conn:
            cur_q = conn.execute("DELETE FROM providers WHERE id = ? AND is_builtin = 0", (provider_id,))
            return cur_q.rowcount > 0

    def save_fetched_models(
        self, provider_id: str, models: List[Dict[str, Any]], error: str = ""
    ) -> List[Dict[str, Any]]:
        ts = now_iso()
        with self.connect() as conn:
            if error:
                conn.execute(
                    "UPDATE providers SET fetch_error=? WHERE id=?",
                    (error[:400], provider_id),
                )
            else:
                conn.execute(
                    "UPDATE providers SET last_fetched_at=?, fetch_error='' WHERE id=?",
                    (ts, provider_id),
                )
                if models:
                    conn.execute(
                        "DELETE FROM provider_models WHERE provider_id = ? AND source IN ('api', 'builtin')",
                        (provider_id,),
                    )
                    for m in models:
                        mid = str(m.get("id") or "").strip()
                        if not mid:
                            continue
                        label = str(m.get("label") or mid).strip()
                        conn.execute(
                            """
                            INSERT INTO provider_models(provider_id, model_id, label, supports_tools, supports_search, source, fetched_at)
                            VALUES(?, ?, ?, ?, ?, 'api', ?)
                            ON CONFLICT(provider_id, model_id) DO UPDATE SET
                              label=excluded.label,
                              supports_search=excluded.supports_search,
                              source='api',
                              fetched_at=excluded.fetched_at
                            """,
                            (
                                provider_id,
                                mid,
                                label,
                                int(bool(m.get("supports_tools"))),
                                int(bool(m.get("supports_search"))),
                                ts,
                            ),
                        )
        return self.list_provider_models(provider_id)

    def list_provider_models(self, provider_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if provider_id:
                rows = conn.execute(
                    "SELECT * FROM provider_models WHERE provider_id = ? ORDER BY source='api' DESC, label ASC",
                    (provider_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT m.*, p.name AS provider_name, p.kind AS provider_kind, p.base_url AS provider_base_url, p.enabled AS provider_enabled
                    FROM provider_models m
                    JOIN providers p ON p.id = m.provider_id
                    ORDER BY p.is_builtin DESC, p.name ASC, m.source='api' DESC, m.label ASC
                    """
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["supports_tools"] = bool(d["supports_tools"])
            d["supports_search"] = bool(d["supports_search"])
            if "provider_enabled" in d:
                d["provider_enabled"] = bool(d["provider_enabled"])
            out.append(d)
        return out

    # ------------------------------------------------------------------ MCP servers
    def list_mcp_servers(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM mcp_servers ORDER BY updated_at DESC, name ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["enabled"] = bool(d["enabled"])
            d["approved"] = bool(d["approved"])
            try:
                d["headers"] = json.loads(d.pop("headers_json") or "{}")
            except ValueError:
                d["headers"] = {}
            try:
                d["tools"] = json.loads(d.pop("tools_cache_json") or "[]")
            except ValueError:
                d["tools"] = []
            out.append(d)
        return out

    def get_mcp_server(self, server_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["approved"] = bool(d["approved"])
        try:
            d["headers"] = json.loads(d.pop("headers_json") or "{}")
        except ValueError:
            d["headers"] = {}
        try:
            d["tools"] = json.loads(d.pop("tools_cache_json") or "[]")
        except ValueError:
            d["tools"] = []
        return d

    def create_mcp_server(
        self,
        name: str,
        transport: str,
        endpoint: str,
        headers: Optional[Dict[str, str]] = None,
        approved: bool = True,
        enabled: bool = True,
    ) -> Dict[str, Any]:
        sid = make_id("mcp")
        ts = now_iso()
        clean_headers = {str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() != "authorization"}
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO mcp_servers(id, name, transport, endpoint, headers_json, enabled, approved, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, name.strip(), transport, endpoint.strip(), json.dumps(clean_headers), int(enabled), int(approved), ts),
            )
        return self.get_mcp_server(sid)  # type: ignore[return-value]

    def update_mcp_server(self, server_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cur = self.get_mcp_server(server_id)
        if not cur:
            return None
        name = str(patch["name"]).strip() if "name" in patch and str(patch["name"]).strip() else cur["name"]
        transport = str(patch.get("transport") or cur["transport"])
        if transport not in ("http", "sse", "raw_http", "raw_stdio"):
            transport = cur["transport"]
        endpoint = str(patch["endpoint"]).strip() if "endpoint" in patch and str(patch["endpoint"]).strip() else cur["endpoint"]
        enabled = int(bool(patch["enabled"])) if "enabled" in patch else int(cur["enabled"])
        approved = int(bool(patch["approved"])) if "approved" in patch else int(cur["approved"])
        last_status = str(patch.get("last_status", cur["last_status"]))
        last_error = str(patch.get("last_error", cur["last_error"]))[:400]
        tools_cache = patch.get("tools", cur["tools"])
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE mcp_servers
                SET name=?, transport=?, endpoint=?, enabled=?, approved=?, last_status=?, last_error=?, tools_cache_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    name,
                    transport,
                    endpoint,
                    enabled,
                    approved,
                    last_status,
                    last_error,
                    json.dumps(tools_cache, ensure_ascii=False),
                    now_iso(),
                    server_id,
                ),
            )
        return self.get_mcp_server(server_id)

    def delete_mcp_server(self, server_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))
            return cur.rowcount > 0

    def list_custom_agents(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM custom_agents ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def get_custom_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM custom_agents WHERE id = ?", (agent_id,)).fetchone()
            return dict(row) if row else None

    def create_custom_agent(self, name: str, role: str = "Specialist Worker", system_prompt: str = "", badge: str = "") -> Dict[str, Any]:
        aid = make_id("agent")
        clean_name = (name or "").strip()[:48] or "Worker Agent"
        clean_badge = (badge or "".join(w[0].upper() for w in clean_name.split()[:2]) or "AG")[:3]
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO custom_agents(id, name, badge, role, system_prompt, enabled, created_at)
                VALUES(?, ?, ?, ?, ?, 1, ?)
                """,
                (aid, clean_name, clean_badge, (role or "Specialist Worker").strip()[:80], (system_prompt or "").strip()[:2000], now_iso()),
            )
        return self.get_custom_agent(aid)  # type: ignore[return-value]

    def delete_custom_agent(self, agent_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM custom_agents WHERE id = ?", (agent_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ contacts (local automation calling)
    def upsert_contact(self, name: str, phone: str, aliases: str = "") -> Dict[str, Any]:
        clean_name = " ".join(str(name or "").split()).strip()[:80]
        clean_phone = "".join(ch for ch in str(phone or "") if ch.isdigit() or ch == "+").strip()[:32]
        if not clean_name or not clean_phone:
            raise ValueError("Contact name and phone number are required.")
        cid = make_id("cnt")
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO contacts(id, name, phone, aliases, created_at)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    phone = excluded.phone,
                    aliases = CASE WHEN excluded.aliases != '' THEN excluded.aliases ELSE contacts.aliases END
                """,
                (cid, clean_name, clean_phone, str(aliases or "").strip()[:160], ts),
            )
            row = conn.execute("SELECT * FROM contacts WHERE name = ?", (clean_name,)).fetchone()
        return dict(row)

    def find_contacts(self, query: str = "") -> List[Dict[str, Any]]:
        q = " ".join(str(query or "").split()).strip().lower()
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM contacts ORDER BY name ASC").fetchall()
        all_rows = [dict(r) for r in rows]
        if not q:
            return all_rows[:30]
        exact = [
            c for c in all_rows
            if c["name"].lower() == q or q in [a.strip().lower() for a in c.get("aliases", "").split(",") if a.strip()]
        ]
        if exact:
            return exact[:10]
        partial = [
            c for c in all_rows
            if q in c["name"].lower() or q in c.get("aliases", "").lower() or q in c["phone"].lower()
        ]
        return partial[:15]

    def delete_contact(self, contact_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
            return cur.rowcount > 0

    def export_backup_json(self) -> str:
        """Export user study, projects, providers metadata, and chat history without any API keys or tokens."""
        with self.connect() as conn:
            payload = {
                "format": "kyros-v1-backup",
                "exported_at": now_iso(),
                "settings": self.get_all_settings(),
                "providers": self.list_providers(),
                "mcp_servers": self.list_mcp_servers(),
                "projects": [dict(r) for r in conn.execute("SELECT * FROM projects").fetchall()],
                "conversations": [dict(r) for r in conn.execute("SELECT * FROM conversations").fetchall()],
                "messages": [dict(r) for r in conn.execute("SELECT * FROM messages").fetchall()],
                "study_subjects": [dict(r) for r in conn.execute("SELECT * FROM study_subjects").fetchall()],
                "study_chapters": [dict(r) for r in conn.execute("SELECT * FROM study_chapters").fetchall()],
                "study_tasks": [dict(r) for r in conn.execute("SELECT * FROM study_tasks").fetchall()],
                "study_tests": [dict(r) for r in conn.execute("SELECT * FROM study_tests").fetchall()],
                "study_questions": [dict(r) for r in conn.execute("SELECT * FROM study_questions").fetchall()],
                "study_reminders": [dict(r) for r in conn.execute("SELECT * FROM study_reminders").fetchall()],
            }
        return json.dumps(payload, ensure_ascii=False, indent=2)
