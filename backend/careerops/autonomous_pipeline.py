"""Trusted server-side autonomous discovery -> workflow -> device task pipeline.

Runs independently of any open browser tab or owner session cookie via:
    PYTHONPATH=backend python -m careerops.autonomous_pipeline
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from .db import migrate, session
from .eligibility import evaluate_job
from .integrations.discovery import is_excluded_employer, record_discovery_run, refresh_configured_boards, refresh_summary


def _utc_now_dt() -> datetime:
    return datetime.now(timezone.utc)


def claim_autonomous_run(trigger: str = "cron", lease_minutes: int = 30) -> int | None:
    """Atomically acquire a DB-backed run lock so overlapping cron/worker runs cannot collide."""
    now_dt = _utc_now_dt()
    now = now_dt.isoformat()
    lease_exp = (now_dt + timedelta(minutes=lease_minutes)).isoformat()
    with session() as db:
        active = db.execute(
            text("""SELECT id FROM autonomous_runs
                    WHERE status='running' AND lease_expires_at IS NOT NULL AND lease_expires_at>:now
                    LIMIT 1"""),
            {"now": now},
        ).first()
        if active:
            return None
        run_id = db.execute(
            text("""INSERT INTO autonomous_runs(trigger,status,started_at,lease_expires_at)
                    VALUES(:trigger,'running',:now,:lease) RETURNING id"""),
            {"trigger": trigger, "now": now, "lease": lease_exp},
        ).scalar_one()
        return int(run_id)


def _auto_create_workflows_and_tasks(owner_id: str, max_new_tasks: int = 10) -> dict[str, int]:
    now = _utc_now_dt().isoformat()
    eligible_count = 0
    workflows_created = 0
    tasks_queued = 0
    with session() as db:
        jobs = db.execute(
            text("""SELECT j.id,j.external_id,j.title,j.location,j.department,j.description,j.posting_url,j.source_kind,c.name AS company
                    FROM jobs j JOIN companies c ON c.id=j.company_id
                    WHERE j.status='open' AND j.dismissed=FALSE AND j.source_kind='live'
                    ORDER BY j.fetched_at DESC,j.id DESC LIMIT 200""")
        ).mappings().all()

        dev = db.execute(
            text("""SELECT id FROM local_devices
                    WHERE owner_id=:owner AND revoked=FALSE
                    ORDER BY COALESCE(last_seen_at,'') DESC,id DESC LIMIT 1"""),
            {"owner": owner_id},
        ).mappings().first()

        profile = db.execute(text("SELECT id,display_name FROM candidate_profiles WHERE id=1")).mappings().first()
        kb_rows = db.execute(
            text("SELECT category,fact_key,value_json,review_status FROM candidate_knowledge_facts WHERE owner_id=:owner AND review_status='verified'"),
            {"owner": owner_id},
        ).mappings().all()
        primary_doc = db.execute(
            text("""SELECT id,original_filename,version,checksum FROM candidate_documents
                    WHERE owner_id=:owner AND category='resume' AND is_current=TRUE
                    ORDER BY is_primary DESC,id DESC LIMIT 1"""),
            {"owner": owner_id},
        ).mappings().first()

        for row in jobs:
            job = dict(row)
            if is_excluded_employer(job.get("company")):
                continue
            ev = evaluate_job(job, {})
            if ev["eligibility"] == "ineligible":
                continue
            eligible_count += 1

            wf = db.execute(
                text("SELECT id FROM application_workflows WHERE job_id=:job LIMIT 1"),
                {"job": job["id"]},
            ).first()
            if not wf:
                draft = {
                    "claim_policy": "verified_only",
                    "eligibility": ev,
                    "automation_status": "queued_autonomous" if dev else "waiting_for_device",
                    "employer_application_form_reviewed": False,
                }
                wf_id = db.execute(
                    text("""INSERT INTO application_workflows(job_id,status,idempotency_key,draft_data,missing_fields,notes,created_at,updated_at)
                            VALUES(:job,'draft',:idem,:draft,'[]','Created by autonomous discovery pipeline',:now,:now)
                            RETURNING id"""),
                    {"job": job["id"], "idem": f"auto-job-{job['id']}", "draft": json.dumps(draft, ensure_ascii=False), "now": now},
                ).scalar_one()
                workflows_created += 1
            else:
                wf_id = wf[0]

            if dev and tasks_queued < max_new_tasks:
                existing_task = db.execute(
                    text("""SELECT id FROM local_browser_tasks
                            WHERE workflow_id=:wf AND status IN ('pending','claimed','completed')
                            LIMIT 1"""),
                    {"wf": wf_id},
                ).first()
                if not existing_task:
                    payload = {
                        "profile": dict(profile) if profile else {"display_name": ""},
                        "facts": {},
                        "knowledge_facts": [dict(r) for r in kb_rows],
                        "reviewed_answers": {},
                        "resume_meta": dict(primary_doc) if primary_doc else None,
                    }
                    db.execute(
                        text("""INSERT INTO local_browser_tasks(owner_id,device_id,workflow_id,action,portal_url,payload_json,status,created_at,updated_at)
                                VALUES(:owner,:dev,:wf,'start',:url,:payload,'pending',:now,:now)"""),
                        {
                            "owner": owner_id,
                            "dev": dev["id"],
                            "wf": wf_id,
                            "url": str(job.get("posting_url") or ""),
                            "payload": json.dumps(payload, ensure_ascii=False),
                            "now": now,
                        },
                    )
                    tasks_queued += 1

    return {
        "eligible_count": eligible_count,
        "workflows_created": workflows_created,
        "tasks_queued": tasks_queued,
    }


def build_daily_summary(run_record: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run_record.get("id"),
        "status": run_record.get("status"),
        "fetched_count": run_record.get("fetched_count", 0),
        "eligible_count": run_record.get("eligible_count", 0),
        "workflows_created": run_record.get("workflows_created", 0),
        "tasks_queued": run_record.get("tasks_queued", 0),
        "failed_count": run_record.get("failed_count", 0),
        "error_summary": run_record.get("error_summary"),
    }


def build_failure_alert(run_id: int, failed_stage: str, error: str, *, retry_scheduled: bool = True) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "failed_stage": failed_stage,
        "error": error[:400],
        "retry_scheduled": retry_scheduled,
        "user_action_required": not retry_scheduled,
    }


async def run_autonomous_cycle(
    *,
    owner_id: str = "owner",
    trigger: str = "cron",
    interval_minutes: int = 360,
    max_new_tasks: int = 10,
    refresh_fn=None,
) -> dict[str, Any]:
    """Execute one locked, durable discovery -> eligibility -> workflow -> task cycle."""
    run_id = claim_autonomous_run(trigger=trigger)
    if run_id is None:
        return {"ran": False, "reason": "run_already_in_progress"}

    try:
        results = await (refresh_fn() if refresh_fn else refresh_configured_boards())
        disc_summary = refresh_summary(results)
        record_discovery_run(results, interval_minutes=interval_minutes)
        fetched = sum(int(r.get("jobs_returned") or 0) for r in results)
        failed = sum(1 for r in results if r.get("status") == "failed")
        pipe = _auto_create_workflows_and_tasks(owner_id, max_new_tasks=max_new_tasks)
        status = "completed" if failed == 0 else ("partially_completed" if failed < len(results) else "failed")
        finished = _utc_now_dt().isoformat()
        err_msg = None if failed == 0 else f"{failed} source(s) failed during refresh."
        summary = {"discovery": disc_summary, **pipe}
        with session() as db:
            db.execute(
                text("""UPDATE autonomous_runs
                        SET status=:status,finished_at=:fin,fetched_count=:fetched,eligible_count=:elig,
                            workflows_created=:wfs,tasks_queued=:tasks,failed_count=:failed,
                            error_summary=:err,summary_json=:summary
                        WHERE id=:id"""),
                {
                    "status": status, "fin": finished, "fetched": fetched,
                    "elig": pipe["eligible_count"], "wfs": pipe["workflows_created"],
                    "tasks": pipe["tasks_queued"], "failed": failed, "err": err_msg,
                    "summary": json.dumps(summary), "id": run_id,
                },
            )
        out = {
            "ran": True, "run_id": run_id, "status": status, "fetched_count": fetched,
            "failed_count": failed, "error_summary": err_msg, **pipe,
        }
        if status == "failed":
            out["alert"] = build_failure_alert(run_id, "discovery_refresh", err_msg or "All sources failed.", retry_scheduled=True)
        out["daily_summary"] = build_daily_summary({**out, "id": run_id})
        return out
    except Exception as exc:
        finished = _utc_now_dt().isoformat()
        err_msg = f"{type(exc).__name__}: {exc}"[:400]
        with session() as db:
            db.execute(
                text("UPDATE autonomous_runs SET status='failed',finished_at=:fin,error_summary=:err WHERE id=:id"),
                {"fin": finished, "err": err_msg, "id": run_id},
            )
        return {
            "ran": True, "run_id": run_id, "status": "failed", "error_summary": err_msg,
            "alert": build_failure_alert(run_id, "autonomous_cycle", err_msg, retry_scheduled=True),
        }


def main() -> None:
    migrate()
    result = asyncio.run(run_autonomous_cycle(trigger="cron"))
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
