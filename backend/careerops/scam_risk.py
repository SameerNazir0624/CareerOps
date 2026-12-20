"""Heuristic scam-risk checks for job postings; never claims guaranteed safety or fraud."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

KNOWN_EMPLOYER_DOMAINS: dict[str, tuple[str, ...]] = {
    "infosys": ("infosys.com",),
    "jpmorgan chase": ("jpmorganchase.com", "jpmorgan.com", "jpmc.fa.oraclecloud.com"),
    "jpmorganchase": ("jpmorganchase.com", "jpmorgan.com", "jpmc.fa.oraclecloud.com"),
    "deloitte": ("deloitte.com",),
    "cognizant": ("cognizant.com",),
    "capgemini": ("capgemini.com",),
    "stripe": ("stripe.com", "greenhouse.io"),
    "replit": ("replit.com", "ashbyhq.com"),
    "whereby": ("whereby.com", "lever.co"),
}

KNOWN_ATS_SUFFIXES = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "oraclecloud.com",
    "icims.com",
    "smartrecruiters.com",
    "taleo.net",
    "avature.net",
    "workable.com",
    "recruitee.com",
    "linkedin.com",
)

SUSPICIOUS_HOST_SUFFIXES = (
    "blogspot.com",
    "wixsite.com",
    "weebly.com",
    "wordpress.com",
    "sites.google.com",
    "bit.ly",
    "tinyurl.com",
    "t.me",
    "wa.me",
)

PAYMENT_PATTERN = re.compile(
    r"\b(?:registration\s+fee|security\s+deposit|training\s+fee|processing\s+fee|refundable\s+deposit|"
    r"pay\s+(?:a\s+)?fee|wire\s+transfer|gift\s+card|cryptocurrency|crypto\s+payment|upfront\s+payment)\b",
    re.I,
)
ID_BANKING_PATTERN = re.compile(
    r"\b(?:aadhaar|aadhar|pan\s+card|passport\s+number|social\s+security|ssn|"
    r"bank\s+account(?:\s+number)?|routing\s+number|ifsc\s+code|credit\s+card|debit\s+card|upi\s+id|kyc\s+documents?)\b",
    re.I,
)
PERSONAL_EMAIL_PATTERN = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?:gmail\.com|yahoo\.com|yahoo\.co\.in|hotmail\.com|outlook\.com|proton\.me|protonmail\.com|rediffmail\.com)\b",
    re.I,
)
MESSAGING_OR_HYPE_PATTERN = re.compile(
    r"\b(?:whatsapp\s+(?:only|hr|me|on)|telegram\s+(?:only|hr|me|on)|no\s+interview\s+required|"
    r"guaranteed\s+(?:job|offer|placement)|instant\s+offer)\b",
    re.I,
)


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith(f".{suffix}")


def _check_url(url: str, company: str, label: str, warnings: list[dict[str, str]]) -> None:
    if not url:
        return
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        warnings.append({
            "code": "insecure_or_invalid_url",
            "severity": "high",
            "message": f"{label} does not use a valid HTTPS URL.",
            "evidence": url[:160],
        })
        return
    if any(_host_matches(host, bad) for bad in SUSPICIOUS_HOST_SUFFIXES):
        warnings.append({
            "code": "suspicious_hosting_or_shortener",
            "severity": "high",
            "message": f"{label} uses a free-hosting, messaging, or URL-shortener domain.",
            "evidence": host,
        })
        return
    expected = KNOWN_EMPLOYER_DOMAINS.get(company.strip().casefold())
    if expected and not (
        any(_host_matches(host, dom) for dom in expected)
        or any(_host_matches(host, ats) for ats in KNOWN_ATS_SUFFIXES)
    ):
        warnings.append({
            "code": "domain_employer_mismatch",
            "severity": "high",
            "message": f"{label} host ({host}) does not match {company}'s known official domain or a recognized ATS.",
            "evidence": f"{company} -> {host}",
        })


def assess_scam_risk(job: dict[str, Any], *, duplicate_suspicious_contact: bool = False) -> dict[str, Any]:
    """Return heuristic scam-risk warnings and evidence for a job posting."""
    warnings: list[dict[str, str]] = []
    company = str(job.get("company") or "").strip()
    description = str(job.get("description") or "")
    title = str(job.get("title") or "")
    combined = f"{title}\n{description}"

    _check_url(str(job.get("posting_url") or ""), company, "Posting URL", warnings)
    if job.get("application_url"):
        _check_url(str(job.get("application_url") or ""), company, "Application URL", warnings)

    if match := PAYMENT_PATTERN.search(combined):
        warnings.append({
            "code": "payment_or_fee_request",
            "severity": "high",
            "message": "Posting mentions payment, deposit, or fee requirements.",
            "evidence": match.group(0),
        })
    if match := ID_BANKING_PATTERN.search(combined):
        warnings.append({
            "code": "sensitive_id_or_banking_request",
            "severity": "high",
            "message": "Posting requests sensitive identity or banking details.",
            "evidence": match.group(0),
        })
    if match := PERSONAL_EMAIL_PATTERN.search(combined):
        warnings.append({
            "code": "personal_email_recruiter",
            "severity": "medium",
            "message": "Posting includes a free personal email address instead of a corporate domain.",
            "evidence": match.group(0),
        })
    if match := MESSAGING_OR_HYPE_PATTERN.search(combined):
        warnings.append({
            "code": "messaging_only_or_guaranteed_offer",
            "severity": "medium",
            "message": "Posting uses messaging-only contact or guaranteed-offer language.",
            "evidence": match.group(0),
        })
    if duplicate_suspicious_contact:
        warnings.append({
            "code": "duplicate_suspicious_contact",
            "severity": "high",
            "message": "Same personal contact or description pattern appears across multiple postings.",
            "evidence": "Repeated contact/description heuristic",
        })

    high_count = sum(1 for w in warnings if w["severity"] == "high")
    med_count = sum(1 for w in warnings if w["severity"] == "medium")
    if high_count >= 1 or med_count >= 2:
        risk_level = "high_risk"
    elif med_count == 1:
        risk_level = "needs_review"
    else:
        risk_level = "low"

    return {
        "risk_level": risk_level,
        "warnings": warnings,
        "disclaimer": "Heuristic risk indicators only; does not guarantee a listing is safe or definitively fraudulent.",
    }
