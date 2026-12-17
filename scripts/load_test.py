#!/usr/bin/env python3
"""Loopback load test for ShortLink API.

Run against a server with raised rate limits, for example:
  RATE_LIMIT_REQUESTS=1000000 API_IP_RATE_LIMIT_REQUESTS=1000000 \
  AUTH_RATE_LIMIT_REQUESTS=1000 REDIRECT_RATE_LIMIT_REQUESTS=1000000 \
  python scripts/load_test.py
"""

import argparse
import asyncio
import json
import math
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Awaitable, Callable

import httpx


@dataclass
class ScenarioResult:
    scenario: str
    requests: int
    concurrency: int
    failures: int
    elapsed_seconds: float
    requests_per_second: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float


def percentile(sorted_values: list[float], percent: float) -> float:
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(percent / 100.0 * len(sorted_values)))
    return sorted_values[min(len(sorted_values) - 1, rank - 1)]


async def run_scenario(
    name: str,
    total_requests: int,
    concurrency: int,
    call: Callable[[int], Awaitable[int]],
) -> ScenarioResult:
    semaphore = asyncio.Semaphore(concurrency)
    latencies_ms: list[float] = []
    failures = 0

    async def one(index: int) -> None:
        nonlocal failures
        async with semaphore:
            started = time.perf_counter()
            try:
                status_code = await call(index)
                elapsed_ms = (time.perf_counter() - started) * 1000
                latencies_ms.append(elapsed_ms)
                if status_code >= 400:
                    failures += 1
            except Exception:
                failures += 1

    started = time.perf_counter()
    await asyncio.gather(*(one(index) for index in range(total_requests)))
    elapsed = time.perf_counter() - started

    latencies_ms.sort()
    return ScenarioResult(
        scenario=name,
        requests=total_requests,
        concurrency=concurrency,
        failures=failures,
        elapsed_seconds=round(elapsed, 3),
        requests_per_second=round(total_requests / elapsed, 1) if elapsed > 0 else 0.0,
        p50_ms=round(percentile(latencies_ms, 50), 2),
        p95_ms=round(percentile(latencies_ms, 95), 2),
        p99_ms=round(percentile(latencies_ms, 99), 2),
        max_ms=round(latencies_ms[-1], 2) if latencies_ms else 0.0,
    )


async def count_links(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    total = 0
    cursor = None
    while True:
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        response = await client.get("/api/v1/links", params=params, headers=headers)
        response.raise_for_status()
        body = response.json()
        total += len(body["items"])
        if not body["has_more"]:
            return total
        cursor = body["next_cursor"]


async def main(args: argparse.Namespace) -> int:
    base_url = args.base_url.rstrip("/")
    run_id = uuid.uuid4().hex[:10]
    limits = httpx.Limits(
        max_connections=args.concurrency + 10,
        max_keepalive_connections=args.concurrency + 10,
    )
    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(20.0),
        limits=limits,
        follow_redirects=False,
    ) as client:
        register = await client.post(
            "/api/v1/auth/register",
            json={"email": f"load-{run_id}@example.com", "password": "load-test-password-123"},
        )
        register.raise_for_status()
        token = register.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        link_response = await client.post(
            "/api/v1/links",
            json={
                "long_url": "https://example.com/load-test-destination",
                "slug": f"load-{run_id}",
            },
            headers=headers,
        )
        link_response.raise_for_status()
        link = link_response.json()
        slug = link["slug"]

        setup_count = 0
        for index in range(25):
            create = await client.post(
                "/api/v1/links",
                json={"long_url": f"https://example.com/setup/{run_id}/{index}"},
                headers=headers,
            )
            create.raise_for_status()
            setup_count += 1

        results: list[ScenarioResult] = []

        if args.redirects > 0:
            redirect_result = await run_scenario(
                "redirect",
                args.redirects,
                args.concurrency,
                lambda _: _redirect(client, slug),
            )
            results.append(redirect_result)

        if args.reads > 0:
            read_result = await run_scenario(
                "list_links",
                args.reads,
                args.concurrency,
                lambda _: _read_links(client, headers),
            )
            results.append(read_result)

        if args.writes > 0:
            write_result = await run_scenario(
                "create_link",
                args.writes,
                args.concurrency,
                lambda index: _create_link(client, headers, run_id, index),
            )
            results.append(write_result)

        stats = (await client.get(f"/api/v1/links/{link['id']}/stats", headers=headers)).json()
        final_link_count = await count_links(client, headers)
        expected_links = 1 + setup_count + args.writes
        expected_clicks = args.redirects

        report = {
            "base_url": base_url,
            "settings": {
                "redirect_requests": args.redirects,
                "read_requests": args.reads,
                "write_requests": args.writes,
                "concurrency": args.concurrency,
            },
            "scenarios": [asdict(result) for result in results],
            "verification": {
                "expected_links": expected_links,
                "actual_links": final_link_count,
                "expected_clicks": expected_clicks,
                "actual_clicks": stats["click_count"],
                "links_match": final_link_count == expected_links,
                "clicks_match": stats["click_count"] == expected_clicks,
            },
        }
        print(json.dumps(report, indent=2))
        return 0 if report["verification"]["links_match"] and report["verification"]["clicks_match"] else 1


async def _redirect(client: httpx.AsyncClient, slug: str) -> int:
    response = await client.get(
        f"/{slug}",
        headers={"user-agent": "ShortLinkLoadTest/1.0"},
    )
    return response.status_code


async def _read_links(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    response = await client.get("/api/v1/links", params={"limit": 20}, headers=headers)
    return response.status_code


async def _create_link(
    client: httpx.AsyncClient, headers: dict[str, str], run_id: str, index: int
) -> int:
    response = await client.post(
        "/api/v1/links",
        json={"long_url": f"https://example.com/load/{run_id}/{index}"},
        headers=headers,
    )
    return response.status_code


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--redirects", type=int, default=2000)
    parser.add_argument("--reads", type=int, default=1000)
    parser.add_argument("--writes", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=40)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
