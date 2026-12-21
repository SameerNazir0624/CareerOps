from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from sqlalchemy import text

from careerops.autonomous_pipeline import (
    build_failure_alert,
    claim_autonomous_run,
    run_autonomous_cycle,
)
from careerops.db import dispose_engines, migrate, session


def test_autonomous_pipeline_locks_auto_creates_nium_workflow_and_is_idempotent(monkeypatch, tmp_path):
    db_file = tmp_path / "auto.sqlite3"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    dispose_engines()
    migrate()

    now = datetime.now(timezone.utc).isoformat()
    with session() as db:
        # Pair device_id=2 (no owner session cookie used!)
        db.execute(text("""INSERT INTO local_devices(id,owner_id,device_name,token_hash,scopes,revoked,created_at,last_seen_at)
            VALUES(2,'owner','Windows Workstation','hash-dev-2','tasks:read,tasks:report,documents:read',FALSE,:now,:now)"""), {"now": now})
        # Seed live Nium (2-3 yrs -> eligible), Senior (4+ yrs -> ineligible), and Capgemini (excluded)
        for name, ext, title, desc in [
            ("Nium", "4d1f00af-5e5b-4dee-a178-fbd41f42cc01", "Data Engineer II", "2-3 years of professional experience in Data Engineering."),
            ("Acme", "acme-senior-1", "Staff Data Engineer", "4+ years of experience required."),
            ("Capgemini", "cap-1", "Junior Data Engineer", "0-1 years of experience."),
        ]:
            db.execute(text("INSERT INTO companies(name,website) VALUES(:n,'https://example.com') ON CONFLICT(name) DO NOTHING"), {"n": name})
            cid = db.execute(text("SELECT id FROM companies WHERE name=:n"), {"n": name}).scalar_one()
            db.execute(text("""INSERT INTO jobs(company_id,external_id,title,location,department,employment_type,experience,description,posting_url,posted_at,source_kind,source_provider,source_board_id,source_url,fetched_at,status)
                VALUES(:cid,:ext,:title,'Mumbai','Data','Full time','Unknown',:desc,'https://jobs.lever.co/nium/4d1f00af-5e5b-4dee-a178-fbd41f42cc01',:now,'live','lever','nium','https://jobs.lever.co/nium',:now,'open')"""),
                {"cid": cid, "ext": ext, "title": title, "desc": desc, "now": now})

    async def fake_refresh():
        return [{"provider": "lever", "board_id": "nium", "status": "success", "jobs_returned": 3, "error": None}]

    # First run -> creates ONLY the Nium workflow & queues 1 task for device_id=2
    r1 = asyncio.run(run_autonomous_cycle(owner_id="owner", trigger="cron", refresh_fn=fake_refresh))
    assert r1["ran"] is True
    assert r1["status"] == "completed"
    assert r1["eligible_count"] == 1
    assert r1["workflows_created"] == 1
    assert r1["tasks_queued"] == 1
    assert "alert" not in r1
    assert r1["daily_summary"]["workflows_created"] == 1

    # Second run -> idempotent (0 duplicate workflows, 0 duplicate tasks)
    r2 = asyncio.run(run_autonomous_cycle(owner_id="owner", trigger="cron", refresh_fn=fake_refresh))
    assert r2["ran"] is True
    assert r2["workflows_created"] == 0
    assert r2["tasks_queued"] == 0

    # Verify lock blocks overlapping runs
    run_id = claim_autonomous_run("cron")
    assert run_id is not None
    assert claim_autonomous_run("cron") is None

    # Verify failure alert structure
    alert = build_failure_alert(99, "discovery_refresh", "All sources failed", retry_scheduled=True)
    assert alert["run_id"] == 99
    assert alert["retry_scheduled"] is True
    assert alert["user_action_required"] is False

    # Verify no owner tokens or passwords inside queued task payload
    with session() as db:
        payload = db.execute(text("SELECT payload_json FROM local_browser_tasks")).scalar_one()
        assert "password" not in payload.lower()
        assert "session" not in payload.lower()
    dispose_engines()
