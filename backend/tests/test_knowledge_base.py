from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from careerops.auth import require_access
from careerops.db import dispose_engines, engine_for
from careerops.main import app


@pytest.fixture
def client(monkeypatch):
    path = Path(__file__).parent / f".knowledge-{uuid4().hex}.sqlite3"
    monkeypatch.setenv("CAREEROPS_DB", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CAREEROPS_SEED_FIXTURES", "true")
    monkeypatch.setenv("CAREEROPS_ENV", "development")
    monkeypatch.delenv("CAREEROPS_ACCESS_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("CAREEROPS_SESSION_SECRET", raising=False)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    dispose_engines()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def pdf_with_text(text: str) -> bytes:
    def pdf_string(value: str) -> bytes:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("ascii")

    commands = []
    for index, line in enumerate(text.splitlines()):
        y = 720 - 14 * index
        commands.append(f"BT /F1 11 Tf 72 {y} Td ".encode() + b"(" + pdf_string(line) + b") Tj ET\n")
    stream = b"".join(commands)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    payload = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(payload))
        payload.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref_offset = len(payload)
    payload.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        payload.extend(f"{offset:010d} 00000 n \n".encode())
    payload.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode())
    return bytes(payload)


def resume_text(start="January 2024", name="Jane Doe"):
    return "\n".join([
        name, "Professional Summary", "Data engineer with 2 years of experience building reliable data pipelines.",
        "Experience", "Data Engineer | Acme Data", f"{start} - Present", "Built Python and AWS pipelines for analytics.",
        "Education", "BSc Computer Science, Example University, 2022", "Certifications", "AWS Certified Cloud Practitioner",
        "Projects", "Retail pipeline: Built a Python and SQL ingestion project.", "Achievements", "Reduced runtime by 35 percent",
        "jane@example.invalid", "+1 555 123 4567",
    ])


def upload(client, content: bytes, *, filename="resume.pdf", category="resume", version_of=None, primary=False, content_type="application/pdf"):
    params = {"filename": filename, "category": category}
    if primary:
        params["primary"] = "true"
    if version_of is not None:
        params["version_of"] = str(version_of)
    return client.post("/api/candidate-knowledge/documents", params=params, content=content, headers={"content-type": content_type})


def test_pdf_upload_extracts_source_backed_facts_and_stores_document(client):
    response = upload(client, pdf_with_text(resume_text()), primary=True)
    assert response.status_code == 200
    result = response.json()
    assert result["duplicate"] is False
    assert result["document"]["processing_status"] == "processed"
    assert result["document"]["page_count"] == 1
    assert result["document"]["is_primary"] is True
    facts = result["facts"]
    skills = [fact for fact in facts if fact["category"] == "skill"]
    assert {fact["value"]["name"] for fact in skills} >= {"Python", "AWS", "SQL"}
    employment = next(fact for fact in facts if fact["fact_key"].startswith("employment:"))
    assert employment["value"]["start_date"] == "January 2024"
    assert employment["source_document_id"] == result["document"]["id"]
    assert "Data Engineer | Acme Data" in employment["evidence_text"]
    assert all(0 <= fact["confidence"] <= 1 for fact in facts)
    assert all(fact["review_status"] == ("verified" if fact["confidence"] >= 0.70 else "extracted") for fact in facts)
    assert result["summary"]["extracted_count"] == len(facts)
    assert client.get(f"/api/candidate-knowledge/documents/{result['document']['id']}/content").content.startswith(b"%PDF-")


def test_upload_rejects_unsupported_mime_signature_empty_and_oversize(client, monkeypatch):
    valid = pdf_with_text("Jane Doe")
    assert upload(client, valid, content_type="text/plain").status_code == 415
    assert upload(client, b"not a pdf").status_code == 415
    assert upload(client, b"").status_code == 422
    monkeypatch.setenv("CAREEROPS_MAX_PDF_BYTES", "1024")
    assert upload(client, b"%PDF-1.4\n" + b" " * 1100).status_code == 413
    assert client.get("/api/candidate-knowledge").json()["documents"] == []


