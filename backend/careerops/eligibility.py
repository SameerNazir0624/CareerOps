"""Conservative, deterministic job eligibility and evidence matching."""

from __future__ import annotations

import json
import re
from typing import Any

# Only explicit experience language is treated as a hard requirement. Titles such
# as Senior/Associate are intentionally not interpreted as years.
_NUMBER = r"(\d+(?:\.\d+)?)"
MINIMUM_PATTERNS = (
    re.compile(rf"\b(?:minimum(?: of)?|at least|requires?)\s+{_NUMBER}\s*(?:\+\s*)?(?:years?|yrs?)\b", re.I),
    re.compile(rf"\b{_NUMBER}\s*\+\s*(?:years?|yrs?)\s+(?:of\s+)?(?:[A-Za-z-]+\s+){{0,3}}experience\b", re.I),
)
RANGE_PATTERNS = (
    re.compile(rf"\b{_NUMBER}\s*(?:-|–|to)\s*{_NUMBER}\s*(?:years?|yrs?)(?:\s+of)?\s+experience\b", re.I),
    re.compile(rf"\b{_NUMBER}\s*(?:-|–|to)\s*{_NUMBER}\s*(?:years?|yrs?)\b", re.I),
)
REQUIRED_SKILLS_PATTERNS = (
    re.compile(r"\b(?:required skills?|must[- ]have skills?|essential skills?)\s*[:\-]\s*((?:[^.;\n]|\.(?=\S)){1,240})", re.I),
    re.compile(r"\bmust have\s+((?:[^.;\n]|\.(?=\S)){1,160})", re.I),
    re.compile(r"\b([A-Za-z0-9+#-]{2,60}(?:\.[A-Za-z0-9+#-]+)*)\s+(?:(?:is|are) )?required\b", re.I),
)
PREFERRED_SKILLS_PATTERN = re.compile(r"\b(?:preferred|nice[- ]to[- ]have|desired)(?:\s+skills?)?\s*[:\-]?\s*((?:[^.;\n]|\.(?=\S)){1,200})|\b([A-Za-z0-9+#-]+(?:\.[A-Za-z0-9+#-]+)*)\s+(?:is\s+)?preferred\b", re.I)
AUTH_REQUIREMENT = re.compile(r"(?:must be|need to be|requirement[: ]+).{0,80}(?:authorized|authorised) to work", re.I)


def _job_text(job: dict[str, Any]) -> str:
    return " ".join(str(job.get(key) or "") for key in ("title", "department", "description"))


def experience_requirement(job: dict[str, Any]) -> tuple[float | None, float | None, str | None, bool]:
    text = str(job.get("description") or "")
    ranges = {(float(low), float(high)) for pattern in RANGE_PATTERNS for low, high in pattern.findall(text)}
    if len(ranges) == 1:
        low, high = next(iter(ranges))
        match = next((m for pattern in RANGE_PATTERNS if (m := pattern.search(text))), None)
        return low, high, match.group(0) if match else None, False
    mins = {float(value) for pattern in MINIMUM_PATTERNS for value in pattern.findall(text)}
    if ranges or len(mins) > 1:
        return None, None, None, True
    if mins:
        low = next(iter(mins))
        match = next((m for pattern in MINIMUM_PATTERNS if (m := pattern.search(text))), None)
        return low, None, match.group(0) if match else None, False
    return None, None, None, False


def required_years(job: dict[str, Any]) -> float | None:
    low, high, _, ambiguous = experience_requirement(job)
    return low if not ambiguous and high is None else None


def _skills_from_pattern(text: str, pattern: re.Pattern[str]) -> list[str]:
    found: list[str] = []
    for match in pattern.findall(text):
        segment = re.split(r"\b(?:preferred|plus|desired|experience)\b", match, flags=re.I)[0]
        for item in re.split(r",|\s+and\s+|\s*&\s*|/", segment, flags=re.I):
            clean = item.strip(" \t:-•*().;")
            if 1 < len(clean) < 64 and clean.casefold() not in {x.casefold() for x in found}:
                found.append(clean)
    return found[:15]


def required_skills(job: dict[str, Any]) -> list[str]:
    # Requirement keywords apply to the job description. Including the title
    # here can accidentally turn "Data Engineer" into a required skill when a
    # later description sentence contains the word "required".
    text = str(job.get("description") or "")
    found: list[str] = []
    for pattern in REQUIRED_SKILLS_PATTERNS:
        for skill in _skills_from_pattern(text, pattern):
            if skill.casefold() not in {item.casefold() for item in found}:
                found.append(skill)
    return found[:15]


