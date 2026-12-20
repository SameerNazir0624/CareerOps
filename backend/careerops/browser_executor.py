"""Real, visible Playwright browser execution engine for employer application portals."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .application_materials import _display, _question_fact_keys

CAPTCHA_SELECTORS = (
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'iframe[src*="challenges.cloudflare.com"]',
    ".g-recaptcha",
    ".h-captcha",
    ".cf-turnstile",
)
LOGIN_MARKERS = ("sign in to apply", "log in to apply", "create an account to apply")
CONFIRMATION_PATTERN = re.compile(
    r"\b(?:thank you for applying|application (?:has been )?(?:received|submitted)|"
    r"we(?:'ve| have) received your application|successfully submitted|confirmation (?:number|id|code))\b",
    re.I,
)
REF_PATTERN = re.compile(r"(?:confirmation|reference|application)\s*(?:id|number|code|#)?\s*[:#]\s*([A-Za-z0-9-]{4,40})", re.I)


def _redact(text: str, secrets_to_mask: list[str]) -> str:
    masked = text
    for item in secrets_to_mask:
        if item and len(item) >= 3:
            masked = masked.replace(item, "[REDACTED]")
    return masked


def _verified_candidate_values(
    profile: dict[str, Any],
    facts: dict[str, dict[str, Any]],
    knowledge_facts: list[dict[str, Any]],
    reviewed_answers: dict[str, str],
) -> tuple[dict[str, Any], list[str]]:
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
    parts = full_name.split() if full_name else []
    first_name = parts[0] if parts else ""
    last_name = " ".join(parts[1:]) if len(parts) > 1 else ""

    email = ""
    phone = ""
    for k, v in verified_kb.items():
        if not email and "email" in k.lower():
            email = str(v.get("email") if isinstance(v, dict) else v).strip()
        if not phone and "phone" in k.lower():
            phone = str(v.get("phone") if isinstance(v, dict) else v).strip()

    location = ""
    if "preferred_locations" in verified_facts:
        locs = verified_facts["preferred_locations"]["value"]
        location = str(locs[0] if isinstance(locs, list) and locs else locs).strip()

    mask = [x for x in (email, phone, full_name) if x]
    return {
        "first_name": first_name,
        "last_name": last_name,
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "location": location,
        "verified_facts": verified_facts,
        "reviewed_answers": reviewed_answers,
    }, mask


def _match_field_value(label: str, name: str, candidate: dict[str, Any]) -> tuple[str | None, str | None]:
    lname = name.lower()
    llabel = label.lower()
    if lname in {"first_name", "preferred_name"} or "first name" in llabel:
        return (candidate["first_name"] or None), "candidate_profile"
    if lname == "last_name" or "last name" in llabel:
        return (candidate["last_name"] or None), "candidate_profile"
    if lname in {"name", "full_name"} or llabel == "full name":
        return (candidate["full_name"] or None), "candidate_profile"
    if "email" in lname or "email" in llabel:
        return (candidate["email"] or None), "verified_knowledge_base"
    if "phone" in lname or "phone" in llabel or "mobile" in llabel:
        return (candidate["phone"] or None), "verified_knowledge_base"
    if "location" in lname or "city" in llabel:
        return (candidate["location"] or None), "verified_candidate_facts"

    for q, ans in candidate["reviewed_answers"].items():
        if q.strip().lower() in llabel or llabel in q.strip().lower():
            if ans and ans.strip():
                return ans.strip(), "reviewed_application_answer"

    keys = _question_fact_keys(label or name)
    vf = candidate["verified_facts"]
    support = [f"{k.replace('_', ' ')}: {_display(vf[k]['value'])}" for k in keys if k in vf]
    if support:
        return "; ".join(support), "verified_candidate_facts"
    return None, None


def execute_browser_application(
    *,
    portal_url: str,
    profile: dict[str, Any],
    facts: dict[str, dict[str, Any]],
    knowledge_facts: list[dict[str, Any]],
    reviewed_answers: dict[str, str],
    resume_doc: dict[str, Any] | None,
    auto_submit: bool = False,
    headless: bool | None = None,
    run_id: str = "run",
) -> dict[str, Any]:
    """Launch a visible Playwright Chrome browser, inspect & fill the real DOM, attach resume, and enforce submission policy."""
    from playwright.sync_api import sync_playwright

    if urlsplit(portal_url).scheme not in {"http", "https"}:
        return {"status": "blocked_invalid_url", "submission_state": "not_submitted", "reason": "Portal URL must be HTTP(S).", "trace": [], "screenshots": []}

    candidate, mask_values = _verified_candidate_values(profile, facts, knowledge_facts, reviewed_answers)
    use_headless = headless if headless is not None else (os.getenv("CAREEROPS_BROWSER_HEADLESS", "false").lower() == "true")
    artifact_dir = Path(tempfile.gettempdir()) / "careerops-browser-runs" / re.sub(r"[^A-Za-z0-9_-]", "_", run_id)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    trace: list[dict[str, Any]] = []
    screenshots: list[str] = []
    temp_resume_path: Path | None = None

    def log_step(step: str, detail: str) -> None:
        trace.append({
            "at": datetime.now(timezone.utc).isoformat(),
            "step": step,
            "detail": _redact(detail, mask_values)[:400],
        })

    def snap(page, name: str) -> None:
        path = artifact_dir / f"{len(screenshots)+1:02d}_{name}.png"
        try:
            page.screenshot(path=str(path), full_page=False)
            screenshots.append(str(path))
        except Exception:
            pass

    if resume_doc and resume_doc.get("content"):
        safe_fname = re.sub(r"[^A-Za-z0-9._-]", "_", str(resume_doc.get("original_filename") or "resume.pdf"))
        temp_resume_path = artifact_dir / safe_fname
        temp_resume_path.write_bytes(bytes(resume_doc["content"]))

    try:
        with sync_playwright() as pw:
            launch_kwargs: dict[str, Any] = {"headless": use_headless, "args": ["--disable-blink-features=AutomationControlled"]}
            chrome_path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
            edge_path = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
            if chrome_path.exists():
                launch_kwargs["executable_path"] = str(chrome_path)
            elif edge_path.exists():
                launch_kwargs["executable_path"] = str(edge_path)

            browser = pw.chromium.launch(**launch_kwargs)
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()
            try:
                response = page.goto(portal_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                http_status = response.status if response else None
                log_step("portal_opened", f"Opened {portal_url} (HTTP {http_status})")
                snap(page, "portal_opened")

                if http_status in {401, 403, 429}:
                    return {
                        "status": "blocked_access_restricted",
                        "submission_state": "not_submitted",
                        "reason": f"Portal returned HTTP {http_status}; CareerOps will not bypass access restrictions.",
                        "http_status": http_status,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                body_text = page.locator("body").inner_text(timeout=5000) if page.locator("body").count() else ""
                lowered = body_text.casefold()
                if any(page.locator(sel).count() > 0 for sel in CAPTCHA_SELECTORS) or "verify you are human" in lowered:
                    log_step("captcha_detected", "Portal presents a CAPTCHA or anti-bot verification gate.")
                    snap(page, "captcha_blocked")
                    return {
                        "status": "blocked_human_verification_required",
                        "submission_state": "not_submitted",
                        "reason": "Portal requires CAPTCHA or anti-bot verification; manual completion required.",
                        "http_status": http_status,
                        "trace": trace,
                        "screenshots": screenshots,
                    }
                if page.locator('input[type="password"]').count() > 0 or any(m in lowered for m in LOGIN_MARKERS):
                    log_step("login_detected", "Portal requires candidate login.")
                    return {
                        "status": "blocked_login_required",
                        "submission_state": "not_submitted",
                        "reason": "Portal requires account login; CareerOps will not bypass login walls.",
                        "http_status": http_status,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                # Scroll to trigger lazy-rendered form sections
                page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
                page.wait_for_timeout(400)
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(400)
                page.evaluate("window.scrollTo(0, 0)")

                # Inspect & fill visible inputs/textareas/selects
                controls = page.locator("input:not([type='hidden']):not([type='submit']):not([type='button']), textarea, select")
                total_controls = min(controls.count(), 60)
                inspected_fields: list[dict[str, Any]] = []
                filled_fields: list[str] = []
                missing_required: list[str] = []
                resume_attached_filename: str | None = None

                for idx in range(total_controls):
                    loc = controls.nth(idx)
                    try:
                        if not loc.is_visible():
                            continue
                        loc.scroll_into_view_if_needed(timeout=2000)
                        tag = loc.evaluate("el => el.tagName.toLowerCase()")
                        itype = (loc.get_attribute("type") or tag).lower()
                        name = loc.get_attribute("name") or loc.get_attribute("id") or f"field_{idx}"
                        aria_label = loc.get_attribute("aria-label") or ""
                        placeholder = loc.get_attribute("placeholder") or ""
                        label_text = loc.evaluate("""el => {
                            if (el.id) {
                                const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                                if (lbl) return lbl.innerText.trim();
                            }
                            const parentLbl = el.closest('label');
                            return parentLbl ? parentLbl.innerText.trim() : '';
                        }""") or aria_label or placeholder or name
                        required = bool(
                            loc.get_attribute("required") is not None
                            or loc.get_attribute("aria-required") == "true"
                            or "*" in label_text
                        )
                    except Exception:
                        continue

                    if itype == "file":
                        if temp_resume_path and temp_resume_path.exists() and ("resume" in label_text.lower() or "cv" in label_text.lower() or "resume" in name.lower() or resume_attached_filename is None):
                            loc.set_input_files(str(temp_resume_path))
                            attached = loc.evaluate("el => el.files && el.files[0] ? el.files[0].name : null")
                            if attached:
                                resume_attached_filename = attached
                                filled_fields.append(name)
                                log_step("resume_attached", f"Attached resume file '{attached}' into input '{name}'.")
                        elif required:
                            missing_required.append(label_text)
                        inspected_fields.append({"name": name, "label": label_text, "type": "file", "required": required, "filled": bool(resume_attached_filename)})
                        continue

                    if itype in {"checkbox", "radio"}:
                        inspected_fields.append({"name": name, "label": label_text, "type": itype, "required": required, "filled": False})
                        continue

                    val, source = _match_field_value(label_text, name, candidate)
                    was_filled = False
                    if val:
                        try:
                            if tag == "select":
                                loc.select_option(label=val)
                            else:
                                loc.fill(val)
                            was_filled = True
                            filled_fields.append(name)
                        except Exception:
                            was_filled = False
                    if required and not was_filled:
                        current_val = ""
                        try:
                            current_val = loc.input_value()
                        except Exception:
                            pass
                        if not current_val.strip():
                            missing_required.append(label_text)
                    inspected_fields.append({"name": name, "label": label_text, "type": itype, "required": required, "filled": was_filled, "source": source})

                log_step("form_filled", f"Inspected {len(inspected_fields)} visible fields; filled {len(filled_fields)}; missing_required={len(missing_required)}.")
                snap(page, "form_filled")

                if not inspected_fields:
                    return {
                        "status": "no_form_fields_found",
                        "submission_state": "not_submitted",
                        "reason": "No visible application form controls were rendered on this page.",
                        "http_status": http_status,
                        "inspected_fields": [],
                        "filled_fields": [],
                        "missing_required_fields": [],
                        "resume_attached_filename": None,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                if missing_required:
                    return {
                        "status": "awaiting_candidate_input",
                        "submission_state": "not_submitted",
                        "reason": "Mandatory form fields are missing verified candidate answers.",
                        "http_status": http_status,
                        "inspected_fields": inspected_fields,
                        "filled_fields": filled_fields,
                        "missing_required_fields": missing_required,
                        "resume_attached_filename": resume_attached_filename,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                if not auto_submit:
                    return {
                        "status": "filled_ready_for_review",
                        "submission_state": "not_submitted",
                        "reason": "All mandatory fields populated; stopped before Submit per review policy.",
                        "http_status": http_status,
                        "inspected_fields": inspected_fields,
                        "filled_fields": filled_fields,
                        "missing_required_fields": [],
                        "resume_attached_filename": resume_attached_filename,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                # Policy allows submission: locate submit button
                submit_btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Submit application'), button:has-text('Submit Application')")
                if submit_btn.count() == 0:
                    return {
                        "status": "submit_button_not_found",
                        "submission_state": "not_submitted",
                        "reason": "Could not locate a Submit button on the rendered page.",
                        "http_status": http_status,
                        "inspected_fields": inspected_fields,
                        "filled_fields": filled_fields,
                        "missing_required_fields": [],
                        "resume_attached_filename": resume_attached_filename,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                submit_btn.first.scroll_into_view_if_needed()
                submit_btn.first.click(timeout=10000)
                page.wait_for_timeout(3000)
                post_text = page.locator("body").inner_text(timeout=5000) if page.locator("body").count() else ""
                snap(page, "post_submit")

                if CONFIRMATION_PATTERN.search(post_text):
                    ref_m = REF_PATTERN.search(post_text)
                    ref_code = ref_m.group(1) if ref_m else None
                    log_step("submission_confirmed", f"Portal confirmation detected (ref={ref_code or 'text_only'}).")
                    return {
                        "status": "submitted_confirmed",
                        "submission_state": "submitted",
                        "confirmation_text": post_text[:500],
                        "confirmation_reference": ref_code,
                        "http_status": http_status,
                        "inspected_fields": inspected_fields,
                        "filled_fields": filled_fields,
                        "missing_required_fields": [],
                        "resume_attached_filename": resume_attached_filename,
                        "trace": trace,
                        "screenshots": screenshots,
                    }

                log_step("submission_uncertain", "Submit was clicked, but no portal confirmation message was detected.")
                return {
                    "status": "uncertain_submission_requires_verification",
                    "submission_state": "uncertain_submission_requires_verification",
                    "reason": "Submit clicked, but confirmation could not be verified. Do not blindly retry.",
                    "http_status": http_status,
                    "inspected_fields": inspected_fields,
                    "filled_fields": filled_fields,
                    "missing_required_fields": [],
                    "resume_attached_filename": resume_attached_filename,
                    "trace": trace,
                    "screenshots": screenshots,
                }
            finally:
                context.close()
                browser.close()
    finally:
        if temp_resume_path and temp_resume_path.exists():
            temp_resume_path.unlink(missing_ok=True)