def test_scanned_pdf_and_parser_failure_are_persisted_with_clear_status(client):
    scanned = pdf_with_text("")
    # A valid page with no text operators simulates an image-only/scanned PDF.
    scanned = scanned.replace(b"BT /F1 11 Tf 72 720 Td () Tj ET\n", b"q Q\n")
    scan_response = upload(client, scanned, filename="scan.pdf")
    assert scan_response.status_code == 200
    assert scan_response.json()["document"]["processing_status"] == "scanned_image_only"
    assert scan_response.json()["facts"] == []
    broken = upload(client, b"%PDF-1.4\nnot a valid object table", filename="broken.pdf")
    assert broken.status_code == 200
    assert broken.json()["document"]["processing_status"] == "failed"
    assert "could not be parsed" in broken.json()["document"]["processing_message"].lower()


def test_duplicate_detection_and_version_history_do_not_overwrite(client):
    first = upload(client, pdf_with_text(resume_text()), primary=True).json()["document"]
    duplicate = upload(client, pdf_with_text(resume_text()), filename="copy.pdf", version_of=first["id"])
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"] is True
    assert duplicate.json()["document"]["id"] == first["id"]
    second = upload(client, pdf_with_text(resume_text("February 2024")), filename="resume-v2.pdf", version_of=first["id"])
    assert second.status_code == 200
    second_doc = second.json()["document"]
    assert second_doc["version"] == 2 and second_doc["is_primary"] is True
    docs = client.get("/api/candidate-knowledge").json()["documents"]
    assert len(docs) == 2
    old = next(doc for doc in docs if doc["id"] == first["id"])
    assert old["is_current"] is False
    assert old["checksum"] != second_doc["checksum"]


def test_candidate_confirmation_protects_verified_facts_and_conflicts_need_resolution(client):
    first = upload(client, pdf_with_text(resume_text()), primary=True).json()
    employment = next(fact for fact in first["facts"] if fact["fact_key"].startswith("employment:"))
    assert client.patch(f"/api/candidate-knowledge/facts/{employment['id']}/review", json={"status":"verified"}).status_code == 200
    second = upload(client, pdf_with_text(resume_text("September 2024")), version_of=first["document"]["id"]).json()
    second_employment = next(fact for fact in second["facts"] if fact["fact_key"].startswith("employment:"))
    assert employment["fact_key"] == second_employment["fact_key"]
    base = client.get("/api/candidate-knowledge").json()
    assert base["overview"]["unresolved_conflicts"] == 1
    conflict = next(item for item in base["conflicts"] if item["status"] == "unresolved")
    assert len(conflict["facts"]) == 2
    original_after_upload = next(fact for fact in base["facts"] if fact["id"] == employment["id"])
    assert original_after_upload["review_status"] == "verified"
    attempted = client.patch(f"/api/candidate-knowledge/facts/{conflict['facts'][1]['id']}/review", json={"status":"verified"})
    assert attempted.status_code == 409
    chosen = next(fact for fact in conflict["facts"] if fact["source_document_id"] == second["document"]["id"])
    resolution = client.post(f"/api/candidate-knowledge/conflicts/{conflict['id']}/resolve", json={"fact_id":chosen["id"],"resolution_note":"Confirmed against employment records."})
    assert resolution.status_code == 200 and resolution.json()["status"] == "resolved"
    final = client.get("/api/candidate-knowledge").json()
    statuses = {fact["id"]:fact["review_status"] for fact in final["facts"]}
    assert statuses[chosen["id"]] == "verified"
    assert statuses[employment["id"]] == "rejected"


def test_manual_conflict_correction_is_explicit_and_preserves_competing_evidence(client):
    first = upload(client, pdf_with_text(resume_text()), primary=True).json()
    employment = next(fact for fact in first["facts"] if fact["fact_key"].startswith("employment:"))
    second = upload(client, pdf_with_text(resume_text("September 2024")), version_of=first["document"]["id"]).json()
    conflict = next(item for item in client.get("/api/candidate-knowledge").json()["conflicts"] if item["status"] == "unresolved")
    response = client.post(f"/api/candidate-knowledge/conflicts/{conflict['id']}/resolve", json={"correction":"March 2024", "resolution_note":"Checked with signed offer letter."})
    assert response.status_code == 200
    assert len(response.json()["facts"]) == 3
    after = client.get("/api/candidate-knowledge").json()
    correction = next(fact for fact in after["facts"] if fact["extraction_method"] == "candidate_correction")
    assert correction["value"]["correction"] == "March 2024"
    assert correction["review_status"] == "verified"
    assert all(fact["review_status"] == "rejected" for fact in after["facts"] if fact["id"] in {employment["id"], next(f["id"] for f in second["facts"] if f["fact_key"].startswith("employment:"))})


