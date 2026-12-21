"""PREDICT (Phase 3, pre-OAuth): workload & deadline risk, conflict detection,
measured task-duration learning, and realistic daily plan generation.

Configuration comes from the central config (``config.py``):
- ``UPLOAD_CADENCE_DAYS`` (default 3), ``WORK_START`` (default 15:00),
  ``PERSONAL_TIME`` (protected 13:00-15:00 window), ``FOCUS_REVIEW_TIME`` (15:10).
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .config import get_central_config
from .database import KyrosDatabase, make_id, now_iso

DEFAULT_WORK_START = "15:00"
DEFAULT_WORK_END = "22:00"
DEFAULT_PERSONAL_WINDOW = "13:00-15:00"
DEFAULT_UPLOAD_CADENCE_DAYS = 3
DEFAULT_DAILY_CAPACITY_MINUTES = 240
DEFAULT_TASK_MINUTES = 60
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
UPLOAD_TASK_TYPES = ("publish", "upload", "schedule")

PREDICT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS predict_task_runs (
    id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL DEFAULT 'general',
    title TEXT NOT NULL DEFAULT '',
    planned_minutes INTEGER NOT NULL DEFAULT 0,
    actual_minutes INTEGER NOT NULL DEFAULT 0,
    task_date TEXT NOT NULL DEFAULT '',
    pipeline_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_predict_runs_type ON predict_task_runs(task_type, created_at DESC);

CREATE TABLE IF NOT EXISTS predict_plans (
    id TEXT PRIMARY KEY,
    plan_date TEXT NOT NULL,
    plan_json TEXT NOT NULL DEFAULT '{}',
    risk_level TEXT NOT NULL DEFAULT 'low',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_predict_plans_date ON predict_plans(plan_date DESC, created_at DESC);
"""


def _parse_hhmm(value: Any, field_name: str = "time") -> int:
    raw = str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if not m:
        raise ValueError(f"{field_name} must be HH:MM (24h).")
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"{field_name} must be a valid 24h time.")
    return hh * 60 + mm


def _fmt_hhmm(minutes: int) -> str:
    minutes = max(0, int(minutes))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _parse_window(range_str: Any, field_name: str = "personal_window") -> Tuple[int, int]:
    raw = str(range_str or "").strip() or DEFAULT_PERSONAL_WINDOW
    parts = [p.strip() for p in raw.split("-")]
    if len(parts) != 2:
        raise ValueError(f"{field_name} must be HH:MM-HH:MM.")
    start = _parse_hhmm(parts[0], f"{field_name} start")
    end = _parse_hhmm(parts[1], f"{field_name} end")
    if end <= start:
        raise ValueError(f"{field_name} end must be after start.")
    return start, end


def _parse_date(value: Any, field_name: str = "date") -> date:
    raw = str(value or "").strip()
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        raise ValueError(f"{field_name} must be YYYY-MM-DD.")


def init_predict_schema(db: KyrosDatabase) -> None:
    """Create predict tables idempotently."""
    with db.connect() as conn:
        conn.executescript(PREDICT_SCHEMA_SQL)


