"""Persistence boundary for complete, successful ATS board snapshots."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import text

from ..db import session
from .ats import Board, SourceError, configured_boards, fetch_board

EMPLOYERS_PATH = Path(__file__).resolve().parents[1] / "employers.json"
EXCLUDED_EMPLOYERS = {"capgemini"}


def is_excluded_employer(name: str | None) -> bool:
    return bool(name and any(ex in name.strip().lower() for ex in EXCLUDED_EMPLOYERS))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def register_boards(boards: list[Board] | None = None) -> dict[tuple[str, str, str], int]:
    configured = boards or configured_boards()
    found: dict[tuple[str, str, str], int] = {}
    with session() as db:
        for board in configured:
            db.execute(text("INSERT INTO companies(name,website) VALUES(:name,:website) ON CONFLICT(name) DO NOTHING"), {"name": board.company, "website": board.website})
            company_id = db.execute(text("SELECT id FROM companies WHERE name=:name"), {"name": board.company}).scalar_one()
            db.execute(text("""INSERT INTO ats_boards(provider,board_id,company_id,careers_url,identifier_source_url,region,active)
              VALUES(:provider,:board_id,:company_id,:careers_url,:identifier_source_url,:region,TRUE)
              ON CONFLICT(provider,board_id,region) DO UPDATE SET company_id=excluded.company_id,careers_url=excluded.careers_url,identifier_source_url=excluded.identifier_source_url,active=TRUE"""),
              {"provider": board.provider, "board_id": board.board_id, "company_id": company_id, "careers_url": board.careers_url, "identifier_source_url": board.identifier_source_url, "region": board.region})
            board_db_id = db.execute(text("SELECT id FROM ats_boards WHERE provider=:provider AND board_id=:board_id AND region=:region"), {"provider": board.provider, "board_id": board.board_id, "region": board.region}).scalar_one()
            found[(board.provider, board.board_id, board.region)] = board_db_id
    return found


def register_employers() -> None:
    """Seed the editable registry from employer provenance reviewed by a person."""
    config = json.loads(EMPLOYERS_PATH.read_text(encoding="utf-8"))
    with session() as db:
        for employer in config["employers"]:
            excluded = is_excluded_employer(employer["name"])
            db.execute(text("INSERT INTO companies(name,website) VALUES(:name,:website) ON CONFLICT(name) DO NOTHING"), {
                "name": employer["name"], "website": employer["career_url"]})
            db.execute(text("""INSERT INTO employer_registry(name,career_url,provider,board_id,source_provenance,source_url,verified_at,integration_status,enabled,registry_group,source_type)
              VALUES(:name,:career_url,:provider,:board_id,:provenance,:source_url,:verified_at,:status,:enabled,:group_name,:source_type)
              ON CONFLICT(name) DO UPDATE SET career_url=excluded.career_url,provider=excluded.provider,board_id=excluded.board_id,
              source_provenance=excluded.source_provenance,source_url=excluded.source_url,verified_at=excluded.verified_at,
              registry_group=excluded.registry_group,source_type=excluded.source_type,
              enabled=CASE WHEN lower(excluded.name) LIKE '%capgemini%' THEN FALSE ELSE employer_registry.enabled END"""), {
                "name": employer["name"], "career_url": employer["career_url"], "provider": employer.get("provider"),
                "board_id": employer.get("board_id"), "provenance": employer["source_provenance"], "source_url": employer["source_url"],
                "verified_at": config["verified_at"], "status": "excluded_by_policy" if excluded else employer["integration_status"],
                "enabled": False if excluded else employer["enabled"],
                "group_name": employer["registry_group"], "source_type": employer["source_type"]})


async def sync_board(board: Board, *, client=None) -> dict:
    if is_excluded_employer(board.company):
        return {"provider": board.provider, "board_id": board.board_id, "company": board.company, "status": "excluded",
                "jobs_returned": 0, "jobs_upserted": 0, "duplicates": 0, "retry_count": 0, "error": "Excluded by candidate policy.", "fetched_at": utc_now()}
    board_ids = register_boards([board])
    db_board_id = board_ids[(board.provider, board.board_id, board.region)]
    started = utc_now()
    with session() as db:
        run_id = db.execute(text("INSERT INTO ats_sync_runs(board_id,status,started_at) VALUES(:id,'running',:started) RETURNING id"), {"id": db_board_id, "started": started}).scalar_one()
    retry_count = 0
    try:
        records, retry_count, response_duplicates, status_codes = await fetch_board(board, client)
        finished = utc_now()
        with session() as db:
            company_id = db.execute(text("SELECT company_id FROM ats_boards WHERE id=:id"), {"id": db_board_id}).scalar_one()
            known = set(db.execute(text("SELECT external_id FROM jobs WHERE source_provider=:provider AND source_board_id=:board"), {"provider": board.provider, "board": board.board_id}).scalars())
            duplicate_count = response_duplicates + sum(record.external_id in known for record in records)
            values: list[dict] = []
            for job in records:
                values.append({"company_id": company_id, "external_id": job.external_id, "title": job.title, "location": job.location,
                    "department": job.department, "employment_type": job.employment_type, "description": job.description,
                    "description_html": job.description_html, "posting_url": job.posting_url, "posted_at": job.posted_at,
                    "source_provider": job.source_provider, "source_board_id": job.source_board_id, "source_url": job.source_url,
                    "fetched_at": finished})
            if values:
                db.execute(text("""INSERT INTO jobs(company_id,external_id,title,location,department,employment_type,experience,description,description_html,posting_url,posted_at,source_kind,source_provider,source_board_id,source_url,fetched_at,status)
                  VALUES(:company_id,:external_id,:title,:location,:department,:employment_type,'Unknown',:description,:description_html,:posting_url,:posted_at,'live',:source_provider,:source_board_id,:source_url,:fetched_at,'open')
                  ON CONFLICT(company_id,external_id) DO UPDATE SET title=excluded.title,location=excluded.location,department=excluded.department,employment_type=excluded.employment_type,description=excluded.description,description_html=excluded.description_html,posting_url=excluded.posting_url,posted_at=excluded.posted_at,source_kind='live',source_provider=excluded.source_provider,source_board_id=excluded.source_board_id,source_url=excluded.source_url,fetched_at=excluded.fetched_at,status='open'"""), values)
                ids = {f"id_{index}": job.external_id for index, job in enumerate(records)}
                tokens = ",".join(f":{key}" for key in ids)
                db.execute(text(f"UPDATE jobs SET status='closed' WHERE source_provider=:provider AND source_board_id=:board AND source_kind='live' AND status='open' AND external_id NOT IN ({tokens})"), {"provider": board.provider, "board": board.board_id, **ids})
            else:
                db.execute(text("UPDATE jobs SET status='closed' WHERE source_provider=:provider AND source_board_id=:board AND source_kind='live' AND status='open'"), {"provider": board.provider, "board": board.board_id})
            for job in records:
                job_id = db.execute(text("SELECT id FROM jobs WHERE company_id=:company AND external_id=:external"), {"company": company_id, "external": job.external_id}).scalar_one()
                source_exists = db.execute(text("SELECT id FROM job_sources WHERE job_id=:job_id AND source_name=:source"), {"job_id": job_id, "source": board.provider}).scalar_one_or_none()
                if source_exists:
                    db.execute(text("UPDATE job_sources SET source_url=:url,fetched_at=:fetched WHERE id=:id"), {"url": job.source_url, "fetched": finished, "id": source_exists})
                else:
                    db.execute(text("INSERT INTO job_sources(job_id,source_name,source_url,fetched_at) VALUES(:job_id,:source,:url,:fetched)"), {"job_id": job_id, "source": board.provider, "url": job.source_url, "fetched": finished})
            state = "success" if records else "empty"
            db.execute(text("UPDATE ats_sync_runs SET status=:status,finished_at=:finished,jobs_returned=:returned,jobs_upserted=:upserted,duplicates=:duplicates,retry_count=:retries WHERE id=:id"),
                       {"status": state, "finished": finished, "returned": len(records), "upserted": len(records), "duplicates": duplicate_count, "retries": retry_count, "id": run_id})
            db.execute(text("""UPDATE employer_registry SET last_successful_sync_at=:finished,last_sync_error=NULL,
              integration_status='verified_live_api' WHERE provider=:provider AND board_id=:board"""),
              {"finished": finished, "provider": board.provider, "board": board.board_id})
        return {"provider": board.provider, "board_id": board.board_id, "company": board.company, "status": state,
                "jobs_returned": len(records), "jobs_upserted": len(records), "duplicates": duplicate_count, "retry_count": retry_count,
                "normalization": {"title_present": sum(bool(job.title) for job in records),
                    "source_identifier_present": sum(bool(job.external_id) for job in records),
                    "location_present": sum(bool(job.location and job.location != "Location not listed") for job in records),
                    "description_present": sum(bool(job.description) for job in records),
                    "application_link_https": sum(urlparse(job.posting_url).scheme == "https" for job in records),
                    "publication_date_present": sum(bool(job.posted_at) for job in records)},
                "error": None, "fetched_at": finished, "http_status": status_codes[-1] if status_codes else None,
                "http_statuses": status_codes}
    except Exception as exc:
        finished = utc_now()
        retries = int(getattr(exc, "retries", retry_count))
        http_status = getattr(exc, "status_code", None)
        error = f"{type(exc).__name__}: {exc}"[:800]
        with session() as db:
            db.execute(text("UPDATE ats_sync_runs SET status='failed',finished_at=:finished,retry_count=:retries,error=:error WHERE id=:id"),
                       {"finished": finished, "retries": retries, "error": error, "id": run_id})
            db.execute(text("UPDATE employer_registry SET last_sync_error=:error WHERE provider=:provider AND board_id=:board"),
                       {"error": error, "provider": board.provider, "board": board.board_id})
        return {"provider": board.provider, "board_id": board.board_id, "company": board.company, "status": "failed",
                "jobs_returned": 0, "jobs_upserted": 0, "duplicates": 0, "retry_count": retries, "error": error,
                "fetched_at": finished, "http_status": http_status, "http_statuses": [http_status] if http_status else []}


async def refresh_configured_boards() -> list[dict]:
    register_boards()
    register_employers()
    with session() as db:
        enabled = {(row["provider"].casefold(), row["board_id"]) for row in db.execute(text("SELECT provider,board_id FROM employer_registry WHERE enabled=TRUE AND board_id IS NOT NULL")).mappings()}
    results = []
    for board in configured_boards():
        if (board.provider, board.board_id) in enabled:
            results.append(await sync_board(board))
    return results


def refresh_summary(results: list[dict]) -> dict:
    """Report whole-run state without treating a valid empty source as failure."""
    counts = {status: sum(1 for item in results if item.get("status") == status)
              for status in ("success", "empty", "failed")}
    if not results or counts["failed"] == len(results):
        state = "failed"
    elif counts["failed"]:
        state = "partially_completed"
    else:
        state = "completed"
    return {"status": state, "source_counts": counts, "enabled_sources": len(results)}


def seed_development_fixtures() -> None:
    """Create clearly labeled development-only fixtures without replacing live jobs."""
    fixtures = [
        ("Northstar Labs", "https://example.com/northstar", "fixture-northstar-01", "Product Operations Associate", "Remote, US", "Product", "Full time", "1-3 years", "Coordinate product launches, maintain operating metrics, and improve team workflows.", "https://example.com/jobs/northstar-01", "2026-12-15", 88, "Illustrative fixture score, not based on candidate facts."),
        ("Juniper Systems", "https://example.com/juniper", "fixture-juniper-02", "Customer Success Analyst", "New York, NY, Hybrid", "Customer Success", "Full time", "2+ years", "Analyze customer health signals and partner with support and product teams to improve retention.", "https://example.com/jobs/juniper-02", "2026-12-13", 74, "Illustrative fixture score, not based on candidate facts."),
        ("Atlas Works", "https://example.com/atlas", "fixture-atlas-03", "Operations Coordinator", "Austin, TX, On site", "Operations", "Contract", "Entry level", "Support scheduling, documentation, and operational reporting for a growing field team.", "https://example.com/jobs/atlas-03", "2026-12-10", 61, "Illustrative fixture score, not based on candidate facts."),
    ]
    now = utc_now()
    with session() as db:
        for company, website, external_id, title, location, department, kind, experience, description, url, posted, score, explanation in fixtures:
            db.execute(text("INSERT INTO companies(name,website) VALUES(:name,:website) ON CONFLICT(name) DO NOTHING"), {"name": company, "website": website})
            company_id = db.execute(text("SELECT id FROM companies WHERE name=:name"), {"name": company}).scalar_one()
            db.execute(text("""INSERT INTO jobs(company_id,external_id,title,location,department,employment_type,experience,description,posting_url,posted_at,source_kind,source_provider,source_board_id,source_url,fetched_at,status)
              VALUES(:company,:external,:title,:location,:department,:kind,:experience,:description,:url,:posted,'fixture','fixture','',:url,:now,'open')
              ON CONFLICT(company_id,external_id) DO NOTHING"""), {"company": company_id, "external": external_id, "title": title, "location": location, "department": department, "kind": kind, "experience": experience, "description": description, "url": url, "posted": posted, "now": now})
            job_id = db.execute(text("SELECT id FROM jobs WHERE company_id=:company AND external_id=:external"), {"company": company_id, "external": external_id}).scalar_one()
            db.execute(text("INSERT INTO job_matches(job_id,score,explanation,evaluated_at) VALUES(:job,:score,:explanation,:now) ON CONFLICT(job_id) DO NOTHING"), {"job": job_id, "score": score, "explanation": explanation, "now": now})
        job_id = db.execute(text("SELECT id FROM jobs WHERE external_id='fixture-northstar-01'")).scalar_one()
        existing = db.execute(text("SELECT id FROM applications WHERE idempotency_key='fixture-app-northstar'")).scalar_one_or_none()
        if not existing:
            app_id = db.execute(text("INSERT INTO applications(job_id,status,idempotency_key,last_activity_at) VALUES(:job,'prepared','fixture-app-northstar',:now) RETURNING id"), {"job": job_id, "now": now}).scalar_one()
            db.execute(text("INSERT INTO application_events(application_id,event_type,detail,created_at) VALUES(:app,'prepared','Development fixture application; no employer submission occurred.',:now)"), {"app": app_id, "now": now})
            db.execute(text("INSERT INTO pending_tasks(application_id,title,description,status,created_at) VALUES(:app,'Confirm years of product operations experience','Fixture task; resolve only after candidate verification.','pending',:now)"), {"app": app_id, "now": now})


def get_discovery_schedule(default_interval_minutes: int = 360) -> dict:
    with session() as db:
        row = db.execute(text("SELECT id,interval_minutes,last_run_at,last_success_at,next_run_at,last_status,last_summary_json FROM discovery_schedule WHERE id=1")).mappings().first()
        if not row:
            db.execute(text("INSERT INTO discovery_schedule(id,interval_minutes) VALUES(1,:interval) ON CONFLICT(id) DO NOTHING"), {"interval": default_interval_minutes})
            row = db.execute(text("SELECT id,interval_minutes,last_run_at,last_success_at,next_run_at,last_status,last_summary_json FROM discovery_schedule WHERE id=1")).mappings().first()
    data = dict(row)
    data["last_summary"] = json.loads(data.pop("last_summary_json") or "{}")
    return data


def record_discovery_run(results: list[dict], *, interval_minutes: int = 360) -> dict:
    from datetime import timedelta

    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    next_run = (now_dt + timedelta(minutes=interval_minutes)).isoformat()
    summary = refresh_summary(results)
    last_success = now if summary["status"] in ("completed", "partially_completed") else None
    with session() as db:
        prev = db.execute(text("SELECT last_success_at FROM discovery_schedule WHERE id=1")).scalar_one_or_none()
        db.execute(text("""INSERT INTO discovery_schedule(id,interval_minutes,last_run_at,last_success_at,next_run_at,last_status,last_summary_json)
            VALUES(1,:interval,:now,:last_ok,:next,:status,:summary)
            ON CONFLICT(id) DO UPDATE SET interval_minutes=excluded.interval_minutes,last_run_at=excluded.last_run_at,
            last_success_at=COALESCE(excluded.last_success_at,discovery_schedule.last_success_at),
            next_run_at=excluded.next_run_at,last_status=excluded.last_status,last_summary_json=excluded.last_summary_json"""), {
            "interval": interval_minutes, "now": now, "last_ok": last_success or prev, "next": next_run,
            "status": summary["status"], "summary": json.dumps(summary),
        })
    return get_discovery_schedule(interval_minutes)


async def run_scheduled_discovery_if_due(*, interval_minutes: int = 360) -> dict:
    sched = get_discovery_schedule(interval_minutes)
    now = utc_now()
    if sched.get("next_run_at") and str(sched["next_run_at"]) > now:
        return {"ran": False, "schedule": sched}
    results = await refresh_configured_boards()
    updated = record_discovery_run(results, interval_minutes=int(sched.get("interval_minutes") or interval_minutes))
    return {"ran": True, "summary": refresh_summary(results), "schedule": updated, "items": results}
