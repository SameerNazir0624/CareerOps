from __future__ import annotations

import asyncio
from careerops.db import dispose_engines, migrate
from careerops.integrations.ats import Board, normalize_jobs
from careerops.integrations.discovery import (
    get_discovery_schedule,
    is_excluded_employer,
    record_discovery_run,
    sync_board,
)


def test_amazon_jobs_adapter_normalizes_public_search_json():
    board = Board(
        provider="amazon_jobs",
        board_id="india-data-engineer",
        company="Amazon",
        website="https://www.amazon.jobs",
        careers_url="https://www.amazon.jobs/en/",
        identifier_source_url="https://www.amazon.jobs/en/search.json",
    )
    raw = [{
        "id_icims": "10624190",
        "title": "Data Engineer I, Translation Services Data and Analytics",
        "normalized_location": "Hyderabad, TS, IND",
        "job_category": "Data Science",
        "job_schedule_type": "Full time",
        "description": "<p>Build scalable data pipelines.</p>",
        "basic_qualifications": "<ul><li>1+ years of data engineering experience</li><li>SQL and Python</li></ul>",
        "preferred_qualifications": "Spark and EMR",
        "job_path": "/en/jobs/10624190/data-engineer-i-translation-services-data-and-analytics",
        "posted_date": "December 9, 2026",
    }]
    records, dupes = normalize_jobs(board, raw)
    assert dupes == 0
    assert len(records) == 1
    r = records[0]
    assert r.external_id == "10624190"
    assert r.company == "Amazon"
    assert "Hyderabad" in r.location
    assert "1+ years of data engineering experience" in r.description
    assert r.posting_url == "https://www.amazon.jobs/en/jobs/10624190/data-engineer-i-translation-services-data-and-analytics"


def test_capgemini_excluded_and_discovery_schedule_persists(monkeypatch, tmp_path):
    db_file = tmp_path / "sched.sqlite3"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    dispose_engines()
    migrate()

    assert is_excluded_employer("Capgemini") is True
    assert is_excluded_employer("Capgemini India") is True
    assert is_excluded_employer("Amazon") is False

    cap_board = Board(
        provider="greenhouse",
        board_id="capgemini",
        company="Capgemini",
        website="https://www.capgemini.com",
        careers_url="https://www.capgemini.com/careers",
        identifier_source_url="https://www.capgemini.com/careers",
    )
    res = asyncio.run(sync_board(cap_board))
    assert res["status"] == "excluded"

    sched = get_discovery_schedule(360)
    assert sched["interval_minutes"] == 360
    assert sched["last_run_at"] is None

    record_discovery_run([{"provider": "amazon_jobs", "status": "success", "jobs_returned": 10}])
    # Simulate backend restart
    dispose_engines()
    after = get_discovery_schedule(360)
    assert after["last_status"] == "completed"
    assert after["last_success_at"] is not None
    assert after["next_run_at"] is not None
    dispose_engines()
