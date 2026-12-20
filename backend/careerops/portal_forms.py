"""Read-only portal form inspection and verified-fact prefill mapping (never auto-submits)."""

from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from .application_materials import _display, _question_fact_keys

BLOCK_MARKERS = ("captcha", "verify you are human", "g-recaptcha", "hcaptcha", "cf-turnstile", "access denied")


def _extract_html_form_fields(html_text: str) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tag_match in re.finditer(r"<(input|textarea|select)\b([^>]*)>", html_text, flags=re.I | re.S):
        tag = tag_match.group(1).lower()
        attrs = tag_match.group(2)
        name_m = re.search(r'\bname=["\']([^"\']+)["\']', attrs, flags=re.I)
        if not name_m:
            continue
        name = html.unescape(name_m.group(1)).strip()
        if not name or name.lower() in seen:
            continue
        type_m = re.search(r'\btype=["\']([^"\']+)["\']', attrs, flags=re.I)
        ftype = (type_m.group(1).lower() if type_m else tag)
        if ftype in {"hidden", "submit", "button", "reset", "image"}:
            continue
        if any(tok in name.lower() for tok in ("csrf", "authenticity_token", "captcha", "honeypot")):
            continue
        seen.add(name.lower())
        placeholder_m = re.search(r'\bplaceholder=["\']([^"\']+)["\']', attrs, flags=re.I)
        aria_m = re.search(r'\baria-label=["\']([^"\']+)["\']', attrs, flags=re.I)
        label = html.unescape((aria_m or placeholder_m).group(1)).strip() if (aria_m or placeholder_m) else name.replace("_", " ").title()
        required = bool(re.search(r"\brequired\b", attrs, flags=re.I))
        fields.append({"name": name, "label": label, "type": ftype, "required": required, "options": []})
    return fields[:40]


async def inspect_portal_form(job: dict[str, Any], *, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Inspect a public portal's application form fields without bypassing CAPTCHA, login, or WAF."""
    provider = str(job.get("source_provider") or "").lower()
    board_id = str(job.get("source_board_id") or "").strip()
    external_id = str(job.get("external_id") or "").strip()
    portal_url = str(job.get("application_url") or job.get("posting_url") or "").strip()
    owned = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0),
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": "CareerOps/0.1 (+portal form inspector)", "Accept": "application/json,text/html"},
    )
    try:
        if provider == "greenhouse" and board_id and external_id:
            api_url = f"https://boards-api.greenhouse.io/v1/boards/{board_id}/jobs/{external_id}?questions=true"
            try:
                resp = await http.get(api_url)
            except httpx.HTTPError as exc:
                return {"portal_status": "fetch_failed", "provider": "greenhouse", "portal_url": portal_url,
                        "reason": f"Greenhouse form API request failed ({type(exc).__name__}).", "fields": []}
            if resp.status_code != 200:
                return {"portal_status": "blocked_or_unsupported", "provider": "greenhouse", "portal_url": portal_url,
                        "reason": f"Greenhouse form API returned HTTP {resp.status_code}.", "fields": []}
            payload = resp.json()
            fields: list[dict[str, Any]] = []
            for q in payload.get("questions") or []:
                label = str(q.get("label") or "").strip()
                required = bool(q.get("required"))
                for f in q.get("fields") or []:
                    fname = str(f.get("name") or "").strip()
                    if not fname:
                        continue
                    opts = [str(v.get("label") or v.get("value") or "") for v in (f.get("values") or []) if isinstance(v, dict)]
                    fields.append({
                        "name": fname,
                        "label": label or fname,
                        "type": str(f.get("type") or "input_text"),
                        "required": required,
                        "options": [o for o in opts if o][:25],
                    })
            return {"portal_status": "form_fields_extracted" if fields else "no_fields_exposed",
                    "provider": "greenhouse", "portal_url": portal_url, "schema_source": api_url,
                    "reason": None, "fields": fields}

        if not portal_url or urlsplit(portal_url).scheme != "https":
            return {"portal_status": "blocked_or_unsupported", "provider": provider or "unknown",
                    "portal_url": portal_url, "reason": "No valid HTTPS application portal URL available.", "fields": []}

        target_url = f"{portal_url.rstrip('/')}/apply" if provider == "lever" and not portal_url.rstrip("/").endswith("/apply") else portal_url
        try:
            resp = await http.get(target_url)
        except httpx.HTTPError as exc:
            return {"portal_status": "fetch_failed", "provider": provider or "official_portal", "portal_url": target_url,
                    "reason": f"Portal request failed ({type(exc).__name__}).", "fields": []}

        if resp.status_code in {401, 403, 429} or resp.status_code >= 400:
            return {"portal_status": "blocked_or_unsupported", "provider": provider or "official_portal", "portal_url": target_url,
                    "reason": f"Portal returned HTTP {resp.status_code}; CareerOps will not bypass access controls.", "fields": []}

        body = resp.text[:300_000]
        lowered = body.casefold()
        if any(marker in lowered for marker in BLOCK_MARKERS):
            return {"portal_status": "blocked_or_unsupported", "provider": provider or "official_portal", "portal_url": target_url,
                    "reason": "Portal contains CAPTCHA or anti-bot gate; manual browser completion is required.", "fields": []}

        if provider == "ashby" and "window.__appData" in body:
            m = re.search(r"window\.__appData\s*=\s*(\{.*?\});", body)
            if m:
                try:
                    data = json.loads(m.group(1))
                    sections = ((data.get("posting") or {}).get("applicationForm") or {}).get("sections") or []
                    ashby_fields: list[dict[str, Any]] = []
                    for sec in sections:
                        for entry in sec.get("fields") or []:
                            f = entry.get("field") or entry
                            fname = str(f.get("path") or f.get("id") or "").strip()
                            if fname:
                                ashby_fields.append({
                                    "name": fname,
                                    "label": str(f.get("title") or fname),
                                    "type": str(f.get("type") or "String"),
                                    "required": bool(entry.get("isRequired")),
                                    "options": [],
                                })
                    if ashby_fields:
                        return {"portal_status": "form_fields_extracted", "provider": "ashby",
                                "portal_url": target_url, "reason": None, "fields": ashby_fields}
                except (ValueError, TypeError):
                    pass
            return {"portal_status": "client_rendered_browser_required", "provider": "ashby", "portal_url": target_url,
                    "reason": "Ashby application form is client-rendered; open the portal in a browser to inspect and fill fields.", "fields": []}

        html_fields = _extract_html_form_fields(body)
        if html_fields:
            return {"portal_status": "form_fields_extracted", "provider": provider or "official_portal",
                    "portal_url": target_url, "reason": None, "fields": html_fields}
        return {"portal_status": "client_rendered_browser_required", "provider": provider or "official_portal", "portal_url": target_url,
                "reason": "Portal did not expose static HTML form fields (likely client-rendered or login-gated); complete in browser.", "fields": []}
    finally:
        if owned:
            await http.aclose()


