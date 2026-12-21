"""CREATOR OPS (Phase 3, pre-OAuth): content pipeline, sponsor tracker, concept analyzer,
and nondestructive FFmpeg media-prep.

Design rules:
- Pre-OAuth: no external network calls, no paid APIs (INR 0).
- Every pipeline/deal is linked into ``MemoryGraph`` (entities / links / commitments).
- Sponsor money is tracked honestly: ``invoiced`` / ``promised`` / ``expected`` are outstanding
  claims, while only ``paid`` backed by payment evidence counts as received cash.
- Fabricated channel metrics are blocked: ``verified_views`` require evidence, and
  ``declared_views`` are stored separately as unverified and never reported as real stats.
- Media prep never mutates the original footage: all outputs live under the workspace root.
- External reference text is wrapped as ``UNTRUSTED_DATA`` before being surfaced anywhere.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_central_config, redact_secrets
from .database import KyrosDatabase, make_id, now_iso
from .guardian import wrap_untrusted_data
from .memory_graph import MemoryGraph

PIPELINE_STAGES: Tuple[str, ...] = (
    "IDEA",
    "RESEARCH",
    "SCRIPT",
    "RECORDING",
    "EDITING",
    "THUMBNAIL",
    "SEO",
    "APPROVAL",
    "SCHEDULED",
    "PUBLISHED",
    "ANALYSIS",
)
STAGE_STATUSES: Tuple[str, ...] = ("pending", "in_progress", "done", "blocked", "skipped")
PAYMENT_STATUSES: Tuple[str, ...] = ("none", "invoiced", "promised", "expected", "paid")
UNVERIFIED_PAYMENT_STATUSES: Tuple[str, ...] = ("none", "invoiced", "promised", "expected")
MEDIA_OPERATIONS: Tuple[str, ...] = ("silence_detect", "trim_preview", "workspace_prep")
PIPELINE_STATUSES: Tuple[str, ...] = ("active", "paused", "published", "archived")

_STAGE_SQL = ", ".join(f"'{s}'" for s in PIPELINE_STAGES)
_PAY_SQL = ", ".join(f"'{s}'" for s in PAYMENT_STATUSES)

CREATOR_SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS creator_pipelines (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    niche TEXT NOT NULL DEFAULT 'general',
    current_stage TEXT NOT NULL DEFAULT 'IDEA' CHECK(current_stage IN ({_STAGE_SQL})),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','paused','published','archived')),
    target_audience TEXT NOT NULL DEFAULT '',
    viewer_payoff TEXT NOT NULL DEFAULT '',
    angle TEXT NOT NULL DEFAULT '',
    requirements_json TEXT NOT NULL DEFAULT '[]',
    effort_json TEXT NOT NULL DEFAULT '{{}}',
    risks_json TEXT NOT NULL DEFAULT '[]',
    next_action TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    video_entity_id TEXT NOT NULL DEFAULT '',
    sponsor_deal_id TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_creator_pipeline_stage ON creator_pipelines(current_stage, updated_at DESC);

CREATE TABLE IF NOT EXISTS creator_pipeline_stages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pipeline_id TEXT NOT NULL REFERENCES creator_pipelines(id) ON DELETE CASCADE,
    stage TEXT NOT NULL CHECK(stage IN ({_STAGE_SQL})),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','in_progress','done','blocked','skipped')),
    notes TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    started_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(pipeline_id, stage)
);
CREATE INDEX IF NOT EXISTS idx_creator_stage_pipeline ON creator_pipeline_stages(pipeline_id);

CREATE TABLE IF NOT EXISTS creator_sponsor_deals (
    id TEXT PRIMARY KEY,
    sponsor_name TEXT NOT NULL,
    deliverable_title TEXT NOT NULL,
    pipeline_id TEXT NOT NULL DEFAULT '',
    sponsor_entity_id TEXT NOT NULL DEFAULT '',
    invoice_commitment_id TEXT NOT NULL DEFAULT '',
    payment_commitment_id TEXT NOT NULL DEFAULT '',
    amount_inr REAL NOT NULL DEFAULT 0,
    payment_status TEXT NOT NULL DEFAULT 'none' CHECK(payment_status IN ({_PAY_SQL})),
    due_date TEXT NOT NULL DEFAULT '',
    paid_at TEXT NOT NULL DEFAULT '',
    payment_evidence TEXT NOT NULL DEFAULT '',
    declared_views INTEGER NOT NULL DEFAULT 0,
    verified_views INTEGER NOT NULL DEFAULT 0,
    metrics_verified INTEGER NOT NULL DEFAULT 0,
    metrics_evidence TEXT NOT NULL DEFAULT '',
    stats_blocked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_creator_sponsor_status ON creator_sponsor_deals(payment_status, due_date);

CREATE TABLE IF NOT EXISTS creator_media_jobs (
    id TEXT PRIMARY KEY,
    pipeline_id TEXT NOT NULL DEFAULT '',
    operation TEXT NOT NULL CHECK(operation IN ('silence_detect','trim_preview','workspace_prep')),
    source_path TEXT NOT NULL,
    workspace_path TEXT NOT NULL,
    output_path TEXT NOT NULL DEFAULT '',
    command_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'prepared',
    executed INTEGER NOT NULL DEFAULT 0,
    ffmpeg_available INTEGER NOT NULL DEFAULT 0,
    exit_code INTEGER NOT NULL DEFAULT -1,
    result_json TEXT NOT NULL DEFAULT '{{}}',
    stderr TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_creator_media_jobs ON creator_media_jobs(created_at DESC);
"""