def preferred_skills(job: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for match in PREFERRED_SKILLS_PATTERN.finditer(str(job.get("description") or "")):
        value = match.group(1) or match.group(2) or ""
        for skill in re.split(r",|\s+and\s+|\s*&\s*|/", value, flags=re.I):
            clean = skill.strip(" \t:-•*().;")
            if 1 < len(clean) < 64 and clean.casefold() not in {item.casefold() for item in found}:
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


MAX_ALLOWED_MIN_EXPERIENCE = 3.0
EXCLUDED_EMPLOYERS = ("capgemini",)


def evaluate_job(job: dict[str, Any], facts: dict[str, dict[str, Any]], career_preferences: dict[str, Any] | None = None) -> dict[str, Any]:
    text = _job_text(job)
    reasons: list[str] = []
    evidence: list[dict[str, str]] = []
    missing: list[str] = []
    failed: list[str] = []
    unknown_hard = False
    experience_gap_warning: str | None = None
    experience_gap_years: float | None = None
    if any(ex in str(job.get("company", "")).casefold() for ex in EXCLUDED_EMPLOYERS):
        failed.append("excluded_employer")
        reasons.append("Excluded by candidate policy: Capgemini is permanently excluded.")
    low, high, exp_evidence, ambiguous_exp = experience_requirement(job)
    years_fact = facts.get("years_experience")
    if ambiguous_exp:
        reasons.append("The posting contains conflicting or ambiguous experience thresholds; manual review is needed.")
        unknown_hard = True
    elif low is None:
        reasons.append("No explicit minimum experience requirement could be parsed safely.")
    elif exp_evidence:
        evidence.append({"requirement": "experience", "text": exp_evidence, "source": "job description"})
        if years_fact and years_fact.get("verification_status") == "verified":
            try:
                actual = float(years_fact["value"])
                label = "candidate self-report marked verified" if years_fact.get("source") == "candidate_self_report" else "verified candidate fact"
                # The upper end of a stated range is descriptive, not an
                # automatic disqualifier for a more experienced candidate.
                meets = actual >= low
                requirement = f"Explicit minimum: {low:g} years" + (f" (stated range up to {high:g} years)" if high is not None else "")
                reasons.append(f"{requirement}. Candidate has {actual:g} years ({label}).")
                if not meets:
                    experience_gap_years = round(low - actual, 2)
                    if low <= MAX_ALLOWED_MIN_EXPERIENCE:
                        experience_gap_warning = (
                            f"Experience gap warning: below stated minimum by {experience_gap_years:g} year(s) "
                            f"(role states {low:g} years minimum; candidate has {actual:g} years). "
                            "Allowed for review/preparation under the <=3-year minimum policy."
                        )
                        reasons.append(experience_gap_warning)
                        unknown_hard = True
                    else:
                        experience_gap_warning = (
                            f"Excluded by experience policy: minimum {low:g} years exceeds the 3-year allowed ceiling "
                            f"(candidate has {actual:g} years; gap of {experience_gap_years:g} year(s))."
                        )
                        reasons.append(experience_gap_warning)
                        failed.append("years_experience")
            except (ValueError, TypeError):
                reasons.append("Experience requirement found, but the stored candidate value is not numeric.")
                missing.append("years_experience")
                unknown_hard = True
        else:
            requirement = f"Explicit minimum: {low:g} years" + (f" (stated range up to {high:g} years)" if high is not None else "")
            reasons.append(f"{requirement}. Verified candidate experience is missing.")
            missing.append("years_experience")
            unknown_hard = True

    mandatory = required_skills(job)
    preferred = preferred_skills(job)
    skills_fact = facts.get("skills")
    verified_skills = skills_fact.get("value", []) if skills_fact and skills_fact.get("verification_status") == "verified" else []
    if not isinstance(verified_skills, list):
        verified_skills = []
    skill_names = [s for s in verified_skills if isinstance(s, str)]
    matched_required = [req for req in mandatory if any(req.casefold() == s.casefold() for s in skill_names)]
    missing_skills = [req for req in mandatory if req not in matched_required]
    matched_preferred = [req for req in preferred if any(req.casefold() == s.casefold() for s in skill_names)]
    if mandatory:
        for skill in mandatory:
            evidence.append({"requirement": "mandatory skill", "text": skill, "source": "job description"})
        if not skills_fact or skills_fact.get("verification_status") != "verified":
            reasons.append("Mandatory skills are listed, but verified candidate skills are missing.")
            missing.append("skills")
            unknown_hard = True
        elif missing_skills:
            reasons.append("Verified candidate skills do not include all explicitly mandatory skills: " + ", ".join(missing_skills) + ".")
            failed.append("skills")
        else:
            reasons.append("All explicitly mandatory skills match the verified candidate skills.")
    if preferred:
        evidence.extend({"requirement": "preferred skill", "text": skill, "source": "job description"} for skill in preferred)
        reasons.append("Preferred skills matched: " + (", ".join(matched_preferred) if matched_preferred else "none recorded") + ". Missing preferred skills do not fail eligibility.")

    if AUTH_REQUIREMENT.search(text):
        snippet = AUTH_REQUIREMENT.search(text).group(0)
        evidence.append({"requirement": "work authorization", "text": snippet, "source": "job description"})
        auth = facts.get("work_authorization")
        reasons.append("The posting mentions work authorization; jurisdiction and sponsorship details need manual review.")
        if not auth or auth.get("verification_status") != "verified":
            missing.append("work_authorization")
            unknown_hard = True

    has_hard_requirement = low is not None or ambiguous_exp or bool(mandatory) or bool(AUTH_REQUIREMENT.search(text))
    eligibility = "ineligible" if failed else "unknown" if ambiguous_exp or not has_hard_requirement else "potentially_eligible" if unknown_hard else "eligible"
    preferences = career_preferences or {}
    role_targets = [str(value) for value in (preferences.get("primary_roles", []) + preferences.get("secondary_roles", [])) if isinstance(value, str)]
    preferred_locations = [str(value) for value in preferences.get("locations", []) if isinstance(value, str)]
    preferred_employers = [str(value) for value in preferences.get("preferred_employers", []) if isinstance(value, str)]
    excluded_roles = [str(value) for value in preferences.get("excluded_roles", []) if isinstance(value, str)]
    arrangement = [str(value).casefold() for value in preferences.get("work_arrangement", []) if isinstance(value, str)]
    role_text = f"{job.get('title','')} {job.get('department','')}".casefold()
    location_text = str(job.get("location", "")).casefold()
    company_text = str(job.get("company", "")).casefold()
    configured = any(fact.get("verification_status") == "verified" and fact.get("value") not in (None, "", [], {}) for fact in facts.values())
    overlaps = [s for s in skill_names if s.casefold() in text.casefold()]
    preference_alignment = {
        "target_role": "matched" if any(role.casefold() in role_text for role in role_targets) else "no_preference_match" if role_targets else "not_set",
        "location": "matched" if any(loc.casefold() in location_text for loc in preferred_locations) else "no_preference_match" if preferred_locations else "not_set",
        "employer": "matched" if any(company.casefold() in company_text for company in preferred_employers) else "no_preference_match" if preferred_employers else "not_set",
        "excluded_role": next((role for role in excluded_roles if role.casefold() in role_text), None),
        "work_arrangement": "matched" if any((x == "remote" and "remote" in location_text) or (x == "hybrid" and "hybrid" in location_text) or (x == "office" and any(y in location_text for y in ("on-site", "onsite", "office"))) for x in arrangement) else "review" if arrangement else "not_set",
        "skills_to_develop": [skill for skill in preferences.get("skills_to_develop", []) if isinstance(skill, str) and skill.casefold() in text.casefold()][:15],
    }
    if not reasons:
        reasons.append("No explicit hard requirements were found in the supplied job description.")
    return {"eligibility": eligibility, "reasons": reasons, "evidence": evidence, "matched_verified_skills": overlaps,
            "required_years": low if not ambiguous_exp else None, "required_experience_max": high,
            "experience_gap_years": experience_gap_years, "experience_gap_warning": experience_gap_warning,
            "required_skills": mandatory, "preferred_skills": preferred, "matched_required_skills": matched_required,
            "matched_preferred_skills": matched_preferred, "missing_requirements": list(dict.fromkeys(missing)),
            "skill_match_quality": "unknown" if not skill_names else "matched" if overlaps else "no_verified_overlap",
            "preference_alignment": preference_alignment, "profile_required": not configured,
            "match_basis": "verified candidate facts only" if configured else "profile required"}
