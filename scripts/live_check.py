"""Read public ATS postings and verify idempotent local upserts; never submits applications."""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from careerops.db import migrate
from careerops.integrations.ats import configured_boards
from careerops.integrations.discovery import register_boards, register_employers, sync_board
from careerops.db import session
from sqlalchemy import text


def check_dns(host: str) -> dict:
    try:
        addresses = sorted({row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
        return {"status": "resolved", "addresses": addresses}
    except OSError as exc:
        return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}


async def run() -> dict:
    migrate()
    register_boards()
    register_employers()
    configured = {(board.provider, board.board_id): board for board in configured_boards()}
    with session() as db:
        employers = [dict(row) for row in db.execute(text("SELECT name,career_url,provider,board_id,source_url,source_provenance,integration_status,enabled,registry_group FROM employer_registry ORDER BY registry_group,name")).mappings()]
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "read_only_requests": True, "employers": []}
    for employer in employers:
        board = configured.get(((employer["provider"] or "").casefold(), employer["board_id"]))
        if not employer["enabled"] or board is None:
            report["employers"].append({**employer,"request_result":"disabled" if not employer["enabled"] else "unsupported",
                "jobs_returned":0,"jobs_stored_or_updated":0,"duplicates":0,"retry_count":0,"error":None,
                "note":"No request made: source is disabled or has no verified public connector."})
            continue
        host = urlparse(board.request_url).hostname or ""
        dns = check_dns(host)
        first = await sync_board(board)
        repeat = await sync_board(board) if first["status"] in {"success", "empty"} else None
        report["employers"].append({
            **employer,
            "provider": board.provider,
            "employer": board.company,
            "board_id": board.board_id,
            "region": board.region,
            "endpoint_host": host,
            "dns": dns,
            "request_result": first["status"],
            "http_status": first.get("http_status"),
            "jobs_returned": first["jobs_returned"],
            "jobs_stored_or_updated": first["jobs_upserted"],
            "normalized_field_counts": first.get("normalization", {}),
            "duplicates": first["duplicates"],
            "retry_count": first["retry_count"],
            "error": first["error"],
            "fetched_at": first["fetched_at"],
            "repeat_result": repeat["status"] if repeat else None,
            "repeat_http_status": repeat["http_status"] if repeat else None,
            "repeat_duplicates": repeat["duplicates"] if repeat else None,
            "repeat_retry_count": repeat["retry_count"] if repeat else None,
            "repeat_error": repeat["error"] if repeat else None,
        })
    report["all_sources_succeeded"] = all(row["request_result"] in {"success", "empty", "disabled", "unsupported"} for row in report["employers"])
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional path to save the JSON report")
    args = parser.parse_args()
    report = asyncio.run(run())
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if report["all_sources_succeeded"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