class PlanPredictor:
    """Workload/deadline risk estimator + daily plan generator with duration learning."""

    def __init__(self, db: KyrosDatabase):
        self.db = db
        init_predict_schema(db)

    # ---------------------------------------------------------------- config
    def central_config(self) -> Dict[str, Any]:
        return get_central_config(self.db)

    @staticmethod
    def _resolve_cadence(payload: Dict[str, Any], cfg: Dict[str, Any]) -> int:
        raw = payload.get("upload_cadence_days")
        if raw is None or str(raw).strip() == "":
            raw = cfg.get("UPLOAD_CADENCE_DAYS", DEFAULT_UPLOAD_CADENCE_DAYS)
        try:
            cadence = int(raw)
        except (TypeError, ValueError):
            raise ValueError("upload_cadence_days must be an integer between 1 and 30.")
        if not (1 <= cadence <= 30):
            raise ValueError("upload_cadence_days must be between 1 and 30.")
        return cadence

    # ---------------------------------------------------------------- learning
    def record_task_run(
        self,
        task_type: str = "general",
        title: str = "",
        planned_minutes: Any = 0,
        actual_minutes: Any = 0,
        task_date: str = "",
        pipeline_id: str = "",
    ) -> Dict[str, Any]:
        try:
            actual = int(round(float(actual_minutes)))
        except (TypeError, ValueError):
            raise ValueError("actual_minutes must be a number.")
        if actual <= 0:
            raise ValueError("actual_minutes must be greater than 0.")
        actual = min(actual, 1440)
        try:
            planned = max(0, int(round(float(planned_minutes or 0))))
        except (TypeError, ValueError):
            planned = 0
        planned = min(planned, 1440)
        ttype = str(task_type or "general").strip().lower()[:40] or "general"
        raw_date = str(task_date or "").strip()[:10]
        try:
            tdate = date.fromisoformat(raw_date).isoformat() if raw_date else date.today().isoformat()
        except ValueError:
            tdate = date.today().isoformat()
        rid = make_id("run")
        ts = now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO predict_task_runs(
                    id, task_type, title, planned_minutes, actual_minutes, task_date, pipeline_id, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rid, ttype, str(title or "")[:200], planned, actual, tdate, str(pipeline_id or "")[:64], ts),
            )
        return {
            "id": rid,
            "task_type": ttype,
            "title": str(title or "")[:200],
            "planned_minutes": planned,
            "actual_minutes": actual,
            "task_date": tdate,
            "pipeline_id": str(pipeline_id or "")[:64],
            "created_at": ts,
        }

    def learned_stats(self) -> Dict[str, Any]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT task_type, COUNT(*) AS n, AVG(actual_minutes) AS avg_actual,
                       AVG(planned_minutes) AS avg_planned
                FROM predict_task_runs WHERE actual_minutes > 0 GROUP BY task_type
                """
            ).fetchall()
            overall = conn.execute(
                "SELECT COUNT(*) AS n, AVG(actual_minutes) AS avg_actual FROM predict_task_runs WHERE actual_minutes > 0"
            ).fetchone()
        by_type: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            by_type[r["task_type"]] = {
                "samples": int(r["n"]),
                "avg_minutes": round(float(r["avg_actual"]), 1),
                "avg_planned_minutes": round(float(r["avg_planned"] or 0.0), 1),
            }
        overall_avg = (
            round(float(overall["avg_actual"]), 1)
            if overall and overall["avg_actual"] is not None
            else None
        )
        return {
            "by_type": by_type,
            "overall_avg_minutes": overall_avg,
            "total_samples": int(overall["n"]) if overall else 0,
        }

    def learned_duration(self, task_type: str, fallback_minutes: int = DEFAULT_TASK_MINUTES) -> int:
        stats = self.learned_stats()
        ttype = str(task_type or "general").strip().lower()
        entry = stats["by_type"].get(ttype)
        if entry and entry["avg_minutes"] > 0:
            return int(round(entry["avg_minutes"]))
        if stats["overall_avg_minutes"]:
            return int(round(stats["overall_avg_minutes"]))
        return int(fallback_minutes)

    # ---------------------------------------------------------------- helpers
    def _normalize_tasks(
        self, raw_tasks: Any, learned: Dict[str, Any], today: date
    ) -> List[Dict[str, Any]]:
        if raw_tasks is None:
            return []
        if not isinstance(raw_tasks, list):
            raise ValueError("tasks must be a list.")
        out: List[Dict[str, Any]] = []
        for i, raw in enumerate(raw_tasks):
            if not isinstance(raw, dict):
                raise ValueError("Each task must be an object.")
            title = str(raw.get("title") or raw.get("name") or f"Task {i + 1}").strip()[:200]
            ttype = str(raw.get("task_type") or raw.get("type") or "general").strip().lower()[:40] or "general"
            due_raw = str(raw.get("due_date") or "").strip()
            due = _parse_date(due_raw, "due_date") if due_raw else today
            priority = str(raw.get("priority") or "medium").strip().lower()
            if priority not in PRIORITY_RANK:
                priority = "medium"
            planned = raw.get("estimated_minutes", raw.get("planned_minutes", raw.get("duration_minutes")))
            explicit = planned is not None and str(planned).strip() != ""
            entry = learned["by_type"].get(ttype) or {}
            learned_avg = float(entry.get("avg_minutes") or 0.0) if entry else 0.0
            learned_samples = int(entry.get("samples") or 0) if entry else 0
            overrun = False
            if explicit:
                try:
                    minutes = int(round(float(planned)))
                except (TypeError, ValueError):
                    raise ValueError("estimated_minutes must be a number.")
                if minutes <= 0:
                    raise ValueError("estimated_minutes must be greater than 0.")
                effective = minutes
                if learned_samples >= 1 and learned_avg > minutes * 1.15:
                    effective = int(round(learned_avg))
                    overrun = True
            else:
                if learned_samples >= 1 and learned_avg > 0:
                    minutes = int(round(learned_avg))
                elif learned.get("overall_avg_minutes"):
                    minutes = int(round(float(learned["overall_avg_minutes"])))
                else:
                    minutes = DEFAULT_TASK_MINUTES
                effective = minutes
            minutes = max(5, min(1440, int(minutes)))
            effective = max(5, min(1440, int(effective)))
            scheduled = str(raw.get("scheduled_time") or raw.get("due_time") or raw.get("start_time") or "").strip()
            out.append(
                {
                    "id": str(raw.get("id") or f"t{i + 1}")[:64],
                    "title": title,
                    "task_type": ttype,
                    "due_date": due,
                    "priority": priority,
                    "minutes": minutes,
                    "effective_minutes": effective,
                    "explicit_minutes": explicit,
                    "planned_minutes": int(minutes) if explicit else None,
                    "learned_avg_minutes": round(learned_avg, 1) if learned_samples else None,
                    "learned_samples": learned_samples,
                    "learned_overrun": overrun,
                    "scheduled_time": scheduled,
                    "pipeline_id": str(raw.get("pipeline_id") or "")[:64],
                }
            )
        return out

    @staticmethod
    def _is_upload_task(t: Dict[str, Any]) -> bool:
        if t["task_type"] in UPLOAD_TASK_TYPES:
            return True
        low = t["title"].lower()
        return ("upload" in low) or ("publish" in low) or ("schedule" in low and "video" in low)

    # ---------------------------------------------------------------- risk
    def estimate_risk(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self.central_config()
        today = _parse_date(payload.get("today") or date.today().isoformat(), "today")
        work_start = _parse_hhmm(payload.get("work_start") or cfg.get("WORK_START") or DEFAULT_WORK_START, "work_start")
        work_end = _parse_hhmm(payload.get("work_end") or DEFAULT_WORK_END, "work_end")
        if work_end <= work_start:
            raise ValueError("work_end must be after work_start.")
        p_start, p_end = _parse_window(
            payload.get("personal_window") or cfg.get("PERSONAL_TIME") or DEFAULT_PERSONAL_WINDOW
        )
        try:
            capacity = int(payload.get("daily_capacity_minutes") or DEFAULT_DAILY_CAPACITY_MINUTES)
        except (TypeError, ValueError):
            raise ValueError("daily_capacity_minutes must be a number.")
        if capacity <= 0:
            raise ValueError("daily_capacity_minutes must be positive.")
        cadence = self._resolve_cadence(payload, cfg)
        learned = self.learned_stats()
        tasks = self._normalize_tasks(payload.get("tasks") or [], learned, today)

        conflicts: List[Dict[str, Any]] = []

        def add_conflict(
            ctype: str,
            severity: str,
            message: str,
            task_id: str = "",
            day: str = "",
        ) -> None:
            item: Dict[str, Any] = {
                "type": ctype,
                "severity": severity,
                "message": message,
            }
            if task_id:
                item["task_id"] = task_id
            if day:
                item["date"] = day
            conflicts.append(item)

        personal_range = f"{_fmt_hhmm(p_start)}-{_fmt_hhmm(p_end)}"
        work_start_s = _fmt_hhmm(work_start)
        work_end_s = _fmt_hhmm(work_end)

        # 1. Explicit scheduled-time conflicts
        for t in tasks:
            if not t["scheduled_time"]:
                continue
            st_min = _parse_hhmm(t["scheduled_time"], "scheduled_time")
            if p_start <= st_min < p_end:
                add_conflict(
                    "personal_window",
                    "high",
                    f"'{t['title']}' is scheduled at {t['scheduled_time']} inside the protected "
                    f"personal window {personal_range}.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            elif st_min < work_start:
                add_conflict(
                    "before_work_block",
                    "medium",
                    f"'{t['title']}' is scheduled at {t['scheduled_time']}, before the work block "
                    f"starts at {work_start_s}.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            elif st_min >= work_end:
                add_conflict(
                    "after_work_end",
                    "medium",
                    f"'{t['title']}' is scheduled at {t['scheduled_time']}, after the work block "
                    f"ends at {work_end_s}.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            elif st_min + t["effective_minutes"] > work_end:
                add_conflict(
                    "exceeds_work_end",
                    "medium",
                    f"'{t['title']}' starting at {t['scheduled_time']} runs past the work block "
                    f"end at {work_end_s}.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )

        # 2. Daily load and overload detection
        max_due = max([t["due_date"] for t in tasks] + [today])
        day_cap: Dict[date, int] = {}
        cursor_day = today
        while cursor_day <= max_due:
            day_cap[cursor_day] = capacity
            cursor_day += timedelta(days=1)

        def assigned_day(t: Dict[str, Any]) -> date:
            return t["due_date"] if t["due_date"] >= today else today

        overloaded_days: Dict[str, Dict[str, Any]] = {}
        overloaded_task_ids: Dict[str, List[str]] = {}
        for day in sorted(day_cap):
            assigned = [t for t in tasks if assigned_day(t) == day]
            used = sum(t["effective_minutes"] for t in assigned)
            if used > capacity:
                overloaded_days[day.isoformat()] = {
                    "required_minutes": used,
                    "capacity_minutes": capacity,
                    "overflow_minutes": used - capacity,
                    "task_count": len(assigned),
                }
                overloaded_task_ids[day.isoformat()] = [t["id"] for t in assigned]
                add_conflict(
                    "overloaded_day",
                    "high" if used > capacity * 1.4 else "medium",
                    f"{day.isoformat()} has {used} min of due work against {capacity} min of "
                    f"work-block capacity ({used - capacity} min over).",
                    day=day.isoformat(),
                )

        # 3. Deadline feasibility (earliest-due-first capacity allocation)
        remaining = {d: capacity for d in day_cap}
        ordered = sorted(
            tasks,
            key=lambda t: (t["due_date"], PRIORITY_RANK.get(t["priority"], 1), t["effective_minutes"]),
        )
        task_meta: Dict[str, Dict[str, Any]] = {}
        for t in ordered:
            need = t["effective_minutes"]
            last_day = max(t["due_date"], today)
            days = [d for d in sorted(remaining) if d <= last_day]
            available = sum(remaining[d] for d in days)
            slack = available - need
            left = need
            for dd in days:
                if left <= 0:
                    break
                take = min(remaining[dd], left)
                remaining[dd] -= take
                left -= take
            shortfall = left
            task_meta[t["id"]] = {"slack_minutes": slack, "shortfall_minutes": shortfall}
            if t["due_date"] < today:
                add_conflict(
                    "overdue",
                    "high",
                    f"'{t['title']}' was due {t['due_date'].isoformat()} (already overdue).",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            if shortfall > 0:
                add_conflict(
                    "deadline_at_risk",
                    "high",
                    f"'{t['title']}' needs {need} min but is short by {shortfall} min of capacity "
                    f"before {t['due_date'].isoformat()}.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            elif slack < max(15, need * 0.25):
                add_conflict(
                    "tight_slack",
                    "medium",
                    f"'{t['title']}' has only {max(0, slack)} min of slack before "
                    f"{t['due_date'].isoformat()}.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            if need > capacity:
                add_conflict(
                    "task_exceeds_daily_capacity",
                    "high",
                    f"'{t['title']}' needs {need} min, more than the {capacity} min daily capacity; "
                    f"split it across days.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )
            if t["learned_overrun"]:
                add_conflict(
                    "duration_overrun",
                    "medium",
                    f"'{t['title']}' is estimated at {t['minutes']} min but measured tasks of type "
                    f"'{t['task_type']}' average {t['learned_avg_minutes']} min.",
                    task_id=t["id"],
                    day=t["due_date"].isoformat(),
                )

        # 4. Upload cadence checks
        next_upload_due: Optional[str] = None
        next_due_date: Optional[date] = None
        last_up_raw = str(payload.get("last_upload_date") or "").strip()
        cadence_flag = False
        if last_up_raw:
            last_up = _parse_date(last_up_raw, "last_upload_date")
            next_due_date = last_up + timedelta(days=cadence)
            next_upload_due = next_due_date.isoformat()
        upload_tasks = sorted(
            [t for t in tasks if self._is_upload_task(t)], key=lambda t: t["due_date"]
        )
        if next_due_date is not None:
            for t in upload_tasks:
                if t["due_date"] > next_due_date:
                    cadence_flag = True
                    add_conflict(
                        "upload_cadence_slip",
                        "medium",
                        f"'{t['title']}' due {t['due_date'].isoformat()} is after the next cadence "
                        f"upload date {next_due_date.isoformat()} (every {cadence} day(s)).",
                        task_id=t["id"],
                        day=t["due_date"].isoformat(),
                    )
            in_window = [
                t for t in upload_tasks if today <= t["due_date"] <= next_due_date
            ]
            if len(in_window) > 1:
                cadence_flag = True
                add_conflict(
                    "cadence_overcommit",
                    "medium",
                    f"{len(in_window)} upload/publish tasks are due before the next cadence slot "
                    f"{next_due_date.isoformat()} (cadence {cadence}d).",
                    day=next_due_date.isoformat(),
                )
            needed_before = sum(
                t["effective_minutes"] for t in tasks if assigned_day(t) <= next_due_date
            )
            days_until = max(0, (next_due_date - today).days + 1)
            available_before = days_until * capacity
            if needed_before > available_before:
                cadence_flag = True
                add_conflict(
                    "cadence_at_risk",
                    "high",
                    f"Work due before the next upload ({next_due_date.isoformat()}) needs "
                    f"{needed_before} min but only {available_before} min of capacity is available.",
                    day=next_due_date.isoformat(),
                )
        elif len(upload_tasks) > 1:
            for prev, cur in zip(upload_tasks, upload_tasks[1:]):
                gap = (cur["due_date"] - prev["due_date"]).days
                if gap < cadence:
                    cadence_flag = True
                    add_conflict(
                        "cadence_overcommit",
                        "medium",
                        f"'{cur['title']}' is due only {gap} day(s) after '{prev['title']}' "
                        f"(upload cadence is {cadence} day(s)).",
                        task_id=cur["id"],
                        day=cur["due_date"].isoformat(),
                    )

        # 5. Per-task risk scoring
        task_results: List[Dict[str, Any]] = []
        for t in tasks:
            meta = task_meta.get(t["id"], {"slack_minutes": 0, "shortfall_minutes": 0})
            t_conflicts = [c for c in conflicts if c.get("task_id") == t["id"]]
            score = 0
            reasons: List[str] = []
            if t["due_date"] < today:
                score += 60
                reasons.append(f"Overdue since {t['due_date'].isoformat()}.")
            if meta["shortfall_minutes"] > 0:
                score += 45
                reasons.append(
                    f"Short by {meta['shortfall_minutes']} min of work-block time before the deadline."
                )
            elif meta["slack_minutes"] < max(15, t["effective_minutes"] * 0.25):
                score += 20
                reasons.append("Tight slack before the deadline.")
            if t["learned_overrun"]:
                score += 10
                reasons.append(
                    f"Measured history averages {t['learned_avg_minutes']} min vs "
                    f"{t['minutes']} min planned."
                )
            for c in t_conflicts:
                if c.get("type") in ("overdue", "deadline_at_risk"):
                    continue  # already weighted above
                score += 30 if c["severity"] == "high" else (15 if c["severity"] == "medium" else 5)
                reasons.append(c["message"])
            a_day = assigned_day(t).isoformat()
            if a_day in overloaded_task_ids and t["id"] in overloaded_task_ids[a_day]:
                score += 10
                reasons.append(f"Shares overloaded day {a_day} with other due work.")
            score = max(0, min(100, score))
            risk_level = "high" if score >= 60 else ("medium" if score >= 30 else "low")
            task_results.append(
                {
                    "id": t["id"],
                    "title": t["title"],
                    "task_type": t["task_type"],
                    "priority": t["priority"],
                    "due_date": t["due_date"].isoformat(),
                    "scheduled_time": t["scheduled_time"],
                    "estimated_minutes": t["effective_minutes"],
                    "planned_minutes": t["planned_minutes"],
                    "learned_overrun": t["learned_overrun"],
                    "slack_minutes": meta["slack_minutes"],
                    "shortfall_minutes": meta["shortfall_minutes"],
                    "risk_level": risk_level,
                    "risk_score": score,
                    "reasons": reasons,
                    "conflicts": t_conflicts,
                }
            )

        # 6. Overall risk
        base_scores = [r["risk_score"] for r in task_results]
        for c in conflicts:
            base_scores.append(60 if c["severity"] == "high" else (35 if c["severity"] == "medium" else 15))
        overall_score = max(base_scores + [0])
        if len(conflicts) > 1:
            overall_score = min(100, overall_score + min(20, 5 * (len(conflicts) - 1)))
        overall_level = "high" if overall_score >= 60 else ("medium" if overall_score >= 30 else "low")

        recommendations: List[str] = []
        conflict_types = {c["type"] for c in conflicts}
        if not tasks:
            recommendations.append("No tasks provided; add tasks with due dates to assess risk.")
        if "personal_window" in conflict_types:
            recommendations.append(
                f"Move tasks out of the protected personal window {personal_range}; "
                f"the work block starts at {work_start_s}."
            )
        if "before_work_block" in conflict_types or "after_work_end" in conflict_types:
            recommendations.append(f"Schedule work inside the {work_start_s}-{work_end_s} work block.")
        if overloaded_days:
            recommendations.append(
                f"Split overloaded day(s) across the week; daily capacity is {capacity} min."
            )
        if cadence_flag:
            suffix = f" (next due {next_upload_due})" if next_upload_due else ""
            recommendations.append(f"Align publish/upload tasks with the {cadence}-day upload cadence{suffix}.")
        if overall_level == "high":
            recommendations.append(
                "At least one deadline is at risk: reduce scope, split the task, or start earlier."
            )
        elif overall_level == "medium":
            recommendations.append("Some slack is tight: keep a buffer block free and avoid new tasks.")
        elif tasks:
            recommendations.append("Plan is realistic within the configured windows and capacity.")

        return {
            "ok": True,
            "today": today.isoformat(),
            "config": {
                "work_start": work_start_s,
                "work_end": work_end_s,
                "personal_window": personal_range,
                "upload_cadence_days": cadence,
                "daily_capacity_minutes": capacity,
            },
            "overall": {
                "risk_level": overall_level,
                "risk_score": overall_score,
                "conflict_count": len(conflicts),
                "high_conflicts": sum(1 for c in conflicts if c["severity"] == "high"),
            },
            "tasks": task_results,
            "conflicts": conflicts,
            "overloaded_days": overloaded_days,
            "next_upload_due": next_upload_due,
            "learned_durations": learned,
            "recommendations": recommendations,
            "disclaimer": (
                "Risk estimates use planned/measured durations and configured windows; "
                "they are planning heuristics, not guarantees of output or views."
            ),
        }

    # ---------------------------------------------------------------- daily plan
    def generate_daily_plan(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self.central_config()
        plan_date = _parse_date(payload.get("date") or date.today().isoformat(), "date")
        recorded_runs: List[Dict[str, Any]] = []
        raw_completed = payload.get("completed_tasks") or []
        if not isinstance(raw_completed, list):
            raise ValueError("completed_tasks must be a list.")
        for run in raw_completed:
            if not isinstance(run, dict):
                raise ValueError("Each completed task must be an object.")
            recorded_runs.append(
                self.record_task_run(
                    task_type=str(run.get("task_type") or "general"),
                    title=str(run.get("title") or ""),
                    planned_minutes=run.get("planned_minutes", 0),
                    actual_minutes=run.get("actual_minutes", 0),
                    task_date=str(run.get("task_date") or plan_date.isoformat()),
                    pipeline_id=str(run.get("pipeline_id") or ""),
                )
            )

        work_start = _parse_hhmm(payload.get("work_start") or cfg.get("WORK_START") or DEFAULT_WORK_START, "work_start")
        work_end = _parse_hhmm(payload.get("work_end") or DEFAULT_WORK_END, "work_end")
        if work_end <= work_start:
            raise ValueError("work_end must be after work_start.")
        p_start, p_end = _parse_window(
            payload.get("personal_window") or cfg.get("PERSONAL_TIME") or DEFAULT_PERSONAL_WINDOW
        )
        try:
            capacity = int(payload.get("daily_capacity_minutes") or DEFAULT_DAILY_CAPACITY_MINUTES)
        except (TypeError, ValueError):
            raise ValueError("daily_capacity_minutes must be a number.")
        if capacity <= 0:
            raise ValueError("daily_capacity_minutes must be positive.")
        cadence = self._resolve_cadence(payload, cfg)
        learned = self.learned_stats()
        raw_tasks = payload.get("tasks") or []
        tasks = self._normalize_tasks(raw_tasks, learned, plan_date)

        risk_payload = dict(payload)
        risk_payload["today"] = plan_date.isoformat()
        risk = self.estimate_risk(risk_payload)

        ordered = sorted(
            tasks,
            key=lambda t: (t["due_date"], PRIORITY_RANK.get(t["priority"], 1), t["effective_minutes"]),
        )

        slots: List[Dict[str, Any]] = []
        unscheduled: List[Dict[str, Any]] = []
        routine_minutes = 0
        cursor = work_start
        if bool(payload.get("include_routine", True)):
            try:
                review_time = _parse_hhmm(cfg.get("FOCUS_REVIEW_TIME") or "", "FOCUS_REVIEW_TIME")
            except ValueError:
                review_time = work_start + 10
            review_end = review_time if review_time > work_start else work_start + 10
            review_end = min(review_end, work_end)
            if review_end > work_start:
                slots.append(
                    {
                        "start": _fmt_hhmm(work_start),
                        "end": _fmt_hhmm(review_end),
                        "title": "Focus review — pick top 3 and prep workspace",
                        "task_type": "routine",
                        "kind": "routine",
                        "estimated_minutes": review_end - work_start,
                    }
                )
                routine_minutes = review_end - work_start
                cursor = review_end

        used = routine_minutes
        scheduled_task_minutes = 0
        for t in ordered:
            minutes = int(t["effective_minutes"])
            if p_start <= cursor < p_end:
                cursor = p_end
            if used + minutes > capacity or cursor + minutes > work_end:
                reason = "daily_capacity_exceeded" if used + minutes > capacity else "work_block_exceeded"
                suggested = (plan_date + timedelta(days=1)).isoformat()
                unscheduled.append(
                    {
                        "id": t["id"],
                        "title": t["title"],
                        "task_type": t["task_type"],
                        "estimated_minutes": minutes,
                        "reason": reason,
                        "suggested_date": suggested,
                    }
                )
                continue
            start_m = cursor
            end_m = start_m + minutes
            slots.append(
                {
                    "start": _fmt_hhmm(start_m),
                    "end": _fmt_hhmm(end_m),
                    "title": t["title"],
                    "task_type": t["task_type"],
                    "kind": "task",
                    "task_id": t["id"],
                    "due_date": t["due_date"].isoformat(),
                    "estimated_minutes": minutes,
                }
            )
            used += minutes
            scheduled_task_minutes += minutes
            cursor = end_m + 5

        notes: List[str] = [
            f"Personal window {_fmt_hhmm(p_start)}-{_fmt_hhmm(p_end)} is protected; "
            f"work block runs {_fmt_hhmm(work_start)}-{_fmt_hhmm(work_end)}.",
        ]
        if unscheduled:
            notes.append(
                f"{len(unscheduled)} task(s) did not fit; move them to the suggested date or reduce scope."
            )
        if risk["overall"]["risk_level"] == "high":
            notes.append("Risk is HIGH — review the conflicts before committing to this plan.")
        if recorded_runs:
            notes.append(f"Learned from {len(recorded_runs)} completed task run(s).")

        plan_id = make_id("plan")
        created_at = now_iso()
        plan: Dict[str, Any] = {
            "ok": True,
            "plan_id": plan_id,
            "date": plan_date.isoformat(),
            "slots": slots,
            "scheduled_minutes": routine_minutes + scheduled_task_minutes,
            "task_minutes": scheduled_task_minutes,
            "routine_minutes": routine_minutes,
            "capacity_minutes": capacity,
            "remaining_minutes": max(0, capacity - used),
            "scheduled_task_count": sum(1 for s in slots if s["kind"] == "task"),
            "unscheduled": unscheduled,
            "risk": risk["overall"],
            "conflicts": risk["conflicts"],
            "config": {
                "work_start": _fmt_hhmm(work_start),
                "work_end": _fmt_hhmm(work_end),
                "personal_window": f"{_fmt_hhmm(p_start)}-{_fmt_hhmm(p_end)}",
                "upload_cadence_days": cadence,
                "daily_capacity_minutes": capacity,
            },
            "next_upload_due": risk["next_upload_due"],
            "learned_durations": learned,
            "recorded_runs": len(recorded_runs),
            "notes": notes,
            "disclaimer": (
                "Daily plan is a realistic estimate based on configured windows and measured task "
                "durations; it does not guarantee output or views."
            ),
            "created_at": created_at,
        }
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO predict_plans(id, plan_date, plan_json, risk_level, created_at) VALUES(?, ?, ?, ?, ?)",
                (
                    plan_id,
                    plan_date.isoformat(),
                    json.dumps(plan, ensure_ascii=False),
                    risk["overall"]["risk_level"],
                    created_at,
                ),
            )
        self.db.log_audit(
            "predict",
            "generate_plan",
            plan_id,
            "ok",
            f"{plan_date.isoformat()} risk={risk['overall']['risk_level']}",
        )
        return plan

    def list_plans(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM predict_plans ORDER BY created_at DESC, plan_date DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                plan = json.loads(r["plan_json"] or "{}")
            except ValueError:
                plan = {}
            out.append(
                {
                    "id": r["id"],
                    "plan_date": r["plan_date"],
                    "risk_level": r["risk_level"],
                    "created_at": r["created_at"],
                    "plan": plan,
                }
            )
        return out
