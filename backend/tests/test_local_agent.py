from __future__ import annotations

import http.server
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from careerops.auth import make_password_hash
from careerops.browser_sessions import close_browser_session
from careerops.credential_vault import delete_credential, list_credentials, update_credential_state, upsert_credential
from careerops.db import dispose_engines
from careerops.local_agent import process_one_local_task
from careerops.main import app


class _MockEmployerPortal(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        cookie = self.headers.get("Cookie", "")
        if self.path == "/apply":
            if "portal_auth=ok" in cookie:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"<html><body><form method='POST' action='/submit'>"
                    b"<label for='fn'>First Name *</label><input id='fn' name='first_name' required />"
                    b"<label for='res'>Resume/CV *</label><input id='res' name='resume' type='file' required />"
                    b"<button type='submit'>Submit application</button>"
                    b"</form></body></html>"
                )
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h2>Sign in to apply</h2>"
                b"<form method='POST' action='/login'><input name='email' type='email'/><input name='pw' type='password'/><button type='submit'>Sign in</button></form>"
                b"</body></html>"
            )
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path == "/login":
            self.send_response(302)
            self.send_header("Set-Cookie", "portal_auth=ok; Path=/; Max-Age=3600")
            self.send_header("Location", "/apply")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body><h2>Thank you for applying!</h2><p>Confirmation ID: LOC-4242</p></body></html>")