def map_candidate_to_portal_fields(
    fields: list[dict[str, Any]],
    profile: dict[str, Any],
    facts: dict[str, dict[str, Any]],
    knowledge_facts: list[dict[str, Any]],
    primary_doc: dict[str, Any] | None,
) -> dict[str, Any]:
    """Map only verified candidate facts and primary resume to portal fields; never invent values."""
    verified_facts = {
        k: v for k, v in facts.items()
        if v.get("verification_status") == "verified" and v.get("value") not in (None, "", [], {})
    }
    verified_kb: dict[str, Any] = {}
    for row in knowledge_facts:
        if row.get("review_status") == "verified":
            try:
                val = json.loads(row.get("value_json") or "null")
            except (ValueError, TypeError):
                val = row.get("value_json")
            if val not in (None, "", [], {}):
                verified_kb[f"{row.get('category')}:{row.get('fact_key')}"] = val

    full_name = str(profile.get("display_name") or "").strip()
    name_parts = full_name.split() if full_name else []
    first_name = name_parts[0] if name_parts else ""
    last_name = " ".join(name_parts[1:]) if len(name_parts) > 1 else ""

    mapped: list[dict[str, Any]] = []
    missing_required: list[str] = []
    missing_optional: list[str] = []
    resume_attachment = (
        {"document_id": primary_doc["id"], "filename": primary_doc["original_filename"], "file_size": primary_doc["file_size"]}
        if primary_doc else None
    )

    for field in fields:
        fname = field["name"].lower()
        flabel = field["label"].lower()
        ftype = field["type"].lower()
        required = bool(field.get("required"))
        value: Any = None
        source = ""

        if ftype in {"input_file", "file"} or any(k in flabel for k in ("resume", "cv")) or fname in {"resume", "cv"}:
            if resume_attachment:
                value = f"Attach file: {resume_attachment['filename']}"
                source = "primary_candidate_document"
        elif fname in {"first_name", "preferred_name"} or "first name" in flabel:
            if first_name:
                value, source = first_name, "candidate_profile"
        elif fname == "last_name" or "last name" in flabel:
            if last_name:
                value, source = last_name, "candidate_profile"
        elif fname in {"name", "full_name"} or flabel == "full name":
            if full_name:
                value, source = full_name, "candidate_profile"
        elif "email" in fname or "email" in flabel:
            for k, v in verified_kb.items():
                if "email" in k.lower():
                    value, source = str(v), "verified_knowledge_base"
                    break
        elif "phone" in fname or "phone" in flabel:
            for k, v in verified_kb.items():
                if "phone" in k.lower():
                    value, source = str(v), "verified_knowledge_base"
                    break
        elif "location" in fname or "city" in flabel:
            if "preferred_locations" in verified_facts:
                locs = verified_facts["preferred_locations"]["value"]
                value = locs[0] if isinstance(locs, list) and locs else str(locs)
                source = "verified_candidate_facts"
        else:
            keys = _question_fact_keys(field["label"])
            support = [f"{k.replace('_', ' ')}: {_display(verified_facts[k]['value'])}" for k in keys if k in verified_facts]
            if support:
                value = "; ".join(support)
                source = "verified_candidate_facts"

        status = "mapped" if value is not None else "missing_candidate_info"
        if value is None:
            if required:
                missing_required.append(field["label"])
            else:
                missing_optional.append(field["label"])
        mapped.append({
            "name": field["name"],
            "label": field["label"],
            "type": field["type"],
            "required": required,
            "value": value,
            "source": source or None,
            "status": status,
        })

    return {
        "mapped_fields": mapped,
        "missing_required_fields": missing_required,
        "missing_optional_fields": missing_optional,
        "resume_attachment": resume_attachment,
        "ready_for_review": True,
        "submission_policy": "manual_approval_required_never_auto_submit",
    }
