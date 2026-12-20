"""Read-only adapters for documented Greenhouse, Ashby, and Lever postings APIs."""

from __future__ import annotations

import asyncio
import html
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

BOARDS_PATH = Path(__file__).resolve().parents[1] / "boards.json"
TIMEOUT = httpx.Timeout(15.0, connect=8.0)
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_RETRIES = 2


@dataclass(frozen=True)
class Board:
    provider: str
    board_id: str
    company: str
    website: str
    careers_url: str
    identifier_source_url: str
    region: str = "global"

    @property
    def request_url(self) -> str:
        if self.provider == "greenhouse":
            return f"https://boards-api.greenhouse.io/v1/boards/{self.board_id}/jobs?content=true"
        if self.provider == "ashby":
            return f"https://api.ashbyhq.com/posting-api/job-board/{self.board_id}"
        if self.provider == "lever":
            host = "api.eu.lever.co" if self.region == "eu" else "api.lever.co"
            return f"https://{host}/v0/postings/{self.board_id}?mode=json&limit=100"
        if self.provider == "remotive":
            return f"https://remotive.com/api/remote-jobs?category={self.board_id}&limit=50"
        if self.provider == "arbeitnow":
            return "https://www.arbeitnow.com/api/job-board-api"
        if self.provider == "amazon_jobs":
            from urllib.parse import quote_plus
            return f"https://www.amazon.jobs/en/search.json?base_query={quote_plus('Data Engineer')}&loc_query={quote_plus('India')}&result_limit=50"
        raise ValueError(f"Unsupported ATS provider: {self.provider}")


@dataclass(frozen=True)
class JobRecord:
    external_id: str
    title: str
    company: str
    location: str
    department: str
    employment_type: str
    description: str
    description_html: str
    posting_url: str
    posted_at: str
    source_provider: str
    source_board_id: str
    source_url: str


class SourceError(RuntimeError):
    def __init__(self, message: str, retries: int = 0, status_code: int | None = None):
        super().__init__(message)
        self.retries = retries
        self.status_code = status_code


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.parts.append(data.strip())


def strip_html(value: str) -> str:
    parser = _PlainText()
    parser.feed(value)
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def configured_boards() -> list[Board]:
    payload = json.loads(BOARDS_PATH.read_text(encoding="utf-8"))
    boards = []
    for item in payload["boards"]:
        provider = item["provider"]
        if provider not in {"greenhouse", "ashby", "lever", "remotive", "arbeitnow"}:
            continue
        boards.append(Board(**{**item, "region": item.get("region", "global")}))
    return boards


async def _request_json(client: httpx.AsyncClient, url: str, *, headers: dict[str, str] | None = None) -> tuple[Any, int, int]:
    retries = 0
    for attempt in range(MAX_RETRIES + 1):
        try:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt < MAX_RETRIES:
                        retries += 1
                        retry_after = response.headers.get("Retry-After", "")
                        delay = min(3.0, max(0.25, float(retry_after))) if retry_after.isdigit() else 0.25 * (2 ** attempt)
                        await asyncio.sleep(delay)
                        continue
                if response.status_code < 200 or response.status_code >= 300:
                    raise SourceError(f"HTTP {response.status_code}", retries, response.status_code)
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise SourceError(f"Response exceeded {MAX_RESPONSE_BYTES} byte limit", retries)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            if attempt < MAX_RETRIES:
                retries += 1
                await asyncio.sleep(0.25 * (2 ** attempt))
                continue
            raise SourceError(f"{type(exc).__name__}: {exc}", retries) from exc
        try:
            return json.loads(raw), retries, response.status_code
        except ValueError as exc:
            raise SourceError("Response was not valid JSON", retries) from exc
    raise SourceError("Request attempts exhausted", retries)


def _string(value: Any, fallback: str = "") -> str:
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _identifier(value: Any) -> str:
    # Greenhouse uses integer job IDs while Ashby and Lever commonly use strings.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def _url(value: Any, fallback: str) -> str:
    candidate = _string(value, fallback)
    parsed = urlparse(candidate)
    return candidate if parsed.scheme == "https" and parsed.netloc else fallback


async def _lever_jobs(client: httpx.AsyncClient, board: Board) -> tuple[list[dict], int, list[int]]:
    all_jobs: list[dict] = []
    retries = 0
    status_codes: list[int] = []
    skip = 0
    for _ in range(100):
        host = "api.eu.lever.co" if board.region == "eu" else "api.lever.co"
        url = f"https://{host}/v0/postings/{board.board_id}?mode=json&limit=100&skip={skip}"
        payload, used, status_code = await _request_json(client, url)
        retries += used
        status_codes.append(status_code)
        if not isinstance(payload, list):
            raise SourceError("Lever response shape was not a job list", retries)
        all_jobs.extend(item for item in payload if isinstance(item, dict))
        if len(payload) < 100:
            return all_jobs, retries, status_codes
        skip += len(payload)
    raise SourceError("Lever pagination exceeded 100 pages", retries)