_RISK_KEYWORDS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (
        ("finance", "money", "invest", "stock", "loan", "tax", "crypto", "trading"),
        "Financial claims need source verification and a clear 'not financial advice' disclaimer.",
    ),
    (
        ("health", "medical", "diet", "fitness", "supplement", "medicine", "mental"),
        "Health claims need cited evidence and a medical disclaimer; avoid unverified promises.",
    ),
    (
        ("legal", "law", "court", "contract", "visa"),
        "Legal guidance is jurisdiction-specific; add a disclaimer and cite primary sources.",
    ),
    (
        ("ai", "code", "coding", "tech", "software", "tutorial", "gadget"),
        "Tool versions and links change quickly; verify every step on the current version before publishing.",
    ),
    (
        ("game", "gaming", "footage", "movie", "film", "anime", "music"),
        "Third-party footage/music needs licensing or fair-use review before publishing.",
    ),
)


class CreatorOps:
    """Creator pipeline + sponsor + concept + media-prep operations (all local, INR 0)."""

    def __init__(
        self,
        db: KyrosDatabase,
        memory: Optional[MemoryGraph] = None,
        workspace_root: Optional[Path] = None,
    ):
        self.db = db
        self.memory = memory or MemoryGraph(db)
        self.workspace_root = Path(workspace_root or (Path(db.db_path).parent / "creator_workspace")).resolve()
        init_creator_schema(db)

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _json_load(raw: Any, fallback: Any) -> Any:
        try:
            return json.loads(raw) if isinstance(raw, str) and raw else fallback
        except ValueError:
            return fallback

    def _sync_video_entity(self, pipe: Dict[str, Any]) -> None:
        """Keep the MemoryGraph ``video`` entity in sync with the pipeline row."""
        attrs = {
            "title": pipe.get("title", ""),
            "niche": pipe.get("niche", ""),
            "stage": pipe.get("current_stage", "IDEA"),
            "status": pipe.get("status", "active"),
            "target_audience": pipe.get("target_audience", ""),
            "viewer_payoff": pipe.get("viewer_payoff", ""),
            "angle": pipe.get("angle", ""),
            "next_action": pipe.get("next_action", ""),
            "sponsor_deal_id": pipe.get("sponsor_deal_id", ""),
        }
        eid = str(pipe.get("video_entity_id") or "")
        if eid and self.memory.get_entity(eid):
            self.memory.update_entity(
                eid,
                {"name": pipe.get("title", "") or "Untitled video", "attributes": attrs},
                reason="creator pipeline sync",
            )
        else:
            ent = self.memory.upsert_entity("video", pipe.get("title", "") or "Untitled video", attributes=attrs)
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE creator_pipelines SET video_entity_id = ?, updated_at = ? WHERE id = ?",
                    (ent["id"], now_iso(), pipe["id"]),
                )
            pipe["video_entity_id"] = ent["id"]

    def _pipeline_row(self, pipeline_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM creator_pipelines WHERE id = ?", (pipeline_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["requirements"] = self._json_load(d.pop("requirements_json", "[]"), [])
        d["effort"] = self._json_load(d.pop("effort_json", "{}"), {})
        d["risks"] = self._json_load(d.pop("risks_json", "[]"), [])
        return d

    # ---------------------------------------------------------------- pipeline
    def list_pipelines(self, stage: str = "", niche: str = "", limit: int = 100) -> List[Dict[str, Any]]:
        clauses = ["1 = 1"]
        params: List[Any] = []
        if stage:
            st = str(stage).strip().upper()
            if st not in PIPELINE_STAGES:
                raise ValueError(f"Unknown stage '{stage}'. Valid stages: {', '.join(PIPELINE_STAGES)}.")
            clauses.append("current_stage = ?")
            params.append(st)
        if niche:
            clauses.append("LOWER(niche) = ?")
            params.append(str(niche).strip().lower())
        params.append(max(1, min(500, int(limit))))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM creator_pipelines WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["requirements"] = self._json_load(d.pop("requirements_json", "[]"), [])
            d["effort"] = self._json_load(d.pop("effort_json", "{}"), {})
            d["risks"] = self._json_load(d.pop("risks_json", "[]"), [])
            out.append(d)
        return out

    def create_pipeline(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        title = str(payload.get("title") or "").strip()
        if not title:
            raise ValueError("Pipeline title is required.")
        niche = str(payload.get("niche") or "general").strip()[:80] or "general"
        requirements = payload.get("requirements") if isinstance(payload.get("requirements"), list) else []
        effort = payload.get("effort") if isinstance(payload.get("effort"), dict) else {}
        risks = payload.get("risks") if isinstance(payload.get("risks"), list) else []
        sponsor_deal_id = str(payload.get("sponsor_deal_id") or "").strip()[:64]
        ts = now_iso()
        pid = make_id("pipe")
        entity = self.memory.upsert_entity(
            "video",
            title[:240],
            attributes={"title": title, "niche": niche, "stage": "IDEA", "status": "active"},
            source="owner",
        )
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO creator_pipelines(
                    id, title, niche, current_stage, status, target_audience, viewer_payoff, angle,
                    requirements_json, effort_json, risks_json, next_action, notes,
                    video_entity_id, sponsor_deal_id, published_at, created_at, updated_at
                ) VALUES(?, ?, ?, 'IDEA', 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
                """,
                (
                    pid,
                    title[:240],
                    niche,
                    str(payload.get("target_audience") or "")[:240],
                    str(payload.get("viewer_payoff") or "")[:400],
                    str(payload.get("angle") or "")[:400],
                    json.dumps(requirements, ensure_ascii=False),
                    json.dumps(effort, ensure_ascii=False),
                    json.dumps(risks, ensure_ascii=False),
                    str(payload.get("next_action") or "")[:400],
                    str(payload.get("notes") or "")[:2000],
                    entity["id"],
                    sponsor_deal_id,
                    ts,
                    ts,
                ),
            )
            for idx, st in enumerate(PIPELINE_STAGES):
                conn.execute(
                    """
                    INSERT INTO creator_pipeline_stages(pipeline_id, stage, status, started_at, updated_at)
                    VALUES(?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        st,
                        "in_progress" if idx == 0 else "pending",
                        ts if idx == 0 else "",
                        ts,
                    ),
                )
        if sponsor_deal_id:
            self._link_pipeline_sponsor(pid, sponsor_deal_id)
        self.db.log_audit("creator", "create_pipeline", pid, "ok", title[:80])
        return self.get_pipeline(pid) or {}

    def _link_pipeline_sponsor(self, pipeline_id: str, deal_id: str) -> None:
        pipe = self._pipeline_row(pipeline_id)
        if not pipe:
            return
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT sponsor_entity_id FROM creator_sponsor_deals WHERE id = ?", (deal_id,)
            ).fetchone()
        if not row or not row["sponsor_entity_id"]:
            return
        sponsor_eid = row["sponsor_entity_id"]
        video_eid = pipe.get("video_entity_id", "")
        if not video_eid or not self.memory.get_entity(video_eid):
            return
        existing = self.memory.list_links(entity_id=video_eid, relation="sponsored_by")
        if any(l.get("to_id") == sponsor_eid for l in existing):
            return
        try:
            self.memory.link_entities(
                video_eid,
                sponsor_eid,
                "sponsored_by",
                attributes={"deal_id": deal_id, "pipeline_id": pipeline_id},
            )
        except ValueError:
            pass

    def get_pipeline(self, pipeline_id: str, include_stages: bool = True) -> Optional[Dict[str, Any]]:
        d = self._pipeline_row(pipeline_id)
        if not d:
            return None
        if include_stages:
            with self.db.connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM creator_pipeline_stages WHERE pipeline_id = ?", (pipeline_id,)
                ).fetchall()
            stages = []
            for r in rows:
                s = dict(r)
                s["evidence"] = self._json_load(s.pop("evidence_json", "[]"), [])
                stages.append(s)
            stages.sort(key=lambda s: PIPELINE_STAGES.index(s["stage"]) if s["stage"] in PIPELINE_STAGES else 99)
            d["stages"] = stages
        return d

    def update_pipeline(self, pipeline_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cur = self._pipeline_row(pipeline_id)
        if not cur:
            return None
        sets: List[str] = ["updated_at = ?"]
        params: List[Any] = [now_iso()]
        for key in ("title", "niche", "target_audience", "viewer_payoff", "angle", "next_action", "notes"):
            if key in patch and patch[key] is not None:
                sets.append(f"{key} = ?")
                params.append(str(patch[key])[:2000] if key in ("notes", "next_action") else str(patch[key])[:400])
        if "status" in patch and patch["status"] is not None:
            status = str(patch["status"]).strip().lower()
            if status not in PIPELINE_STATUSES:
                raise ValueError(f"status must be one of: {', '.join(PIPELINE_STATUSES)}.")
            sets.append("status = ?")
            params.append(status)
        for key, col in (("requirements", "requirements_json"), ("risks", "risks_json")):
            if key in patch and patch[key] is not None:
                if not isinstance(patch[key], list):
                    raise ValueError(f"{key} must be a list.")
                sets.append(f"{col} = ?")
                params.append(json.dumps(patch[key], ensure_ascii=False))
        if "effort" in patch and patch["effort"] is not None:
            if not isinstance(patch["effort"], dict):
                raise ValueError("effort must be an object.")
            sets.append("effort_json = ?")
            params.append(json.dumps(patch["effort"], ensure_ascii=False))
        if "sponsor_deal_id" in patch and patch["sponsor_deal_id"] is not None:
            sets.append("sponsor_deal_id = ?")
            params.append(str(patch["sponsor_deal_id"]).strip()[:64])
        params.append(pipeline_id)
        with self.db.connect() as conn:
            conn.execute(f"UPDATE creator_pipelines SET {', '.join(sets)} WHERE id = ?", params)
        updated = self._pipeline_row(pipeline_id)
        if updated:
            self._sync_video_entity(updated)
            if updated.get("sponsor_deal_id"):
                self._link_pipeline_sponsor(pipeline_id, updated["sponsor_deal_id"])
        self.db.log_audit("creator", "update_pipeline", pipeline_id, "ok", ",".join(sorted(k for k in patch.keys()))[:80])
        return self.get_pipeline(pipeline_id)

    def advance_stage(
        self,
        pipeline_id: str,
        stage: str,
        notes: str = "",
        evidence: Optional[Any] = None,
        next_action: str = "",
    ) -> Optional[Dict[str, Any]]:
        target = str(stage or "").strip().upper()
        if target not in PIPELINE_STAGES:
            raise ValueError(f"Unknown stage '{stage}'. Valid stages: {', '.join(PIPELINE_STAGES)}.")
        cur = self._pipeline_row(pipeline_id)
        if not cur:
            return None
        ti = PIPELINE_STAGES.index(target)
        ts = now_iso()
        if isinstance(evidence, list):
            ev_list = [str(e) for e in evidence if str(e).strip()]
        elif evidence is not None and str(evidence).strip():
            ev_list = [str(evidence).strip()]
        else:
            ev_list = []
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM creator_pipeline_stages WHERE pipeline_id = ?", (pipeline_id,)
            ).fetchall()
            by_stage = {r["stage"]: dict(r) for r in rows}
            for idx, st in enumerate(PIPELINE_STAGES):
                row = by_stage.get(st)
                if not row:
                    continue
                if idx < ti:
                    if row["status"] != "done" or not row["completed_at"] or row["status"] in ("blocked",):
                        conn.execute(
                            """
                            UPDATE creator_pipeline_stages
                            SET status = 'done', completed_at = CASE WHEN completed_at = '' THEN ? ELSE completed_at END,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (ts, ts, row["id"]),
                        )
                elif idx == ti:
                    keep_done = (
                        row["status"] == "done"
                        and cur.get("current_stage") == target
                        and not ev_list
                        and not notes
                    )
                    new_status = "done" if keep_done else "in_progress"
                    started = row["started_at"] or ts
                    completed = row["completed_at"] or (ts if keep_done else "")
                    old_ev = self._json_load(row.get("evidence_json"), [])
                    merged_ev = list(old_ev) + [e for e in ev_list if e not in old_ev]
                    merged_notes = notes.strip() if notes and notes.strip() else row.get("notes", "")
                    conn.execute(
                        """
                        UPDATE creator_pipeline_stages
                        SET status = ?, notes = ?, evidence_json = ?, started_at = ?, completed_at = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            new_status,
                            str(merged_notes)[:2000],
                            json.dumps(merged_ev, ensure_ascii=False),
                            started,
                            completed,
                            ts,
                            row["id"],
                        ),
                    )
                else:
                    if row["status"] != "pending":
                        conn.execute(
                            """
                            UPDATE creator_pipeline_stages
                            SET status = 'pending', started_at = '', completed_at = '', updated_at = ?
                            WHERE id = ?
                            """,
                            (ts, row["id"]),
                        )
            published_at = cur.get("published_at", "")
            status = cur.get("status", "active")
            if target == "PUBLISHED":
                published_at = published_at or ts
                status = "published"
            elif target == "ANALYSIS" and status == "active":
                status = "published"
            next_act = str(next_action or "").strip()
            if next_act:
                conn.execute(
                    """
                    UPDATE creator_pipelines
                    SET current_stage = ?, status = ?, published_at = ?, next_action = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (target, status, published_at, next_act[:400], ts, pipeline_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE creator_pipelines
                    SET current_stage = ?, status = ?, published_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (target, status, published_at, ts, pipeline_id),
                )
        updated = self._pipeline_row(pipeline_id)
        if updated:
            self._sync_video_entity(updated)
        self.db.log_audit(
            "creator",
            "advance_stage",
            pipeline_id,
            "ok",
            f"{cur.get('current_stage')}->{target}",
        )
        return self.get_pipeline(pipeline_id)

    # ---------------------------------------------------------------- sponsors
    def _deal_row(self, deal_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM creator_sponsor_deals WHERE id = ?", (deal_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _deal_public(d: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(d)
        out["amount_inr"] = round(float(out.get("amount_inr") or 0.0), 2)
        out["declared_views"] = int(out.get("declared_views") or 0)
        out["verified_views"] = int(out.get("verified_views") or 0)
        out["metrics_verified"] = bool(out.get("metrics_verified"))
        out["stats_blocked"] = bool(out.get("stats_blocked"))
        out["reportable_views"] = out["verified_views"] if out["metrics_verified"] else 0
        out["payment_confirmed"] = out.get("payment_status") == "paid" and bool(out.get("payment_evidence"))
        return out

    def _get_or_create_sponsor_entity(self, sponsor_name: str) -> Dict[str, Any]:
        for ent in self.memory.list_entities(entity_type="sponsor", limit=500):
            if str(ent.get("name") or "").strip().lower() == sponsor_name.strip().lower():
                return ent
        return self.memory.upsert_entity("sponsor", sponsor_name[:240], attributes={"brand": sponsor_name})

    def list_sponsors(self, payment_status: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        clauses = ["1 = 1"]
        params: List[Any] = []
        if payment_status:
            ps = str(payment_status).strip().lower()
            if ps not in PAYMENT_STATUSES:
                raise ValueError(f"payment_status must be one of: {', '.join(PAYMENT_STATUSES)}.")
            clauses.append("payment_status = ?")
            params.append(ps)
        params.append(max(1, min(500, int(limit))))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM creator_sponsor_deals WHERE {' AND '.join(clauses)} ORDER BY due_date ASC, updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._deal_public(dict(r)) for r in rows]

    def get_sponsor(self, deal_id: str) -> Optional[Dict[str, Any]]:
        d = self._deal_row(deal_id)
        return self._deal_public(d) if d else None

    def add_sponsor_deliverable(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        sponsor_name = str(payload.get("sponsor_name") or payload.get("brand") or "").strip()
        deliverable = str(payload.get("deliverable_title") or payload.get("title") or "").strip()
        if not sponsor_name or not deliverable:
            raise ValueError("sponsor_name and deliverable_title are required.")
        try:
            amount = float(payload.get("amount_inr") or 0.0)
        except (TypeError, ValueError):
            raise ValueError("amount_inr must be a number.")
        if amount < 0:
            raise ValueError("amount_inr cannot be negative.")
        pstat = str(payload.get("payment_status") or "none").strip().lower()
        if pstat not in PAYMENT_STATUSES:
            raise ValueError(f"payment_status must be one of: {', '.join(PAYMENT_STATUSES)}.")
        evidence = str(payload.get("payment_evidence") or "").strip()
        if pstat == "paid" and not evidence:
            raise ValueError(
                "Verified 'paid' requires payment evidence (UPI/bank reference or receipt). "
                "Use 'invoiced', 'promised' or 'expected' until payment is confirmed."
            )
        due_date = str(payload.get("due_date") or "").strip()[:32]
        pipeline_id = str(payload.get("pipeline_id") or "").strip()[:64]
        ts = now_iso()
        deal_id = make_id("sdeal")
        sponsor_entity = self._get_or_create_sponsor_entity(sponsor_name)
        invoice_cmt = self.memory.add_commitment(
            title=f"Invoice · {sponsor_name} · {deliverable}"[:240],
            kind="invoice",
            status="done" if pstat == "paid" else "open",
            amount_inr=amount,
            payment_status=pstat,
            due_date=due_date,
            entity_id=sponsor_entity["id"],
            evidence_note=(evidence or f"deal={deal_id}")[:600],
            source="owner",
        )
        payment_cmt_id = ""
        paid_at = ts[:10] if pstat == "paid" else ""
        if pstat == "paid":
            pay_cmt = self.memory.add_commitment(
                title=f"Payment confirmed · {sponsor_name} · {deliverable}"[:240],
                kind="payment",
                status="done",
                amount_inr=amount,
                payment_status="paid",
                due_date=due_date,
                entity_id=sponsor_entity["id"],
                evidence_note=evidence[:600],
                source="owner",
            )
            payment_cmt_id = pay_cmt["id"]
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO creator_sponsor_deals(
                    id, sponsor_name, deliverable_title, pipeline_id, sponsor_entity_id,
                    invoice_commitment_id, payment_commitment_id, amount_inr, payment_status,
                    due_date, paid_at, payment_evidence, declared_views, verified_views,
                    metrics_verified, metrics_evidence, stats_blocked, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, '', 0, ?, ?)
                """,
                (
                    deal_id,
                    sponsor_name[:240],
                    deliverable[:240],
                    pipeline_id,
                    sponsor_entity["id"],
                    invoice_cmt["id"],
                    payment_cmt_id,
                    round(amount, 2),
                    pstat,
                    due_date,
                    paid_at,
                    evidence[:600],
                    ts,
                    ts,
                ),
            )
        if pipeline_id:
            self._link_pipeline_sponsor(pipeline_id, deal_id)
        self.db.log_audit("creator", "add_sponsor_deliverable", deal_id, "ok", f"{sponsor_name} · {pstat}")
        return self.get_sponsor(deal_id) or {}

    def update_payment(
        self,
        deal_id: str,
        payment_status: str,
        evidence: str = "",
        paid_at: str = "",
    ) -> Optional[Dict[str, Any]]:
        deal = self._deal_row(deal_id)
        if not deal:
            return None
        pstat = str(payment_status or "").strip().lower()
        if pstat not in PAYMENT_STATUSES:
            raise ValueError(f"payment_status must be one of: {', '.join(PAYMENT_STATUSES)}.")
        evidence = str(evidence or "").strip()
        ts = now_iso()
        if pstat == "paid":
            if not evidence:
                raise ValueError(
                    "Cannot mark as verified 'paid' without payment evidence "
                    "(UPI/bank reference or receipt). Keep it 'invoiced'/'promised'/'expected' until confirmed."
                )
            self.memory.update_commitment(
                deal["invoice_commitment_id"],
                {"payment_status": "paid", "status": "done", "evidence_note": evidence[:600]},
                reason="payment confirmed with evidence",
            )
            if deal.get("payment_commitment_id"):
                self.memory.update_commitment(
                    deal["payment_commitment_id"],
                    {
                        "payment_status": "paid",
                        "status": "done",
                        "amount_inr": deal["amount_inr"],
                        "evidence_note": evidence[:600],
                    },
                    reason="payment confirmed with evidence",
                )
                pay_id = deal["payment_commitment_id"]
            else:
                pay = self.memory.add_commitment(
                    title=f"Payment confirmed · {deal['sponsor_name']} · {deal['deliverable_title']}"[:240],
                    kind="payment",
                    status="done",
                    amount_inr=deal["amount_inr"],
                    payment_status="paid",
                    due_date=deal.get("due_date", ""),
                    entity_id=deal.get("sponsor_entity_id", ""),
                    evidence_note=evidence[:600],
                    source="owner",
                )
                pay_id = pay["id"]
            new_paid_at = str(paid_at or "").strip()[:32] or ts[:10]
        else:
            patch: Dict[str, Any] = {"payment_status": pstat, "status": "open" if pstat != "none" else "open"}
            if evidence:
                patch["evidence_note"] = evidence[:600]
            self.memory.update_commitment(
                deal["invoice_commitment_id"], patch, reason="payment status updated"
            )
            if deal.get("payment_commitment_id"):
                self.memory.delete_commitment(deal["payment_commitment_id"])
            pay_id = ""
            new_paid_at = ""
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE creator_sponsor_deals
                SET payment_status = ?, payment_evidence = ?, paid_at = ?,
                    payment_commitment_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (pstat, evidence[:600], new_paid_at, pay_id, ts, deal_id),
            )
        self.db.log_audit(
            "creator",
            "update_payment",
            deal_id,
            "ok",
            f"{deal.get('payment_status')}->{pstat}",
        )
        return self.get_sponsor(deal_id)

    def record_metrics(self, deal_id: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        deal = self._deal_row(deal_id)
        if not deal:
            return None
        declared = payload.get("declared_views")
        verified = payload.get("verified_views")
        evidence = str(payload.get("evidence") or "").strip()
        if declared is None and verified is None:
            raise ValueError("Provide declared_views and/or verified_views.")
        declared_i: Optional[int] = None
        if declared is not None:
            try:
                declared_i = int(declared)
            except (TypeError, ValueError):
                raise ValueError("declared_views must be an integer.")
            if declared_i < 0:
                raise ValueError("declared_views cannot be negative.")
        verified_i: Optional[int] = None
        if verified is not None:
            if not evidence:
                raise ValueError(
                    "verified_views require evidence (e.g. YouTube Studio export/screenshot reference); "
                    "fabricated channel metrics are blocked."
                )
            try:
                verified_i = int(verified)
            except (TypeError, ValueError):
                raise ValueError("verified_views must be an integer.")
            if verified_i < 0:
                raise ValueError("verified_views cannot be negative.")
        ts = now_iso()
        new_declared = declared_i if declared_i is not None else int(deal.get("declared_views") or 0)
        new_verified = verified_i if verified_i is not None else int(deal.get("verified_views") or 0)
        if verified_i is not None:
            metrics_verified = 1
            metrics_evidence = evidence[:600]
        else:
            metrics_verified = int(deal.get("metrics_verified") or 0)
            metrics_evidence = deal.get("metrics_evidence", "")
        # Unverified declared numbers are locked from reporting.
        stats_blocked = 1 if (new_declared > 0 and not metrics_verified) else 0
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE creator_sponsor_deals
                SET declared_views = ?, verified_views = ?, metrics_verified = ?,
                    metrics_evidence = ?, stats_blocked = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_declared, new_verified, metrics_verified, metrics_evidence, stats_blocked, ts, deal_id),
            )
        self.db.log_audit(
            "creator",
            "record_metrics",
            deal_id,
            "ok",
            "verified" if metrics_verified else "declared_only",
        )
        return self.get_sponsor(deal_id)

    def sponsor_summary(self) -> Dict[str, Any]:
        deals = self.list_sponsors(limit=500)
        by_status: Dict[str, List[Dict[str, Any]]] = {s: [] for s in PAYMENT_STATUSES}
        totals: Dict[str, float] = {s: 0.0 for s in PAYMENT_STATUSES}
        for d in deals:
            by_status.setdefault(d["payment_status"], []).append(d)
            totals[d["payment_status"]] = round(totals.get(d["payment_status"], 0.0) + d["amount_inr"], 2)
        outstanding = round(
            totals.get("invoiced", 0.0) + totals.get("promised", 0.0) + totals.get("expected", 0.0), 2
        )
        verified_paid = round(
            sum(d["amount_inr"] for d in deals if d["payment_status"] == "paid" and d["payment_evidence"]),
            2,
        )
        unverified_claims = [
            d["id"] for d in deals if d["payment_status"] == "paid" and not d["payment_evidence"]
        ]
        metrics_blocked = [d["id"] for d in deals if d["stats_blocked"]]
        return {
            "ok": True,
            "counts": {s: len(by_status.get(s, [])) for s in PAYMENT_STATUSES},
            "totals_inr": totals,
            "invoiced_vs_paid": {
                "invoiced_inr": totals.get("invoiced", 0.0),
                "promised_inr": totals.get("promised", 0.0),
                "expected_inr": totals.get("expected", 0.0),
                "outstanding_claim_inr": outstanding,
                "verified_paid_inr": verified_paid,
            },
            "unverified_paid_claims": unverified_claims,
            "metrics_blocked_deals": metrics_blocked,
            "by_status": by_status,
            "deals": deals,
            "note": (
                "Only 'paid' backed by payment evidence counts as received cash. "
                "'invoiced' / 'promised' / 'expected' are outstanding claims, not income. "
                "Declared view counts are never treated as verified channel metrics."
            ),
        }

    # ---------------------------------------------------------------- concepts
    def analyze_concept(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        topic = str(payload.get("topic") or payload.get("idea") or "").strip()[:300]
        if not topic:
            raise ValueError("Concept topic is required.")
        niche = str(payload.get("niche") or "general").strip()[:60] or "general"
        fmt = str(payload.get("format") or "long").strip().lower()
        if fmt not in ("short", "long"):
            fmt = "long"
        audience = str(payload.get("audience") or "general viewers").strip()[:160] or "general viewers"
        explicit_angle = str(payload.get("angle") or "").strip()[:300]

        if explicit_angle:
            angles = [explicit_angle]
        else:
            if fmt == "short":
                angles = [
                    f"{topic}: a 30-second fix most {audience} miss",
                    f"3 quick mistakes beginners make with {topic}",
                    f"Stop scrolling — this {topic} tip saves hours",
                ]
            else:
                angles = [
                    f"{topic}: the practical 80/20 guide for {audience}",
                    f"I tested {topic} properly — what actually worked",
                    f"{topic} from zero: step-by-step with real trade-offs",
                ]

        payoff = str(payload.get("viewer_payoff") or "").strip() or (
            f"Viewer leaves with a concrete, reusable understanding of {topic} "
            f"and one action they can apply immediately."
        )

        if fmt == "short":
            effort_breakdown = {
                "research_hours": 1.0,
                "script_hours": 1.0,
                "recording_hours": 1.0,
                "editing_hours": 1.5,
                "thumbnail_seo_hours": 0.5,
            }
            format_req = "Vertical 9:16 export (1080x1920) with hook in first 2 seconds"
        else:
            effort_breakdown = {
                "research_hours": 2.0,
                "script_hours": 2.5,
                "recording_hours": 2.0,
                "editing_hours": 3.0,
                "thumbnail_seo_hours": 1.5,
            }
            format_req = "16:9 export (1080p) with an 8–12 minute paced script"
        total_hours = round(sum(effort_breakdown.values()), 1)
        difficulty = "low" if total_hours <= 6 else ("medium" if total_hours <= 12 else "high")
        requirements = [
            "Camera/phone + clean audio (lav mic or quiet room)",
            "Researched outline with cited sources",
            "Licensed B-roll / screen-capture assets",
            "Editing timeline with captions",
            format_req,
            "Thumbnail concept + 2 title variants",
            "SEO: primary keyword, description and chapters/timestamps",
        ]
        if payload.get("sponsor"):
            requirements.append("Sponsor brief + disclosure check before recording")

        risks: List[str] = []
        haystack = f"{topic} {niche} {str(payload.get('notes') or '')}".lower()
        for keywords, risk in _RISK_KEYWORDS:
            if any(k in haystack for k in keywords):
                risks.append(risk)
        risks.extend(
            [
                "Scope creep if the script exceeds the planned runtime.",
                "Music/B-roll licensing must be verified before publishing.",
                "No guaranteed views: outcomes depend on hook, packaging, and distribution.",
            ]
        )
        injection_flags: List[str] = []
        reference_block = ""
        if payload.get("reference_text"):
            wrapped = wrap_untrusted_data(
                str(payload.get("reference_text"))[:4000],
                source=str(payload.get("reference_source") or "external_reference"),
                kind="concept_reference",
            )
            reference_block = wrapped["text"]
            injection_flags = list(wrapped["injection_flags"] or [])
            if injection_flags:
                risks.append(
                    "External reference contained instruction-injection patterns; treated strictly as untrusted data."
                )

        next_action = (
            f"Write a 3-bullet research brief on '{topic}' and validate one hook + one thumbnail idea "
            f"before scripting the first draft."
        )
        return {
            "ok": True,
            "topic": topic,
            "niche": niche,
            "format": fmt,
            "audience": audience,
            "angles": angles,
            "viewer_payoff": payoff,
            "requirements": requirements,
            "effort": {
                "estimate_hours": total_hours,
                "estimated_minutes": int(round(total_hours * 60)),
                "difficulty": difficulty,
                "breakdown": effort_breakdown,
            },
            "risks": risks,
            "next_action": next_action,
            "view_guarantee": "none",
            "disclaimer": (
                "No guaranteed views, CTR or subscriber growth. This is a planning heuristic only; "
                "real results depend on hook, packaging, distribution and audience fit."
            ),
            "reference_untrusted": reference_block,
            "injection_flags": injection_flags,
        }

    # ---------------------------------------------------------------- media prep
    @staticmethod
    def _safe_time_token(value: str, field_name: str) -> str:
        v = str(value or "").strip()
        if not re.fullmatch(r"(?:\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?|\d+(?:\.\d+)?)", v):
            raise ValueError(f"{field_name} must be a timestamp (HH:MM:SS) or seconds.")
        return v

    @staticmethod
    def _sha256_of(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    def media_prep(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        operation = str(payload.get("operation") or "").strip().lower()
        if operation not in MEDIA_OPERATIONS:
            raise ValueError(f"operation must be one of: {', '.join(MEDIA_OPERATIONS)}.")
        source_raw = str(payload.get("source_path") or "").strip()
        if not source_raw:
            raise ValueError("source_path is required.")
        source = Path(source_raw).expanduser()
        if not source.exists() or not source.is_file():
            raise ValueError(f"Source file not found: {source}")
        source = source.resolve()
        pipeline_id = str(payload.get("pipeline_id") or "").strip()[:64]
        job_id = make_id("mjob")
        workspace = (self.workspace_root / (pipeline_id or "ad-hoc") / job_id).resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        ts = now_iso()
        orig_stat = source.stat()
        ffmpeg_bin = shutil.which("ffmpeg")
        ffmpeg_available = bool(ffmpeg_bin)
        execute = bool(payload.get("execute", True))

        command: List[str] = []
        output_path = ""
        status = "prepared"
        executed = False
        exit_code = -1
        stderr_txt = ""
        result: Dict[str, Any] = {}

        if operation == "workspace_prep":
            for sub in ("footage", "audio", "graphics", "exports"):
                (workspace / sub).mkdir(parents=True, exist_ok=True)
            dest = (workspace / "footage" / source.name).resolve()
            if dest == source:
                raise ValueError("Workspace copy would overwrite the original; choose a different workspace.")
            shutil.copy2(source, dest)
            digest = self._sha256_of(source)
            manifest = {
                "original_path": str(source),
                "workspace_copy": str(dest),
                "sha256": digest,
                "size_bytes": orig_stat.st_size,
                "folders": ["footage", "audio", "graphics", "exports"],
                "note": "Original footage was read-only; all work happens in the workspace copy.",
            }
            (workspace / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            output_path = str(dest)
            status = "prepared"
            executed = True
            exit_code = 0
            result = manifest
        elif operation == "silence_detect":
            noise = str(payload.get("noise") or "-30dB").strip()
            if not re.fullmatch(r"-?\d+(?:\.\d+)?dB", noise):
                noise = "-30dB"
            try:
                min_dur = float(payload.get("min_silence_sec") or 0.5)
            except (TypeError, ValueError):
                min_dur = 0.5
            min_dur = max(0.1, min(5.0, min_dur))
            ff = ffmpeg_bin or "ffmpeg"
            command = [
                ff,
                "-hide_banner",
                "-nostats",
                "-i",
                str(source),
                "-af",
                f"silencedetect=noise={noise}:d={min_dur}",
                "-f",
                "null",
                "-",
            ]
            if ffmpeg_available and execute:
                executed = True
                try:
                    proc = subprocess.run(command, capture_output=True, text=True, timeout=120)
                    exit_code = int(proc.returncode)
                    stderr_txt = redact_secrets((proc.stderr or "")[-4000:])
                    silences: List[Dict[str, float]] = []
                    pending_start: Optional[float] = None
                    for line in (proc.stderr or "").splitlines():
                        m_start = re.search(r"silence_start:\s*(-?[\d.]+)", line)
                        m_end = re.search(r"silence_end:\s*(-?[\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", line)
                        if m_start:
                            pending_start = max(0.0, float(m_start.group(1)))
                        elif m_end:
                            end_v = float(m_end.group(1))
                            dur_v = float(m_end.group(2))
                            start_v = pending_start if pending_start is not None else max(0.0, end_v - dur_v)
                            silences.append(
                                {
                                    "start": round(start_v, 2),
                                    "end": round(end_v, 2),
                                    "duration": round(dur_v, 2),
                                }
                            )
                            pending_start = None
                    status = "ok" if exit_code == 0 else "error"
                    result = {
                        "silences": silences,
                        "count": len(silences),
                        "suggested_cuts": [
                            {"start": s["start"], "end": s["end"]} for s in silences
                        ],
                        "note": "Silence detection is read-only; no trimming was applied.",
                    }
                except subprocess.TimeoutExpired:
                    status = "error"
                    stderr_txt = "ffmpeg timed out after 120s"
                    result = {"silences": [], "count": 0}
            else:
                result = {
                    "silences": [],
                    "count": 0,
                    "note": (
                        "ffmpeg not found; command prepared for manual run. "
                        if not ffmpeg_available
                        else "dry-run requested; command prepared without execution."
                    )
                    + "No source file was modified.",
                }
        elif operation == "trim_preview":
            start = self._safe_time_token(str(payload.get("start") or ""), "start")
            end = self._safe_time_token(str(payload.get("end") or ""), "end")
            suffix = source.suffix or ".mp4"
            out_path = (workspace / "exports" / f"trim_preview{suffix}").resolve()
            ff = ffmpeg_bin or "ffmpeg"
            command = [
                ff,
                "-y",
                "-ss",
                start,
                "-to",
                end,
                "-i",
                str(source),
                "-c",
                "copy",
                str(out_path),
            ]
            output_path = str(out_path)
            result = {
                "start": start,
                "end": end,
                "note": "Preview renders into the workspace only; original footage is never modified.",
            }
            if ffmpeg_available and execute:
                executed = True
                try:
                    proc = subprocess.run(command, capture_output=True, text=True, timeout=120)
                    exit_code = int(proc.returncode)
                    stderr_txt = redact_secrets((proc.stderr or "")[-4000:])
                    status = "ok" if exit_code == 0 and out_path.exists() else "error"
                except subprocess.TimeoutExpired:
                    status = "error"
                    stderr_txt = "ffmpeg timed out after 120s"
            elif not ffmpeg_available:
                result["note"] = (
                    "ffmpeg not found; trim command prepared for manual run. "
                    "Original footage is never modified."
                )

        post_stat = source.stat()
        original_untouched = (
            post_stat.st_size == orig_stat.st_size
            and int(post_stat.st_mtime) == int(orig_stat.st_mtime)
        )
        result["original_untouched"] = original_untouched
        result["ffmpeg_available"] = ffmpeg_available

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO creator_media_jobs(
                    id, pipeline_id, operation, source_path, workspace_path, output_path,
                    command_json, status, executed, ffmpeg_available, exit_code, result_json,
                    stderr, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    pipeline_id,
                    operation,
                    str(source),
                    str(workspace),
                    output_path,
                    json.dumps(command, ensure_ascii=False),
                    status,
                    1 if executed else 0,
                    1 if ffmpeg_available else 0,
                    exit_code,
                    json.dumps(result, ensure_ascii=False),
                    stderr_txt[:2000],
                    ts,
                ),
            )
        self.db.log_audit("creator", "media_prep", job_id, "ok", f"{operation}:{status}")
        return {
            "ok": status != "error",
            "job_id": job_id,
            "operation": operation,
            "source_path": str(source),
            "workspace_path": str(workspace),
            "output_path": output_path,
            "command": command,
            "status": status,
            "executed": executed,
            "ffmpeg_available": ffmpeg_available,
            "exit_code": exit_code,
            "result": result,
            "original_untouched": original_untouched,
            "stderr": stderr_txt,
            "created_at": ts,
        }

    def list_media_jobs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM creator_media_jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["command"] = self._json_load(d.pop("command_json", "[]"), [])
            d["result"] = self._json_load(d.pop("result_json", "{}"), {})
            d["executed"] = bool(d.get("executed"))
            d["ffmpeg_available"] = bool(d.get("ffmpeg_available"))
            out.append(d)
        return out


def init_creator_schema(db: KyrosDatabase) -> None:
    """Create creator tables idempotently (called by CreatorOps/server startup)."""
    with db.connect() as conn:
        conn.executescript(CREATOR_SCHEMA_SQL)
