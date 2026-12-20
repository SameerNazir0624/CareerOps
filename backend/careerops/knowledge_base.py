"""Private, bounded PDF parsing and conservative fact extraction."""
from __future__ import annotations

import hashlib
import io
import os
import re
from pathlib import PurePosixPath
from typing import Any

from pypdf import PdfReader

DEFAULT_MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_EXTRACTED_CHARS = 200_000
DEFAULT_ACCEPTANCE_THRESHOLD = float(os.getenv("CAREEROPS_FACT_ACCEPTANCE_THRESHOLD", "0.70"))
HIGH_CONFIDENCE_THRESHOLD = 0.90
DOCUMENT_CATEGORIES = {"resume", "cover_letter", "certification", "academic_record", "project", "portfolio", "assessment", "other"}


class PDFProcessingError(ValueError):
    pass


def max_pdf_bytes() -> int:
    raw = os.getenv("CAREEROPS_MAX_PDF_BYTES", "").strip()
    try:
        configured = int(raw) if raw else DEFAULT_MAX_PDF_BYTES
    except ValueError:
        configured = DEFAULT_MAX_PDF_BYTES
    return min(max(configured, 1024), 20 * 1024 * 1024)


def safe_filename(value: str) -> str:
    name = re.split(r"[\\/]", value.strip())[-1]
    name = re.sub(r"[^\w .()\-\[\]]", "_", name, flags=re.UNICODE).strip(" .")
    if not name or len(name) > 255 or not name.lower().endswith(".pdf"):
        raise PDFProcessingError("Upload a PDF with a valid .pdf filename.")
    return name


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_pdf(data: bytes) -> dict[str, Any]:
    if not data:
        raise PDFProcessingError("The uploaded PDF is empty.")
    if not data.startswith(b"%PDF-"):
        raise PDFProcessingError("The file does not have a valid PDF signature.")
    if len(data) > max_pdf_bytes():
        raise PDFProcessingError("The PDF exceeds the configured upload size limit.")
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise PDFProcessingError("Password-protected PDFs are not supported.")
        page_count = len(reader.pages)
        if page_count > MAX_PDF_PAGES:
            raise PDFProcessingError(f"PDFs are limited to {MAX_PDF_PAGES} pages.")
        chunks: list[str] = []
        total = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            remaining = MAX_EXTRACTED_CHARS - total
            if remaining <= 0:
                break
            text = text[:remaining]
            chunks.append(text)
            total += len(text)
        extracted = "\n".join(chunks).strip()
    except PDFProcessingError:
        raise
    except Exception:
        raise PDFProcessingError("The PDF could not be parsed. Check that it is a valid, readable PDF.") from None
    if not extracted:
        return {"text": "", "page_count": page_count, "status": "scanned_image_only", "quality": 0.0,
                "message": "No text layer was found. Scanned or image-only PDFs are retained but not OCR-processed."}
    words = len(re.findall(r"\b[\w+#.\-]+\b", extracted))
    quality = min(1.0, round(words / max(page_count * 45, 1), 3))
    status = "processed" if quality >= 0.35 else "processed_low_quality"
    message = "" if status == "processed" else "Text was extracted, but coverage is low; review the source before confirming facts."
    return {"text": extracted, "page_count": page_count, "status": status, "quality": quality, "message": message}


_HEADINGS = {
    "employment": re.compile(r"^(experience|employment(?: history)?|work experience|professional experience)$", re.I),
    "education": re.compile(r"^(education|academic background|qualifications)$", re.I),
    "certification": re.compile(r"^(certifications?|licenses?|licences)$", re.I),
    "project": re.compile(r"^(projects?|selected projects|personal projects)$", re.I),
    "achievement": re.compile(r"^(awards?|achievements?|honors?|honours)$", re.I),
    "summary": re.compile(r"^(professional summary|summary|profile|objective|about me)$", re.I),
}
_DATE = r"(?:\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4}\b|\b\d{1,2}[/-]\d{4}\b|\b(?:19|20)\d{2}\b)"
_DATE_RANGE = re.compile(rf"(?P<start>{_DATE})\s*(?:-|–|—|to|through)\s*(?P<end>present|current|now|{_DATE})", re.I)
_SKILLS = (
    "Python", "SQL", "Java", "Scala", "JavaScript", "TypeScript", "AWS", "Azure", "GCP", "Snowflake", "Databricks",
    "Apache Spark", "PySpark", "Kafka", "Airflow", "dbt", "Docker", "Kubernetes", "Terraform", "PostgreSQL", "MySQL",
    "Oracle", "Redshift", "BigQuery", "Hadoop", "Pandas", "Git", "Linux", "Jenkins", "GitHub Actions", "Power BI", "Tableau",
)
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d)(?!\w)")


def fact_acceptance_tier(confidence: float, review_status: str) -> str:
    if review_status == "conflicting":
        return "conflict"
    if review_status == "rejected":
        return "rejected"
    if review_status == "verified":
        return "auto_accepted"
    return "pending_review"


