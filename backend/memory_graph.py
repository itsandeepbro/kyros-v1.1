"""MEMORY: relational entity graph + SQLite FTS5 hybrid retrieval + continuity importers.

Tables (created in ``database.py::V2_SCHEMA_SQL``):
- ``memory_entities``   typed facts (project, video, sponsor, person, deliverable, decision, ...)
- ``memory_links``      explicit relations between entities (sponsor -> video -> invoice ...)
- ``memory_commitments`` commitments / invoices / payments / deadlines / deliverables / decisions
- ``memory_corrections`` full old/new history for every edit
- ``memory_fts``        FTS5 index over entity & commitment text for instant offline search

Every record carries: ``source``, ``created_at``/``updated_at``, ``timezone`` (entities),
``confidence``, ``confirmation_status`` (``confirmed`` | ``extracted_suggestion`` | ``estimate``)
and ``supersedes_id`` (correction chain). Records superseded by a newer non-deleted record are
excluded from primary queries and reported separately instead of silently chosen.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .database import KyrosDatabase, make_id, now_iso

ENTITY_TYPES = (
    "project",
    "video",
    "sponsor",
    "person",
    "deliverable",
    "decision",
    "task",
    "contact",
    "invoice",
    "payment",
    "workflow",
    "conversation",
    "note",
    "file",
    "other",
)
COMMITMENT_KINDS = ("commitment", "invoice", "payment", "deadline", "deliverable", "decision")
COMMITMENT_STATUSES = ("open", "pending", "done", "cancelled", "overdue")
PAYMENT_STATUSES = ("none", "invoiced", "promised", "expected", "paid")
CONFIRMATION_STATUSES = ("confirmed", "extracted_suggestion", "estimate")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_status(raw: Any, allowed: Tuple[str, ...], default: str) -> str:
    val = str(raw or "").strip().lower().replace(" ", "_")
    return val if val in allowed else default


def _clamp_conf(raw: Any, default: float = 1.0) -> float:
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return default


def _fts_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9ऀ-ॿ]+", str(raw or ""))
    tokens = [t for t in tokens if len(t) >= 1][:12]
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens)


def _entity_text(rec: Dict[str, Any]) -> str:
    attrs = rec.get("attributes") or {}
    attrs_txt = " ".join(f"{k}: {v}" for k, v in attrs.items() if not isinstance(v, (dict, list)))
    return f"{rec.get('entity_type', '')} {rec.get('name', '')} {attrs_txt}".strip()


def _commitment_text(rec: Dict[str, Any]) -> str:
    return (
        f"{rec.get('kind', '')} {rec.get('title', '')} status: {rec.get('status', '')} "
        f"payment: {rec.get('payment_status', '')} amount: {rec.get('amount_inr', 0)} "
        f"due: {rec.get('due_date', '')} {rec.get('evidence_note', '')}"
    ).strip()


class MemoryGraph:
    """Relational memory with FTS5 search, correction history and export/import."""

    def __init__(self, db: KyrosDatabase):
        self.db = db

    # ------------------------------------------------------------------ FTS
    def _fts_delete(self, conn: Any, kind: str, record_id: str) -> None:
        try:
            conn.execute("DELETE FROM memory_fts WHERE record_kind = ? AND record_id = ?", (kind, record_id))
        except Exception:
            pass

    def _fts_insert(self, conn: Any, kind: str, record_id: str, text: str) -> None:
        self._fts_delete(conn, kind, record_id)
        conn.execute(
            "INSERT INTO memory_fts(record_kind, record_id, content) VALUES(?, ?, ?)",
            (kind, record_id, text),
        )

    def rebuild_index(self) -> Dict[str, int]:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM memory_fts")
            ents = conn.execute("SELECT * FROM memory_entities WHERE deleted = 0").fetchall()
            comms = conn.execute("SELECT * FROM memory_commitments WHERE deleted = 0").fetchall()
            for e in ents:
                self._fts_insert(conn, "entity", e["id"], _entity_text(dict(e)))
            for c in comms:
                self._fts_insert(conn, "commitment", c["id"], _commitment_text(dict(c)))
        return {"entities": len(ents), "commitments": len(comms)}

    # ------------------------------------------------------------------ entities
    def upsert_entity(
        self,
        entity_type: str,
        name: str,
        attributes: Optional[Dict[str, Any]] = None,
        entity_id: str = "",
        source: str = "owner",
        timezone: str = "Asia/Kolkata",
        confidence: float = 1.0,
        confirmation_status: str = "confirmed",
        supersedes_id: str = "",
    ) -> Dict[str, Any]:
        etype = _clean_status(entity_type, ENTITY_TYPES, "other")
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Entity name is required.")
        attrs = attributes if isinstance(attributes, dict) else {}
        status = _clean_status(confirmation_status, CONFIRMATION_STATUSES, "confirmed")
        conf = _clamp_conf(confidence)
        ts = now_iso()
        if entity_id:
            cur = self.get_entity(entity_id, include_deleted=True)
            if cur:
                return self.update_entity(
                    entity_id,
                    {
                        "entity_type": etype,
                        "name": clean_name,
                        "attributes": attrs,
                        "source": source,
                        "timezone": timezone,
                        "confidence": conf,
                        "confirmation_status": status,
                        "supersedes_id": supersedes_id,
                    },
                    reason="upsert",
                )
        eid = entity_id or make_id("mem")
        rec = {
            "id": eid,
            "entity_type": etype,
            "name": clean_name[:240],
            "attributes": attrs,
            "source": str(source or "owner")[:64],
            "timezone": str(timezone or "Asia/Kolkata")[:64],
            "confidence": conf,
            "confirmation_status": status,
            "supersedes_id": str(supersedes_id or ""),
            "created_at": ts,
            "updated_at": ts,
        }
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_entities(id, entity_type, name, attributes_json, source, timezone,
                                             confidence, confirmation_status, supersedes_id, deleted, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    eid,
                    rec["entity_type"],
                    rec["name"],
                    json.dumps(attrs, ensure_ascii=False),
                    rec["source"],
                    rec["timezone"],
                    conf,
                    status,
                    rec["supersedes_id"],
                    ts,
                    ts,
                ),
            )
            self._fts_insert(conn, "entity", eid, _entity_text(rec))
        if supersedes_id:
            self._record_correction("memory_entities", supersedes_id, {}, {"superseded_by": eid}, "superseded by new entity")
        return self.get_entity(eid) or rec

    def _row_to_entity(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["attributes"] = json.loads(d.pop("attributes_json", "{}") or "{}")
        except ValueError:
            d["attributes"] = {}
        d["deleted"] = bool(d.get("deleted"))
        return d

    def get_entity(self, entity_id: str, include_deleted: bool = False) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM memory_entities WHERE id = ?", (entity_id,)).fetchone()
        if not row:
            return None
        d = self._row_to_entity(row)
        if d["deleted"] and not include_deleted:
            return None
        sup = self.superseded_by("entity", entity_id)
        d["superseded_by"] = sup
        return d

    def list_entities(
        self,
        entity_type: str = "",
        include_deleted: bool = False,
        include_superseded: bool = False,
        confirmation_status: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if not include_deleted:
            clauses.append("deleted = 0")
        if entity_type:
            clauses.append("entity_type = ?")
            params.append(entity_type)
        if confirmation_status:
            clauses.append("confirmation_status = ?")
            params.append(confirmation_status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM memory_entities{where} ORDER BY updated_at DESC, created_at DESC LIMIT ?", params
            ).fetchall()
        out = [self._row_to_entity(r) for r in rows]
        for d in out:
            d["superseded_by"] = self.superseded_by("entity", d["id"])
        if not include_superseded:
            out = [d for d in out if not d["superseded_by"]]
        return out

    def update_entity(self, entity_id: str, patch: Dict[str, Any], reason: str = "", source: str = "owner") -> Optional[Dict[str, Any]]:
        cur = self.get_entity(entity_id)
        if not cur:
            return None
        new = dict(cur)
        for key in ("entity_type", "name", "attributes", "source", "timezone", "confidence", "confirmation_status", "supersedes_id"):
            if key in patch and patch[key] is not None:
                new[key] = patch[key]
        new["entity_type"] = _clean_status(new["entity_type"], ENTITY_TYPES, "other")
        new["name"] = str(new["name"]).strip()[:240] or cur["name"]
        new["attributes"] = new["attributes"] if isinstance(new["attributes"], dict) else {}
        new["confirmation_status"] = _clean_status(new["confirmation_status"], CONFIRMATION_STATUSES, "confirmed")
        new["confidence"] = _clamp_conf(new["confidence"])
        new["source"] = str(new["source"] or "owner")[:64]
        new["timezone"] = str(new["timezone"] or "Asia/Kolkata")[:64]
        ts = now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE memory_entities SET entity_type = ?, name = ?, attributes_json = ?, source = ?, timezone = ?,
                    confidence = ?, confirmation_status = ?, supersedes_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new["entity_type"],
                    new["name"],
                    json.dumps(new["attributes"], ensure_ascii=False),
                    new["source"],
                    new["timezone"],
                    new["confidence"],
                    new["confirmation_status"],
                    str(new["supersedes_id"] or ""),
                    ts,
                    entity_id,
                ),
            )
            self._fts_insert(conn, "entity", entity_id, _entity_text(new))
        changed = {k: v for k, v in new.items() if cur.get(k) != v and k not in ("updated_at", "superseded_by")}
        if changed:
            self._record_correction("memory_entities", entity_id, cur, new, reason or "updated", source=source)
        return self.get_entity(entity_id)

    def delete_entity(self, entity_id: str) -> bool:
        cur = self.get_entity(entity_id)
        if not cur:
            return False
        ts = now_iso()
        with self.db.connect() as conn:
            conn.execute("UPDATE memory_entities SET deleted = 1, updated_at = ? WHERE id = ?", (ts, entity_id))
            conn.execute("UPDATE memory_links SET deleted = 1, updated_at = ? WHERE from_id = ? OR to_id = ?", (ts, entity_id, entity_id))
            self._fts_delete(conn, "entity", entity_id)
        self._record_correction("memory_entities", entity_id, cur, {"deleted": True}, "deleted")
        return True

    # ------------------------------------------------------------------ links
    def link_entities(
        self,
        from_id: str,
        to_id: str,
        relation: str,
        attributes: Optional[Dict[str, Any]] = None,
        source: str = "owner",
        confidence: float = 1.0,
        confirmation_status: str = "confirmed",
    ) -> Dict[str, Any]:
        if not self.get_entity(from_id) or not self.get_entity(to_id):
            raise ValueError("Both entities must exist and not be deleted.")
        rel = str(relation or "related_to").strip()[:64]
        lid = make_id("lnk")
        ts = now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_links(id, from_id, to_id, relation, attributes_json, source, confidence,
                                          confirmation_status, deleted, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    lid,
                    from_id,
                    to_id,
                    rel,
                    json.dumps(attributes or {}, ensure_ascii=False),
                    str(source or "owner")[:64],
                    _clamp_conf(confidence),
                    _clean_status(confirmation_status, CONFIRMATION_STATUSES, "confirmed"),
                    ts,
                    ts,
                ),
            )
        return self.get_link(lid) or {}

    def _row_to_link(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["attributes"] = json.loads(d.pop("attributes_json", "{}") or "{}")
        except ValueError:
            d["attributes"] = {}
        d["deleted"] = bool(d.get("deleted"))
        return d

    def get_link(self, link_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM memory_links WHERE id = ?", (link_id,)).fetchone()
        return self._row_to_link(row) if row else None

    def list_links(self, entity_id: str = "", relation: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        clauses = ["deleted = 0"]
        params: List[Any] = []
        if entity_id:
            clauses.append("(from_id = ? OR to_id = ?)")
            params.extend([entity_id, entity_id])
        if relation:
            clauses.append("relation = ?")
            params.append(relation)
        params.append(max(1, min(500, int(limit))))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM memory_links WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?", params
            ).fetchall()
        return [self._row_to_link(r) for r in rows]

    def unlink(self, link_id: str) -> bool:
        with self.db.connect() as conn:
            cur = conn.execute("UPDATE memory_links SET deleted = 1, updated_at = ? WHERE id = ? AND deleted = 0", (now_iso(), link_id))
        return cur.rowcount > 0

    # ------------------------------------------------------------------ commitments
    def add_commitment(
        self,
        title: str,
        kind: str = "commitment",
        status: str = "open",
        amount_inr: float = 0.0,
        payment_status: str = "none",
        due_date: str = "",
        entity_id: str = "",
        evidence_note: str = "",
        source: str = "owner",
        confirmation_status: str = "confirmed",
        supersedes_id: str = "",
        commitment_id: str = "",
    ) -> Dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValueError("Commitment title is required.")
        cid = commitment_id or make_id("cmt")
        ts = now_iso()
        k = _clean_status(kind, COMMITMENT_KINDS, "commitment")
        st = _clean_status(status, COMMITMENT_STATUSES, "open")
        pstat = _clean_status(payment_status, PAYMENT_STATUSES, "none")
        conf = _clean_status(confirmation_status, CONFIRMATION_STATUSES, "confirmed")
        rec = {
            "id": cid,
            "title": clean_title[:240],
            "kind": k,
            "status": st,
            "amount_inr": round(float(amount_inr or 0.0), 2),
            "payment_status": pstat,
            "due_date": str(due_date or "")[:32],
            "entity_id": str(entity_id or ""),
            "evidence_note": str(evidence_note or "")[:600],
            "source": str(source or "owner")[:64],
            "confirmation_status": conf,
            "supersedes_id": str(supersedes_id or ""),
            "created_at": ts,
            "updated_at": ts,
        }
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_commitments(id, title, kind, status, amount_inr, payment_status, due_date,
                    entity_id, evidence_note, source, confirmation_status, supersedes_id, deleted, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    cid,
                    rec["title"],
                    k,
                    st,
                    rec["amount_inr"],
                    pstat,
                    rec["due_date"],
                    rec["entity_id"],
                    rec["evidence_note"],
                    rec["source"],
                    conf,
                    rec["supersedes_id"],
                    ts,
                    ts,
                ),
            )
            self._fts_insert(conn, "commitment", cid, _commitment_text(rec))
        if supersedes_id:
            self._record_correction("memory_commitments", supersedes_id, {}, {"superseded_by": cid}, "superseded by new commitment")
        return self.get_commitment(cid) or rec

    def _row_to_commitment(self, row: Any) -> Dict[str, Any]:
        d = dict(row)
        d["deleted"] = bool(d.get("deleted"))
        return d

    def get_commitment(self, commitment_id: str) -> Optional[Dict[str, Any]]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM memory_commitments WHERE id = ?", (commitment_id,)).fetchone()
        if not row:
            return None
        d = self._row_to_commitment(row)
        if d["deleted"]:
            return None
        d["superseded_by"] = self.superseded_by("commitment", commitment_id)
        return d

    def list_commitments(
        self,
        kind: str = "",
        status: str = "",
        payment_status: str = "",
        include_superseded: bool = False,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        clauses = ["deleted = 0"]
        params: List[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if payment_status:
            clauses.append("payment_status = ?")
            params.append(payment_status)
        params.append(max(1, min(500, int(limit))))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM memory_commitments WHERE {' AND '.join(clauses)} ORDER BY due_date ASC, updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        out = [self._row_to_commitment(r) for r in rows]
        for d in out:
            d["superseded_by"] = self.superseded_by("commitment", d["id"])
        if not include_superseded:
            out = [d for d in out if not d["superseded_by"]]
        return out

    def update_commitment(self, commitment_id: str, patch: Dict[str, Any], reason: str = "", source: str = "owner") -> Optional[Dict[str, Any]]:
        cur = self.get_commitment(commitment_id)
        if not cur:
            return None
        new = dict(cur)
        for key in ("title", "kind", "status", "amount_inr", "payment_status", "due_date", "entity_id", "evidence_note", "source", "confirmation_status", "supersedes_id"):
            if key in patch and patch[key] is not None:
                new[key] = patch[key]
        new["title"] = str(new["title"]).strip()[:240] or cur["title"]
        new["kind"] = _clean_status(new["kind"], COMMITMENT_KINDS, "commitment")
        new["status"] = _clean_status(new["status"], COMMITMENT_STATUSES, "open")
        new["payment_status"] = _clean_status(new["payment_status"], PAYMENT_STATUSES, "none")
        new["confirmation_status"] = _clean_status(new["confirmation_status"], CONFIRMATION_STATUSES, "confirmed")
        new["amount_inr"] = round(float(new["amount_inr"] or 0.0), 2)
        ts = now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE memory_commitments SET title = ?, kind = ?, status = ?, amount_inr = ?, payment_status = ?,
                    due_date = ?, entity_id = ?, evidence_note = ?, source = ?, confirmation_status = ?,
                    supersedes_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new["title"],
                    new["kind"],
                    new["status"],
                    new["amount_inr"],
                    new["payment_status"],
                    str(new["due_date"] or "")[:32],
                    str(new["entity_id"] or ""),
                    str(new["evidence_note"] or "")[:600],
                    str(new["source"] or "owner")[:64],
                    new["confirmation_status"],
                    str(new["supersedes_id"] or ""),
                    ts,
                    commitment_id,
                ),
            )
            self._fts_insert(conn, "commitment", commitment_id, _commitment_text(new))
        changed = {k: v for k, v in new.items() if cur.get(k) != v and k not in ("updated_at", "superseded_by")}
        if changed:
            self._record_correction("memory_commitments", commitment_id, cur, new, reason or "updated", source=source)
        return self.get_commitment(commitment_id)

    def delete_commitment(self, commitment_id: str) -> bool:
        cur = self.get_commitment(commitment_id)
        if not cur:
            return False
        with self.db.connect() as conn:
            conn.execute("UPDATE memory_commitments SET deleted = 1, updated_at = ? WHERE id = ?", (now_iso(), commitment_id))
            self._fts_delete(conn, "commitment", commitment_id)
        self._record_correction("memory_commitments", commitment_id, cur, {"deleted": True}, "deleted")
        return True

    # ------------------------------------------------------------------ corrections & supersession
    def _record_correction(
        self,
        target_table: str,
        target_id: str,
        old: Dict[str, Any],
        new: Dict[str, Any],
        reason: str = "",
        source: str = "owner",
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_corrections(id, target_table, target_id, old_json, new_json, reason, source, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    make_id("cor"),
                    target_table,
                    target_id,
                    json.dumps(old or {}, ensure_ascii=False, default=str),
                    json.dumps(new or {}, ensure_ascii=False, default=str),
                    str(reason or "")[:400],
                    str(source or "owner")[:64],
                    now_iso(),
                ),
            )

    def list_corrections(self, target_id: str = "", limit: int = 100) -> List[Dict[str, Any]]:
        with self.db.connect() as conn:
            if target_id:
                rows = conn.execute(
                    "SELECT * FROM memory_corrections WHERE target_id = ? ORDER BY created_at DESC LIMIT ?",
                    (target_id, max(1, min(500, int(limit)))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memory_corrections ORDER BY created_at DESC LIMIT ?",
                    (max(1, min(500, int(limit))),),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["old"] = json.loads(d.pop("old_json") or "{}")
                d["new"] = json.loads(d.pop("new_json") or "{}")
            except ValueError:
                d["old"], d["new"] = {}, {}
            out.append(d)
        return out

    def superseded_by(self, kind: str, record_id: str) -> str:
        """Return the id of the active record that supersedes ``record_id`` (or '')."""
        table = "memory_entities" if kind == "entity" else "memory_commitments"
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT id FROM {table} WHERE supersedes_id = ? AND deleted = 0 ORDER BY created_at DESC LIMIT 1",
                (record_id,),
            ).fetchone()
        return row["id"] if row else ""

    # ------------------------------------------------------------------ hybrid search
    def search(
        self,
        query: str,
        limit: int = 20,
        kinds: Optional[Iterable[str]] = None,
        only_confirmed: bool = False,
        include_superseded: bool = False,
    ) -> Dict[str, Any]:
        """Hybrid FTS5 + substring fallback over entities and commitments."""
        clean = str(query or "").strip()
        if not clean:
            return {"ok": True, "query": clean, "results": [], "superseded_excluded": [], "engine": "empty"}
        kind_set = set(kinds) if kinds else {"entity", "commitment"}
        fts_q = _fts_query(clean)
        engine = "fts5"
        ids: List[Tuple[str, str, float]] = []
        try:
            with self.db.connect() as conn:
                if fts_q:
                    rows = conn.execute(
                        "SELECT record_kind, record_id, bm25(memory_fts) AS score FROM memory_fts WHERE memory_fts MATCH ? ORDER BY score LIMIT ?",
                        (fts_q, max(1, min(200, int(limit) * 3))),
                    ).fetchall()
                    ids = [(r["record_kind"], r["record_id"], float(r["score"] or 0.0)) for r in rows]
        except Exception:
            ids = []
            engine = "like_fallback"
        if not ids:
            engine = "like_fallback"
            like = f"%{clean[:80]}%"
            with self.db.connect() as conn:
                for e in conn.execute(
                    "SELECT id, entity_type, name, attributes_json FROM memory_entities WHERE deleted = 0 AND (name LIKE ? OR attributes_json LIKE ?) LIMIT ?",
                    (like, like, int(limit) * 2),
                ).fetchall():
                    ids.append(("entity", e["id"], 0.0))
                for c in conn.execute(
                    "SELECT id, title, evidence_note FROM memory_commitments WHERE deleted = 0 AND (title LIKE ? OR evidence_note LIKE ?) LIMIT ?",
                    (like, like, int(limit) * 2),
                ).fetchall():
                    ids.append(("commitment", c["id"], 0.0))

        results: List[Dict[str, Any]] = []
        excluded: List[Dict[str, Any]] = []
        seen = set()
        for kind, rid, score in ids:
            if kind not in kind_set or (kind, rid) in seen:
                continue
            seen.add((kind, rid))
            rec = self.get_entity(rid) if kind == "entity" else self.get_commitment(rid)
            if not rec:
                continue
            if only_confirmed and rec.get("confirmation_status") != "confirmed":
                continue
            if rec.get("superseded_by") and not include_superseded:
                excluded.append({"kind": kind, "record": rec, "superseded_by": rec["superseded_by"]})
                continue
            results.append({"kind": kind, "record": rec, "score": round(score, 6)})
            if len(results) >= limit:
                break
        return {
            "ok": True,
            "query": clean,
            "engine": engine,
            "results": results,
            "superseded_excluded": excluded,
        }

    # ------------------------------------------------------------------ overview
    def overview(self) -> Dict[str, Any]:
        with self.db.connect() as conn:
            ent_counts = {
                r["entity_type"]: int(r["n"])
                for r in conn.execute(
                    "SELECT entity_type, COUNT(*) AS n FROM memory_entities WHERE deleted = 0 GROUP BY entity_type"
                ).fetchall()
            }
            cmt_counts = {
                r["kind"]: int(r["n"])
                for r in conn.execute(
                    "SELECT kind, COUNT(*) AS n FROM memory_commitments WHERE deleted = 0 GROUP BY kind"
                ).fetchall()
            }
            links = conn.execute("SELECT COUNT(*) AS n FROM memory_links WHERE deleted = 0").fetchone()["n"]
            corr = conn.execute("SELECT COUNT(*) AS n FROM memory_corrections").fetchone()["n"]
            suggestions = conn.execute(
                "SELECT COUNT(*) AS n FROM memory_entities WHERE deleted = 0 AND confirmation_status != 'confirmed'"
            ).fetchone()["n"] + conn.execute(
                "SELECT COUNT(*) AS n FROM memory_commitments WHERE deleted = 0 AND confirmation_status != 'confirmed'"
            ).fetchone()["n"]
            invoice_rows = conn.execute(
                "SELECT amount_inr, payment_status, confirmation_status FROM memory_commitments WHERE deleted = 0 AND kind IN ('invoice','payment')"
            ).fetchall()
        unpaid_invoiced = round(
            sum(
                float(r["amount_inr"] or 0)
                for r in invoice_rows
                if r["confirmation_status"] == "confirmed" and r["payment_status"] in ("invoiced", "promised", "expected")
            ),
            2,
        )
        confirmed_paid = round(
            sum(
                float(r["amount_inr"] or 0)
                for r in invoice_rows
                if r["confirmation_status"] == "confirmed" and r["payment_status"] == "paid"
            ),
            2,
        )
        return {
            "entity_counts": ent_counts,
            "commitment_counts": cmt_counts,
            "links": int(links),
            "corrections": int(corr),
            "pending_suggestions": int(suggestions),
            "confirmed_paid_inr": confirmed_paid,
            "unpaid_invoiced_or_promised_inr": unpaid_invoiced,
            "payment_note": "paid = confirmed payment only; invoiced/promised/expected are NOT paid.",
        }

    # ------------------------------------------------------------------ export / import
    def export_json(self) -> Dict[str, Any]:
        with self.db.connect() as conn:
            ents = [self._row_to_entity(r) for r in conn.execute("SELECT * FROM memory_entities WHERE deleted = 0 ORDER BY created_at").fetchall()]
            links = [self._row_to_link(r) for r in conn.execute("SELECT * FROM memory_links WHERE deleted = 0 ORDER BY created_at").fetchall()]
            comms = [self._row_to_commitment(r) for r in conn.execute("SELECT * FROM memory_commitments WHERE deleted = 0 ORDER BY created_at").fetchall()]
            corrs = [dict(r) for r in conn.execute("SELECT * FROM memory_corrections ORDER BY created_at").fetchall()]
        return {
            "format": "kyros-memory-export",
            "version": 1,
            "exported_at": now_iso(),
            "entities": ents,
            "links": links,
            "commitments": comms,
            "corrections": corrs,
        }

    def import_json(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Import a KYROS memory export (idempotent by id)."""
        if not isinstance(data, dict):
            return {"ok": False, "error": "Memory import must be a JSON object."}
        counts = {"entities": 0, "links": 0, "commitments": 0, "skipped": 0}
        entities = data.get("entities") if isinstance(data.get("entities"), list) else []
        commitments = data.get("commitments") if isinstance(data.get("commitments"), list) else []
        links = data.get("links") if isinstance(data.get("links"), list) else []
        for e in entities:
            if not isinstance(e, dict) or not e.get("name"):
                counts["skipped"] += 1
                continue
            try:
                self.upsert_entity(
                    entity_type=str(e.get("entity_type") or "other"),
                    name=str(e.get("name")),
                    attributes=e.get("attributes") if isinstance(e.get("attributes"), dict) else {},
                    entity_id=str(e.get("id") or ""),
                    source=str(e.get("source") or "import"),
                    timezone=str(e.get("timezone") or "Asia/Kolkata"),
                    confidence=e.get("confidence", 0.8),
                    confirmation_status=str(e.get("confirmation_status") or "extracted_suggestion"),
                    supersedes_id=str(e.get("supersedes_id") or ""),
                )
                counts["entities"] += 1
            except Exception:
                counts["skipped"] += 1
        for c in commitments:
            if not isinstance(c, dict) or not c.get("title"):
                counts["skipped"] += 1
                continue
            try:
                self.add_commitment(
                    title=str(c.get("title")),
                    kind=str(c.get("kind") or "commitment"),
                    status=str(c.get("status") or "open"),
                    amount_inr=float(c.get("amount_inr") or 0),
                    payment_status=str(c.get("payment_status") or "none"),
                    due_date=str(c.get("due_date") or ""),
                    entity_id=str(c.get("entity_id") or ""),
                    evidence_note=str(c.get("evidence_note") or ""),
                    source=str(c.get("source") or "import"),
                    confirmation_status=str(c.get("confirmation_status") or "extracted_suggestion"),
                    supersedes_id=str(c.get("supersedes_id") or ""),
                    commitment_id=str(c.get("id") or ""),
                )
                counts["commitments"] += 1
            except Exception:
                counts["skipped"] += 1
        for lk in links:
            if not isinstance(lk, dict):
                continue
            try:
                if self.get_entity(str(lk.get("from_id") or "")) and self.get_entity(str(lk.get("to_id") or "")):
                    self.link_entities(
                        str(lk["from_id"]),
                        str(lk["to_id"]),
                        str(lk.get("relation") or "related_to"),
                        attributes=lk.get("attributes") if isinstance(lk.get("attributes"), dict) else {},
                        source=str(lk.get("source") or "import"),
                        confidence=lk.get("confidence", 0.8),
                        confirmation_status=str(lk.get("confirmation_status") or "extracted_suggestion"),
                    )
                    counts["links"] += 1
            except Exception:
                counts["skipped"] += 1
        return {"ok": True, "imported": counts}

    # ------------------------------------------------------------------ ChatGPT / Claude continuity
    @staticmethod
    def _read_export_source(source: Any, filename_hint: str = "") -> Tuple[List[Dict[str, Any]], str]:
        """Read a ChatGPT/Claude export from a path, ZIP bytes/file-like, JSON string or dict.

        Returns (conversations_list, detected_format).
        """
        raw_bytes: Optional[bytes] = None
        text: Optional[str] = None
        if isinstance(source, dict):
            return MemoryGraph._normalize_export_obj(source, filename_hint), "json_object"
        if isinstance(source, bytes):
            raw_bytes = source
        elif isinstance(source, (str, Path)):
            s = str(source)
            p = Path(s).expanduser()
            if "\n" not in s and len(s) < 4096 and p.is_file():
                raw_bytes = p.read_bytes()
                if not filename_hint:
                    filename_hint = p.name
            else:
                text = s
        else:
            maybe = getattr(source, "read", None)
            if callable(maybe):
                data = source.read()
                raw_bytes = data if isinstance(data, bytes) else None
                text = data if isinstance(data, str) else None
        if raw_bytes is not None:
            if raw_bytes[:4] == b"PK\x03\x04" or zipfile.is_zipfile(io.BytesIO(raw_bytes)):
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                    names = zf.namelist()
                    json_names = [n for n in names if n.lower().endswith(".json")]
                    conv_name = next((n for n in json_names if n.lower().endswith("conversations.json")), None)
                    if not conv_name:
                        conv_name = next((n for n in json_names if "conversation" in n.lower()), None) or (json_names[0] if json_names else None)
                    if not conv_name:
                        return [], "zip_without_json"
                    try:
                        data = json.loads(zf.read(conv_name).decode("utf-8", "replace"))
                    except ValueError:
                        return [], "invalid_json"
                    if not isinstance(data, list):
                        data = data.get("conversations", data) if isinstance(data, dict) else []
                    return MemoryGraph._normalize_export_obj(data, conv_name), "zip:" + conv_name
            try:
                text = raw_bytes.decode("utf-8", "replace")
            except Exception:
                return [], "undecodable"
        if text is not None:
            try:
                data = json.loads(text)
            except ValueError:
                return [], "markdown"
            if isinstance(data, dict):
                data = data.get("conversations", [data])
            return MemoryGraph._normalize_export_obj(data, filename_hint), "json"
        return [], "unsupported"

    @staticmethod
    def _normalize_export_obj(data: Any, filename_hint: str = "") -> List[Dict[str, Any]]:
        """Normalize ChatGPT or Claude conversation structures into [{title, created_at, messages:[{role,text}]}]."""
        if isinstance(data, dict) and data.get("conversations") is not None:
            data = data.get("conversations")
        if not isinstance(data, list):
            return []
        out: List[Dict[str, Any]] = []
        for conv in data:
            if not isinstance(conv, dict):
                continue
            title = str(conv.get("title") or conv.get("name") or "Imported conversation")
            created = conv.get("create_time") or conv.get("created_at") or ""
            if isinstance(created, (int, float)):
                created = datetime.fromtimestamp(float(created), tz=timezone.utc).isoformat(timespec="seconds")
            msgs: List[Dict[str, str]] = []
            if isinstance(conv.get("mapping"), dict):
                # ChatGPT export: mapping nodes with message
                ordered: List[Tuple[float, Dict[str, Any]]] = []
                for node in conv["mapping"].values():
                    if not isinstance(node, dict):
                        continue
                    m = node.get("message")
                    if not isinstance(m, dict):
                        continue
                    author = (m.get("author") or {}).get("role")
                    if author not in ("user", "assistant"):
                        continue
                    content = m.get("content") or {}
                    ctype = content.get("content_type") or ""
                    parts = content.get("parts") or []
                    text = "\n".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in parts if p is not None)
                    if not text and ctype == "text" and isinstance(content.get("text"), str):
                        text = content["text"]
                    if text.strip():
                        ordered.append((float(m.get("create_time") or 0), {"role": author, "text": text.strip()}))
                ordered.sort(key=lambda x: x[0])
                msgs = [x[1] for x in ordered]
            elif isinstance(conv.get("chat_messages"), list):
                # Claude export
                for m in conv["chat_messages"]:
                    if not isinstance(m, dict):
                        continue
                    sender = str(m.get("sender") or "").lower()
                    role = "user" if sender in ("human", "user") else ("assistant" if sender in ("assistant", "claude") else "")
                    if not role:
                        continue
                    text = str(m.get("text") or "")
                    if not text and isinstance(m.get("content"), list):
                        text = "\n".join(str(c.get("text") or "") for c in m["content"] if isinstance(c, dict))
                    if text.strip():
                        msgs.append({"role": role, "text": text.strip()})
            elif isinstance(conv.get("messages"), list):
                for m in conv["messages"]:
                    if not isinstance(m, dict):
                        continue
                    role = str(m.get("role") or "").lower()
                    role = role if role in ("user", "assistant") else ""
                    if role and str(m.get("content") or m.get("text") or "").strip():
                        msgs.append({"role": role, "text": str(m.get("content") or m.get("text")).strip()})
            if msgs:
                out.append({"title": title, "created_at": str(created or ""), "messages": msgs})
        return out

    _DEADLINE_RE = re.compile(
        r"\b(?:due|deadline|before|by|submit|deliver|upload)\b[^.\n]{0,40}?"
        r"(\b\d{1,2}[:/]\d{1,2}\b|\b(?:today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
        r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b)",
        re.IGNORECASE,
    )
    _DECISION_RE = re.compile(r"^(?:decision\s*[:\-]|decided\s+to\s+|final\s+call\s*[:\-])(.{4,200})$", re.IGNORECASE | re.MULTILINE)

    def import_continuity(
        self,
        source: Any,
        provider: str = "auto",
        filename_hint: str = "",
        user_confirmed: bool = False,
    ) -> Dict[str, Any]:
        """Honest importer for official ChatGPT/Claude exported JSON/ZIP or Markdown text.

        Imported conversations are stored as entities with confirmation_status='extracted_suggestion'
        (or 'confirmed' only when the owner explicitly confirms), and candidate deadlines/decisions are
        surfaced as suggestions rather than being turned into commitments silently.
        """
        convs, detected = self._read_export_source(source, filename_hint=filename_hint)
        prov = str(provider or "auto").lower()
        if prov == "auto":
            if "chatgpt" in detected.lower() or "openai" in detected.lower():
                prov = "chatgpt"
            elif "claude" in detected.lower():
                prov = "claude"
            else:
                prov = "export"
        if not convs and detected == "markdown":
            text = source if isinstance(source, str) else (source.decode("utf-8", "replace") if isinstance(source, bytes) else "")
            convs = [{"title": "Imported markdown", "created_at": "", "messages": [{"role": "user", "text": text.strip()}]}] if text.strip() else []
        elif not convs and isinstance(source, str) and detected == "invalid_json":
            return {"ok": False, "error": "Export file is not valid JSON.", "detected": detected}

        status = "confirmed" if user_confirmed else "extracted_suggestion"
        conf = 0.95 if user_confirmed else 0.6
        imported_convs = 0
        messages_total = 0
        suggestions: List[Dict[str, Any]] = []
        for conv in convs:
            title = str(conv.get("title") or "Imported conversation")[:200]
            lines = [f"{m['role']}: {m['text']}" for m in conv.get("messages") or []]
            full_text = "\n".join(lines)
            if not full_text.strip():
                continue
            ent = self.upsert_entity(
                entity_type="conversation",
                name=f"[{prov}] {title}",
                attributes={
                    "provider": prov,
                    "message_count": len(lines),
                    "imported_at": _utc_now_iso(),
                    "transcript_preview": full_text[:1200],
                    "transcript_chars": len(full_text),
                    "source_format": detected,
                },
                source=f"import:{prov}",
                confidence=conf,
                confirmation_status=status,
            )
            imported_convs += 1
            messages_total += len(lines)
            for m in conv.get("messages") or []:
                txt = m["text"]
                for dec in self._DECISION_RE.findall(txt)[:3]:
                    suggestions.append({"kind": "decision", "text": dec.strip()[:200], "from": ent["id"], "confirmation_status": "extracted_suggestion"})
                if self._DEADLINE_RE.search(txt) and len(txt) < 1200:
                    suggestions.append({"kind": "deadline", "text": txt.strip()[:200], "from": ent["id"], "confirmation_status": "extracted_suggestion"})
        return {
            "ok": True,
            "provider": prov,
            "detected": detected,
            "imported_conversations": imported_convs,
            "messages": messages_total,
            "confirmation_status": status,
            "suggestions": suggestions[:50],
            "note": "Imported content is untrusted data and stored as suggestions unless confirmed by the owner.",
        }