def test_preferences_partially_update_and_stay_separate_from_document_facts(client):
    first = client.put("/api/candidate-knowledge/preferences", json={"primary_roles":["Data Engineer"],"locations":["Pune"]})
    second = client.put("/api/candidate-knowledge/preferences", json={"career_direction":"Build production data platforms."})
    assert first.status_code == second.status_code == 200
    prefs = client.get("/api/candidate-knowledge").json()["preferences"]
    assert prefs["primary_roles"] == ["Data Engineer"] and prefs["locations"] == ["Pune"]
    assert prefs["career_direction"] == "Build production data platforms."
    assert client.get("/api/candidate-knowledge").json()["facts"] == []
    assert client.put("/api/candidate-knowledge/preferences", json={"minimum_experience":5,"maximum_experience":2}).status_code == 422


def test_verified_knowledge_and_preferences_feed_matching_and_application_drafts(client):
    document = upload(client, pdf_with_text(resume_text())).json()
    python_fact = next(fact for fact in document["facts"] if fact["fact_key"] == "skill:python")
    assert client.patch(f"/api/candidate-knowledge/facts/{python_fact['id']}/review", json={"status":"verified"}).status_code == 200
    client.put("/api/candidate-knowledge/preferences", json={"primary_roles":["Data Engineer"],"locations":["Pune"],"preferred_employers":["Acme"],"work_arrangement":["remote"],"skills_to_develop":["SQL"]})
    job = client.post("/api/linkedin/jobs", json={"url":"https://www.linkedin.com/jobs/view/123456/","title":"Data Engineer","company":"Acme Data","location":"Pune · Remote","description":"Required skills: Python"}).json()
    result = client.get("/api/jobs?source=linkedin_user").json()
    matched = next(item for item in result["items"] if item["id"] == -job["id"])
    assert matched["eligibility"]["matched_verified_skills"] == ["Python"]
    assert matched["eligibility"]["preference_alignment"]["target_role"] == "matched"
    assert matched["eligibility"]["preference_alignment"]["location"] == "matched"
    draft = client.post("/api/application-workflows", json={"linkedin_job_id":job["id"]})
    assert draft.status_code == 200
    assert draft.json()["draft_data"]["claims"]["skills"]["source"] == "candidate_knowledge_base"


def test_assistant_context_labels_verified_and_unverified_facts_and_excludes_contact_by_default(client):
    text = resume_text() + "\nExperience\n2022 - Present\nData migration work"
    document = upload(client, pdf_with_text(text)).json()
    python_fact = next(fact for fact in document["facts"] if fact["fact_key"] == "skill:python")
    client.patch(f"/api/candidate-knowledge/facts/{python_fact['id']}/review", json={"status":"verified"})
    client.put("/api/candidate-knowledge/preferences", json={"primary_roles":["Data Engineer"],"salary_minimum":100000})
    from careerops.assistant import build_context
    context = build_context("Which skills and projects should I highlight for data engineer roles?", owner_id="local-development")["data"]
    assert any(fact["fact"] == "skill:python" for fact in context["verified_candidate_knowledge"])
    assert context["unverified_extracted_knowledge"]
    assert context["career_preferences"]["primary_roles"] == ["Data Engineer"]
    assert "salary_minimum" not in context["career_preferences"]
    assert "contact.email" not in repr(context)


