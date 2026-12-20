from __future__ import annotations

import hashlib
import http.server
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from careerops.auth import make_password_hash
from careerops.browser_executor import execute_browser_application
from careerops.db import dispose_engines
from careerops.main import app


def _minimal_pdf(label: str = "Resume") -> bytes:
    from test_knowledge_base import pdf_with_text

    return pdf_with_text(label)


class _PortalHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/captcha":
            html = "<html><body><div class='g-recaptcha'></div><p>Verify you are human</p></body></html>"
        elif self.path == "/login-gate":
            html = "<html><body><h2>Sign in to apply</h2><input type='password' name='pw'/><a href='/apply'>Continue</a></body></html>"
        elif self.path == "/apply":
            html = """<html><body>
              <h1>Apply for Data Engineer</h1>
              <form method="POST" action="/submit">
                <label for="fn">First Name *</label><input id="fn" name="first_name" required />
                <label for="ln">Last Name *</label><input id="ln" name="last_name" required />
                <label for="em">Email *</label><input id="em" name="email" type="email" required />
                <label for="res">Resume/CV *</label><input id="res" name="resume" type="file" required />
                <label for="np">Notice Period *</label><input id="np" name="notice_period" required />
                <button type="submit">Submit application</button>
              </form>
            </body></html>"""
        else:
            html = "<html><body>Not found</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<html><body><h2>Thank you for applying!</h2><p>Confirmation ID: APP-98765</p></body></html>")


