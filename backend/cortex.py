"""CORTEX: persistent task lifecycle, event queue and Fast/Deep routing.

Task states (stored in ``cortex_tasks``):
    QUEUED -> PLANNED -> WAITING_FOR_APPROVAL -> RUNNING -> VERIFYING -> SUCCEEDED
    plus BLOCKED, FAILED, CANCELLED.

Every task has an ``idempotency_key``; creating a task with the same key while an earlier
non-terminal task is in flight returns the existing task and starts no duplicate work.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, List, Optional

from .config import redact_secrets
from .database import KyrosDatabase, make_id, now_iso
from .guardian import Guardian

TASK_STATES = (
    "QUEUED",
    "PLANNED",
    "WAITING_FOR_APPROVAL",
    "RUNNING",
    "VERIFYING",
    "SUCCEEDED",
    "BLOCKED",
    "FAILED",
    "CANCELLED",
)
TERMINAL_STATES = ("SUCCEEDED", "BLOCKED", "FAILED", "CANCELLED")

# Allowed transitions (explicit state machine)
ALLOWED_TRANSITIONS: Dict[str, tuple] = {
    "QUEUED": ("PLANNED", "RUNNING", "WAITING_FOR_APPROVAL", "BLOCKED", "FAILED", "CANCELLED"),
    "PLANNED": ("RUNNING", "WAITING_FOR_APPROVAL", "BLOCKED", "FAILED", "CANCELLED"),
    "WAITING_FOR_APPROVAL": ("RUNNING", "BLOCKED", "FAILED", "CANCELLED"),
    "RUNNING": ("VERIFYING", "SUCCEEDED", "BLOCKED", "FAILED", "CANCELLED", "WAITING_FOR_APPROVAL"),
    "VERIFYING": ("SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"),
    "SUCCEEDED": (),
    "BLOCKED": ("QUEUED", "CANCELLED"),
    "FAILED": ("QUEUED", "CANCELLED"),
    "CANCELLED": (),
}

PRIORITY_ORDER = {"urgent": 0, "high": 1, "normal": 2, "low": 3}

_JSON_COLS = {
    "inputs_json": "inputs",
    "preconditions_json": "preconditions",
    "allowed_tools_json": "allowed_tools",
    "evidence_json": "evidence",
    "result_json": "result",
    "errors_json": "errors",
}


def _row_to_task(row: Any) -> Dict[str, Any]:
    d = dict(row)
    for col, key in _JSON_COLS.items():
        raw = d.pop(col, "[]" if col.endswith(("preconditions_json", "allowed_tools_json", "evidence_json", "errors_json")) else "{}")
        try:
            d[key] = json.loads(raw) if raw else ([] if "json" in col and col != "inputs_json" and col != "result_json" else {})
        except ValueError:
            d[key] = raw
    d["requires_approval"] = bool(d.get("requires_approval"))
    return d


EventCallback = Callable[[str, Dict[str, Any]], None]


class CortexEngine:
    """SQLite-backed task engine with bounded event queue and ordered callbacks."""

    def __init__(self, db: KyrosDatabase, guardian: Optional[Guardian] = None, max_queue: int = 200):
        self.db = db
        self.guardian = guardian or Guardian(db)
        self._lock = threading.RLock()
        self._events: Deque[Dict[str, Any]] = deque(maxlen=max_queue)
        self._callbacks: List[EventCallback] = []
        self._debounce_seen: Dict[str, float] = {}

    # ---- callbacks ----
    def add_listener(self, cb: EventCallback) -> None:
        if cb not in self._callbacks:
            self._callbacks.append(cb)

    def remove_listener(self, cb: EventCallback) -> None:
        if cb in self._callbacks:
            self._callbacks.remove(cb)

    def emit(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        ev = {"event_type": event_type, "payload": payload, "ts": time.time()}
        with self._lock:
            self._events.append(ev)
            listeners = list(self._callbacks)
        for cb in listeners:
            try:
                cb(event_type, payload)
            except Exception:
                pass
        return ev

    def recent_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._events)[-max(1, min(200, int(limit))):]

    # ---- debounce ----
    def should_process(self, key: str, window_sec: float = 2.0) -> bool:
        """Return False when the same trigger key was handled within ``window_sec``."""
        now = time.time()
        with self._lock:
            last = self._debounce_seen.get(key, 0.0)
            if now - last < window_sec:
                return False
            self._debounce_seen[key] = now
            return True

    def classify_path(self, message: Optional[str] = None, explicit_path: str = "") -> Dict[str, Any]:
        """Route a request to the Fast Path (deterministic) or Deep Path (model reasoning)."""
        if explicit_path in ("fast", "deep"):
            return {"path": explicit_path, "reason": "explicit", "suggested_tools": []}
        clean = str(message or "").strip()
        if not clean:
            return {"path": "fast", "reason": "empty_message", "suggested_tools": []}
        try:
            from .agents_tools import classify_chat_command

            cmd = classify_chat_command(clean)
            if cmd and cmd.get("type") != "blocked":
                return {"path": "fast", "reason": "deterministic_command", "suggested_tools": [cmd.get("tool_id", "")]}
        except Exception:
            pass
        lower = clean.lower()
        if lower.startswith("/research ") or lower.startswith("/search "):
            return {"path": "deep", "reason": "research_command", "suggested_tools": ["web_search"]}
        try:
            from .providers import DEEP_REASONING_RE, HEAVY_CREATION_RE

            if HEAVY_CREATION_RE.search(clean):
                return {"path": "deep", "reason": "heavy_creation", "suggested_tools": []}
            if DEEP_REASONING_RE.search(clean):
                return {"path": "deep", "reason": "deep_reasoning", "suggested_tools": []}
        except Exception:
            pass
        if len(clean) > 220:
            return {"path": "deep", "reason": "long_request", "suggested_tools": []}
        return {"path": "fast", "reason": "simple_request", "suggested_tools": []}

    # ---- task CRUD ----
    def create_task(
        self,
        objective: str,
        trigger: str = "user_request",
        path: str = "fast",
        priority: str = "normal",
        idempotency_key: str = "",
        inputs: Optional[Dict[str, Any]] = None,
        preconditions: Optional[List[str]] = None,
        allowed_tools: Optional[List[str]] = None,
        data_scope: str = "local",
        requires_approval: bool = False,
        timeout_sec: int = 60,
        retry_limit: int = 1,
        cost_estimate_inr: float = 0.0,
        verification_method: str = "",
        conversation_id: str = "",
        correlation_id: str = "",
        task_id: str = "",
    ) -> Dict[str, Any]:
        """Create a task (or return an existing in-flight task with the same idempotency key)."""
        clean_obj = str(objective or "").strip()
        if not clean_obj:
            raise ValueError("objective is required")
        key = str(idempotency_key or "").strip()
        if key:
            existing = self.find_active_by_idempotency_key(key)
            if existing:
                existing["_deduplicated"] = True
                return existing
        tid = task_id or make_id("task")
        ts = now_iso()
        corr = correlation_id or make_id("corr")
        placeholders = ",".join("?" for _ in range(22))
        with self.db.connect() as conn:
            conn.execute(
                f"""
                INSERT INTO cortex_tasks(
                    id, correlation_id, objective, trigger, owner, priority, path, state,
                    inputs_json, preconditions_json, allowed_tools_json, data_scope,
                    requires_approval, idempotency_key, timeout_sec, retry_limit, retry_count,
                    cost_estimate_inr, verification_method, conversation_id, created_at, updated_at
                ) VALUES({placeholders})
                """,
                (
                    tid,
                    corr,
                    clean_obj[:2000],
                    str(trigger or "user_request")[:64],
                    "owner",
                    priority if priority in PRIORITY_ORDER else "normal",
                    "deep" if path == "deep" else "fast",
                    "QUEUED",
                    json.dumps(inputs or {}, ensure_ascii=False, default=str),
                    json.dumps(preconditions or []),
                    json.dumps(allowed_tools or []),
                    str(data_scope or "local")[:32],
                    1 if requires_approval else 0,
                    key[:200],
                    max(1, int(timeout_sec)),
                    max(0, int(retry_limit)),
                    0,
                    float(cost_estimate_inr or 0.0),
                    str(verification_method or "")[:200],
                    str(conversation_id or ""),
                    ts,
                    ts,
                ),
            )
        task = self.get_task(tid) or {}
        self._log_event(tid, "created", {"state": "QUEUED", "path": task.get("path"), "trigger": task.get("trigger")})
        self.emit("task", {"task": task})
        return task

    def find_active_by_idempotency_key(self, key: str) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        placeholders = ",".join("?" for _ in TERMINAL_STATES)
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT * FROM cortex_tasks WHERE idempotency_key = ? AND state NOT IN ({placeholders}) ORDER BY created_at DESC LIMIT 1",
                (key, *TERMINAL_STATES),
            ).fetchone()
        return _row_to_task(row) if row else None

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM cortex_tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(row) if row else None

    def list_tasks(
        self,
        state: str = "",
        path: str = "",
        limit: int = 50,
        include_terminal: bool = True,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if state:
            clauses.append("state = ?")
            params.append(state)
        elif not include_terminal:
            clauses.append(f"state NOT IN ({','.join('?' for _ in TERMINAL_STATES)})")
            params.extend(TERMINAL_STATES)
        if path in ("fast", "deep"):
            clauses.append("path = ?")
            params.append(path)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(200, int(limit))))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM cortex_tasks{where} ORDER BY updated_at DESC, created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [_row_to_task(r) for r in rows]

    def _log_event(self, task_id: str, event_type: str, payload: Optional[Dict[str, Any]] = None) -> None:
        try:
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT INTO cortex_events(task_id, event_type, payload_json, created_at) VALUES(?, ?, ?, ?)",
                    (task_id, event_type, json.dumps(payload or {}, ensure_ascii=False, default=str), now_iso()),
                )
        except Exception:
            pass

    def get_task_events(self, task_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM cortex_events WHERE task_id = ? ORDER BY id ASC LIMIT ?",
                (task_id, max(1, min(500, int(limit)))),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
            except ValueError:
                d["payload"] = {}
            out.append(d)
        return out

    def transition(
        self,
        task_id: str,
        new_state: str,
        patch: Optional[Dict[str, Any]] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Apply a validated state transition and persist the event."""
        if new_state not in TASK_STATES:
            raise ValueError(f"Unknown task state: {new_state}")
        cur = self.get_task(task_id)
        if not cur:
            raise KeyError(f"Task not found: {task_id}")
        old_state = cur["state"]
        if new_state == old_state:
            return cur
        if new_state not in ALLOWED_TRANSITIONS.get(old_state, ()):
            raise ValueError(f"Illegal task transition {old_state} -> {new_state}")
        ts = now_iso()
        sets = ["state = ?", "updated_at = ?"]
        params: List[Any] = [new_state, ts]
        p = patch or {}
        if "result" in p:
            sets.append("result_json = ?")
            params.append(json.dumps(p["result"], ensure_ascii=False, default=str))
        if "evidence" in p:
            sets.append("evidence_json = ?")
            params.append(json.dumps(p["evidence"], ensure_ascii=False, default=str))
        if "errors" in p:
            sets.append("errors_json = ?")
            params.append(json.dumps(p["errors"], ensure_ascii=False, default=str))
        if "recovery" in p:
            sets.append("recovery = ?")
            params.append(str(p["recovery"] or "")[:400])
        if "next_steps" in p:
            sets.append("next_steps = ?")
            params.append(str(p["next_steps"] or "")[:400])
        if "retry_count" in p:
            sets.append("retry_count = ?")
            params.append(int(p["retry_count"]))
        if "requires_approval" in p:
            sets.append("requires_approval = ?")
            params.append(1 if p["requires_approval"] else 0)
        if "cancellation_state" in p:
            sets.append("cancellation_state = ?")
            params.append(str(p["cancellation_state"] or "none")[:32])
        if "allowed_tools" in p:
            sets.append("allowed_tools_json = ?")
            params.append(json.dumps(p["allowed_tools"] or []))
        if new_state in TERMINAL_STATES:
            sets.append("completed_at = ?")
            params.append(ts)
        params.append(task_id)
        with self.db.connect() as conn:
            conn.execute(f"UPDATE cortex_tasks SET {', '.join(sets)} WHERE id = ?", params)
        task = self.get_task(task_id) or {}
        self._log_event(task_id, "transition", {"from": old_state, "to": new_state, "reason": reason})
        self.emit("task", {"task": task, "from": old_state, "to": new_state, "reason": reason})
        return task

    def queue(self, task_id: str, reason: str = "") -> Dict[str, Any]:
        return self.transition(task_id, "QUEUED", reason=reason)

    def plan(self, task_id: str, allowed_tools: Optional[List[str]] = None, reason: str = "") -> Dict[str, Any]:
        patch = {"allowed_tools": allowed_tools} if allowed_tools is not None else None
        return self.transition(task_id, "PLANNED", patch=patch, reason=reason)

    def await_approval(self, task_id: str, approval_id: str = "", reason: str = "") -> Dict[str, Any]:
        return self.transition(
            task_id,
            "WAITING_FOR_APPROVAL",
            patch={"requires_approval": True},
            reason=reason or (f"approval:{approval_id}" if approval_id else "approval_required"),
        )

    def start(self, task_id: str, reason: str = "") -> Dict[str, Any]:
        cur = self.get_task(task_id)
        if not cur:
            raise KeyError(f"Task not found: {task_id}")
        if cur["state"] in ("QUEUED", "PLANNED", "WAITING_FOR_APPROVAL"):
            return self.transition(task_id, "RUNNING", reason=reason)
        return self.transition(task_id, "RUNNING", reason=reason)

    def verify(self, task_id: str, method: str = "", evidence: Optional[List[Any]] = None) -> Dict[str, Any]:
        patch: Dict[str, Any] = {}
        if evidence is not None:
            patch["evidence"] = evidence
        return self.transition(task_id, "VERIFYING", patch=patch or None, reason=method)

    def succeed(self, task_id: str, result: Optional[Dict[str, Any]] = None, evidence: Optional[List[Any]] = None) -> Dict[str, Any]:
        return self.transition(task_id, "SUCCEEDED", patch={"result": result or {}, "evidence": evidence or []}, reason="verified")

    def fail(self, task_id: str, error: str, recovery: str = "", next_steps: str = "") -> Dict[str, Any]:
        cur = self.get_task(task_id) or {}
        errors = list(cur.get("errors") or [])
        errors.append(redact_secrets(str(error))[:400])
        return self.transition(
            task_id,
            "FAILED",
            patch={"errors": errors, "recovery": recovery, "next_steps": next_steps},
            reason=redact_secrets(str(error))[:200],
        )

    def block(self, task_id: str, reason: str, next_steps: str = "", requires_approval: Optional[bool] = None) -> Dict[str, Any]:
        patch: Dict[str, Any] = {"next_steps": next_steps or reason}
        if requires_approval is not None:
            patch["requires_approval"] = requires_approval
        return self.transition(task_id, "BLOCKED", patch=patch, reason=redact_secrets(str(reason))[:200])

    def cancel(self, task_id: str, reason: str = "owner_cancel") -> Dict[str, Any]:
        return self.transition(
            task_id,
            "CANCELLED",
            patch={"cancellation_state": "cancelled", "next_steps": ""},
            reason=reason,
        )

    def record_retry(self, task_id: str) -> Optional[Dict[str, Any]]:
        cur = self.get_task(task_id)
        if not cur:
            return None
        used = int(cur.get("retry_count") or 0) + 1
        with self.db.connect() as conn:
            conn.execute("UPDATE cortex_tasks SET retry_count = ?, updated_at = ? WHERE id = ?", (used, now_iso(), task_id))
        return self.get_task(task_id)

    def can_retry(self, task_id: str) -> bool:
        cur = self.get_task(task_id)
        if not cur:
            return False
        return int(cur.get("retry_count") or 0) < int(cur.get("retry_limit") or 0) and cur["state"] in ("FAILED", "BLOCKED")

    # ---- convenience: run a deterministic fast tool under a task ----
    def run_fast_tool(
        self,
        objective: str,
        tool_id: str,
        params: Dict[str, Any],
        invoke: Callable[[str, Dict[str, Any]], Dict[str, Any]],
        trigger: str = "user_request",
        idempotency_key: str = "",
        conversation_id: str = "",
    ) -> Dict[str, Any]:
        """Create → plan → run → verify a deterministic tool call as a tracked task."""
        route = self.classify_path(explicit_path="fast")
        task = self.create_task(
            objective=objective,
            trigger=trigger,
            path="fast",
            idempotency_key=idempotency_key,
            inputs={"tool_id": tool_id, "params": params, "route": route},
            allowed_tools=[tool_id],
            data_scope="local",
            verification_method="tool_result_ok",
            conversation_id=conversation_id,
        )
        tid = task["id"]
        if task.get("_deduplicated"):
            task.pop("_deduplicated", None)
            return {"task": task, "result": task.get("result") or {}}
        if task["state"] == "QUEUED":
            self.plan(tid, allowed_tools=[tool_id])
            try:
                self.transition(tid, "RUNNING", reason="fast_path")
                res = invoke(tool_id, params) or {}
                if res.get("requires_approval"):
                    self.await_approval(tid, reason="approval_required")
                    self.emit("approval", {"task_id": tid, "approval": res.get("approval")})
                    return {"task": self.get_task(tid), "result": res}
                if res.get("ok"):
                    self.verify(tid, method="tool_result_ok")
                    self.succeed(tid, result=res)
                    return {"task": self.get_task(tid), "result": res}
                self.fail(tid, str(res.get("error") or "Tool returned failure"))
                return {"task": self.get_task(tid), "result": res}
            except Exception as exc:  # noqa: BLE001
                self.fail(tid, f"{type(exc).__name__}: {exc}")
                return {"task": self.get_task(tid), "result": {"ok": False, "error": str(exc)}}
        return {"task": task, "result": task.get("result") or {}}

    # ---- summary ----
    def summary(self) -> Dict[str, Any]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT state, COUNT(*) AS n FROM cortex_tasks GROUP BY state").fetchall()
            deep = conn.execute("SELECT COUNT(*) AS n FROM cortex_tasks WHERE path = 'deep'").fetchone()
            active = conn.execute(
                f"SELECT COUNT(*) AS n FROM cortex_tasks WHERE state NOT IN ({','.join('?' for _ in TERMINAL_STATES)})",
                TERMINAL_STATES,
            ).fetchone()
        counts = {r["state"]: int(r["n"]) for r in rows}
        return {
            "counts_by_state": counts,
            "active": int(active["n"]) if active else 0,
            "deep_path_total": int(deep["n"]) if deep else 0,
            "states": list(TASK_STATES),
        }
