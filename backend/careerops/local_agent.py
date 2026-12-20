"""Local Windows agent: owns DPAPI credentials & persistent Chrome profiles, polls cloud tasks over HTTPS."""

from __future__ import annotations

import argparse
import base64
import time
from typing import Any

import httpx

from .browser_sessions import resume_browser_session, start_browser_session, submit_browser_session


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
    task = nxt.json().get("task")
    if not task:
        return None

    payload = task["payload"]
    resume_doc = None
    if payload.get("resume_doc_b64"):
        resume_doc = {
            "original_filename": payload.get("resume_filename") or "resume.pdf",
            "content": base64.b64decode(payload["resume_doc_b64"]),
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
        if args.pair_code and not token:
            ex = client.post("/api/local-agent/exchange", json={"pairing_code": args.pair_code.strip()})
            if ex.status_code != 200:
                raise SystemExit(f"Pairing exchange failed (HTTP {ex.status_code})")
            token = ex.json()["device_token"]
            print(f"Paired device_id={ex.json()['device_id']}. Store device token securely.", flush=True)
        if not token:
            raise SystemExit("Provide --device-token or --pair-code.")
        print(f"Local agent polling {base} every {args.interval}s...", flush=True)
        while True:
            try:
                handled = process_one_local_task(client, token)
                if handled:
                    print(f"Completed task_id={handled['task_id']} status={handled['result']['status']}", flush=True)
                else:
                    time.sleep(args.interval)
            except (httpx.HTTPError, RuntimeError) as exc:
                msg = str(exc)
                if "HTTP 401" in msg or "HTTP 403" in msg:
                    raise SystemExit(f"Local agent stopped: {msg}")
                print(f"Transient polling error: {msg}; retrying in {args.interval}s", flush=True)
                time.sleep(args.interval)


if __name__ == "__main__":
    main()
