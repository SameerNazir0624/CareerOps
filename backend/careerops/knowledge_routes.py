"""Authenticated endpoints for private documents, candidate facts and preferences."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text

from .auth import require_access
from .db import session
from .knowledge_base import DOCUMENT_CATEGORIES, PDFProcessingError, checksum, extract_facts, max_pdf_bytes, parse_pdf, safe_filename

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
    return [{**dict(row), "value": _json(row["value_json"], {}), "value_json": None} for row in rows]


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
    counts = db.execute(text("""SELECT (SELECT COUNT(*) FROM candidate_documents WHERE owner_id=:owner) AS documents,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner) AS facts,
        (SELECT COUNT(*) FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified') AS verified,
        (SELECT COUNT(*) FROM candidate_fact_conflicts WHERE owner_id=:owner AND status='unresolved') AS conflicts"""), {"owner": owner_id}).mappings().one()
    verified = db.execute(text("SELECT DISTINCT category FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified'"), {"owner": owner_id}).scalars().all()
    recent = db.execute(text("SELECT d.original_filename,p.status FROM candidate_documents d LEFT JOIN candidate_document_processing p ON p.document_id=d.id WHERE d.owner_id=:owner ORDER BY d.uploaded_at DESC,d.id DESC LIMIT 1"), {"owner": owner_id}).mappings().first()
    return {"document_count": counts["documents"], "fact_count": counts["facts"], "verified_fact_count": counts["verified"],
            "unresolved_conflicts": counts["conflicts"], "profile_completeness": round(100 * len(set(verified) & set(CORE_CATEGORIES)) / len(CORE_CATEGORIES)),
            "profile_completeness_basis": "verified information across core profile categories",
            "most_recent_document": dict(recent) if recent else None}


def _insert_fact(db, owner_id: str, document_id: int, fact: dict, now: str) -> int:
    encoded = json.dumps(fact["value"], ensure_ascii=False, sort_keys=True)
    candidates = db.execute(text("""SELECT id,value_json,review_status FROM candidate_knowledge_facts WHERE owner_id=:owner AND fact_key=:key
        AND review_status IN ('extracted','verified','conflicting') ORDER BY id"""), {"owner": owner_id, "key": fact["fact_key"]}).mappings().all()
    fact_id = db.execute(text("""INSERT INTO candidate_knowledge_facts(owner_id,category,fact_key,value_json,source_document_id,evidence_text,extraction_method,confidence,review_status,created_at,updated_at)
        VALUES(:owner,:category,:key,:value,:document,:evidence,:method,:confidence,'extracted',:now,:now) RETURNING id"""), {
            "owner": owner_id, "category": fact["category"], "key": fact["fact_key"], "value": encoded, "document": document_id,
            "evidence": fact["evidence_text"], "method": fact["extraction_method"], "confidence": fact["confidence"], "now": now}).scalar_one()
    incompatible = [row for row in candidates if json.dumps(_json(row["value_json"], {}), ensure_ascii=False, sort_keys=True).casefold() != encoded.casefold()]
    if not incompatible:
        return fact_id
    conflict = db.execute(text("SELECT id FROM candidate_fact_conflicts WHERE owner_id=:owner AND fact_key=:key AND status='unresolved' ORDER BY id DESC"), {"owner": owner_id, "key": fact["fact_key"]}).first()
    if conflict:
        conflict_id = conflict[0]
    else:
        conflict_id = db.execute(text("INSERT INTO candidate_fact_conflicts(owner_id,fact_key,category,status,created_at) VALUES(:owner,:key,:category,'unresolved',:now) RETURNING id"), {
            "owner": owner_id, "key": fact["fact_key"], "category": fact["category"], "now": now}).scalar_one()
        for previous in candidates:
            db.execute(text("INSERT INTO candidate_conflict_facts(conflict_id,fact_id) VALUES(:conflict,:fact) ON CONFLICT DO NOTHING"), {"conflict": conflict_id, "fact": previous["id"]})
            if previous["review_status"] == "extracted":
                db.execute(text("UPDATE candidate_knowledge_facts SET review_status='conflicting',updated_at=:now WHERE id=:id"), {"now": now, "id": previous["id"]})
    db.execute(text("UPDATE candidate_knowledge_facts SET review_status='conflicting',updated_at=:now WHERE id=:id"), {"now": now, "id": fact_id})
    db.execute(text("INSERT INTO candidate_conflict_facts(conflict_id,fact_id) VALUES(:conflict,:fact) ON CONFLICT DO NOTHING"), {"conflict": conflict_id, "fact": fact_id})
    return fact_id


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
    try:
        parsed = parse_pdf(data)
        facts = extract_facts(parsed["text"]) if parsed["text"] else []
        finished = _now()
        with session() as db:
            db.execute(text("UPDATE candidate_document_processing SET status=:status,extraction_quality=:quality,page_count=:pages,extracted_char_count=:chars,message=:message,completed_at=:now WHERE document_id=:id"), {
                "status": parsed["status"], "quality": parsed["quality"], "pages": parsed["page_count"], "chars": len(parsed["text"]), "message": parsed["message"], "now": finished, "id": document_id})
            for fact in facts:
                _insert_fact(db, owner_id, document_id, fact, finished)
    except PDFProcessingError as exc:
        finished = _now()
        with session() as db:
            db.execute(text("UPDATE candidate_document_processing SET status='failed',message=:message,completed_at=:now WHERE document_id=:id"), {"message": str(exc)[:300], "now": finished, "id": document_id})
    except Exception:
        finished = _now()
        with session() as db:
            db.execute(text("UPDATE candidate_document_processing SET status='failed',message='The document could not be processed safely.',completed_at=:now WHERE document_id=:id"), {"now": finished, "id": document_id})
    with session() as db:
        document = _document(db, document_id, owner_id)
        document_facts = [fact for fact in _fact_list(db, owner_id) if fact["source_document_id"] == document_id]
    return {"duplicate": False, "document": document, "facts": document_facts}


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
        row = db.execute(text("SELECT category FROM candidate_documents WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id}).first()
        if not row:
            raise HTTPException(404, "Document not found.")
        if row[0] != "resume":
            raise HTTPException(422, "Only a resume can be selected as the primary resume.")
        db.execute(text("UPDATE candidate_documents SET is_primary=FALSE WHERE owner_id=:owner AND category='resume'"), {"owner": owner_id})
        db.execute(text("UPDATE candidate_documents SET is_primary=TRUE WHERE id=:id AND owner_id=:owner"), {"id": document_id, "owner": owner_id})
        return {"document": _document(db, document_id, owner_id)}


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


@router.patch("/facts/{fact_id}/review")
def review_fact(fact_id: int, body: FactReviewInput, owner_id: str = Depends(require_access)):
    now = _now()
    with session() as db:
        fact = db.execute(text("SELECT review_status FROM candidate_knowledge_facts WHERE id=:id AND owner_id=:owner"), {"id": fact_id, "owner": owner_id}).first()
        if not fact:
            raise HTTPException(404, "Candidate fact not found.")
        if fact[0] != "extracted":
            raise HTTPException(409, "Only an extracted fact without an unresolved conflict can be reviewed individually.")
        conflict = db.execute(text("SELECT 1 FROM candidate_conflict_facts cf JOIN candidate_fact_conflicts c ON c.id=cf.conflict_id WHERE cf.fact_id=:id AND c.status='unresolved' LIMIT 1"), {"id": fact_id}).first()
        if conflict:
            raise HTTPException(409, "Resolve the conflicting values before reviewing this fact.")
        db.execute(text("UPDATE candidate_knowledge_facts SET review_status=:status,updated_at=:now WHERE id=:id AND owner_id=:owner"), {"status": body.status, "now": now, "id": fact_id, "owner": owner_id})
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