def test_owner_scoping_covers_documents_facts_and_evidence(client):
    from careerops.knowledge_routes import _fact_list

    app.dependency_overrides[require_access] = lambda: "candidate-one"
    created = upload(client, pdf_with_text(resume_text())).json()
    document_id = created["document"]["id"]
    fact_id = created["facts"][0]["id"]
    app.dependency_overrides[require_access] = lambda: "candidate-two"
    assert client.get("/api/candidate-knowledge").json()["documents"] == []
    assert client.get(f"/api/candidate-knowledge/documents/{document_id}/content").status_code == 404
    assert client.patch(f"/api/candidate-knowledge/facts/{fact_id}/review", json={"status":"verified"}).status_code == 404
    app.dependency_overrides.clear()
    app.dependency_overrides[require_access] = lambda: "candidate-one"
    assert len(client.get("/api/candidate-knowledge").json()["facts"]) == len(created["facts"])


def test_document_deletion_cascades_its_extracted_facts_and_conflicts(client):
    first = upload(client, pdf_with_text(resume_text()), primary=True).json()
    upload(client, pdf_with_text(resume_text("September 2024")), version_of=first["document"]["id"])
    assert client.get("/api/candidate-knowledge").json()["overview"]["unresolved_conflicts"] == 1
    deleted = client.delete(f"/api/candidate-knowledge/documents/{first['document']['id']}")
    assert deleted.status_code == 200
    data = client.get("/api/candidate-knowledge").json()
    assert data["overview"]["document_count"] == 1
    assert not any(fact["source_document_id"] == first["document"]["id"] for fact in data["facts"])
    assert data["overview"]["unresolved_conflicts"] == 0


def test_database_reopens_with_documents_facts_preferences_and_primary_resume(client):
    document = upload(client, pdf_with_text(resume_text()), primary=True).json()
    fact = next(item for item in document["facts"] if item["fact_key"] == "skill:python")
    client.patch(f"/api/candidate-knowledge/facts/{fact['id']}/review", json={"status":"verified"})
    client.put("/api/candidate-knowledge/preferences", json={"locations":["Pune"]})
    with engine_for().connect() as connection:
        docs = connection.exec_driver_sql("SELECT COUNT(*) FROM candidate_documents").scalar_one()
        facts = connection.exec_driver_sql("SELECT COUNT(*) FROM candidate_knowledge_facts WHERE review_status='verified'").scalar_one()
        prefs = connection.exec_driver_sql("SELECT preferences_json FROM career_preferences WHERE owner_id='local-development'").scalar_one()
    assert docs == 1 and facts >= 1 and 'Pune' in prefs
    assert client.get("/api/candidate-knowledge").json()["documents"][0]["is_primary"] is True


def test_confirmed_resume_facts_autofill_profile_without_overwriting_manual_verified_facts(client):
    document = upload(client, pdf_with_text(resume_text()), primary=True).json()
    # Before confirmation, profile remains empty
    assert client.get("/api/candidate/profile").json()["profile"]["display_name"] == ""

    # Confirm personal name and python skill
    name_fact = next(f for f in document["facts"] if f["fact_key"] == "personal.name")
    py_fact = next(f for f in document["facts"] if f["fact_key"] == "skill:python")
    assert client.patch(f"/api/candidate-knowledge/facts/{name_fact['id']}/review", json={"status": "verified"}).status_code == 200
    assert client.patch(f"/api/candidate-knowledge/facts/{py_fact['id']}/review", json={"status": "verified"}).status_code == 200

    profile = client.get("/api/candidate/profile").json()
    assert profile["profile"]["display_name"] != ""
    assert "Python" in profile["facts"]["skills"]["value"]
    assert profile["facts"]["skills"]["verification_status"] == "verified"

    # Manually edit and verify skills (e.g. Data Engineer skills with spaces)
    client.put("/api/candidate/profile", json={
        "display_name": "Candidate Edited",
        "target_roles": ["Data Engineer", "AWS Data Engineer"],
        "preferred_locations": ["Mumbai", "Pune"],
        "skills": ["Python", "SQL", "Snowflake"],
        "verified_facts": ["skills"],
    })
    # Autofill must NOT overwrite manually verified skills or display_name
    autofill = client.post("/api/candidate-knowledge/autofill-profile").json()
    assert "skills" not in autofill["updated_fields"]
    assert "display_name" not in autofill["updated_fields"]

    dispose_engines()
    persisted = client.get("/api/candidate/profile").json()
    assert persisted["profile"]["display_name"] == "Candidate Edited"
    assert persisted["facts"]["target_roles"]["value"] == ["Data Engineer", "AWS Data Engineer"]
    assert persisted["facts"]["preferred_locations"]["value"] == ["Mumbai", "Pune"]
    assert persisted["facts"]["skills"]["value"] == ["Python", "SQL", "Snowflake"]


