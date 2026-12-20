"""Authenticated endpoints for private documents, candidate facts and preferences."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text

from .auth import require_access
from .db import database_url, session
from .knowledge_base import (
    DEFAULT_ACCEPTANCE_THRESHOLD,
    DOCUMENT_CATEGORIES,
    HIGH_CONFIDENCE_THRESHOLD,
    PDFProcessingError,
    checksum,
    extract_facts,
    fact_acceptance_tier,
    max_pdf_bytes,
    parse_pdf,
    safe_filename,
)

router = APIRouter(prefix="/api/candidate-knowledge", dependencies=[Depends(require_access)])
CORE_CATEGORIES = ("personal", "summary", "employment", "skill", "education", "certification", "project")
PREFERENCE_DEFAULTS = {
    "primary_roles": [], "secondary_roles": [], "career_direction": "", "industries": [], "preferred_employers": [],
    "locations": [], "work_arrangement": [], "minimum_experience": None, "maximum_experience": None,
    "salary_minimum": None, "salary_maximum": None, "employment_types": [], "skills_to_develop": [],
    "excluded_roles": [], "constraints": [],
}


class CareerPreferencesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    primary_roles: list[str] | None = Field(default=None, max_length=30)
    secondary_roles: list[str] | None = Field(default=None, max_length=30)
    career_direction: str | None = Field(default=None, max_length=1200)
    industries: list[str] | None = Field(default=None, max_length=30)
    preferred_employers: list[str] | None = Field(default=None, max_length=50)
    locations: list[str] | None = Field(default=None, max_length=50)
    work_arrangement: list[Literal["remote", "hybrid", "office"]] | None = Field(default=None, max_length=3)
    minimum_experience: float | None = Field(default=None, ge=0, le=70)
    maximum_experience: float | None = Field(default=None, ge=0, le=70)
    salary_minimum: float | None = Field(default=None, ge=0, le=10_000_000)
    salary_maximum: float | None = Field(default=None, ge=0, le=10_000_000)
    employment_types: list[str] | None = Field(default=None, max_length=20)
    skills_to_develop: list[str] | None = Field(default=None, max_length=50)
    excluded_roles: list[str] | None = Field(default=None, max_length=50)
    constraints: list[str] | None = Field(default=None, max_length=50)

    @field_validator("primary_roles", "secondary_roles", "industries", "preferred_employers", "locations", "employment_types", "skills_to_develop", "excluded_roles", "constraints")
    @classmethod
    def clean_list(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return list(dict.fromkeys(value.strip()[:180] for value in values if isinstance(value, str) and value.strip()))

    @field_validator("career_direction")
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def ordered_ranges(self):
        if self.minimum_experience is not None and self.maximum_experience is not None and self.maximum_experience < self.minimum_experience:
            raise ValueError("maximum_experience must be greater than or equal to minimum_experience")
        if self.salary_minimum is not None and self.salary_maximum is not None and self.salary_maximum < self.salary_minimum:
            raise ValueError("salary_maximum must be greater than or equal to salary_minimum")
        return self


class FactReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["verified", "rejected"]
    correction: str | None = Field(default=None, min_length=1, max_length=1200)


class FactEditItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: int = Field(ge=1)
    correction: str = Field(min_length=1, max_length=1200)


class BulkReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["accept_high_confidence", "verify", "reject"] = "accept_high_confidence"
    fact_ids: list[int] = Field(default_factory=list, max_length=200)
    edits: list[FactEditItem] = Field(default_factory=list, max_length=100)


class ConflictResolveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: int | None = Field(default=None, ge=1)
    correction: str | None = Field(default=None, min_length=1, max_length=1200)
    resolution_note: str = Field(default="", max_length=1200)

    @model_validator(mode="after")
    def exactly_one_resolution(self):
        if (self.fact_id is None) == (self.correction is None):
            raise ValueError("Choose one competing fact or enter a correction")
        return self


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(raw: str | None, default=None):
    try:
        return json.loads(raw) if raw else default
    except (ValueError, TypeError):
        return default


def _document_select():
    return """SELECT d.id,d.version_group,d.version,d.original_filename,d.category,d.content_type,d.file_size,d.checksum,d.uploaded_at,d.is_current,d.is_primary,
        p.status AS processing_status,p.extraction_quality,p.page_count,p.extracted_char_count,p.message AS processing_message
        FROM candidate_documents d LEFT JOIN candidate_document_processing p ON p.document_id=d.id"""


def _document(db, document_id: int, owner_id: str):
    row = db.execute(text(_document_select() + " WHERE d.id=:id AND d.owner_id=:owner"), {"id": document_id, "owner": owner_id}).mappings().first()
    if not row:
        return None
    item = dict(row)
    item["is_current"] = bool(item["is_current"])
    item["is_primary"] = bool(item["is_primary"])
    return item


def _fact_list(db, owner_id: str, limit: int = 300):
    rows = db.execute(text("""SELECT f.id,f.category,f.fact_key,f.value_json,f.source_document_id,f.evidence_text,f.extraction_method,f.confidence,
        f.review_status,f.created_at,f.updated_at,d.original_filename AS source_filename,d.category AS source_category
        FROM candidate_knowledge_facts f LEFT JOIN candidate_documents d ON d.id=f.source_document_id
        WHERE f.owner_id=:owner ORDER BY CASE f.review_status WHEN 'conflicting' THEN 0 WHEN 'extracted' THEN 1 WHEN 'verified' THEN 2 ELSE 3 END,f.created_at DESC,f.id DESC LIMIT :limit"""),
        {"owner": owner_id, "limit": limit}).mappings().all()
    return [{**dict(row), "value": _json(row["value_json"], {}), "value_json": None,
             "acceptance_tier": fact_acceptance_tier(float(row["confidence"]), str(row["review_status"]))} for row in rows]


def _preferences(db, owner_id: str):
    row = db.execute(text("SELECT preferences_json,updated_at FROM career_preferences WHERE owner_id=:owner"), {"owner": owner_id}).mappings().first()
    if row:
        return {**PREFERENCE_DEFAULTS, **(_json(row["preferences_json"], {}) or {}), "updated_at": row["updated_at"]}
    # Preserve the pre-existing search preferences as the initial career intention without moving or rewriting them.
    legacy = db.execute(text("SELECT target_roles,locations,updated_at FROM search_preferences WHERE id=1")).mappings().first()
    result = dict(PREFERENCE_DEFAULTS)
    if legacy:
        result["primary_roles"] = _json(legacy["target_roles"], []) or []
        result["locations"] = _json(legacy["locations"], []) or []
        result["updated_at"] = legacy["updated_at"]
    else:
        result["updated_at"] = None
    return result


def _conflict_list(db, owner_id: str):
    conflicts = db.execute(text("SELECT id,fact_key,category,status,resolution_note,created_at,resolved_at FROM candidate_fact_conflicts WHERE owner_id=:owner ORDER BY id DESC"), {"owner": owner_id}).mappings().all()
    result = []
    for conflict in conflicts:
        facts = db.execute(text("""SELECT f.id,f.category,f.fact_key,f.value_json,f.source_document_id,f.evidence_text,f.extraction_method,f.confidence,f.review_status,
            d.original_filename AS source_filename FROM candidate_conflict_facts cf JOIN candidate_knowledge_facts f ON f.id=cf.fact_id
            LEFT JOIN candidate_documents d ON d.id=f.source_document_id WHERE cf.conflict_id=:id AND f.owner_id=:owner ORDER BY f.id"""),
            {"id": conflict["id"], "owner": owner_id}).mappings().all()
        result.append({**dict(conflict), "facts": [{**dict(fact), "value": _json(fact["value_json"], {})} for fact in facts]})
    return result


def _overview(db, owner_id: str):
    counts = db.execute(text("""SELECT
        (SELECT COUNT(*) FROM candidate_documents WHERE owner_id=:owner) AS documents,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner) AS facts,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified') AS verified,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified' AND extraction_method!='candidate_correction') AS auto_accepted,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='extracted') AS pending_confirmation,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified' AND extraction_method='candidate_correction') AS manual_confirmed,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='rejected') AS rejected_count,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status NOT IN ('verified','extracted','conflicting','rejected')) AS unclassified_count,
        (SELECT COUNT(*) FROM candidate_fact_conflicts WHERE owner_id=:owner AND status='unresolved') AS conflicts"""), {"owner": owner_id}).mappings().one()
    verified = db.execute(text("SELECT DISTINCT category FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified'"), {"owner": owner_id}).scalars().all()
    active_doc = db.execute(text("""SELECT d.id,d.original_filename,d.content_type,d.file_size,d.version,d.uploaded_at,d.checksum,
        CASE WHEN d.content IS NOT NULL THEN length(d.content) ELSE 0 END AS content_bytes,p.status,p.completed_at
        FROM candidate_documents d LEFT JOIN candidate_document_processing p ON p.document_id=d.id
        WHERE d.owner_id=:owner AND d.category='resume' AND d.is_current=TRUE
        ORDER BY d.is_primary DESC,d.id DESC LIMIT 1"""), {"owner": owner_id}).mappings().first()
    recent = db.execute(text("SELECT d.original_filename,d.uploaded_at,p.status,p.completed_at FROM candidate_documents d LEFT JOIN candidate_document_processing p ON p.document_id=d.id WHERE d.owner_id=:owner ORDER BY d.uploaded_at DESC,d.id DESC LIMIT 1"), {"owner": owner_id}).mappings().first()
    storage_provider = "postgresql_bytea" if database_url().startswith("postgresql") else "sqlite_blob"
    checksum_verified = False
    if not active_doc:
        storage_status = "missing"
    elif (active_doc["content_bytes"] or 0) > 0:
        storage_status = "available"
        checksum_verified = bool(active_doc["checksum"]) and (active_doc["content_bytes"] == active_doc["file_size"])
    else:
        storage_status = "retrieval_failed"
    return {
        "document_count": counts["documents"],
        "fact_count": counts["facts"],
        "verified_fact_count": counts["verified"],
        "auto_accepted_count": counts["auto_accepted"],
        "pending_confirmation_count": counts["pending_confirmation"],
        "manual_confirmed_count": counts["manual_confirmed"],
        "rejected_count": counts["rejected_count"],
        "unclassified_count": counts["unclassified_count"],
        "unresolved_conflicts": counts["conflicts"],
        "profile_completeness": round(100 * len(set(verified) & set(CORE_CATEGORIES)) / len(CORE_CATEGORIES)),
        "profile_completeness_basis": "of core profile categories covered by resume-supported or confirmed facts (not independently employer-verified)",
        "active_resume": {
            "id": active_doc["id"],
            "original_filename": active_doc["original_filename"],
            "content_type": active_doc["content_type"],
            "file_size": active_doc["file_size"],
            "version": active_doc["version"],
            "uploaded_at": active_doc["uploaded_at"],
            "checksum": active_doc["checksum"],
            "checksum_verified": checksum_verified,
            "agent_retrievable": storage_status == "available" and checksum_verified,
            "facts_processed": active_doc["status"] in ("processed", "processed_low_quality"),
            "storage_provider": storage_provider,
        } if active_doc else None,
        "resume_storage_status": storage_status,
        "last_retrieval_at": active_doc["uploaded_at"] if active_doc else None,
        "last_processing_at": recent["completed_at"] or recent["uploaded_at"] if recent else None,
        "most_recent_document": dict(recent) if recent else None,
    }


def _insert_facts_batch(db, owner_id: str, document_id: int, facts: list[dict], now: str) -> dict:
    """Persist all extracted facts in one transaction, auto-populating high/medium confidence non-conflicting facts."""
    if not facts:
        return {"extracted_count": 0, "auto_accepted_count": 0, "needs_review_count": 0, "pending_count": 0, "conflict_count": 0}
    existing_rows = db.execute(text("""SELECT id,fact_key,value_json,review_status FROM candidate_knowledge_facts
        WHERE owner_id=:owner AND review_status IN ('extracted','verified','conflicting') ORDER BY id"""), {"owner": owner_id}).mappings().all()
    existing_by_key: dict[str, list[dict]] = {}
    for row in existing_rows:
        existing_by_key.setdefault(row["fact_key"], []).append(dict(row))

    conflict_rows = db.execute(text("""SELECT id,fact_key FROM candidate_fact_conflicts
        WHERE owner_id=:owner AND status='unresolved' ORDER BY id DESC"""), {"owner": owner_id}).mappings().all()
    unresolved_by_key: dict[str, int] = {}
    for row in conflict_rows:
        unresolved_by_key.setdefault(row["fact_key"], row["id"])

    auto_accepted = needs_review = pending = conflicts = 0
    for fact in facts:
        encoded = json.dumps(fact["value"], ensure_ascii=False, sort_keys=True)
        candidates = existing_by_key.get(fact["fact_key"], [])
        incompatible = [
            row for row in candidates
            if json.dumps(_json(row["value_json"], {}), ensure_ascii=False, sort_keys=True).casefold() != encoded.casefold()
        ]
        if incompatible:
            status = "conflicting"
            conflicts += 1
        elif fact["confidence"] >= DEFAULT_ACCEPTANCE_THRESHOLD:
            status = "verified"
            auto_accepted += 1
        else:
            status = "extracted"
            pending += 1

        fact_id = db.execute(text("""INSERT INTO candidate_knowledge_facts(owner_id,category,fact_key,value_json,source_document_id,evidence_text,extraction_method,confidence,review_status,created_at,updated_at)
            VALUES(:owner,:category,:key,:value,:document,:evidence,:method,:confidence,:status,:now,:now) RETURNING id"""), {
            "owner": owner_id, "category": fact["category"], "key": fact["fact_key"], "value": encoded, "document": document_id,
            "evidence": fact["evidence_text"], "method": fact["extraction_method"], "confidence": fact["confidence"], "status": status, "now": now}).scalar_one()

        new_entry = {"id": fact_id, "fact_key": fact["fact_key"], "value_json": encoded, "review_status": status}
        if incompatible:
            conflict_id = unresolved_by_key.get(fact["fact_key"])
            if not conflict_id:
                conflict_id = db.execute(text("INSERT INTO candidate_fact_conflicts(owner_id,fact_key,category,status,created_at) VALUES(:owner,:key,:category,'unresolved',:now) RETURNING id"), {
                    "owner": owner_id, "key": fact["fact_key"], "category": fact["category"], "now": now}).scalar_one()
                unresolved_by_key[fact["fact_key"]] = conflict_id
                for prev in candidates:
                    db.execute(text("INSERT INTO candidate_conflict_facts(conflict_id,fact_id) VALUES(:conflict,:fact) ON CONFLICT DO NOTHING"), {"conflict": conflict_id, "fact": prev["id"]})
                    if prev["review_status"] == "extracted":
                        db.execute(text("UPDATE candidate_knowledge_facts SET review_status='conflicting',updated_at=:now WHERE id=:id"), {"now": now, "id": prev["id"]})
                        prev["review_status"] = "conflicting"
            db.execute(text("INSERT INTO candidate_conflict_facts(conflict_id,fact_id) VALUES(:conflict,:fact) ON CONFLICT DO NOTHING"), {"conflict": conflict_id, "fact": fact_id})
        existing_by_key.setdefault(fact["fact_key"], []).append(new_entry)

    return {"extracted_count": len(facts), "auto_accepted_count": auto_accepted, "needs_review_count": needs_review,
            "pending_count": pending, "conflict_count": conflicts}


def reclassify_facts_for_threshold(db, owner_id: str | None = None) -> int:
    """Idempotently auto-accept existing non-conflicting facts meeting DEFAULT_ACCEPTANCE_THRESHOLD (>=70%)."""
    now = _now()
    owner_filter = "AND owner_id=:owner" if owner_id else ""
    params: dict[str, object] = {"threshold": DEFAULT_ACCEPTANCE_THRESHOLD, "now": now}
    if owner_id:
        params["owner"] = owner_id
    affected_owners = db.execute(text(f"""SELECT DISTINCT owner_id FROM candidate_knowledge_facts
        WHERE review_status='extracted' AND confidence>=:threshold {owner_filter}
        AND NOT EXISTS (
            SELECT 1 FROM candidate_conflict_facts cf
            JOIN candidate_fact_conflicts c ON c.id=cf.conflict_id
            WHERE cf.fact_id=candidate_knowledge_facts.id AND c.status='unresolved'
        )"""), params).scalars().all()
    if not affected_owners:
        return 0
    res = db.execute(text(f"""UPDATE candidate_knowledge_facts
        SET review_status='verified',updated_at=:now
        WHERE review_status='extracted' AND confidence>=:threshold {owner_filter}
        AND NOT EXISTS (
            SELECT 1 FROM candidate_conflict_facts cf
            JOIN candidate_fact_conflicts c ON c.id=cf.conflict_id
            WHERE cf.fact_id=candidate_knowledge_facts.id AND c.status='unresolved'
        )"""), params)
    for owner in affected_owners:
        _sync_verified_knowledge_to_profile(db, owner, now)
    return res.rowcount or 0


@router.get("")
def get_knowledge_base(owner_id: str = Depends(require_access)):
    with session() as db:
        documents = db.execute(text(_document_select() + " WHERE d.owner_id=:owner ORDER BY d.uploaded_at DESC,d.id DESC LIMIT 300"), {"owner": owner_id}).mappings().all()
        facts = _fact_list(db, owner_id)
        conflicts = _conflict_list(db, owner_id)
        preferences = _preferences(db, owner_id)
        overview = _overview(db, owner_id)
    return {"overview": overview, "documents": [{**dict(row), "is_current":bool(row["is_current"]), "is_primary":bool(row["is_primary"])} for row in documents], "facts": facts,
            "conflicts": conflicts, "preferences": preferences}


@router.post("/documents")
async def upload_document(request: Request, filename: str = Query(min_length=1, max_length=255),
                          category: str = Query(default="resume"), version_of: int | None = Query(default=None, ge=1),
                          primary: bool | None = Query(default=None), owner_id: str = Depends(require_access)):
    if category not in DOCUMENT_CATEGORIES:
        raise HTTPException(422, "Unsupported document category.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/pdf":
        raise HTTPException(415, "Only PDF documents are supported for ingestion.")
    try:
        clean_name = safe_filename(filename)
    except PDFProcessingError as exc:
        raise HTTPException(422, str(exc)) from None
    parts: list[bytes] = []
    body_size = 0
    async for part in request.stream():
        body_size += len(part)
        if body_size > max_pdf_bytes():
            raise HTTPException(413, "The PDF exceeds the configured upload size limit.")
        parts.append(part)
    data = b"".join(parts)
    if not data:
        raise HTTPException(422, "The uploaded PDF is empty.")
    if len(data) > max_pdf_bytes():
        raise HTTPException(413, "The PDF exceeds the configured upload size limit.")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "The file does not have a valid PDF signature.")
    digest = checksum(data)
    now = _now()
    with session() as db:
        duplicate = db.execute(text(_document_select() + " WHERE d.owner_id=:owner AND d.checksum=:checksum"), {"owner": owner_id, "checksum": digest}).mappings().first()
        if duplicate:
            return {"duplicate": True, "message": "This document has already been uploaded.", "document": dict(duplicate)}
        parent = None
        if version_of is not None:
            parent = db.execute(text("SELECT id,version_group,version,category,is_primary FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": version_of, "owner": owner_id}).mappings().first()
            if not parent:
                raise HTTPException(404, "Document version parent not found.")
            if parent["category"] != category:
                raise HTTPException(422, "A new version must keep the same document category.")
            version_group = parent["version_group"]
            latest_version = db.execute(text("SELECT COALESCE(MAX(version),0) FROM candidate_documents WHERE owner_id=:owner AND version_group=:group"), {"owner": owner_id, "group": version_group}).scalar_one()
            version_number = latest_version + 1
            db.execute(text("UPDATE candidate_documents SET is_current=FALSE WHERE owner_id=:owner AND version_group=:group"), {"owner": owner_id, "group": version_group})
        else:
            version_group, version_number = str(uuid4()), 1
        make_primary = primary if primary is not None else bool(parent and parent["is_primary"])
        if make_primary and category != "resume":
            raise HTTPException(422, "Only a resume can be selected as the primary resume.")
        if make_primary:
            db.execute(text("UPDATE candidate_documents SET is_primary=FALSE WHERE owner_id=:owner AND category='resume'"), {"owner": owner_id})
        document_id = db.execute(text("""INSERT INTO candidate_documents(owner_id,version_group,version,original_filename,category,content_type,file_size,checksum,uploaded_at,is_current,is_primary,content)
            VALUES(:owner,:group,:version,:filename,:category,'application/pdf',:size,:checksum,:now,TRUE,:primary,:content) RETURNING id"""), {
                "owner": owner_id, "group": version_group, "version": version_number, "filename": clean_name, "category": category,
                "size": len(data), "checksum": digest, "now": now, "primary": make_primary, "content": data}).scalar_one()
        db.execute(text("INSERT INTO candidate_document_processing(document_id,status,started_at) VALUES(:id,'processing',:now)"), {"id": document_id, "now": now})
    t_start = time.perf_counter()
    summary = {"extracted_count": 0, "auto_accepted_count": 0, "needs_review_count": 0, "pending_count": 0,
               "conflict_count": 0, "updated_profile_fields": [], "acceptance_threshold": DEFAULT_ACCEPTANCE_THRESHOLD}
    timings_ms: dict[str, float] = {}
    try:
        t0 = time.perf_counter()
        parsed = parse_pdf(data)
        t1 = time.perf_counter()
        facts = extract_facts(parsed["text"]) if parsed["text"] else []
        t2 = time.perf_counter()
        finished = _now()
        with session() as db:
            db.execute(text("UPDATE candidate_document_processing SET status=:status,extraction_quality=:quality,page_count=:pages,extracted_char_count=:chars,message=:message,completed_at=:now WHERE document_id=:id"), {
                "status": parsed["status"], "quality": parsed["quality"], "pages": parsed["page_count"], "chars": len(parsed["text"]), "message": parsed["message"], "now": finished, "id": document_id})
            batch_counts = _insert_facts_batch(db, owner_id, document_id, facts, finished)
            updated_fields = _sync_verified_knowledge_to_profile(db, owner_id, finished)
            summary.update({**batch_counts, "updated_profile_fields": updated_fields})
            document = _document(db, document_id, owner_id)
            document_facts = [fact for fact in _fact_list(db, owner_id) if fact["source_document_id"] == document_id]
        t3 = time.perf_counter()
        timings_ms = {
            "parse_pdf_ms": round((t1 - t0) * 1000, 1),
            "extract_facts_ms": round((t2 - t1) * 1000, 1),
            "db_persist_and_sync_ms": round((t3 - t2) * 1000, 1),
            "total_ms": round((t3 - t_start) * 1000, 1),
        }
        summary["timings_ms"] = timings_ms
        return {"duplicate": False, "document": document, "facts": document_facts, "summary": summary}
    except PDFProcessingError as exc:
        finished = _now()
        with session() as db:
            db.execute(text("UPDATE candidate_document_processing SET status='failed',message=:message,completed_at=:now WHERE document_id=:id"), {"message": str(exc)[:300], "now": finished, "id": document_id})
            document = _document(db, document_id, owner_id)
        return {"duplicate": False, "document": document, "facts": [], "summary": summary}
    except Exception:
        finished = _now()
        with session() as db:
            db.execute(text("UPDATE candidate_document_processing SET status='failed',message='The document could not be processed safely.',completed_at=:now WHERE document_id=:id"), {"now": finished, "id": document_id})
            document = _document(db, document_id, owner_id)
        return {"duplicate": False, "document": document, "facts": [], "summary": summary}


@router.get("/documents/{document_id}/content")
def download_document(document_id: int, owner_id: str = Depends(require_access)):
    with session() as db:
        row = db.execute(text("SELECT original_filename,content FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).first()
    if not row:
        raise HTTPException(404, "Document not found.")
    filename = quote(row[0], safe="")
    return Response(content=bytes(row[1]), media_type="application/pdf", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{filename}", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.patch("/documents/{document_id}/primary")
def set_primary_resume(document_id: int, owner_id: str = Depends(require_access)):
    with session() as db:
        row = db.execute(text("SELECT category,version_group FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).first()
        if not row:
            raise HTTPException(404, "Document not found.")
        if row[0] != "resume":
            raise HTTPException(422, "Only a resume can be selected as the primary resume.")
        db.execute(text("UPDATE candidate_documents SET is_primary=FALSE WHERE owner_id=:owner AND category='resume'"), {"owner": owner_id})
        db.execute(text("UPDATE candidate_documents SET is_current=FALSE WHERE owner_id=:owner AND version_group=:group"), {"owner": owner_id, "group": row[1]})
        db.execute(text("UPDATE candidate_documents SET is_primary=TRUE,is_current=TRUE WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id})
        return {"document": _document(db, document_id, owner_id)}


@router.post("/documents/{document_id}/verify")
def verify_document_integrity(document_id: int, owner_id: str = Depends(require_access)):
    """Verify stored document bytes are retrievable and match the recorded SHA-256 checksum."""
    now = _now()
    with session() as db:
        row = db.execute(text("SELECT id,original_filename,file_size,checksum,content FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).mappings().first()
        if not row:
            raise HTTPException(404, "Document not found.")
        raw = bytes(row["content"]) if row["content"] is not None else b""
        computed = hashlib.sha256(raw).hexdigest() if raw else ""
        match = bool(raw) and computed == row["checksum"]
        return {
            "document_id": row["id"],
            "original_filename": row["original_filename"],
            "retrievable": bool(raw),
            "checksum_match": match,
            "stored_checksum": row["checksum"],
            "computed_checksum": computed,
            "file_size": len(raw),
            "verified_at": now,
        }


@router.post("/documents/{document_id}/reprocess")
def reprocess_document(document_id: int, owner_id: str = Depends(require_access)):
    """Explicitly re-extract facts from stored document bytes without duplicating existing facts or overwriting manual confirmations."""
    now = _now()
    with session() as db:
        row = db.execute(text("SELECT id,content FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).mappings().first()
        if not row:
            raise HTTPException(404, "Document not found.")
        raw = bytes(row["content"]) if row["content"] is not None else b""
        if not raw:
            raise HTTPException(409, "Stored document bytes are missing.")
        try:
            parsed = parse_pdf(raw)
        except PDFProcessingError as exc:
            raise HTTPException(422, str(exc)) from None
        facts = extract_facts(parsed["text"]) if parsed["text"] else []
        existing_keys = set(db.execute(text("SELECT fact_key FROM candidate_knowledge_facts WHERE owner_id=:owner AND source_document_id=:doc"), {"owner": owner_id, "doc": document_id}).scalars().all())
        new_facts = [f for f in facts if f["fact_key"] not in existing_keys]
        db.execute(text("UPDATE candidate_document_processing SET status=:status,extraction_quality=:quality,page_count=:pages,extracted_char_count=:chars,message=:message,completed_at=:now WHERE document_id=:id"), {
            "status": parsed["status"], "quality": parsed["quality"], "pages": parsed["page_count"], "chars": len(parsed["text"]), "message": parsed["message"], "now": now, "id": document_id})
        batch_counts = _insert_facts_batch(db, owner_id, document_id, new_facts, now)
        updated_fields = _sync_verified_knowledge_to_profile(db, owner_id, now)
        return {"document": _document(db, document_id, owner_id), "summary": {**batch_counts, "updated_profile_fields": updated_fields}}


@router.delete("/documents/{document_id}")
def delete_document(document_id: int, owner_id: str = Depends(require_access)):
    with session() as db:
        row = db.execute(text("SELECT version_group,version,is_current,is_primary FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).mappings().first()
        if not row:
            raise HTTPException(404, "Document not found.")
        fact_ids = db.execute(text("SELECT id FROM candidate_knowledge_facts WHERE source_document_id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).scalars().all()
        for fact_id in fact_ids:
            db.execute(text("UPDATE candidate_fact_conflicts SET resolution_fact_id=NULL WHERE owner_id=:owner AND resolution_fact_id=:fact"), {"owner": owner_id, "fact": fact_id})
        db.execute(text("DELETE FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id})
        db.execute(text("DELETE FROM candidate_fact_conflicts WHERE owner_id=:owner AND (SELECT COUNT(*) FROM candidate_conflict_facts cf WHERE cf.conflict_id=candidate_fact_conflicts.id)<2"), {"owner": owner_id})
        db.execute(text("UPDATE candidate_knowledge_facts SET review_status='extracted' WHERE owner_id=:owner AND review_status='conflicting' AND NOT EXISTS (SELECT 1 FROM candidate_conflict_facts cf JOIN candidate_fact_conflicts c ON c.id=cf.conflict_id WHERE cf.fact_id=candidate_knowledge_facts.id AND c.status='unresolved')"), {"owner": owner_id})
        if row["is_current"]:
            prior = db.execute(text("SELECT id FROM candidate_documents WHERE owner_id=:owner AND version_group=:group ORDER BY version DESC LIMIT 1"), {"owner": owner_id, "group": row["version_group"]}).first()
            if prior:
                db.execute(text("UPDATE candidate_documents SET is_current=TRUE WHERE id=:id"), {"id": prior[0]})
        if row["is_primary"]:
            replacement = db.execute(text("SELECT id FROM candidate_documents WHERE owner_id=:owner AND category='resume' AND is_current=TRUE ORDER BY uploaded_at DESC,id DESC LIMIT 1"), {"owner": owner_id}).first()
            if replacement:
                db.execute(text("UPDATE candidate_documents SET is_primary=TRUE WHERE id=:id"), {"id": replacement[0]})
    return {"deleted": True, "associated_extracted_facts_deleted": True}


def _sync_verified_knowledge_to_profile(db, owner_id: str, now: str) -> list[str]:
    """Populate candidate profile fields from accepted (>=90% / confirmed) and awaiting-review (70-89%) facts without overwriting manual verified facts."""
    rows = db.execute(text("""SELECT category,fact_key,value_json,confidence,review_status FROM candidate_knowledge_facts
        WHERE owner_id=:owner AND (review_status='verified' OR (review_status='extracted' AND confidence>=:threshold))
        ORDER BY id"""), {"owner": owner_id, "threshold": DEFAULT_ACCEPTANCE_THRESHOLD}).mappings().all()
    if not rows:
        return []
    db.execute(text("INSERT INTO candidate_profiles(id,display_name) VALUES(1,'') ON CONFLICT(id) DO NOTHING"))
    updated: list[str] = []
    name_val = ""
    years_val: float | None = None
    years_verified = False
    skills: list[str] = []
    skills_verified = False
    education: list[str] = []
    education_verified = False
    employment: list[str] = []
    employment_verified = False
    summary = ""
    summary_verified = False

    for row in rows:
        val = _json(row["value_json"], {})
        cat = row["category"]
        fkey = row["fact_key"]
        is_verified = row["review_status"] == "verified"
        if cat == "personal" and isinstance(val, dict) and val.get("name"):
            name_val = str(val["name"]).strip()
        elif cat == "skill":
            if isinstance(val, dict) and isinstance(val.get("skills"), list):
                skills.extend(str(s).strip() for s in val["skills"] if str(s).strip())
            elif isinstance(val, dict) and (val.get("name") or val.get("skill")):
                skills.append(str(val.get("name") or val.get("skill")).strip())
            elif isinstance(val, str) and val.strip():
                skills.append(val.strip())
            if is_verified:
                skills_verified = True
        elif cat == "education":
            text_val = (val.get("detail") or val.get("entry") or val.get("correction")) if isinstance(val, dict) else str(val)
            if text_val:
                education.append(str(text_val).strip())
                if is_verified:
                    education_verified = True
        elif cat == "employment":
            if fkey == "experience.total_years" and isinstance(val, dict) and isinstance(val.get("years"), (int, float)):
                years_val = float(val["years"])
                if is_verified:
                    years_verified = True
            elif isinstance(val, dict):
                if val.get("position") or val.get("role") or val.get("employer"):
                    role_name = val.get("position") or val.get("role")
                    dates = " - ".join(p for p in (val.get("start_date"), val.get("end_date")) if p)
                    employment.append(" · ".join(str(p).strip() for p in (role_name, val.get("employer"), dates or val.get("period")) if p))
                    if is_verified:
                        employment_verified = True
                elif val.get("entry") or val.get("correction"):
                    employment.append(str(val.get("entry") or val.get("correction")).strip())
                    if is_verified:
                        employment_verified = True
            elif val:
                employment.append(str(val).strip())
                if is_verified:
                    employment_verified = True
        elif cat == "summary":
            text_val = (val.get("text") or val.get("summary") or val.get("correction")) if isinstance(val, dict) else str(val)
            if text_val:
                summary = str(text_val).strip()
                if is_verified:
                    summary_verified = True

    if name_val:
        prof = db.execute(text("SELECT display_name FROM candidate_profiles WHERE id=1")).first()
        if not prof or not (prof[0] or "").strip():
            db.execute(text("INSERT INTO candidate_profiles(id,display_name) VALUES(1,:name) ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name"), {"name": name_val})
            updated.append("display_name")

    def _upsert_fact(key: str, serialized: str, is_ver: bool) -> None:
        existing = db.execute(text("SELECT id,verification_status FROM candidate_facts WHERE profile_id=1 AND fact_key=:key ORDER BY id DESC"), {"key": key}).first()
        if existing and existing[1] == "verified":
            return
        ver_status = "verified" if is_ver else "unverified"
        src = "confirmed_resume_fact" if is_ver else "resume_extracted_awaiting_review"
        if existing:
            db.execute(text("UPDATE candidate_facts SET fact_value=:val,source=:src,verification_status=:ver,updated_at=:now WHERE id=:id"), {
                "val": serialized, "src": src, "ver": ver_status, "now": now, "id": existing[0]})
        else:
            db.execute(text("INSERT INTO candidate_facts(profile_id,fact_key,fact_value,source,verification_status,updated_at) VALUES(1,:key,:val,:src,:ver,:now)"), {
                "key": key, "val": serialized, "src": src, "ver": ver_status, "now": now})
        updated.append(key)

    if years_val is not None:
        _upsert_fact("years_experience", json.dumps(years_val), years_verified)
    for key, items, is_ver in (
        ("skills", list(dict.fromkeys(skills)), skills_verified),
        ("education", list(dict.fromkeys(education)), education_verified),
        ("employment_history", list(dict.fromkeys(employment)), employment_verified),
    ):
        if items:
            _upsert_fact(key, json.dumps(items, ensure_ascii=False), is_ver)
    if summary:
        _upsert_fact("professional_summary", json.dumps(summary, ensure_ascii=False), summary_verified)
    return updated


@router.post("/autofill-profile")
def autofill_profile(owner_id: str = Depends(require_access)):
    now = _now()
    with session() as db:
        updated = _sync_verified_knowledge_to_profile(db, owner_id, now)
    return {"updated_fields": updated}


@router.post("/facts/bulk-review")
def bulk_review_facts(body: BulkReviewInput, owner_id: str = Depends(require_access)):
    """Batch-confirm, reject, or edit multiple non-conflicting facts in a single transaction."""
    now = _now()
    updated_count = 0
    with session() as db:
        for edit in body.edits:
            res = db.execute(text("""UPDATE candidate_knowledge_facts
                SET value_json=:val,evidence_text=:ev,extraction_method='candidate_correction',confidence=1.0,review_status='verified',updated_at=:now
                WHERE id=:id AND owner_id=:owner AND review_status!='conflicting'"""), {
                "val": json.dumps({"correction": edit.correction.strip()}, ensure_ascii=False),
                "ev": edit.correction.strip(), "now": now, "id": edit.fact_id, "owner": owner_id,
            })
            updated_count += res.rowcount or 0

        if body.action == "accept_high_confidence":
            res = db.execute(text("""UPDATE candidate_knowledge_facts
                SET review_status='verified',updated_at=:now
                WHERE owner_id=:owner AND review_status='extracted' AND confidence>=:threshold"""), {
                "now": now, "owner": owner_id, "threshold": DEFAULT_ACCEPTANCE_THRESHOLD,
            })
            updated_count += res.rowcount or 0
        elif body.fact_ids:
            target_status = "verified" if body.action == "verify" else "rejected"
            binds = {f"fid{i}": fid for i, fid in enumerate(body.fact_ids)}
            placeholders = ",".join(f":fid{i}" for i in range(len(body.fact_ids)))
            res = db.execute(text(f"""UPDATE candidate_knowledge_facts
                SET review_status=:status,updated_at=:now
                WHERE owner_id=:owner AND id IN ({placeholders}) AND review_status IN ('extracted','verified')"""), {
                "status": target_status, "now": now, "owner": owner_id, **binds,
            })
            updated_count += res.rowcount or 0

        updated_fields = _sync_verified_knowledge_to_profile(db, owner_id, now)
        overview = _overview(db, owner_id)
        facts = _fact_list(db, owner_id)
    return {"updated_count": updated_count, "updated_profile_fields": updated_fields, "overview": overview, "facts": facts}


@router.patch("/facts/{fact_id}/review")
def review_fact(fact_id: int, body: FactReviewInput, owner_id: str = Depends(require_access)):
    now = _now()
    with session() as db:
        fact = db.execute(text("SELECT review_status FROM candidate_knowledge_facts WHERE id=:id AND owner_id=:owner"), {"id": fact_id, "owner": owner_id}).first()
        if not fact:
            raise HTTPException(404, "Candidate fact not found.")
        if fact[0] == "conflicting":
            raise HTTPException(409, "Resolve the conflicting values before reviewing this fact.")
        if fact[0] != "extracted" and not (fact[0] == "verified" and body.status == "verified"):
            raise HTTPException(409, "Only an extracted fact without an unresolved conflict can be reviewed individually.")
        conflict = db.execute(text("SELECT 1 FROM candidate_conflict_facts cf JOIN candidate_fact_conflicts c ON c.id=cf.conflict_id WHERE cf.fact_id=:id AND c.status='unresolved' LIMIT 1"), {"id": fact_id}).first()
        if conflict:
            raise HTTPException(409, "Resolve the conflicting values before reviewing this fact.")
        if body.correction and body.status == "verified":
            db.execute(text("""UPDATE candidate_knowledge_facts
                SET value_json=:val,evidence_text=:ev,extraction_method='candidate_correction',confidence=1.0,review_status='verified',updated_at=:now
                WHERE id=:id AND owner_id=:owner"""), {
                "val": json.dumps({"correction": body.correction.strip()}, ensure_ascii=False),
                "ev": body.correction.strip(), "now": now, "id": fact_id, "owner": owner_id,
            })
        else:
            db.execute(text("UPDATE candidate_knowledge_facts SET review_status=:status,updated_at=:now WHERE id=:id AND owner_id=:owner"), {"status": body.status, "now": now, "id": fact_id, "owner": owner_id})
        if body.status == "verified":
            _sync_verified_knowledge_to_profile(db, owner_id, now)
        return next((item for item in _fact_list(db, owner_id) if item["id"] == fact_id), None)


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: int, body: ConflictResolveInput, owner_id: str = Depends(require_access)):
    now = _now()
    with session() as db:
        conflict = db.execute(text("SELECT id,fact_key,category,status FROM candidate_fact_conflicts WHERE id=:id AND owner_id=:owner"), {"id": conflict_id, "owner": owner_id}).mappings().first()
        if not conflict:
            raise HTTPException(404, "Conflict not found.")
        if conflict["status"] != "unresolved":
            raise HTTPException(409, "This conflict has already been resolved.")
        linked = db.execute(text("SELECT f.id FROM candidate_conflict_facts cf JOIN candidate_knowledge_facts f ON f.id=cf.fact_id WHERE cf.conflict_id=:id AND f.owner_id=:owner"), {"id": conflict_id, "owner": owner_id}).scalars().all()
        if body.fact_id is not None:
            if body.fact_id not in linked:
                raise HTTPException(404, "The selected fact is not part of this conflict.")
            winner = body.fact_id
        else:
            value = {"correction": body.correction.strip()}
            winner = db.execute(text("""INSERT INTO candidate_knowledge_facts(owner_id,category,fact_key,value_json,evidence_text,extraction_method,confidence,review_status,created_at,updated_at)
                VALUES(:owner,:category,:key,:value,:evidence,'candidate_correction',1.0,'verified',:now,:now) RETURNING id"""), {
                "owner": owner_id, "category": conflict["category"], "key": conflict["fact_key"], "value": json.dumps(value),
                "evidence": body.correction.strip(), "now": now}).scalar_one()
            db.execute(text("INSERT INTO candidate_conflict_facts(conflict_id,fact_id) VALUES(:conflict,:fact)"), {"conflict": conflict_id, "fact": winner})
        db.execute(text("UPDATE candidate_knowledge_facts SET review_status=CASE WHEN id=:winner THEN 'verified' ELSE 'rejected' END,updated_at=:now WHERE id IN (SELECT fact_id FROM candidate_conflict_facts WHERE conflict_id=:conflict) AND owner_id=:owner"), {
            "winner": winner, "now": now, "conflict": conflict_id, "owner": owner_id})
        db.execute(text("UPDATE candidate_fact_conflicts SET status='resolved',resolution_fact_id=:winner,resolution_note=:note,resolved_at=:now WHERE id=:id AND owner_id=:owner"), {
            "winner": winner, "note": body.resolution_note.strip(), "now": now, "id": conflict_id, "owner": owner_id})
        return next(item for item in _conflict_list(db, owner_id) if item["id"] == conflict_id)


@router.put("/preferences")
def update_career_preferences(body: CareerPreferencesPatch, owner_id: str = Depends(require_access)):
    now = _now()
    updates = body.model_dump(exclude_unset=True, mode="json")
    with session() as db:
        current = _preferences(db, owner_id)
        for key, value in updates.items():
            current[key] = [] if value is None and isinstance(PREFERENCE_DEFAULTS[key], list) else value
        current.pop("updated_at", None)
        db.execute(text("""INSERT INTO career_preferences(owner_id,preferences_json,updated_at) VALUES(:owner,:preferences,:now)
            ON CONFLICT(owner_id) DO UPDATE SET preferences_json=excluded.preferences_json,updated_at=excluded.updated_at"""), {
                "owner": owner_id, "preferences": json.dumps(current, ensure_ascii=False), "now": now})
    return {**current, "updated_at": now}
