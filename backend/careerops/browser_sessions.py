"""Thread-safe, pause/resume Playwright browser session manager for authenticated portals."""

from __future__ import annotations

import os
import queue
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .browser_executor import (
    CAPTCHA_SELECTORS,
    CONFIRMATION_PATTERN,
    LOGIN_MARKERS,
    REF_PATTERN,
    _match_field_value,
    _redact,
    _verified_candidate_values,
)
from .credential_vault import browser_profile_dir, get_authorized_credential, record_session_status

SESSION_TTL_SECONDS = 900  # 15 minutes
SSO_HOST_MARKERS = ("atoz-login.amazon.work", "account.amazon.jobs", "login.", "auth.", "sso.")


class _ManagedBrowserSession:
    def __init__(self, key: tuple[str, int], portal_url: str, headless: bool, run_id: str):
        self.key = key
        self.owner_id = key[0]
        self.portal_url = portal_url
        self.domain = (urlsplit(portal_url).hostname or "default").lower()
        self.headless = headless
        self.run_id = run_id
        self.created_at = time.monotonic()
        self.last_used_at = self.created_at
        self.busy_lock = threading.Lock()
        self.cmd_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.resp_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.closed = False
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def _run_loop(self) -> None:
        from playwright.sync_api import sync_playwright

        artifact_dir = Path(tempfile.gettempdir()) / "careerops-browser-runs" / re.sub(r"[^A-Za-z0-9_-]", "_", self.run_id)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        temp_resume_path: Path | None = None
        screenshots: list[str] = []
        trace: list[dict[str, Any]] = []

        def log_step(step: str, detail: str, mask: list[str]) -> None:
            trace.append({"at": datetime.now(timezone.utc).isoformat(), "step": step, "detail": _redact(detail, mask)[:400]})

        def snap(page, name: str) -> None:
            path = artifact_dir / f"{len(screenshots)+1:02d}_{name}.png"
            try:
                page.screenshot(path=str(path), full_page=False)
                screenshots.append(str(path))
            except Exception:
                pass

        def is_login_page(page) -> bool:
            url_l = page.url.lower()
            if any(m in url_l for m in SSO_HOST_MARKERS) or "/authenticate" in url_l:
                return True
            if page.locator('input[type="password"]').count() > 0:
                return True
            try:
                body_l = page.locator("body").inner_text(timeout=3000).casefold()
                return any(m in body_l for m in LOGIN_MARKERS)
            except Exception:
                return False

        def inspect_and_fill(page, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal temp_resume_path
            candidate, mask = _verified_candidate_values(
                payload["profile"], payload["facts"], payload["knowledge_facts"], payload["reviewed_answers"]
            )
            resume_doc = payload.get("resume_doc")
            if resume_doc and resume_doc.get("content"):
                safe_fname = re.sub(r"[^A-Za-z0-9._-]", "_", str(resume_doc.get("original_filename") or "resume.pdf"))
                temp_resume_path = artifact_dir / safe_fname
                temp_resume_path.write_bytes(bytes(resume_doc["content"]))

            body_text = page.locator("body").inner_text(timeout=5000) if page.locator("body").count() else ""
            lowered = body_text.casefold()
            if any(page.locator(sel).count() > 0 for sel in CAPTCHA_SELECTORS) or "verify you are human" in lowered:
                log_step("captcha_detected", "Portal requires CAPTCHA or anti-bot verification.", mask)
                snap(page, "captcha_blocked")
                return {"status": "blocked_human_verification_required", "submission_state": "not_submitted",
                        "reason": "Portal requires CAPTCHA or anti-bot verification; manual completion required.",
                        "current_url": page.url, "trace": list(trace), "screenshots": list(screenshots)}

            if is_login_page(page):
                # Attempt authorized automated sign-in ONLY if enabled local credentials exist for the exact domain
                def has_security_challenge() -> bool:
                    try:
                        txt = page.locator("body").inner_text(timeout=3000).casefold()
                    except Exception:
                        txt = ""
                    mfa_markers = (
                        "verification code", "one-time password", "enter otp", "two-step",
                        "passkey", "security key", "verify you are human", "approve sign-in",
                        "enter the code", "authenticator app",
                    )
                    return any(page.locator(sel).count() > 0 for sel in CAPTCHA_SELECTORS) or any(m in txt for m in mfa_markers)

                if has_security_challenge():
                    record_session_status(self.owner_id, self.domain, "mfa_required")
                    log_step("security_challenge_detected", "MFA/OTP/passkey/CAPTCHA detected; pausing for user.", mask)
                    snap(page, "mfa_paused")
                    return {"status": "blocked_human_verification_required", "submission_state": "not_submitted",
                            "reason": "MFA/OTP/passkey or CAPTCHA challenge detected. Complete it in the visible browser window, then click Resume.",
                            "current_url": page.url, "trace": list(trace), "screenshots": list(screenshots)}

                cred = get_authorized_credential(self.owner_id, page.url)
                if cred:
                    try:
                        user_inp = page.locator("input[type='email'], input[name*='email' i], input[name*='user' i], input[id*='email' i], input[id*='user' i]")
                        pass_inp = page.locator("input[type='password']")
                        user_vis = user_inp.count() > 0 and user_inp.first.is_visible()
                        pass_vis = pass_inp.count() > 0 and pass_inp.first.is_visible()

                        # Step 1 of two-step login (e.g., atoz-login.amazon.work: #login-email -> Continue)
                        if user_vis and not pass_vis:
                            user_inp.first.fill(cred["username"])
                            next_btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Continue'), button:has-text('Next')")
                            if next_btn.count() > 0:
                                next_btn.first.click(timeout=8000)
                                page.wait_for_timeout(2500)
                                log_step("credential_email_step_submitted", f"Submitted authorized email step for {cred['domain']}", mask)
                            if has_security_challenge():
                                record_session_status(self.owner_id, self.domain, "mfa_required")
                                snap(page, "mfa_paused_step2")
                                return {"status": "blocked_human_verification_required", "submission_state": "not_submitted",
                                        "reason": "MFA/OTP/passkey or CAPTCHA appeared after email step. Complete it manually, then click Resume.",
                                        "current_url": page.url, "trace": list(trace), "screenshots": list(screenshots)}
                            pass_inp = page.locator("input[type='password']")
                            pass_vis = pass_inp.count() > 0 and pass_inp.first.is_visible()
                        elif user_vis:
                            user_inp.first.fill(cred["username"])

                        # Step 2 (or single-step): fill password (never logged) and submit
                        if pass_vis:
                            pass_inp.first.fill(cred["password"])
                            submit_login = page.locator("button[type='submit'], input[type='submit'], button:has-text('Sign in'), button:has-text('Log in'), button:has-text('Continue')")
                            if submit_login.count() > 0:
                                submit_login.first.click(timeout=8000)
                                page.wait_for_timeout(3500)
                                log_step("credential_login_attempted", f"Submitted authorized password step for {cred['domain']}", mask)
                    except Exception:
                        pass
                if is_login_page(page):
                    record_session_status(self.owner_id, self.domain, "mfa_required" if cred else "not_authenticated")
                    log_step("paused_for_login", f"Waiting for user SSO/MFA/login at {page.url}", mask)
                    snap(page, "paused_for_login")
                    return {"status": "paused_for_login", "submission_state": "not_submitted",
                            "reason": "Employer login or MFA/OTP required. Complete verification in the visible browser window, then click Resume.",
                            "current_url": page.url, "trace": list(trace), "screenshots": list(screenshots)}

            record_session_status(self.owner_id, self.domain, "authenticated")
            page.evaluate("window.scrollTo(0, document.body.scrollHeight / 2)")
            page.wait_for_timeout(400)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(400)
            page.evaluate("window.scrollTo(0, 0)")

            # Inspect main document and supported same/ATS iframes
            frames_to_scan = [page.main_frame] + [f for f in page.frames if f != page.main_frame and not any(bad in (f.url or "").lower() for bad in ("recaptcha", "hcaptcha", "challenges.cloudflare"))]
            inspected_fields, filled_fields, missing_required = [], [], []
            resume_attached_filename: str | None = None

            for frame in frames_to_scan:
                controls = frame.locator("input:not([type='hidden']):not([type='submit']):not([type='button']), textarea, select")
                total_controls = min(controls.count(), 60)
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
                        required = bool(loc.get_attribute("required") is not None or loc.get_attribute("aria-required") == "true" or "*" in label_text)
                    except Exception:
                        continue

                    if itype == "file":
                        if temp_resume_path and temp_resume_path.exists() and ("resume" in label_text.lower() or "cv" in label_text.lower() or "resume" in name.lower() or resume_attached_filename is None):
                            loc.set_input_files(str(temp_resume_path))
                            attached = loc.evaluate("el => el.files && el.files[0] ? el.files[0].name : null")
                            if attached:
                                resume_attached_filename = attached
                                filled_fields.append(name)
                                log_step("resume_attached", f"Attached '{attached}' to '{name}'.", mask)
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
                        try:
                            if not loc.input_value().strip():
                                missing_required.append(label_text)
                        except Exception:
                            missing_required.append(label_text)
                    inspected_fields.append({"name": name, "label": label_text, "type": itype, "required": required, "filled": was_filled, "source": source})

            log_step("form_filled", f"Inspected {len(inspected_fields)} fields; filled {len(filled_fields)}; missing_required={len(missing_required)}.", mask)
            snap(page, "form_filled")

            if not inspected_fields:
                return {"status": "no_form_fields_found", "submission_state": "not_submitted",
                        "reason": "No visible application form controls were rendered on this page.",
                        "current_url": page.url, "inspected_fields": [], "filled_fields": [], "missing_required_fields": [],
                        "resume_attached_filename": None, "trace": list(trace), "screenshots": list(screenshots)}

            status = "awaiting_candidate_input" if missing_required else "filled_ready_for_review"
            reason = "Mandatory form fields are missing verified candidate answers." if missing_required else "All mandatory fields populated; stopped before Submit awaiting explicit user approval."
            return {"status": status, "submission_state": "not_submitted", "reason": reason, "current_url": page.url,
                    "inspected_fields": inspected_fields, "filled_fields": filled_fields, "missing_required_fields": missing_required,
                    "resume_attached_filename": resume_attached_filename, "trace": list(trace), "screenshots": list(screenshots)}

        try:
            with sync_playwright() as pw:
                launch_kwargs: dict[str, Any] = {"headless": self.headless, "args": ["--disable-blink-features=AutomationControlled"]}
                chrome_path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
                edge_path = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
                if chrome_path.exists():
                    launch_kwargs["executable_path"] = str(chrome_path)
                elif edge_path.exists():
                    launch_kwargs["executable_path"] = str(edge_path)
                profile_dir = browser_profile_dir(self.owner_id, self.domain)
                context = pw.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    viewport={"width": 1280, "height": 900},
                    **launch_kwargs,
                )
                page = context.pages[0] if context.pages else context.new_page()
                try:
                    while True:
                        cmd = self.cmd_q.get()
                        op = cmd["op"]
                        if op == "close":
                            self.resp_q.put({"status": "closed"})
                            break
                        if op == "start":
                            resp = page.goto(self.portal_url, wait_until="domcontentloaded", timeout=30000)
                            page.wait_for_timeout(2000)
                            log_step("portal_opened", f"Opened {self.portal_url} (HTTP {resp.status if resp else None})", [])
                            if resp and resp.status in {401, 403, 429}:
                                self.resp_q.put({"status": "blocked_access_restricted", "submission_state": "not_submitted",
                                                  "reason": f"Portal returned HTTP {resp.status}.", "http_status": resp.status,
                                                  "trace": list(trace), "screenshots": list(screenshots)})
                                continue
                            # If job detail page has an Apply button and no form controls yet, click Apply
                            if page.locator("form input:not([type='hidden'])").count() == 0:
                                btn = page.locator("#apply-button, a:has-text('Apply now'), button:has-text('Apply now'), a:has-text('Apply'), button:has-text('Apply')")
                                if btn.count() > 0:
                                    try:
                                        btn.first.click(timeout=5000)
                                        page.wait_for_timeout(3000)
                                        log_step("apply_clicked", f"Clicked Apply -> {page.url}", [])
                                    except Exception:
                                        pass
                            self.resp_q.put(inspect_and_fill(page, cmd["payload"]))
                        elif op == "resume":
                            page.wait_for_timeout(1500)
                            log_step("session_resumed", f"Resumed session at {page.url}", [])
                            self.resp_q.put(inspect_and_fill(page, cmd["payload"]))
                        elif op == "submit":
                            submit_btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Submit application'), button:has-text('Submit Application')")
                            if submit_btn.count() == 0:
                                self.resp_q.put({"status": "submit_button_not_found", "submission_state": "not_submitted",
                                                  "reason": "Could not locate Submit button.", "trace": list(trace), "screenshots": list(screenshots)})
                                continue
                            submit_btn.first.scroll_into_view_if_needed()
                            submit_btn.first.click(timeout=10000)
                            page.wait_for_timeout(3000)
                            post_text = page.locator("body").inner_text(timeout=5000) if page.locator("body").count() else ""
                            snap(page, "post_submit")
                            if CONFIRMATION_PATTERN.search(post_text):
                                ref_m = REF_PATTERN.search(post_text)
                                ref_code = ref_m.group(1) if ref_m else None
                                log_step("submission_confirmed", f"Portal confirmation detected (ref={ref_code or 'text_only'}).", [])
                                self.resp_q.put({"status": "submitted_confirmed", "submission_state": "submitted",
                                                  "confirmation_text": post_text[:500], "confirmation_reference": ref_code,
                                                  "trace": list(trace), "screenshots": list(screenshots)})
                            else:
                                log_step("submission_uncertain", "Submit clicked, but confirmation could not be verified.", [])
                                self.resp_q.put({"status": "uncertain_submission_requires_verification",
                                                  "submission_state": "uncertain_submission_requires_verification",
                                                  "reason": "Submit clicked without verified confirmation. Do not blindly retry.",
                                                  "trace": list(trace), "screenshots": list(screenshots)})
                finally:
                    context.close()
        except Exception as exc:
            self.resp_q.put({"status": "browser_error", "submission_state": "not_submitted", "reason": f"{type(exc).__name__}: {exc}",
                              "trace": list(trace), "screenshots": list(screenshots)})
        finally:
            self.closed = True
            if temp_resume_path and temp_resume_path.exists():
                temp_resume_path.unlink(missing_ok=True)