def test_confidence_tiers_bulk_review_and_inline_correction(client):
    text = "Jordan Lee\nSummary\nData Engineer with 1.5 years of experience.\nExperience\n2023 - Present\nBuilt ETL."
    uploaded = upload(client, pdf_with_text(text), primary=True).json()
    summary = uploaded["summary"]
    assert summary["pending_count"] >= 1
    by_key = {f["fact_key"]: f for f in uploaded["facts"]}
    assert by_key["personal.name"]["acceptance_tier"] == "pending_review"
    assert by_key["personal.name"]["review_status"] == "extracted"
    # 70-89.99% is automatically accepted as resume-supported (verified) without confirmation
    assert by_key["experience.total_years"]["acceptance_tier"] == "auto_accepted"
    assert by_key["experience.total_years"]["review_status"] == "verified"

    prof = client.get("/api/candidate/profile").json()
    assert prof["facts"]["years_experience"]["value"] == 1.5
    assert prof["facts"]["years_experience"]["verification_status"] == "verified"
    assert prof["facts"]["years_experience"]["source"] == "confirmed_resume_fact"

    name_fact = by_key["personal.name"]
    bulk = client.post("/api/candidate-knowledge/facts/bulk-review", json={
        "action": "verify",
        "fact_ids": [name_fact["id"]],
        "edits": [{"fact_id": name_fact["id"], "correction": "Jordan A. Lee"}],
    })
    assert bulk.status_code == 200
    assert bulk.json()["updated_count"] >= 1
    updated_fact = next(f for f in bulk.json()["facts"] if f["id"] == name_fact["id"])
    assert updated_fact["review_status"] == "verified"
    assert updated_fact["value"] == {"correction": "Jordan A. Lee"}

    # Re-uploading identical resume must be a duplicate no-op and preserve reviewed facts
    dup = upload(client, pdf_with_text(text), primary=True).json()
    assert dup["duplicate"] is True
    assert client.get("/api/candidate/profile").json()["facts"]["years_experience"]["verification_status"] == "verified"


def test_confidence_threshold_boundaries_and_idempotent_reclassification(client):
    from sqlalchemy import text
    from careerops.knowledge_routes import _insert_facts_batch, reclassify_facts_for_threshold

    doc = upload(client, pdf_with_text("Boundary Test"), primary=True).json()["document"]
    now = "2026-12-20T00:00:00+00:00"
    boundary_facts = [
        {"category": "skill", "fact_key": "skill:below", "value": {"name": "Below70"}, "evidence_text": "Below70", "extraction_method": "deterministic_pdf", "confidence": 0.6999},
        {"category": "skill", "fact_key": "skill:at70", "value": {"name": "At70"}, "evidence_text": "At70", "extraction_method": "deterministic_pdf", "confidence": 0.70},
        {"category": "skill", "fact_key": "skill:at75", "value": {"name": "At75"}, "evidence_text": "At75", "extraction_method": "deterministic_pdf", "confidence": 0.75},
        {"category": "skill", "fact_key": "skill:at89", "value": {"name": "At89"}, "evidence_text": "At89", "extraction_method": "deterministic_pdf", "confidence": 0.89},
        {"category": "skill", "fact_key": "skill:at8999", "value": {"name": "At8999"}, "evidence_text": "At8999", "extraction_method": "deterministic_pdf", "confidence": 0.8999},
        {"category": "skill", "fact_key": "skill:at90", "value": {"name": "At90"}, "evidence_text": "At90", "extraction_method": "deterministic_pdf", "confidence": 0.90},
    ]
    with engine_for().begin() as db:
        _insert_facts_batch(db, "local-development", doc["id"], boundary_facts, now)

    facts = {f["fact_key"]: f for f in client.get("/api/candidate-knowledge").json()["facts"]}
    assert facts["skill:below"]["review_status"] == "extracted"
    assert facts["skill:at70"]["review_status"] == "verified"
    assert facts["skill:at75"]["review_status"] == "verified"
    assert facts["skill:at89"]["review_status"] == "verified"
    assert facts["skill:at8999"]["review_status"] == "verified"
    assert facts["skill:at90"]["review_status"] == "verified"

    # Simulate legacy >=70% fact stored as 'extracted' and verify idempotent reclassification
    with engine_for().begin() as db:
        db.execute(text("UPDATE candidate_knowledge_facts SET review_status='extracted' WHERE fact_key='skill:at75'"))
        first_count = reclassify_facts_for_threshold(db, "local-development")
        second_count = reclassify_facts_for_threshold(db, "local-development")
    assert first_count == 1
    assert second_count == 0
    after = {f["fact_key"]: f for f in client.get("/api/candidate-knowledge").json()["facts"]}
    assert after["skill:at75"]["review_status"] == "verified"
    assert after["skill:below"]["review_status"] == "extracted"



