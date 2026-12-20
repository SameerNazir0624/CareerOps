"""Build conservative application materials from verified candidate facts only."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any


def _value(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return raw
    return raw


def _display(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _claims(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("verification_status") != "verified":
            continue
        value = _value(row.get("fact_value"))
        if value in (None, "", [], {}):
            continue
        key = str(row.get("fact_key") or "")
        output[key] = {"value": value, "source": row.get("source", "unknown"), "updated_at": row.get("updated_at", "")}
    return output


def _question_fact_keys(question: str) -> list[str]:
    text = question.casefold()
    if re.search(r"\b(years?|length of|how long|total experience)\b", text):
        return ["years_experience"]
    if re.search(r"\b(visa|work authori[sz]ation|sponsor(ship)?|right to work)\b", text):
        return ["work_authorization"]
    if re.search(r"\b(degree|education|college|university|graduate|academic)\b", text):
        return ["education"]
    if re.search(r"\b(salary|compensation|pay expectation)\b", text):
        return ["salary_min", "salary_max"]
    if re.search(r"\b(skills?|tools?|technolog(?:y|ies)|programming|cloud platform)\b", text):
        return ["skills"]
    if re.search(r"\b(employer|company|worked|employment|job history|experience|project|achievement|role)\b", text):
        return ["employment_history", "projects", "professional_summary"]
    return []


def build_application_materials(job: dict[str, Any], fact_rows: list[dict[str, Any]], questions: list[str]) -> dict[str, Any]:
    claims = _claims(fact_rows)
    job_text = " ".join(str(job.get(key) or "") for key in ("title", "department", "description")).casefold()
    skills = claims.get("skills", {}).get("value", [])
    if isinstance(skills, str):
        skills = [skills]
    if not isinstance(skills, list):
        skills = []
    matched_skills = [skill for skill in skills if isinstance(skill, str) and skill.casefold() in job_text]
    material_fields = ("professional_summary", "years_experience", "employment_history", "skills", "education", "certifications", "projects", "achievements")
    resume_sections = []
    for key in material_fields:
        claim = claims.get(key)
        if claim is not None:
            value = matched_skills if key == "skills" and matched_skills else claim["value"]
            resume_sections.append({"section": key, "content": value, "source": claim["source"], "fact_updated_at": claim["updated_at"]})
    if "skills" in claims and not matched_skills:
        resume_sections = [section for section in resume_sections if section["section"] != "skills"]
        resume_sections.append({"section": "other_verified_skills_for_review", "content": skills,
                                "source": claims["skills"]["source"], "fact_updated_at": claims["skills"]["updated_at"]})
    answers = []
    for question in questions:
        keys = _question_fact_keys(question)
        support = [{"fact_key": key, **claims[key]} for key in keys if key in claims]
        if support:
            lines = [f"{item['fact_key'].replace('_', ' ')}: {_display(item['value'])}" for item in support]
            answer = "Profile evidence for review: " + "; ".join(lines)
            status = "draft_from_verified_facts"
        else:
            answer = None
            status = "missing_candidate_information"
        answers.append({"question": question, "answer_draft": answer, "status": status, "evidence": support,
                        "missing_information": [] if support else ["No verified candidate fact clearly supports this question."]})
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "job": {"title": job.get("title"), "company": job.get("company"), "external_id": job.get("external_id"),
                "official_vacancy_url": job.get("posting_url"), "description": job.get("description", ""),
                "source_kind": job.get("source_kind"), "retrieved_at": job.get("fetched_at")},
        "resume_draft": {"sections": resume_sections, "source_policy": "Verified profile facts only; edit and format before use."},
        "application_answers": answers,
        "verified_claims_used": list(claims),
        "manual_review_required": True,
        "submission_automation": "disabled",
    }
