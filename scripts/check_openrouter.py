"""Make exactly one budget-reserved OpenRouter free-route verification request."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from careerops.env import load_root_env  # noqa: E402

load_root_env(ROOT / ".env")

from careerops.db import migrate  # noqa: E402
from careerops.openrouter import MODEL, ProviderError, send_free_chat  # noqa: E402


def classify_failure(status_code: int | None, reason: str) -> str:
    if status_code in {401, 403}:
        return "authentication"
    if status_code == 429:
        return "rate limit"
    if status_code == 402:
        return "quota/credits"
    if reason == "request timed out":
        return "timeout"
    if reason == "provider returned an empty response":
        return "empty response"
    if reason in {"provider returned an invalid response", "provider returned no choices",
                  "provider refused the request", "provider response was truncated",
                  "provider response was filtered", "provider returned a tool call without an answer",
                  "provider generation failed"}:
        return "malformed response"
    if reason == "network request failed" or (status_code is not None and status_code >= 500):
        return "provider unavailable"
    return "unknown"


async def main() -> int:
    if not os.getenv("OPENROUTER_API_KEY", "").strip():
        print("Provider: OpenRouter")
        print(f"Requested route: {MODEL}")
        print("API key configured: no")
        print("Result: FAILURE, no request sent")
        return 2

    print("Provider: OpenRouter")
    print(f"Requested route: {MODEL}")
    print("API key configured: yes (value withheld)")
    try:
        migrate()
    except Exception as exc:
        print(f"Result: FAILURE, local database/migration error ({type(exc).__name__})")
        return 2

    messages = [
        {"role": "system", "content": "Return only a JSON object with connected set to true and message set to OpenRouter connection verified."},
        {"role": "user", "content": "Confirm this connection with the requested JSON object."},
    ]
    started = time.perf_counter()
    try:
        result = await send_free_chat(messages, sum(len(item["content"]) for item in messages))
    except HTTPException as exc:
        elapsed = (time.perf_counter() - started) * 1000
        print(f"HTTP status: {exc.status_code} (local budget/configuration check)")
        print(f"Latency: {elapsed:.0f} ms")
        print("Failure classification: local budget/configuration")
        print(f"Sanitized error: {str(exc.detail)[:180]}")
        print("Result: FAILURE, no provider retry attempted")
        return 1
    except ProviderError as exc:
        elapsed = (time.perf_counter() - started) * 1000
        status = str(exc.status_code) if exc.status_code is not None else "unavailable"
        print(f"HTTP status: {status}")
        if exc.model:
            print(f"Actual model: {exc.model}")
        if exc.diagnostics.get("provider"):
            print(f"Actual provider: {exc.diagnostics['provider']}")
        if exc.diagnostics.get("generation_id"):
            print(f"Generation ID: {exc.diagnostics['generation_id']}")
        if exc.diagnostics.get("finish_reason"):
            print(f"Finish reason: {exc.diagnostics['finish_reason']}")
        if "assistant_content_nonempty" in exc.diagnostics:
            state = "non-empty" if exc.diagnostics["assistant_content_nonempty"] else "empty"
            print(f"Assistant text: {state} ({exc.diagnostics.get('assistant_content_chars', 0)} characters)")
        print("Response validation: failed")
        print(f"Latency: {elapsed:.0f} ms")
        print(f"Failure classification: {classify_failure(exc.status_code, exc.reason)}")
        print(f"Token usage: prompt={exc.usage.get('prompt_tokens', 'unavailable')}, completion={exc.usage.get('completion_tokens', 'unavailable')}, total={exc.usage.get('total_tokens', 'unavailable')}")
        print(f"Sanitized error: {exc.reason}")
        print("Result: FAILURE")
        return 1
    except Exception as exc:
        elapsed = (time.perf_counter() - started) * 1000
        print("HTTP status: unavailable")
        print(f"Latency: {elapsed:.0f} ms")
        print("Failure classification: unknown")
        print(f"Sanitized error: local request setup failed ({type(exc).__name__})")
        print("Result: FAILURE")
        return 1

    elapsed = (time.perf_counter() - started) * 1000
    try:
        answer = json.loads(result["content"])
        valid = (result.get("finish_reason") == "stop" and isinstance(answer, dict)
                 and answer.get("connected") is True and isinstance(answer.get("message"), str)
                 and bool(answer["message"].strip()))
    except (TypeError, ValueError):
        valid = False
    usage = result.get("usage", {})
    print(f"HTTP status: {result['status_code']}")
    print(f"Actual model: {result['model']}")
    print(f"Actual provider: {result.get('provider') or 'unavailable'}")
    print(f"Generation ID: {result.get('generation_id') or 'unavailable'}")
    print(f"Finish reason: {result.get('finish_reason') or 'unavailable'}")
    print(f"Latency: {elapsed:.0f} ms")
    print(f"Token usage: prompt={usage.get('prompt_tokens', 'unavailable')}, completion={usage.get('completion_tokens', 'unavailable')}, total={usage.get('total_tokens', 'unavailable')}")
    print(f"Reasoning tokens: {result.get('reasoning_tokens') if result.get('reasoning_tokens') is not None else 'unavailable'}")
    print(f"Response validation: {'passed' if valid else 'failed'}")
    print(f"Result: {'SUCCESS' if valid else 'FAILURE'}")
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
