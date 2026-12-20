"""Local Windows agent: owns DPAPI credentials & persistent Chrome profiles, polls cloud tasks over HTTPS."""

from __future__ import annotations

import argparse
import base64
import hashlib
import time
from typing import Any

import httpx

from .browser_sessions import resume_browser_session, start_browser_session, submit_browser_session
from .credential_vault import (
    decrypt_sealed_credential,
    delete_credential,
    ensure_device_keypair,
    list_credentials,
    load_device_token,
    save_device_token,
    update_credential_state,
    upsert_credential,
)


def register_device_public_key(http_client: Any, device_token: str, device_id: int, *, api_prefix: str = "") -> dict[str, str]:
    """Ensure local DPAPI-protected RSA-OAEP keypair exists and register only the public key with CareerOps."""
    pub = ensure_device_keypair(device_id)
    res = http_client.post(
        f"{api_prefix}/api/local-agent/keys/register",
        headers={"Authorization": f"Bearer {device_token}"},
        json={"public_key_spki": pub["public_key_spki"]},
    )
    if res.status_code != 200:
        raise RuntimeError(f"Failed to register device public key (HTTP {res.status_code})")
    return pub


def _handle_cred_op(http_client: Any, device_token: str, cred_op: dict[str, Any], owner_id: str, api_prefix: str, *, device_id: int | None = None) -> None:
    headers = {"Authorization": f"Bearer {device_token}"}
    op_id = cred_op.get("op_id")
    action = cred_op.get("action")
    result_payload: dict[str, Any] = {"op_id": op_id, "ok": False, "items": []}
    try:
        if action in ("upsert", "update") or cred_op.get("ciphertext_b64"):
            if not cred_op.get("ciphertext_b64"):
                raise ValueError("Refusing unencrypted credential operation; ciphertext_b64 is required.")
            target_dev = int(device_id if device_id is not None else cred_op.get("device_id", -1))
            decrypted = decrypt_sealed_credential(
                target_dev,
                owner_id,
                str(cred_op["ciphertext_b64"]),
                expected_nonce=cred_op.get("nonce"),
                expected_domain=cred_op.get("domain"),
            )
            eff_action = str(decrypted.get("action") or action or "upsert")
            if eff_action == "upsert":
                item = upsert_credential(
                    owner_id,
                    employer=decrypted["employer"],
                    domain=decrypted["domain"],
                    username=decrypted["username"],
                    password=decrypted["password"],
                    enabled=bool(decrypted.get("enabled", True)),
                )
                result_payload.update({"ok": True, "item": item})
            elif eff_action == "update":
                item = update_credential_state(
                    owner_id,
                    decrypted["cred_id"],
                    enabled=decrypted.get("enabled"),
                    password=decrypted.get("password"),
                    username=decrypted.get("username"),
                )
                if not item:
                    result_payload["error"] = "Employer credential not found"
                else:
                    result_payload.update({"ok": True, "item": item})
            else:
                result_payload["error"] = f"Unknown sealed credential action {eff_action}"
        elif action == "update_meta":
            item = update_credential_state(
                owner_id,
                cred_op["cred_id"],
                enabled=cred_op.get("enabled"),
                username=cred_op.get("username"),
            )
            if not item:
                result_payload["error"] = "Employer credential not found"
            else:
                result_payload.update({"ok": True, "item": item})
        elif action == "delete":
            deleted = delete_credential(owner_id, cred_op["cred_id"])
            result_payload.update({"ok": deleted, "deleted": deleted, "error": None if deleted else "Employer credential not found"})
        else:
            result_payload["error"] = f"Unknown credential action {action}"
    except Exception as exc:
        result_payload["error"] = str(exc)
    result_payload["items"] = list_credentials(owner_id)
    http_client.post(f"{api_prefix}/api/local-agent/credentials/sync", headers=headers, json=result_payload)


