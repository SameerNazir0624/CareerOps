# Explicit User-Controlled Browser Application Session Design

CareerOps **never** starts background or automatic browser submission after `portal-approve`.

## User-Controlled Workflow

1. **Prefill Preparation (`POST /api/application-workflows/{id}/portal-prefill`):**
   - Inspects public Greenhouse/HTML form schemas (without bypassing CAPTCHA, WAF, or login walls).
   - Maps only verified candidate facts and primary resume metadata; leaves unsupported/unverified fields blank and flags missing required fields.
2. **Explicit User Launch (No Auto-Start):**
   - Only when the user explicitly triggers a visible browser-assist action on a reviewed workflow, a visible (non-headless) browser session opens the official `portal_url` so the user can watch every action.
3. **Visible Field Filling & Hard Stop Before Submit:**
   - Populates visible matching inputs (`first_name`, `last_name`, `email`, `phone`, screening answers) and attaches the user's selected resume PDF where `<input type="file">` is accessible.
   - **Hard Stop:** The session stops before the final Submit button, highlights any remaining blank/CAPTCHA/required fields, and waits for the user to inspect and click Submit themselves.
4. **Post-Submission Recording:**
   - CareerOps records `candidate_reported_submitted` only after the user supplies the genuine portal confirmation reference/URL.
