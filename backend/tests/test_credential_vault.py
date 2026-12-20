from __future__ import annotations

import http.server
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from careerops.auth import issue_session, make_password_hash
from careerops.credential_vault import get_authorized_credential, upsert_credential
from careerops.db import dispose_engines
from careerops.main import app


@pytest.fixture
def vault_client(monkeypatch, tmp_path):
    db_path = Path(__file__).parent / f".test-vault-{uuid4().hex}.sqlite3"
    vault_path = tmp_path / "vault.json"
    profiles_dir = tmp_path / "profiles"
    monkeypatch.setenv("CAREEROPS_DB", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CAREEROPS_ENV", "development")
    monkeypatch.setenv("CAREEROPS_SEED_FIXTURES", "false")
    monkeypatch.setenv("CAREEROPS_VAULT_PATH", str(vault_path))
    monkeypatch.setenv("CAREEROPS_BROWSER_PROFILES_DIR", str(profiles_dir))
    monkeypatch.setenv("CAREEROPS_SESSION_SECRET", "vault-test-secret-must-be-at-least-32-chars")
    monkeypatch.setenv("CAREEROPS_ACCESS_PASSWORD_HASH", make_password_hash("vault-test-pass"))
    with TestClient(app) as client:
        yield client, vault_path
    dispose_engines()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def test_credential_vault_dpapi_encryption_access_control_and_deletion(vault_client):
    client, vault_path = vault_client
    assert client.get("/api/credentials").status_code == 401

    tok = client.post("/api/auth/login", json={"password": "vault-test-pass"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    created = client.post("/api/credentials", headers=headers, json={
        "employer": "Amazon",
        "domain": "amazon.work",
        "username": "candidate@example.com",
        "password": "SuperSecretVaultPassword!123",
    })
    assert created.status_code == 200
    body = created.json()["item"]
    assert body["employer"] == "Amazon"
    assert body["domain"] == "amazon.work"
    assert body["username_masked"] == "c***@example.com"
    assert "SuperSecretVaultPassword!123" not in created.text
    assert "encrypted_password" not in created.text

    raw_vault = vault_path.read_text(encoding="utf-8")
    assert "SuperSecretVaultPassword!123" not in raw_vault
    assert "dpapi:" in raw_vault

    # Internal decryption works only for authorized domain when enabled
    dec = get_authorized_credential("owner", "https://atoz-login.amazon.work/authenticate")
    assert dec is not None
    assert dec["password"] == "SuperSecretVaultPassword!123"
    assert get_authorized_credential("owner", "https://evil-phishing.example/login") is None

    # Disable & verify internal lookup blocks use
    toggled = client.patch(f"/api/credentials/{body['id']}", headers=headers, json={"enabled": False})
    assert toggled.status_code == 200
    assert toggled.json()["item"]["enabled"] is False
    assert get_authorized_credential("owner", "https://atoz-login.amazon.work/authenticate") is None

    # Delete
    deleted = client.delete(f"/api/credentials/{body['id']}", headers=headers)
    assert deleted.status_code == 200
    assert client.get("/api/credentials", headers=headers).json()["count"] == 0


class _SessionReuseHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        cookie = self.headers.get("Cookie", "")
        if self.path == "/portal":
            if "session=valid_auth_cookie" in cookie:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body><form><label for='fn'>First Name *</label><input id='fn' name='first_name' required /></form></body></html>")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Sign in to apply</h2><form method='POST' action='/do-login'><input name='email' type='email'/><input name='pw' type='password'/><button type='submit'>Sign in</button></form></body></html>")
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.send_response(302)
        self.send_header("Set-Cookie", "session=valid_auth_cookie; Path=/; Max-Age=3600")
        self.send_header("Location", "/portal")
        self.end_headers()


def test_persistent_browser_profile_logs_in_and_reuses_cookie_session(monkeypatch, tmp_path):
    from careerops.browser_sessions import close_browser_session, start_browser_session

    monkeypatch.setenv("CAREEROPS_VAULT_PATH", str(tmp_path / "vault.json"))
    monkeypatch.setenv("CAREEROPS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setenv("CAREEROPS_BROWSER_HEADLESS", "true")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SessionReuseHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        upsert_credential("reuse-owner", employer="MockPortal", domain="127.0.0.1", username="user@example.com", password="pw")
        payload = {"profile": {"display_name": "Aarav Mehta"}, "facts": {}, "knowledge_facts": [], "reviewed_answers": {}, "resume_doc": None}
        # First run: auto-signs in with saved credentials, gets cookie, reaches form
        r1 = start_browser_session("reuse-owner", 1, f"http://127.0.0.1:{srv.server_port}/portal", payload, headless=True)
        assert r1["status"] == "filled_ready_for_review"
        assert "first_name" in r1["filled_fields"]
        close_browser_session("reuse-owner", 1)

        # Disable credential and run again: must REUSE existing persistent cookie without needing credentials!
        from careerops.credential_vault import list_credentials, update_credential_state
        cid = list_credentials("reuse-owner")[0]["id"]
        update_credential_state("reuse-owner", cid, enabled=False)
        r2 = start_browser_session("reuse-owner", 2, f"http://127.0.0.1:{srv.server_port}/portal", payload, headless=True)
        assert r2["status"] == "filled_ready_for_review"
        assert "first_name" in r2["filled_fields"]
        close_browser_session("reuse-owner", 2)
    finally:
        srv.shutdown()
        srv.server_close()



def test_credential_domain_allowlist_and_dpapi_device_token_persistence(monkeypatch, tmp_path):
    from careerops.credential_vault import load_device_token, save_device_token, validate_credential_domain

    monkeypatch.setenv("CAREEROPS_AGENT_TOKEN_PATH", str(tmp_path / "agent_token.json"))
    assert validate_credential_domain("amazon.jobs") == "amazon.jobs"
    assert validate_credential_domain("atoz-login.amazon.work") == "atoz-login.amazon.work"
    with pytest.raises(ValueError, match="allowlist"):
        validate_credential_domain("evil-phishing.example")

    save_device_token("https://careerops-api-3zxy.onrender.com", 1, "secret-device-token-xyz")
    raw = (tmp_path / "agent_token.json").read_text(encoding="utf-8")
    assert "secret-device-token-xyz" not in raw
    assert "dpapi:" in raw
    assert load_device_token("https://careerops-api-3zxy.onrender.com") == (1, "secret-device-token-xyz")



class _TwoStepLoginHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        cookie = self.headers.get("Cookie", "")
        if self.path == "/apply":
            if "twostep=ok" in cookie:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body><form><label for='fn'>First Name *</label><input id='fn' name='first_name' required /></form></body></html>")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Log in or create account</h2><form method='POST' action='/step1'><input id='login-email' name='email' type='email'/><button type='submit'>Continue</button></form></body></html>")
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path == "/step1":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Enter password</h2><form method='POST' action='/step2'><input name='pw' type='password'/><button type='submit'>Sign in</button></form></body></html>")
            return
        self.send_response(302)
        self.send_header("Set-Cookie", "twostep=ok; Path=/; Max-Age=3600")
        self.send_header("Location", "/apply")
        self.end_headers()


def test_two_step_email_then_password_login_flow(monkeypatch, tmp_path):
    from careerops.browser_sessions import close_browser_session, start_browser_session

    monkeypatch.setenv("CAREEROPS_VAULT_PATH", str(tmp_path / "vault.json"))
    monkeypatch.setenv("CAREEROPS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setenv("CAREEROPS_BROWSER_HEADLESS", "true")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TwoStepLoginHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        upsert_credential("owner2", employer="Amazon", domain="127.0.0.1", username="cand@example.com", password="TwoStepPassword!99", enabled=True)
        url = f"http://127.0.0.1:{srv.server_address[1]}/apply"
        res = start_browser_session("owner2", 902, url, {
            "profile": {"display_name": "Sameer Nazir"},
            "facts": {},
            "knowledge_facts": [],
            "reviewed_answers": {},
            "resume_doc": None,
        }, headless=True)
        assert res["status"] == "filled_ready_for_review", res
        assert "TwoStepPassword" not in str(res)
        close_browser_session("owner2", 902)
    finally:
        srv.shutdown()