def _key_part(value: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return clean[:120] or "unspecified"


def _fact(category: str, key: str, value: Any, evidence: str, confidence: float = 0.75) -> dict[str, Any]:
    return {"category": category, "fact_key": key[:300], "value": value,
            "evidence_text": evidence.strip()[:1200], "extraction_method": "deterministic_pdf", "confidence": confidence}


def extract_facts(text: str) -> list[dict[str, Any]]:
    """Extract only literal, source-backed facts; never infer or verify candidate claims."""
    lines = [re.sub(r"\s+", " ", line).strip(" \t•*-\u2022") for line in text.splitlines()]
    lines = [line for line in lines if line]
    facts: list[dict[str, Any]] = []
    if lines:
        first = lines[0]
        if len(first) <= 100 and len(first.split()) <= 8 and not _EMAIL.search(first) and not any(h.fullmatch(first) for h in _HEADINGS.values()):
            facts.append(_fact("personal", "personal.name", {"name": first}, first, 0.65))
    for match in _EMAIL.finditer(text):
        facts.append(_fact("contact", "contact.email", {"email": match.group(0)}, match.group(0), 0.99))
        break
    for match in _PHONE.finditer(text):
        candidate = match.group(0).strip()
        if len(re.sub(r"\D", "", candidate)) >= 8:
            facts.append(_fact("contact", "contact.phone", {"phone": candidate}, candidate, 0.75))
            break
    for skill in _SKILLS:
        match = re.search(rf"(?<![\w]){re.escape(skill)}(?![\w])", text, re.I)
        if match:
            facts.append(_fact("skill", f"skill:{_key_part(skill)}", {"name": skill}, text[max(0, match.start()-80):match.end()+80], 0.95))
    years_match = re.search(r"\b(?P<years>\d+(?:\.\d+)?)\s*\+?\s*years?(?:\s+of)?\s+(?:professional\s+)?experience\b", text, re.I)
    if years_match:
        evidence = text[max(0, years_match.start()-60):years_match.end()+60]
        facts.append(_fact("employment", "experience.total_years", {"years": float(years_match.group("years"))}, evidence, 0.78))

    section = None
    section_lines: dict[str, list[tuple[int, str]]] = {name: [] for name in _HEADINGS}
    for index, line in enumerate(lines):
        heading = next((name for name, pattern in _HEADINGS.items() if pattern.fullmatch(line.rstrip(":"))), None)
        if heading:
            section = heading
            continue
        if re.fullmatch(r"[A-Z][A-Z &/]{2,48}", line) and len(line.split()) <= 5:
            section = None
        if section:
            section_lines[section].append((index, line))

    for index, line in section_lines["summary"][:10]:
        parts = [entry for _, entry in section_lines["summary"] if entry and len(entry) > 25]
        summary = " ".join(parts)[:1200]
        if summary:
            facts.append(_fact("summary", "summary.professional", {"text": summary}, summary, 0.8))
        break

    for index, line in section_lines["employment"]:
        date_match = _DATE_RANGE.search(line)
        if not date_match:
            continue
        prev = lines[index-1] if index > 0 else ""
        line_without_date = (line[:date_match.start()] + " " + line[date_match.end():]).strip(" \t|-•()")
        evidence_parts = [prev if not line_without_date else "", line]
        for following in lines[index+1:index+4]:
            if any(pattern.fullmatch(following.rstrip(":")) for pattern in _HEADINGS.values()):
                break
            evidence_parts.append(following)
        evidence = " | ".join(part for part in evidence_parts if part)[:1200]
        candidate_header = line_without_date if re.search(r"(?:\||@|\bat\b)", line_without_date, re.I) else prev
        heading_match = re.match(r"(?P<role>[^|@]{2,100})\s*(?:\||@|\bat\b)\s*(?P<employer>[^|]{2,120})", candidate_header, re.I)
        role = heading_match.group("role").strip() if heading_match else None
        employer = heading_match.group("employer").strip() if heading_match else None
        key = f"employment:{_key_part(employer)}:{_key_part(role)}" if role and employer else f"employment:entry:{_key_part(candidate_header or line)}"
        value = {"employer": employer, "position": role, "start_date": date_match.group("start"),
                 "end_date": date_match.group("end"), "description": " ".join(evidence_parts[2:])[:800]}
        facts.append(_fact("employment", key, value, evidence, 0.85 if role and employer else 0.62))

    for category in ("education", "certification", "project"):
        for _, line in section_lines[category][:30]:
            if len(line) < 4:
                continue
            key = f"{category}:{_key_part(line)}"
            value_key = {"education": "detail", "certification": "name", "project": "name"}[category]
            facts.append(_fact(category, key, {value_key: line}, line, 0.82))

    for _, line in section_lines["achievement"][:20]:
        if re.search(r"\d|%|\baward(?:ed)?\b|\bwon\b", line, re.I):
            facts.append(_fact("achievement", f"achievement:{_key_part(line)}", {"detail": line}, line, 0.72))
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in facts:
        signature = (item["category"], item["fact_key"], repr(item["value"]))
        unique.setdefault(signature, item)
    return list(unique.values())[:100]