@pytest.fixture
def agent_env(monkeypatch, tmp_path):
    db_path = Path(__file__).parent / f".test-agent-{uuid4().hex}.sqlite3"
    monkeypatch.setenv("CAREEROPS_DB", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CAREEROPS_ENV", "development")
    monkeypatch.setenv("CAREEROPS_SEED_FIXTURES", "false")
    monkeypatch.setenv("CAREEROPS_VAULT_PATH", str(tmp_path / "vault.json"))
    monkeypatch.setenv("CAREEROPS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setenv("CAREEROPS_BROWSER_HEADLESS", "true")
    monkeypatch.setenv("CAREEROPS_SESSION_SECRET", "agent-test-secret-must-be-at-least-32-chars")
    monkeypatch.setenv("CAREEROPS_ACCESS_PASSWORD_HASH", make_password_hash("agent-test-pass"))

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockEmployerPortal)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    with TestClient(app) as client:
        yield client, f"http://127.0.0.1:{srv.server_port}", tmp_path
    srv.shutdown()
    srv.server_close()
    dispose_engines()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def test_local_agent_pairing_dpapi_session_reuse_restart_and_revocation(agent_env):
    from careerops.db import session
    from sqlalchemy import text
    from test_knowledge_base import pdf_with_text

    client, portal_base, tmp_path = agent_env
    # Unauthorized device requests must be rejected
    assert client.get("/api/local-agent/tasks/next").status_code == 401
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": "Bearer invalid-tok"}).status_code == 401

    tok = client.post("/api/auth/login", json={"password": "agent-test-pass"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    # 1. Issue one-time pairing code & exchange for 256-bit device token
    pair_req = client.post("/api/local-agent/pair", headers=h, json={"device_name": "Sameer-Windows-PC"})
    assert pair_req.status_code == 200
    code = pair_req.json()["pairing_code"]
    ex = client.post("/api/local-agent/exchange", json={"pairing_code": code})
    assert ex.status_code == 200
    dev_id = ex.json()["device_id"]
    dev_token = ex.json()["device_token"]
    assert "tasks:read" in ex.json()["scopes"]

    # One-time pairing code cannot be reused
    assert client.post("/api/local-agent/exchange", json={"pairing_code": code}).status_code == 401

    # Expired pairing code must be rejected
    exp_req = client.post("/api/local-agent/pair", headers=h, json={"device_name": "Expired-PC"}).json()
    with session() as db:
        db.execute(text("UPDATE local_pairing_codes SET expires_at='2020-01-01T00:00:00+00:00' WHERE device_name='Expired-PC'"))
    assert client.post("/api/local-agent/exchange", json={"pairing_code": exp_req["pairing_code"]}).status_code == 401

    # 2. Candidate profile & active resume
    client.put("/api/candidate/profile", headers=h, json={
        "display_name": "Aarav Mehta",
        "years_experience": 1.5,
        "skills": ["Python", "SQL"],
        "verified_facts": ["years_experience", "skills"],
    })
    pdf = pdf_with_text("Aarav Mehta\nSummary\nData Engineer with 1.5 years of experience.")
    up = client.post("/api/candidate-knowledge/documents?filename=aarav.pdf&category=resume&primary=true", content=pdf, headers={**h, "Content-Type": "application/pdf"})
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]

    # Cross-owner isolation: another owner's device cannot retrieve this owner's document
    with session() as db:
        import hashlib
        other_tok = "other-owner-token-1234567890"
        db.execute(text("INSERT INTO local_devices(owner_id,device_name,token_hash,scopes,revoked,created_at) VALUES('other-owner','OtherPC',:h,'tasks:read,tasks:report,documents:read',FALSE,'2026-12-20')"),
                   {"h": hashlib.sha256(other_tok.encode()).hexdigest()})
    assert client.get(f"/api/local-agent/documents/{doc_id}/content", headers={"Authorization": f"Bearer {other_tok}"}).status_code == 404
    assert client.get(f"/api/local-agent/documents/{doc_id}/content", headers={"Authorization": f"Bearer {dev_token}"}).status_code == 200

    # 3. Create eligible job & workflow pointing to local mock portal
    with session() as db:
        db.execute(text("INSERT INTO companies(name,website) VALUES('MockCo','https://mock.example')"))
        cid = db.execute(text("SELECT id FROM companies WHERE name='MockCo'")).scalar_one()
        db.execute(text("""INSERT INTO jobs(company_id,external_id,title,location,department,employment_type,experience,description,description_html,posting_url,posted_at,source_kind,source_provider,source_board_id,source_url,fetched_at,status)
            VALUES(:cid,'m1','Data Engineer','Hyderabad','Eng','Full-time','1+ years','1+ years of experience. Python and SQL.','',:url,'2026-12-20','live','mock','mock',:url,'2026-12-20','open')"""),
            {"cid": cid, "url": f"{portal_base}/apply"})
        jid = db.execute(text("SELECT id FROM jobs WHERE external_id='m1'")).scalar_one()
    wf_id = client.post("/api/application-workflows", headers=h, json={"job_id": jid}).json()["id"]

    # 4. Store DPAPI credential locally for 127.0.0.1
    cred = upsert_credential("local-owner", employer="MockCo", domain="127.0.0.1", username="aarav@example.com", password="SecretPortalPassword!")
    assert "SecretPortalPassword!" not in (tmp_path / "vault.json").read_text(encoding="utf-8")

    # 5. Queue 'start' task -> test lease concurrency & expired lease recovery
    q1 = client.post(f"/api/application-workflows/{wf_id}/queue-local-task", headers=h, json={"device_id": dev_id, "action": "start"})
    assert q1.status_code == 200
    t_id = q1.json()["task_id"]
    claimed1 = client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {dev_token}"}).json()["task"]
    assert claimed1["id"] == t_id
    # Second concurrent poll while lease active must return None
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {dev_token}"}).json()["task"] is None
    # Expire lease -> task recovers and can be claimed again
    with session() as db:
        db.execute(text("UPDATE local_browser_tasks SET lease_expires_at='2020-01-01T00:00:00+00:00' WHERE id=:id"), {"id": t_id})
    res1 = process_one_local_task(client, dev_token, owner_id="local-owner", headless=True)
    assert res1 is not None
    assert res1["result"]["status"] == "filled_ready_for_review"
    assert res1["result"]["resume_attached_filename"] == "aarav.pdf"
    # Idempotent duplicate report
    dup_rep = client.post(f"/api/local-agent/tasks/{t_id}/report", headers={"Authorization": f"Bearer {dev_token}"}, json=res1["result"])
    assert dup_rep.status_code == 200
    assert dup_rep.json()["idempotent"] is True
    close_browser_session("local-owner", wf_id)

    # 6. Token rotation -> old token rejected, new token accepted
    rot = client.post(f"/api/local-agent/devices/{dev_id}/rotate", headers=h)
    assert rot.status_code == 200
    new_token = rot.json()["device_token"]
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {dev_token}"}).status_code == 401
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200

    # 7. Delete DPAPI credential & simulate restart -> persistent cookie reuses session!
    assert delete_credential("local-owner", cred["id"]) is True
    assert list_credentials("local-owner") == []
    q2 = client.post(f"/api/application-workflows/{wf_id}/queue-local-task", headers=h, json={"device_id": dev_id, "action": "start"})
    assert q2.status_code == 200
    res2 = process_one_local_task(client, new_token, owner_id="local-owner", headless=True)
    assert res2 is not None
    assert res2["result"]["status"] == "filled_ready_for_review"
    close_browser_session("local-owner", wf_id)

    # 8. Revoke device -> further polling and queueing are rejected!
    rev = client.post(f"/api/local-agent/devices/{dev_id}/revoke", headers=h)
    assert rev.status_code == 200
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {new_token}"}).status_code == 403
    assert client.post(f"/api/application-workflows/{wf_id}/queue-local-task", headers=h, json={"device_id": dev_id, "action": "start"}).status_code == 409


def test_local_agent_requires_https_for_cloud_communication():
    from careerops.local_agent import validate_cloud_base_url

    assert validate_cloud_base_url("https://careerops-api-3zxy.onrender.com/api") == "https://careerops-api-3zxy.onrender.com"
    assert validate_cloud_base_url("http://127.0.0.1:8000/api") == "http://127.0.0.1:8000"
    with pytest.raises(ValueError, match="HTTPS"):
        validate_cloud_base_url("http://careerops-api-3zxy.onrender.com/api")



def test_local_devices_online_and_summary_readiness(agent_env):
    client, _, _ = agent_env
    tok = client.post("/api/auth/login", json={"password": "agent-test-pass"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    pair = client.post("/api/local-agent/pair", headers=h, json={"device_name": "Readiness PC"})
    assert pair.status_code == 200
    ex = client.post("/api/local-agent/exchange", json={"pairing_code": pair.json()["pairing_code"]})
    assert ex.status_code == 200
    dev_id = ex.json()["device_id"]
    dev_token = ex.json()["device_token"]

    # Before polling, device is paired but offline
    devs = client.get("/api/local-agent/devices", headers=h).json()["items"]
    target = next(d for d in devs if d["id"] == dev_id)
    assert target["online"] is False
    sum_before = client.get("/api/summary", headers=h).json()["readiness"]
    assert sum_before["local_agent_paired"] is True
    assert sum_before["local_agent_online"] is False
    assert sum_before["ready_for_application"] is False

    # Poll /tasks/next -> updates last_seen_at -> device becomes online
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {dev_token}"}).status_code == 200
    devs_after = client.get("/api/local-agent/devices", headers=h).json()["items"]
    target_after = next(d for d in devs_after if d["id"] == dev_id)
    assert target_after["online"] is True
    sum_after = client.get("/api/summary", headers=h).json()["readiness"]
    assert sum_after["local_agent_online"] is True

    # Revoke -> paired and online become False
    assert client.post(f"/api/local-agent/devices/{dev_id}/revoke", headers=h).status_code == 200
    sum_revoked = client.get("/api/summary", headers=h).json()["readiness"]
    assert sum_revoked["local_agent_paired"] is False
    assert sum_revoked["local_agent_online"] is False



def test_ephemeral_credential_relay_when_backend_is_posix(agent_env, monkeypatch, tmp_path):
    import base64
    import json
    import threading
    import time
    from datetime import datetime, timedelta, timezone
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from careerops import main as main_mod
    from careerops.local_agent import register_device_public_key

    monkeypatch.setenv("CAREEROPS_AGENT_KEYS_PATH", str(tmp_path / "agent_keys.json"))
    client, _, _ = agent_env
    tok = client.post("/api/auth/login", json={"password": "agent-test-pass"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    pair = client.post("/api/local-agent/pair", headers=h, json={"device_name": "Relay PC"}).json()
    ex = client.post("/api/local-agent/exchange", json={"pairing_code": pair["pairing_code"]}).json()
    dev_id = ex["device_id"]
    dev_token = ex["device_token"]

    # Register Windows Local Agent RSA-OAEP public key (private key stays DPAPI-encrypted on Windows)
    pub_info = register_device_public_key(client, dev_token, dev_id)
    raw_keys_file = (tmp_path / "agent_keys.json").read_text(encoding="utf-8")
    assert "dpapi:" in raw_keys_file
    assert "PRIVATE KEY" not in raw_keys_file

    # Simulate Render Linux backend (_use_local_vault() == False)
    monkeypatch.setattr(main_mod, "_use_local_vault", lambda: False)

    # Plaintext POST /api/credentials MUST be rejected on Render Linux
    r_plain = client.post("/api/credentials", headers=h, json={
        "employer": "Amazon", "domain": "amazon.jobs", "username": "cand@example.com", "password": "MySecretPassword!1",
    })
    assert r_plain.status_code == 400
    assert "Plaintext credential relay is disabled" in r_plain.json()["detail"]

    # Bring device online via poll
    assert client.get("/api/local-agent/tasks/next", headers={"Authorization": f"Bearer {dev_token}"}).status_code == 200

    # Helper to encrypt using ONLY the public key registered on Render
    pub_der = base64.b64decode(pub_info["public_key_spki"])
    pub_key = serialization.load_der_public_key(pub_der)

    def seal(payload: dict) -> str:
        import os as _os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        aes_key = AESGCM.generate_key(bit_length=256)
        iv = _os.urandom(12)
        ct = AESGCM(aes_key).encrypt(iv, json.dumps(payload).encode("utf-8"), None)
        ek = pub_key.encrypt(
            aes_key,
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        envelope = json.dumps({
            "v": 1,
            "ek": base64.b64encode(ek).decode("ascii"),
            "iv": base64.b64encode(iv).decode("ascii"),
            "ct": base64.b64encode(ct).decode("ascii"),
        }).encode("utf-8")
        return base64.b64encode(envelope).decode("ascii")

    # Reject disallowed domain
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat()
    r_bad_dom = client.post("/api/credentials/sealed", headers=h, json={
        "device_id": dev_id, "action": "upsert", "domain": "evil-phishing.example", "nonce": "nonce-bad-domain-1",
        "expires_at": expires_at, "key_fingerprint": pub_info["key_fingerprint"], "ciphertext_b64": "AAAA" * 16,
    })
    assert r_bad_dom.status_code == 400

    # Reject wrong fingerprint
    r_bad_fp = client.post("/api/credentials/sealed", headers=h, json={
        "device_id": dev_id, "action": "upsert", "domain": "amazon.jobs", "nonce": "nonce-bad-fp-1234",
        "expires_at": expires_at, "key_fingerprint": "0" * 64, "ciphertext_b64": "AAAA" * 16,
    })
    assert r_bad_fp.status_code == 409

    # Reject expired envelope
    r_exp = client.post("/api/credentials/sealed", headers=h, json={
        "device_id": dev_id, "action": "upsert", "domain": "amazon.jobs", "nonce": "nonce-expired-123",
        "expires_at": "2020-01-01T00:00:00+00:00", "key_fingerprint": pub_info["key_fingerprint"], "ciphertext_b64": "AAAA" * 16,
    })
    assert r_exp.status_code == 400

    # Valid browser-side sealed payload -> server sees ONLY ciphertext
    nonce = "nonce-valid-e2e-0001"
    ct_b64 = seal({
        "nonce": nonce, "owner_id": "self", "device_id": dev_id, "action": "upsert",
        "employer": "Amazon", "domain": "amazon.jobs", "username": "cand@example.com",
        "password": "MySecretPassword!1", "enabled": True, "expires_at": expires_at,
    })
    assert "MySecretPassword" not in ct_b64

    # Render cannot decrypt the ciphertext using public_key_spki alone
    assert not hasattr(pub_key, "decrypt")

    # Background Windows Local Agent decrypts locally & saves to DPAPI vault
    def _agent_worker():
        time.sleep(0.25)
        process_one_local_task(client, dev_token, owner_id="local-development")

    t = threading.Thread(target=_agent_worker, daemon=True)
    t.start()
    saved = client.post("/api/credentials/sealed", headers=h, json={
        "device_id": dev_id, "action": "upsert", "domain": "amazon.jobs", "nonce": nonce,
        "expires_at": expires_at, "key_fingerprint": pub_info["key_fingerprint"], "ciphertext_b64": ct_b64,
    })
    t.join(timeout=5)
    assert saved.status_code == 200, saved.text
    item = saved.json()["item"]
    assert item["domain"] == "amazon.jobs"
    assert item["username_masked"] == "c***@example.com"
    assert "MySecretPassword" not in str(saved.json())

    # Replay with the same nonce MUST be rejected
    r_replay = client.post("/api/credentials/sealed", headers=h, json={
        "device_id": dev_id, "action": "upsert", "domain": "amazon.jobs", "nonce": nonce,
        "expires_at": expires_at, "key_fingerprint": pub_info["key_fingerprint"], "ciphertext_b64": ct_b64,
    })
    assert r_replay.status_code == 409

    # Synced metadata is visible via GET /api/credentials without secrets
    listed = client.get("/api/credentials", headers=h)
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    assert "MySecretPassword" not in str(listed.json())

    # Revoking device blocks subsequent sealed credential operations
    assert client.post(f"/api/local-agent/devices/{dev_id}/revoke", headers=h).status_code == 200
    r_revoked = client.post("/api/credentials/sealed", headers=h, json={
        "device_id": dev_id, "action": "upsert", "domain": "amazon.work", "nonce": "nonce-after-revoke",
        "expires_at": expires_at, "key_fingerprint": pub_info["key_fingerprint"], "ciphertext_b64": ct_b64,
    })
    assert r_revoked.status_code == 409