_REGISTRY_LOCK = threading.Lock()
_ACTIVE_SESSIONS: dict[tuple[str, int], _ManagedBrowserSession] = {}


def _prune_expired_locked() -> None:
    now = time.monotonic()
    expired = [k for k, s in _ACTIVE_SESSIONS.items() if s.closed or (now - s.last_used_at) > SESSION_TTL_SECONDS]
    for k in expired:
        sess = _ACTIVE_SESSIONS.pop(k)
        if not sess.closed:
            try:
                sess.cmd_q.put({"op": "close"})
            except Exception:
                pass


def start_browser_session(owner_id: str, workflow_id: int, portal_url: str, payload: dict[str, Any], *, headless: bool | None = None) -> dict[str, Any]:
    use_headless = headless if headless is not None else (os.getenv("CAREEROPS_BROWSER_HEADLESS", "false").lower() == "true")
    key = (owner_id, workflow_id)
    with _REGISTRY_LOCK:
        _prune_expired_locked()
        old = _ACTIVE_SESSIONS.pop(key, None)
        if old and not old.closed:
            old.cmd_q.put({"op": "close"})
        sess = _ManagedBrowserSession(key, portal_url, use_headless, run_id=f"wf_{workflow_id}")
        _ACTIVE_SESSIONS[key] = sess
    with sess.busy_lock:
        sess.last_used_at = time.monotonic()
        sess.cmd_q.put({"op": "start", "payload": payload})
        res = sess.resp_q.get(timeout=60)
    if res.get("status") != "paused_for_login":
        # Keep open only if paused or ready for review/submit
        if res.get("status") not in {"filled_ready_for_review", "awaiting_candidate_input"}:
            close_browser_session(owner_id, workflow_id)
    return res