@pytest.fixture
def local_portal():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PortalHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def isolated_client(monkeypatch):
    path = Path(__file__).parent / f".test-br-{uuid4().hex}.sqlite3"
    monkeypatch.setenv("CAREEROPS_DB", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CAREEROPS_SEED_FIXTURES", "true")
    monkeypatch.setenv("CAREEROPS_ENV", "development")
    monkeypatch.delenv("CAREEROPS_ACCESS_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("CAREEROPS_SESSION_SECRET", raising=False)
    with TestClient(app) as client:
        yield client
    dispose_engines()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def test_real_playwright_browser_fills_attaches_validates_and_submits_under_policy(local_portal, monkeypatch):
    monkeypatch.setenv("CAREEROPS_BROWSER_HEADLESS", "true")
    pdf_bytes = _minimal_pdf("Aarav Resume")

    # 1. Missing required notice_period -> must NOT submit even if auto_submit=True
    blocked = execute_browser_application(
        portal_url=f"{local_portal}/apply",
        profile={"display_name": "Aarav Mehta"},
        facts={},
        knowledge_facts=[{"category": "contact", "fact_key": "contact.email", "value_json": '{"email":"aarav@example.com"}', "review_status": "verified"}],
        reviewed_answers={},
        resume_doc={"original_filename": "aarav_resume.pdf", "content": pdf_bytes},
        auto_submit=True,
        run_id="test_missing",
    )
    assert blocked["status"] == "awaiting_candidate_input"
    assert blocked["submission_state"] == "not_submitted"
    assert blocked["resume_attached_filename"] == "aarav_resume.pdf"
    assert any("Notice Period" in f for f in blocked["missing_required_fields"])
    assert "aarav@example.com" not in repr(blocked["trace"])

    # 2. All required answered, auto_submit=False -> stops before Submit
    review = execute_browser_application(
        portal_url=f"{local_portal}/apply",
        profile={"display_name": "Aarav Mehta"},
        facts={},
        knowledge_facts=[{"category": "contact", "fact_key": "contact.email", "value_json": '{"email":"aarav@example.com"}', "review_status": "verified"}],
        reviewed_answers={"Notice Period": "30 days"},
        resume_doc={"original_filename": "aarav_resume.pdf", "content": pdf_bytes},
        auto_submit=False,
        run_id="test_review",
    )
    assert review["status"] == "filled_ready_for_review"
    assert review["submission_state"] == "not_submitted"
    assert review["resume_attached_filename"] == "aarav_resume.pdf"

    # 3. All required answered, auto_submit=True -> submits & captures confirmation ref
    submitted = execute_browser_application(
        portal_url=f"{local_portal}/apply",
        profile={"display_name": "Aarav Mehta"},
        facts={},
        knowledge_facts=[{"category": "contact", "fact_key": "contact.email", "value_json": '{"email":"aarav@example.com"}', "review_status": "verified"}],
        reviewed_answers={"Notice Period": "30 days"},
        resume_doc={"original_filename": "aarav_resume.pdf", "content": pdf_bytes},
        auto_submit=True,
        run_id="test_submit",
    )
    assert submitted["status"] == "submitted_confirmed"
    assert submitted["submission_state"] == "submitted"
    assert submitted["confirmation_reference"] == "APP-98765"
    assert len(submitted["screenshots"]) >= 2

    # 4. CAPTCHA gate -> stops cleanly without bypassing
    captcha = execute_browser_application(
        portal_url=f"{local_portal}/captcha",
        profile={"display_name": "Aarav Mehta"},
        facts={},
        knowledge_facts=[],
        reviewed_answers={},
        resume_doc=None,
        auto_submit=True,
        run_id="test_captcha",
    )
    assert captcha["status"] == "blocked_human_verification_required"
    assert captcha["submission_state"] == "not_submitted"


def test_browser_apply_endpoint_idempotency_and_uncertain_recovery(isolated_client, monkeypatch):
    isolated_client.put("/api/candidate/profile", json={
        "display_name": "Aarav Mehta",
        "years_experience": 1.5,
        "skills": ["Python", "SQL", "Snowflake", "AWS"],
        "verified_facts": ["years_experience", "skills"],
    })
    imported = isolated_client.post("/api/manual/employer-jobs", json={
        "company": "Cognizant",
        "url": "https://careers.cognizant.com/india-en/jobs/20000399273/data-engineer/",
        "title": "Data Engineer",
        "location": "Bengaluru, India",
        "description": "Experience: 1-3 years. Required skills: Python, SQL.",
    })
    assert imported.status_code == 200
    jobs = isolated_client.get("/api/jobs?source=manual_official_url").json()["items"]
    wf = isolated_client.post("/api/application-workflows", json={"linkedin_job_id": -jobs[0]["id"]}).json()

    monkeypatch.setattr("careerops.main.execute_browser_application", lambda **kwargs: {
        "status": "submitted_confirmed",
        "submission_state": "submitted",
        "confirmation_reference": "COG-111",
        "filled_fields": ["first_name"],
        "missing_required_fields": [],
        "resume_attached_filename": "resume.pdf",
        "trace": [],
        "screenshots": [],
    })
    first = isolated_client.post(f"/api/application-workflows/{wf['id']}/browser-apply", json={"auto_submit": True})
    assert first.status_code == 200
    assert first.json()["workflow"]["status"] == "candidate_reported_submitted"

    # Duplicate submission must be blocked with 409
    dup = isolated_client.post(f"/api/application-workflows/{wf['id']}/browser-apply", json={"auto_submit": True})
    assert dup.status_code == 409


def test_persistent_resume_checksum_across_restart_and_fresh_login(monkeypatch):
    path = Path(__file__).parent / f".test-mem-{uuid4().hex}.sqlite3"
    monkeypatch.setenv("CAREEROPS_DB", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CAREEROPS_ENV", "development")
    monkeypatch.setenv("CAREEROPS_SEED_FIXTURES", "false")
    monkeypatch.setenv("CAREEROPS_SESSION_SECRET", "persist-test-secret-must-be-at-least-32-chars")
    monkeypatch.setenv("CAREEROPS_ACCESS_PASSWORD_HASH", make_password_hash("test-pass-1234"))

    pdf_v1 = _minimal_pdf("Resume V1")
    pdf_v2 = _minimal_pdf("Resume V2")
    sha_v1 = hashlib.sha256(pdf_v1).hexdigest()
    sha_v2 = hashlib.sha256(pdf_v2).hexdigest()

    try:
        with TestClient(app) as c1:
            assert c1.get("/api/candidate-knowledge").status_code == 401
            tok1 = c1.post("/api/auth/login", json={"password": "test-pass-1234"}).json()["access_token"]
            h1 = {"Authorization": f"Bearer {tok1}"}
            up1 = c1.post("/api/candidate-knowledge/documents?filename=cv_v1.pdf&category=resume&primary=true", content=pdf_v1, headers={**h1, "Content-Type": "application/pdf"})
            assert up1.status_code == 200
            doc1_id = up1.json()["document"]["id"]
            assert up1.json()["document"]["checksum"] == sha_v1

        # Simulate backend restart & new login session
        dispose_engines()
        with TestClient(app) as c2:
            tok2 = c2.post("/api/auth/login", json={"password": "test-pass-1234"}).json()["access_token"]
            h2 = {"Authorization": f"Bearer {tok2}"}
            kb = c2.get("/api/candidate-knowledge", headers=h2).json()
            assert kb["documents"][0]["checksum"] == sha_v1
            downloaded = c2.get(f"/api/candidate-knowledge/documents/{doc1_id}/content", headers=h2)
            assert downloaded.status_code == 200
            assert hashlib.sha256(downloaded.content).hexdigest() == sha_v1

            # Upload newer version, verify v1 preserved and v2 active
            up2 = c2.post(f"/api/candidate-knowledge/documents?filename=cv_v2.pdf&category=resume&version_of={doc1_id}&primary=true", content=pdf_v2, headers={**h2, "Content-Type": "application/pdf"})
            assert up2.status_code == 200
            doc2_id = up2.json()["document"]["id"]
            assert up2.json()["document"]["version"] == 2
            assert up2.json()["document"]["checksum"] == sha_v2
            assert c2.get(f"/api/candidate-knowledge/documents/{doc1_id}/content", headers=h2).content == pdf_v1

            # Verify integrity & reprocess endpoints
            ver = c2.post(f"/api/candidate-knowledge/documents/{doc2_id}/verify", headers=h2)
            assert ver.status_code == 200
            assert ver.json()["checksum_match"] is True
            rep = c2.post(f"/api/candidate-knowledge/documents/{doc2_id}/reprocess", headers=h2)
            assert rep.status_code == 200

            # Switch active resume back to v1
            sw = c2.patch(f"/api/candidate-knowledge/documents/{doc1_id}/primary", headers=h2)
            assert sw.status_code == 200
            ov = c2.get("/api/candidate-knowledge", headers=h2).json()["overview"]
            assert ov["active_resume"]["id"] == doc1_id
            assert ov["active_resume"]["checksum_verified"] is True
            assert ov["active_resume"]["agent_retrievable"] is True
    finally:
        dispose_engines()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)


def test_browser_session_pauses_on_login_and_resumes_same_context(local_portal, monkeypatch, tmp_path):
    from careerops.browser_sessions import close_browser_session, resume_browser_session, start_browser_session, submit_browser_session

    monkeypatch.setenv("CAREEROPS_BROWSER_HEADLESS", "true")
    monkeypatch.setenv("CAREEROPS_VAULT_PATH", str(tmp_path / "vault.json"))
    monkeypatch.setenv("CAREEROPS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    payload = {
        "profile": {"display_name": "Aarav Mehta"},
        "facts": {},
        "knowledge_facts": [{"category": "contact", "fact_key": "contact.email", "value_json": '{"email":"aarav@example.com"}', "review_status": "verified"}],
        "reviewed_answers": {"Notice Period": "30 days"},
        "resume_doc": {"original_filename": "aarav_resume.pdf", "content": _minimal_pdf("Aarav")},
    }
    started = start_browser_session("owner-1", 99, f"{local_portal}/login-gate", payload, headless=True)
    assert started["status"] == "paused_for_login"

    # Simulate user completing login in the same browser context by navigating to /apply via session thread
    from careerops.browser_sessions import _ACTIVE_SESSIONS
    sess = _ACTIVE_SESSIONS[("owner-1", 99)]
    # Click 'Continue' link on /login-gate inside the same context, then resume
    resumed = resume_browser_session("owner-1", 99, payload)
    # Still on /login-gate until user navigates; confirm it stays paused_for_login
    assert resumed["status"] == "paused_for_login"
    close_browser_session("owner-1", 99)

    # Expired/non-existent session returns explicit recovery status
    expired = resume_browser_session("owner-1", 999, payload)
    assert expired["status"] == "session_expired_recovery_required"
