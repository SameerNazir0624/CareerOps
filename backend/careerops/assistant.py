"""Bounded, read-only database context for the authenticated AI assistant."""

from __future__ import annotations

import json
import re

from sqlalchemy import text

from .db import session
from .eligibility import evaluate_job, fact_map

MAX_CONTEXT_CHARS = 18_000
MAX_HISTORY_MESSAGES = 8


def _json_value(raw: str):
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw[:300]


def build_context(question: str | None = None, owner_id: str = "local-development") -> dict:
    """Read a small fixed set of records. No SQL or tables are selected by a model."""
    terms = set(re.findall(r"[a-z]+", (question or "").lower()))
    career_terms = {"career", "role", "roles", "job", "jobs", "match", "matching", "skill", "skills", "experience", "qualification", "qualifications", "project", "projects", "education", "certification", "certifications", "employer", "employers", "location", "locations", "preference", "preferences", "resume", "profile", "achievement", "achievements", "constraint", "constraints", "name", "personal", "contact", "email", "phone"}
    include_knowledge = question is None or bool(terms & career_terms)
    requested_categories = set()
    if question is None or terms & {"career", "role", "roles", "job", "jobs", "match", "matching", "experience", "profile", "resume", "qualification", "qualifications"}:
        requested_categories.update({"summary", "employment", "skill", "education", "certification", "project", "achievement"})
    if terms & {"name", "personal"}:
        requested_categories.add("personal")
    if terms & {"contact", "email", "phone"}:
        requested_categories.add("contact")
    if terms & {"skill", "skills", "technology", "technologies", "tool", "tools"}:
        requested_categories.add("skill")
    if terms & {"project", "projects"}:
        requested_categories.add("project")
    if terms & {"education", "degree", "certification", "certifications"}:
        requested_categories.update({"education", "certification"})
    if terms & {"employment", "employer", "employers", "experience"}:
        requested_categories.update({"employment", "achievement"})
    if not requested_categories and include_knowledge:
        requested_categories.update({"summary", "skill", "employment", "education", "project"})
    with session() as db:
        facts = db.execute(text("""SELECT fact_key,fact_value,source,verification_status,updated_at
            FROM candidate_facts WHERE profile_id=1 AND fact_key IN
            ('target_roles','preferred_locations','years_experience','skills') ORDER BY fact_key LIMIT 10""")).mappings().all()
        jobs = db.execute(text("""SELECT j.id,j.title,c.name AS company,j.location,j.status,j.saved,j.source_kind,j.source_provider,
            substr(j.description,1,900) AS description,m.score,substr(m.explanation,1,500) AS explanation FROM jobs j JOIN companies c ON c.id=j.company_id
            LEFT JOIN job_matches m ON m.job_id=j.id WHERE j.status='open' AND j.dismissed=FALSE
            ORDER BY j.saved DESC,j.posted_at DESC,j.id DESC LIMIT 8""")).mappings().all()
        manual_jobs = db.execute(text("""SELECT -id AS id,title,company,location,'open' AS status,saved,'user_provided' AS source_kind,
            CASE WHEN source_kind='manual_official_url' THEN 'manual_official_url' ELSE 'linkedin_user' END AS source_provider,
            source_url AS posting_url,substr(description,1,900) AS description
            FROM user_submitted_jobs WHERE dismissed=FALSE ORDER BY saved DESC,created_at DESC,id DESC LIMIT 6""")).mappings().all()
        all_facts = db.execute(text("SELECT fact_key,fact_value,source,verification_status,updated_at FROM candidate_facts WHERE profile_id=1")).mappings().all()
        applications = db.execute(text("""SELECT a.id,j.title,c.name AS company,a.status,a.last_activity_at,
            CASE WHEN a.status IN ('interview','offer','rejected') THEN 'candidate reported and unverified' ELSE 'workspace application record' END AS provenance
            FROM applications a JOIN jobs j ON j.id=a.job_id JOIN companies c ON c.id=j.company_id
            ORDER BY a.last_activity_at DESC,a.id DESC LIMIT 15""")).mappings().all()
        workflows = db.execute(text("""SELECT w.id,COALESCE(j.title,u.title) AS title,COALESCE(c.name,u.company) AS company,
            w.status,w.follow_up_at,w.missing_fields,w.updated_at,
            COALESCE((SELECT verification_status FROM workflow_events e WHERE e.workflow_id=w.id ORDER BY e.id DESC LIMIT 1),'workspace workflow record') AS provenance
            FROM application_workflows w LEFT JOIN jobs j ON j.id=w.job_id LEFT JOIN companies c ON c.id=j.company_id
            LEFT JOIN user_submitted_jobs u ON u.id=w.user_job_id ORDER BY w.updated_at DESC,w.id DESC LIMIT 15""")).mappings().all()
        tasks = db.execute(text("""SELECT substr(t.title,1,200) AS title,substr(t.description,1,240) AS description,t.status,t.created_at FROM pending_tasks t
            WHERE t.status='pending' ORDER BY t.created_at DESC,t.id DESC LIMIT 12""")).mappings().all()
        workflow_tasks = db.execute(text("""SELECT task_key,substr(title,1,200) AS title,substr(description,1,240) AS description,status,created_at FROM workflow_tasks
            WHERE status='pending' ORDER BY created_at DESC,id DESC LIMIT 12""")).mappings().all()
        employers = db.execute(text("""SELECT name,integration_status,enabled,last_successful_sync_at,substr(last_sync_error,1,240) AS last_sync_error,registry_group
            FROM employer_registry ORDER BY CASE registry_group WHEN 'target' THEN 0 ELSE 1 END,name LIMIT 15""")).mappings().all()
        knowledge = []
        if include_knowledge and requested_categories:
            categories = sorted(requested_categories)
            binds = {f"cat{index}": category for index, category in enumerate(categories)}
            category_sql = ",".join(f":cat{index}" for index in range(len(categories)))
            knowledge = db.execute(text(f"""SELECT f.id,f.category,f.fact_key,f.value_json,f.evidence_text,f.review_status,f.source_document_id
                FROM candidate_knowledge_facts f WHERE f.owner_id=:owner AND f.category IN ({category_sql})
                AND f.review_status IN ('verified','extracted','conflicting') ORDER BY CASE f.review_status WHEN 'verified' THEN 0 ELSE 1 END,f.updated_at DESC,f.id DESC LIMIT 35"""),
                {"owner": owner_id, **binds}).mappings().all()
        career_preferences = None
        preference_terms = {"career", "role", "roles", "job", "jobs", "match", "matching", "preference", "preferences", "location", "locations", "employer", "employers", "constraint", "constraints", "salary", "industry", "industries"}
        if question is None or terms & preference_terms:
            row = db.execute(text("SELECT preferences_json FROM career_preferences WHERE owner_id=:owner"), {"owner": owner_id}).first()
            if row:
                try:
                    career_preferences = json.loads(row[0])
                except (ValueError, TypeError):
                    career_preferences = {}
            else:
                legacy_preferences = db.execute(text("SELECT target_roles,locations FROM search_preferences WHERE id=1")).first()
                if legacy_preferences:
                    try:
                        career_preferences = {"primary_roles": json.loads(legacy_preferences[0]), "locations": json.loads(legacy_preferences[1]), "source": "existing search preferences"}
                    except (ValueError, TypeError):
                        career_preferences = None

    fact_items = []
    for row in facts:
        value = _json_value(row["fact_value"])
        if isinstance(value, list):
            value = [str(item)[:120] for item in value[:15]]
        elif isinstance(value, str):
            value = value[:180]
        fact_items.append({"fact": row["fact_key"], "value": value, "source": row["source"],
                           "candidate_confirmation": row["verification_status"], "updated_at": row["updated_at"]})
    context = {"source_note": "All included items are records read from CareerOps. Candidate-confirmed profile values remain self-reported and are not independently verified."}
    if question is None:
        include_jobs = include_applications = include_tasks = include_employers = include_profile = True
    else:
        broad = bool(terms & {"overview", "summarize", "summary", "prioritize", "prioritise", "progress"}) or "job search" in question.lower()
        include_profile = bool(terms & {"match", "matching", "fit", "eligibility", "eligible", "profile", "skill", "skills", "experience", "qualification", "qualifications", "preference", "preferences", "project", "projects", "education", "certification", "employment", "resume", "career", "require", "requires", "requirement", "requirements", "unverified", "verified", "missing", "gap", "gaps"})
        include_jobs = broad or bool(terms & {"job", "jobs", "role", "roles", "opening", "openings", "vacancy", "vacancies", "saved"}) or include_profile
        include_applications = broad or bool(terms & {"application", "applications", "applied", "status", "statuses", "interview", "offer", "rejection", "pipeline"})
        include_tasks = broad or bool(terms & {"task", "tasks", "todo", "pending", "followup", "followups", "step", "steps"})
        include_employers = broad or bool(terms & {"employer", "employers", "coverage", "source", "sources", "ats", "integration", "integrations"})
    if include_profile:
        context["candidate_reported_facts"] = fact_items
    if knowledge:
        context["verified_candidate_knowledge"] = [
            {"category": row["category"], "fact": row["fact_key"], "value": _json_value(row["value_json"]),
             "source_document_id": row["source_document_id"], "evidence": row["evidence_text"][:400], "status": "verified"}
            for row in knowledge if row["review_status"] == "verified"]
        context["unverified_extracted_knowledge"] = [
            {"category": row["category"], "fact": row["fact_key"], "value": _json_value(row["value_json"]),
             "source_document_id": row["source_document_id"], "evidence": row["evidence_text"][:400], "status": row["review_status"]}
            for row in knowledge if row["review_status"] in {"extracted", "conflicting"}]
    if career_preferences:
        # Keep optional compensation and personal constraints out unless the question asks about them.
        selected = {key: value for key, value in career_preferences.items()
                    if key not in {"salary_minimum", "salary_maximum", "constraints"} or
                    (key.startswith("salary") and "salary" in terms) or (key == "constraints" and terms & {"constraint", "constraints", "dealbreaker", "dealbreakers"})}
        selected["provenance"] = "candidate's current career preferences; not resume facts"
        context["career_preferences"] = selected
    if include_jobs:
        parsed_facts = fact_map(all_facts)
        combined_jobs = [dict(row) for row in manual_jobs] + [dict(row) for row in jobs]
        job_records = []
        for row in combined_jobs:
            ev = evaluate_job(row, parsed_facts, career_preferences)
            record = {k: v for k, v in row.items() if k != "description"}
            if row.get("description"):
                record["description_excerpt"] = row["description"]
            record["eligibility"] = {
                "status": ev["eligibility"],
                "reasons": ev["reasons"],
                "required_skills": ev["required_skills"],
                "preferred_skills": ev["preferred_skills"],
                "matched_required_skills": ev["matched_required_skills"],
                "matched_preferred_skills": ev["matched_preferred_skills"],
                "missing_requirements": ev["missing_requirements"],
            }
            job_records.append(record)
        context["open_job_records"] = job_records
    if include_applications:
        context["application_records"] = [dict(row) for row in applications]
        context["application_workflows"] = [{**dict(row), "missing_fields": _json_value(row["missing_fields"])} for row in workflows]
    if include_tasks:
        context["pending_tasks"] = [dict(row) for row in tasks]
        context["pending_workflow_tasks"] = [dict(row) for row in workflow_tasks]
    if include_employers:
        context["employer_source_coverage"] = [dict(row) for row in employers]
    encoded = json.dumps(context, ensure_ascii=False, default=str)
    if len(encoded) > MAX_CONTEXT_CHARS:
        for row in context.get("open_job_records", []):
            row.pop("description_excerpt", None)
        for key in ("open_job_records", "employer_source_coverage", "application_records", "application_workflows", "pending_tasks", "pending_workflow_tasks", "candidate_reported_facts"):
            while context.get(key) and len(json.dumps(context, ensure_ascii=False, default=str)) > MAX_CONTEXT_CHARS:
                context[key].pop()
        encoded = json.dumps(context, ensure_ascii=False, default=str)
    return {"data": context, "encoded": encoded}