def test_overview_reconciles_rejected_and_unclassified_fact_counts(client):
    from sqlalchemy import text
    from careerops.db import engine_for

    doc = upload(client, pdf_with_text("Reconcile Test\nPython SQL"), primary=True).json()["document"]
    now = "2026-12-20T00:00:00+00:00"
    with engine_for().begin() as db:
        db.execute(text("""INSERT INTO candidate_knowledge_facts(owner_id,category,fact_key,value_json,source_document_id,evidence_text,extraction_method,confidence,review_status,created_at,updated_at)
            VALUES('local-development','skill','skill:rejected','{"name":"Old"}',:doc,'Old','deterministic_pdf',0.85,'rejected',:now,:now)"""), {"doc": doc["id"], "now": now})
    ov = client.get("/api/candidate-knowledge").json()["overview"]
    assert ov["rejected_count"] >= 1
    assert ov["unclassified_count"] == 0
    assert ov["fact_count"] == (
        ov["auto_accepted_count"] + ov["manual_confirmed_count"] + ov["pending_confirmation_count"] + ov["unresolved_conflicts"] + ov["rejected_count"] + ov["unclassified_count"]
    )
    assert "accepted and confirmed" not in ov["profile_completeness_basis"].lower()



def test_preferences_update_rejects_updated_at_and_preserves_facts(client):
    doc = upload(client, pdf_with_text("Pref Test\nPython SQL"), primary=True).json()["document"]
    before_facts = client.get("/api/candidate-knowledge").json()["facts"]

    # Sending server-managed updated_at MUST still fail with 422 (strict extra="forbid")
    bad = client.put("/api/candidate-knowledge/preferences", json={
        "minimum_experience": 1.0,
        "updated_at": "2026-12-20T00:00:00+00:00",
    })
    assert bad.status_code == 422
    assert "updated_at" in str(bad.json()).lower()

    # Valid editable payload succeeds and updates server-generated updated_at
    first = client.put("/api/candidate-knowledge/preferences", json={
        "minimum_experience": 1.0,
        "maximum_experience": 3.0,
        "locations": ["Mumbai", "Bengaluru"],
    })
    assert first.status_code == 200
    ts1 = first.json()["updated_at"]
    assert ts1

    second = client.put("/api/candidate-knowledge/preferences", json={
        "minimum_experience": 1.5,
        "maximum_experience": 3.0,
    })
    assert second.status_code == 200
    assert second.json()["minimum_experience"] == 1.5
    assert second.json()["updated_at"] >= ts1

    # Invalid extra field still fails with 422
    extra = client.put("/api/candidate-knowledge/preferences", json={"unknown_field": "x"})
    assert extra.status_code == 422

    # Resume and facts unchanged
    after = client.get("/api/candidate-knowledge").json()
    assert after["documents"][0]["id"] == doc["id"]
    assert len(after["facts"]) == len(before_facts)