async def fetch_board(board: Board, client: httpx.AsyncClient | None = None) -> tuple[list[JobRecord], int, int, list[int]]:
    owned = client is None
    # Public ATS endpoints are directly reachable from the local runtime.
    # Inherited HTTP(S)_PROXY values can point at an unavailable proxy
    # and make every request fail before DNS/TLS. Keep TLS verification enabled
    # while making these public source requests directly.
    session = client or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False, headers={"Accept": "application/json", "User-Agent": "CareerOps/0.1 (+public job discovery)"})
    try:
        if board.provider == "lever":
            raw_jobs, retries, status_codes = await _lever_jobs(session, board)
        else:
            payload, retries, status_code = await _request_json(session, board.request_url)
            status_codes = [status_code]
            raw_jobs = payload.get("data") if board.provider == "arbeitnow" and isinstance(payload, dict) else payload.get("jobs") if isinstance(payload, dict) else None
            if not isinstance(raw_jobs, list):
                raise SourceError(f"{board.provider} response did not contain a jobs list", retries)
        records, duplicates = normalize_jobs(board, raw_jobs)
        return records, retries, duplicates, status_codes
    finally:
        if owned:
            await session.aclose()


def normalize_jobs(board: Board, raw_jobs: list[dict]) -> tuple[list[JobRecord], int]:
    records: list[JobRecord] = []
    seen: set[str] = set()
    duplicates = 0
    for item in raw_jobs:
        if board.provider == "greenhouse":
            external_id = _identifier(item.get("id"))
            departments = item.get("departments") or []
            offices = item.get("offices") or []
            department = ", ".join(_string(x.get("name")) for x in departments if isinstance(x, dict) and _string(x.get("name")))
            location = ", ".join(_string(x.get("location") or x.get("name")) for x in offices if isinstance(x, dict) and _string(x.get("location") or x.get("name")))
            content = _string(item.get("content"))
            posting_url = _url(item.get("absolute_url"), board.careers_url)
            employment_type = _string(item.get("employment_type"), "Unknown")
            posted_at = _string(item.get("updated_at") or item.get("first_published"))
            description_html = content
            description = strip_html(content)
        elif board.provider == "ashby":
            external_id = _identifier(item.get("id"))
            department = _string(item.get("department") or item.get("team"))
            location = _string(item.get("location"))
            description_html = _string(item.get("descriptionHtml"))
            description = _string(item.get("descriptionPlain"), strip_html(description_html))
            posting_url = _url(item.get("applyUrl") or item.get("jobUrl"), board.careers_url)
            employment_type = _string(item.get("employmentType"), "Unknown")
            posted_at = _string(item.get("publishedAt"))
        elif board.provider == "remotive":
            external_id = _identifier(item.get("id"))
            employer_name = _string(item.get("company_name"))
            category = _string(item.get("category"))
            department = " · ".join(p for p in (employer_name, category) if p)
            location = _string(item.get("candidate_required_location"), "Remote")
            description_html = _string(item.get("description"))
            description = strip_html(description_html)
            posting_url = _url(item.get("url"), board.careers_url)
            employment_type = _string(item.get("job_type"), "Unknown")
            posted_at = _string(item.get("publication_date"))
        elif board.provider == "amazon_jobs":
            external_id = _identifier(item.get("id_icims") or item.get("id"))
            department = _string(item.get("job_category"))
            location = _string(item.get("normalized_location") or item.get("location"))
            desc_parts = [
                strip_html(_string(item.get("description"))),
                strip_html(_string(item.get("basic_qualifications"))),
                strip_html(_string(item.get("preferred_qualifications"))),
            ]
            description = "\n\n".join(part for part in desc_parts if part)
            description_html = _string(item.get("description"))
            job_path = _string(item.get("job_path"))
            posting_url = _url(f"https://www.amazon.jobs{job_path}" if job_path.startswith("/") else job_path, board.careers_url)
            employment_type = _string(item.get("job_schedule_type"), "Full time")
            posted_at = _string(item.get("posted_date"))
        elif board.provider == "arbeitnow":
            external_id = _identifier(item.get("slug"))
            employer_name = _string(item.get("company_name"))
            tags = ", ".join(str(t) for t in (item.get("tags") or []) if isinstance(t, str))
            department = " · ".join(p for p in (employer_name, tags) if p)
            location = _string(item.get("location"), "Remote" if item.get("remote") else "Location not listed")
            description_html = _string(item.get("description"))
            description = strip_html(description_html)
            posting_url = _url(item.get("url"), board.careers_url)
            employment_type = ", ".join(str(t) for t in (item.get("job_types") or []) if isinstance(t, str)) or "Unknown"
            created = item.get("created_at")
            posted_at = str(created) if isinstance(created, (str, int, float)) else ""
        else:
            external_id = _identifier(item.get("id"))
            categories = item.get("categories") if isinstance(item.get("categories"), dict) else {}
            department = _string(categories.get("department") or categories.get("team"))
            location = _string(categories.get("location"))
            description_html = _string(item.get("description"))
            description = _string(item.get("descriptionPlain"), strip_html(description_html))
            posting_url = _url(item.get("applyUrl") or item.get("hostedUrl"), board.careers_url)
            employment_type = _string(categories.get("commitment"), "Unknown")
            created = item.get("createdAt")
            posted_at = str(created) if isinstance(created, (str, int, float)) else ""
        if not external_id or not _string(item.get("text") or item.get("title")):
            continue
        if external_id in seen:
            duplicates += 1
            continue
        seen.add(external_id)
        records.append(JobRecord(
            external_id=external_id,
            title=_string(item.get("text") or item.get("title"), "Untitled role"),
            company=board.company,
            location=location or "Location not listed",
            department=department or "",
            employment_type=employment_type or "Unknown",
            description=description,
            description_html=description_html,
            posting_url=posting_url,
            posted_at=posted_at,
            source_provider=board.provider,
            source_board_id=board.board_id,
            source_url=board.request_url.split("?", 1)[0],
        ))
    return records, duplicates
