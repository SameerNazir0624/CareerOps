"""Source-gated referral drafts; contact facts remain candidate-supplied."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit


def build_referral_draft(job: dict[str, Any], facts: list[dict[str, Any]], contact: dict[str, Any]) -> dict[str, Any]:
    claims = []
    for row in facts:
        if row.get("verification_status") != "verified":
            continue
        if row.get("fact_key") not in {"years_experience", "skills", "professional_summary"}:
            continue
        claims.append({"fact_key": row["fact_key"], "value": row.get("fact_value"), "source": row.get("source", "unknown"), "updated_at": row.get("updated_at", "")})
    if not claims:
        raise ValueError("At least one verified candidate experience, skill, or summary fact is required.")
    source_url = str(contact["source_url"])
    if urlsplit(source_url).scheme != "https" or "linkedin.com" in (urlsplit(source_url).hostname or "").casefold():
        raise ValueError("Referral evidence must be an HTTPS public source outside LinkedIn.")
    display_facts = []
    for claim in claims:
        label = "candidate self-report" if claim["source"] == "candidate_self_report" else str(claim["source"]).replace("_", " ")
        display_facts.append(f"{claim['fact_key'].replace('_', ' ')}: {claim['value']} ({label})")
    name = str(contact["name"]).strip()
    first_name = name.split()[0]
    role = str(contact["role"]).strip()
    team = str(contact.get("team") or "").strip()
    location = str(contact.get("location") or "").strip()
    context = ", ".join(value for value in (role, team, location) if value)
    job_id = job.get("external_id") or "not supplied"
    message = (f"Hi {first_name}, I found your public {context} profile through the source below. "
               f"I’m reviewing the {job.get('title')} role at {job.get('company')} (job ID {job_id}). "
               f"My profile evidence includes {'; '.join(display_facts)}. "
               "If you’re comfortable, could you share any advice about the team or the referral process? No pressure either way.")
    return {
        "message_draft": message,
        "job": {"title": job.get("title"), "company": job.get("company"), "external_id": job.get("external_id"), "official_vacancy_url": job.get("posting_url")},
        "contact": {"name": name, "role": role, "team": team, "location": location,
                    "source_url": source_url, "source_evidence": str(contact["source_evidence"]).strip(),
                    "confidence": float(contact["confidence"]), "verification_status": "candidate_supplied_not_independently_verified"},
        "candidate_evidence": claims,
        "manual_review_required": True,
        "delivery_automation": "disabled",
    }