def resume_browser_session(owner_id: str, workflow_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    key = (owner_id, workflow_id)
    with _REGISTRY_LOCK:
        _prune_expired_locked()
        sess = _ACTIVE_SESSIONS.get(key)
    if not sess or sess.closed:
        return {"status": "session_expired_recovery_required", "submission_state": "not_submitted",
                "reason": "No active paused browser session exists (expired or backend restarted). Restart the browser workflow cleanly."}
    with sess.busy_lock:
        sess.last_used_at = time.monotonic()
        sess.cmd_q.put({"op": "resume", "payload": payload})
        res = sess.resp_q.get(timeout=60)
    return res


def submit_browser_session(owner_id: str, workflow_id: int) -> dict[str, Any]:
    key = (owner_id, workflow_id)
    with _REGISTRY_LOCK:
        _prune_expired_locked()
        sess = _ACTIVE_SESSIONS.get(key)
    if not sess or sess.closed:
        return {"status": "session_expired_recovery_required", "submission_state": "not_submitted",
                "reason": "No active browser session ready for submission. Re-run browser prefill and review before submitting."}
    with sess.busy_lock:
        sess.last_used_at = time.monotonic()
        sess.cmd_q.put({"op": "submit"})
        res = sess.resp_q.get(timeout=60)
    close_browser_session(owner_id, workflow_id)
    return res


def close_browser_session(owner_id: str, workflow_id: int) -> None:
    key = (owner_id, workflow_id)
    with _REGISTRY_LOCK:
        sess = _ACTIVE_SESSIONS.pop(key, None)
    if sess and not sess.closed:
        try:
            sess.cmd_q.put({"op": "close"})
            sess.thread.join(timeout=5.0)
        except Exception:
            pass
