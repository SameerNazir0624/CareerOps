from __future__ import annotations

import asyncio

import httpx
import pytest
import careerops.integrations.ats as ats

from careerops.integrations.ats import Board, SourceError, _request_json, fetch_board, normalize_jobs


def board(provider: str) -> Board:
    return Board(provider, "sample", "Sample Co", "https://sample.example", "https://sample.example/careers", "https://sample.example/careers")


def test_greenhouse_numeric_ids_normalize_and_deduplicate():
    jobs, duplicates = normalize_jobs(board("greenhouse"), [
        {"id": 1234, "title": "Engineer", "absolute_url": "https://jobs.example/1234", "content": "<p>Build things</p>"},
        {"id": 1234, "title": "Engineer", "absolute_url": "https://jobs.example/1234"},
    ])
    assert len(jobs) == 1
    assert jobs[0].external_id == "1234"
    assert jobs[0].description == "Build things"
    assert jobs[0].posting_url == "https://jobs.example/1234"
    assert duplicates == 1


def test_ashby_malformed_response_is_rejected():
    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"jobs": "unexpected"}))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(SourceError, match="jobs list"):
                await fetch_board(board("ashby"), client)
    asyncio.run(run())


def test_timeout_and_429_retry_then_success():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("slow source")
        if calls == 2:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"jobs": []})

    async def run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            from careerops.integrations.ats import _request_json
            payload, retries, status = await _request_json(client, "https://api.example/jobs")
            assert payload == {"jobs": []}
            assert retries == 2
            assert status == 200
    asyncio.run(run())
    assert calls == 3


def test_server_error_is_retried_then_reported():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(503, text="temporarily unavailable")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(SourceError) as error:
                await _request_json(client, "https://api.example/jobs")
            assert error.value.retries == 2
            assert error.value.status_code == 503
    asyncio.run(run())
    assert calls == 3


def test_non_json_response_is_rejected():
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="not json"))) as client:
            with pytest.raises(SourceError, match="valid JSON"):
                await _request_json(client, "https://api.example/jobs")
    asyncio.run(run())


def test_oversized_response_is_rejected_before_json_parse(monkeypatch):
    monkeypatch.setattr(ats, "MAX_RESPONSE_BYTES", 10)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 11))) as client:
            with pytest.raises(SourceError, match="byte limit"):
                await _request_json(client, "https://api.example/jobs")
    asyncio.run(run())


def test_remotive_and_arbeitnow_normalization():
    remotive_board = Board("remotive", "data", "Remotive", "https://remotive.com", "https://remotive.com/remote-jobs/data", "https://remotive.com/api/remote-jobs")
    records, dupes = ats.normalize_jobs(remotive_board, [{
        "id": 901,
        "title": "Data Engineer",
        "company_name": "DataCorp",
        "category": "Data",
        "candidate_required_location": "India",
        "description": "<p>Python and SQL required.</p>",
        "url": "https://remotive.com/remote-jobs/data/901",
        "job_type": "full_time",
        "publication_date": "2026-12-19",
    }])
    assert dupes == 0
    assert len(records) == 1
    assert records[0].external_id == "901"
    assert records[0].location == "India"
    assert "DataCorp" in records[0].department

    arbeitnow_board = Board("arbeitnow", "public", "Arbeitnow", "https://www.arbeitnow.com", "https://www.arbeitnow.com/jobs", "https://www.arbeitnow.com/api/job-board-api")
    a_records, _ = ats.normalize_jobs(arbeitnow_board, [{
        "slug": "python-data-engineer-1",
        "title": "Python Data Engineer",
        "company_name": "CloudCo",
        "tags": ["Data Engineering", "Python"],
        "location": "Berlin",
        "remote": True,
        "description": "<p>AWS and Snowflake.</p>",
        "url": "https://www.arbeitnow.com/jobs/python-data-engineer-1",
        "job_types": ["Full time"],
        "created_at": 1766000000,
    }])
    assert len(a_records) == 1
    assert a_records[0].external_id == "python-data-engineer-1"
    assert "CloudCo" in a_records[0].department