def process_one_local_task(
    http_client: Any,
    device_token: str,
    *,
    owner_id: str = "local-owner",
    headless: bool | None = None,
    api_prefix: str = "",
) -> dict[str, Any] | None:
    """Poll for one authorized task, execute locally in Playwright Chrome, and report sanitized status."""
    headers = {"Authorization": f"Bearer {device_token}"}
    nxt = http_client.get(f"{api_prefix}/api/local-agent/tasks/next", headers=headers)
    if nxt.status_code != 200:
        raise RuntimeError(f"Failed to poll local tasks (HTTP {nxt.status_code})")
    body = nxt.json()
    if body.get("cred_op"):
        _handle_cred_op(
            http_client,
            device_token,
            body["cred_op"],
            body.get("owner_id") or owner_id,
            api_prefix,
            device_id=body.get("device_id"),
        )
        return {"cred_op": body["cred_op"]["op_id"], "result": {"status": "cred_op_synced"}}
    task = body.get("task")
    if not task:
        return None

    payload = task["payload"]
    resume_doc = None
    if payload.get("resume_doc_b64"):
        resume_doc = {
            "original_filename": payload.get("resume_filename") or "resume.pdf",
            "content": base64.b64decode(payload["resume_doc_b64"]),
        }
    elif isinstance(payload.get("resume_meta"), dict) and payload["resume_meta"].get("id"):
        meta = payload["resume_meta"]
        doc_res = http_client.get(f"{api_prefix}/api/local-agent/documents/{meta['id']}/content", headers=headers)
        if doc_res.status_code != 200:
            raise RuntimeError(f"Failed to retrieve resume document {meta['id']} (HTTP {doc_res.status_code})")
        raw_bytes = doc_res.content
        expected_sha = str(meta.get("checksum") or "").strip().lower()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
        if expected_sha and actual_sha != expected_sha:
            raise RuntimeError("Retrieved resume SHA-256 checksum mismatch.")
        resume_doc = {
            "original_filename": meta.get("original_filename") or "resume.pdf",
            "content": raw_bytes,
        }
    exec_payload = {
        "profile": payload.get("profile") or {"display_name": ""},
        "facts": payload.get("facts") or {},
        "knowledge_facts": payload.get("knowledge_facts") or [],
        "reviewed_answers": payload.get("reviewed_answers") or {},
        "resume_doc": resume_doc,
    }
    wf_id = int(task["workflow_id"])
    action = task["action"]
    if action == "start":
        res = start_browser_session(owner_id, wf_id, task["portal_url"], exec_payload, headless=headless)
    elif action == "resume":
        res = resume_browser_session(owner_id, wf_id, exec_payload)
    elif action == "submit":
        res = submit_browser_session(owner_id, wf_id)
    else:
        res = {"status": "unsupported_action", "submission_state": "not_submitted", "reason": f"Unknown action {action}"}

    report_body = {
        "status": str(res.get("status") or "failed")[:64],
        "submission_state": str(res.get("submission_state") or "not_submitted")[:64],
        "reason": res.get("reason"),
        "confirmation_reference": res.get("confirmation_reference"),
        "inspected_fields": res.get("inspected_fields") or [],
        "filled_fields": res.get("filled_fields") or [],
        "missing_required_fields": res.get("missing_required_fields") or [],
        "resume_attached_filename": res.get("resume_attached_filename"),
        "trace": res.get("trace") or [],
    }
    rep = http_client.post(f"{api_prefix}/api/local-agent/tasks/{task['id']}/report", headers=headers, json=report_body)
    if rep.status_code != 200:
        raise RuntimeError(f"Failed to report task {task['id']} (HTTP {rep.status_code})")
    return {"task_id": task["id"], "workflow_id": wf_id, "result": report_body}


def validate_cloud_base_url(raw_url: str) -> str:
    from urllib.parse import urlsplit

    base = raw_url.strip().rstrip("/")
    if base.endswith("/api"):
        base = base[:-4]
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and host:
        return base
    if parts.scheme == "http" and host in {"127.0.0.1", "localhost"}:
        return base
    raise ValueError("Cloud communication requires HTTPS (http is allowed only for localhost/127.0.0.1).")


def main() -> None:
    parser = argparse.ArgumentParser(description="CareerOps Local Windows Browser Agent")
    parser.add_argument("--api-base", required=True, help="CareerOps HTTPS API base URL, e.g. https://careerops-api-3zxy.onrender.com")
    parser.add_argument("--device-token", default="", help="Paired local device token")
    parser.add_argument("--pair-code", default="", help="One-time pairing code from CareerOps UI to exchange for a device token")
    parser.add_argument("--interval", type=float, default=5.0, help="Polling interval in seconds")
    args = parser.parse_args()

    base = validate_cloud_base_url(args.api_base)
    with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as client:
        token = args.device_token.strip()
        device_id: int | None = None
        if args.pair_code and not token:
            ex = client.post("/api/local-agent/exchange", json={"pairing_code": args.pair_code.strip()})
            if ex.status_code != 200:
                raise SystemExit(f"Pairing exchange failed (HTTP {ex.status_code})")
            token = ex.json()["device_token"]
            device_id = int(ex.json()["device_id"])
            save_device_token(base, device_id, token)
            print(f"Paired device_id={device_id}. Device token encrypted locally via Windows DPAPI.", flush=True)
        elif not token:
            saved = load_device_token(base)
            if saved:
                device_id, token = saved
                print(f"Loaded DPAPI-encrypted token for device_id={device_id}.", flush=True)
        if not token:
            raise SystemExit("Provide --device-token or --pair-code (no saved DPAPI device token found).")
        if device_id is not None:
            try:
                pub = register_device_public_key(client, token, device_id)
                print(f"Registered device RSA-OAEP public key fingerprint={pub['key_fingerprint'][:16]}...", flush=True)
            except Exception as exc:
                print(f"Warning: could not register public key on startup: {exc}", flush=True)
        try:
            client.post("/api/local-agent/credentials/sync", headers={"Authorization": f"Bearer {token}"}, json={"items": list_credentials("local-development")})
        except Exception:
            pass
        print(f"Local agent polling {base} every {args.interval}s...", flush=True)
        while True:
            try:
                handled = process_one_local_task(client, token)
                if handled:
                    print(f"Completed {handled}", flush=True)
                else:
                    time.sleep(args.interval)
            except (httpx.HTTPError, RuntimeError) as exc:
                msg = str(exc)
                if "HTTP 401" in msg or "HTTP 403" in msg:
                    raise SystemExit(f"Local agent stopped ({msg}). Re-pair at /settings/local-agent if revoked.")
                print(f"Transient polling error: {msg}; retrying in {args.interval}s", flush=True)
                time.sleep(args.interval)


if __name__ == "__main__":
    main()
