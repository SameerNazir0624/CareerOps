"""Conservative, deterministic evidence matching; ambiguous facts remain unknown."""

from __future__ import annotations

import json
import re
from typing import Any


YEARS_PATTERNS = (
    re.compile(r"\b(?:minimum(?: of)?|at least)\s+(\d+(?:\.\d+)?)\s*(?:\+\s*)?(?:years?|yrs?)\b", re.I),
    re.compile(r"\b(\d+(?:\.\d+)?)\s*\+\s*(?:years?|yrs?)\s+(?:of\s+)?experience\b", re.I),
)
REQUIRED_SKILLS_PATTERNS = (
    re.compile(r"\b(?:required skills?|must[- ]have skills?|essential skills?)\s*[:\-]\s*([^.;]{1,240})", re.I),
    re.compile(r"\bmust have\s+([^.;]{1,160})", re.I),
)
AUTH_REQUIREMENT = re.compile(r"(?:must be|need to be|requirement[: ]+).{0,80}(?:authorized|authorised) to work", re.I)


def required_years(job: dict[str, Any]) -> float | None:
    text = f"{job.get('title','')} {job.get('department','')} {job.get('description','')}"
    values = {float(value) for pattern in YEARS_PATTERNS for value in pattern.findall(text)}
    return next(iter(values)) if len(values) == 1 else None


def required_skills(job: dict[str, Any]) -> list[str]:
    text = f"{job.get('title','')} {job.get('description','')}"
    found: list[str] = []
    for pattern in REQUIRED_SKILLS_PATTERNS:
        for match in pattern.findall(text):
            segment = re.split(r"\b(?:preferred|plus|desired|experience)\b", match, flags=re.I)[0]
            for skill in re.split(r",|\s+and\s+|\s*&\s*", segment, flags=re.I):
                clean = skill.strip(" \t:-•*()")
                if 1 < len(clean) < 64 and clean.casefold() not in {x.casefold() for x in found}:
                    found.append(clean)
    return found[:15]


def fact_map(rows) -> dict[str, dict[str, Any]]:
    facts = {}
    for row in rows:
        try:
            value = json.loads(row["fact_value"])
        except (ValueError, TypeError):
            value = row["fact_value"]
        facts[row["fact_key"]] = {"value": value, "source": row["source"], "verification_status": row["verification_status"], "updated_at": row["updated_at"]}
    return facts


def evaluate_job(job: dict[str, Any], facts: dict[str, dict[str, Any]], career_preferences: dict[str, Any] | None = None) -> dict[str, Any]:
    text = f"{job.get('title','')} {job.get('department','')} {job.get('description','')}"
    requirement_values = {float(value) for pattern in YEARS_PATTERNS for value in pattern.findall(text)}
    reasons: list[str] = []
    missing_requirements: list[str] = []
    eligibility = "unknown"
    years_fact = facts.get("years_experience")
    if len(requirement_values) == 1:
        required = next(iter(requirement_values))
        if years_fact and years_fact["verification_status"] == "verified":
            try:
                actual = float(years_fact["value"])
                eligibility = "eligible" if actual >= required else "ineligible"
                reasons.append(f"Explicit minimum: {required:g} years. Candidate reported: {actual:g} years (self-verified).")
            except (ValueError, TypeError):
                reasons.append("Experience requirement found, but the stored candidate value is not numeric.")
        else:
            reasons.append(f"Explicit minimum: {required:g} years. Candidate experience is not verified.")
    elif len(requirement_values) > 1:
        reasons.append("Multiple experience thresholds appear in the posting; manual review is needed.")
    else:
        reasons.append("No explicit minimum experience requirement could be parsed safely.")

    if AUTH_REQUIREMENT.search(text):
        authorization = facts.get("work_authorization")
        reasons.append("The posting mentions work authorization; this rule needs manual review for jurisdiction and sponsorship details.")
        if eligibility == "eligible":
            eligibility = "unknown"
        if authorization is None or authorization["verification_status"] != "verified":
            reasons.append("Candidate work-authorization facts are missing or unverified.")
            missing_requirements.append("work_authorization")

    skills_fact = facts.get("skills")
    verified_skills = skills_fact["value"] if skills_fact and skills_fact["verification_status"] == "verified" else []
    if not isinstance(verified_skills, list):
        verified_skills = []
    haystack = text.casefold()
    overlaps = [skill for skill in verified_skills if isinstance(skill, str) and skill.strip() and skill.casefold() in haystack]
    mandatory_skills = required_skills(job)
    if len(requirement_values) == 1 and (years_fact is None or years_fact["verification_status"] != "verified"):
        missing_requirements.append("years_experience")
    if mandatory_skills:
        if skills_fact is None or skills_fact["verification_status"] != "verified":
            missing_requirements.append("skills")
        elif any(not any(req.casefold() == skill.casefold() for skill in verified_skills if isinstance(skill, str)) for req in mandatory_skills):
            eligibility = "ineligible" if eligibility != "ineligible" else eligibility
            reasons.append("One or more explicitly required skills are not in the verified skills profile.")
    skill_quality = "unknown" if not verified_skills else "matched" if overlaps else "no_verified_overlap"
    configured = any(fact["verification_status"] == "verified" and fact["value"] not in (None, "", [], {}) for fact in facts.values())
    preferences = career_preferences or {}
    role_targets = [str(value) for value in (preferences.get("primary_roles", []) + preferences.get("secondary_roles", [])) if isinstance(value, str)]
    preferred_locations = [str(value) for value in preferences.get("locations", []) if isinstance(value, str)]
    preferred_employers = [str(value) for value in preferences.get("preferred_employers", []) if isinstance(value, str)]
    excluded_roles = [str(value) for value in preferences.get("excluded_roles", []) if isinstance(value, str)]
    arrangement = [str(value).casefold() for value in preferences.get("work_arrangement", []) if isinstance(value, str)]
    role_text = f"{job.get('title','')} {job.get('department','')}".casefold()
    location_text = str(job.get("location", "")).casefold()
    company_text = str(job.get("company", "")).casefold()
    preferences_match = {
        "target_role": ("matched" if any(role.casefold() in role_text for role in role_targets) else "no_preference_match" if role_targets else "not_set"),
        "location": ("matched" if any(location.casefold() in location_text for location in preferred_locations) else "no_preference_match" if preferred_locations else "not_set"),
        "employer": ("matched" if any(company.casefold() in company_text for company in preferred_employers) else "no_preference_match" if preferred_employers else "not_set"),
        "excluded_role": next((role for role in excluded_roles if role.casefold() in role_text), None),
        "work_arrangement": ("matched" if ("remote" in arrangement and "remote" in location_text) or ("hybrid" in arrangement and "hybrid" in location_text) or ("office" in arrangement and any(word in location_text for word in ("on-site", "onsite", "office"))) else "review" if arrangement else "not_set"),
        "skills_to_develop": [skill for skill in preferences.get("skills_to_develop", []) if isinstance(skill, str) and skill.casefold() in text.casefold()][:15],
    }
    return {"eligibility": eligibility, "reasons": reasons, "matched_verified_skills": overlaps,
            "required_years": next(iter(requirement_values)) if len(requirement_values) == 1 else None,
            "required_skills": mandatory_skills, "missing_requirements": missing_requirements,
            "skill_match_quality": skill_quality, "preference_alignment": preferences_match, "profile_required": not configured,
            "match_basis": "verified candidate facts only" if configured else "profile required"}
