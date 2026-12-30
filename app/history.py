"""Temperature history for the page, read back from the Prometheus that scrapes /metrics.

The app keeps no history of its own. With PROMETHEUS_URL set, `GET /api/history` runs a
fixed set of queries there and the page draws them; without it the page shows no history.

Anyone who can open the page can call this, so nothing from the request reaches the
query: the range is one of RANGES, and each answer is reused for CACHE_SECONDS however
many phones ask. What went wrong is only logged, never sent to the page.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
import zlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

log = logging.getLogger(__name__)

# name -> (seconds back, seconds per point). A point averages the readings in its step, so
# a short pump run still shows on the 7-day graph.
RANGES = {"day": (24 * 3600, 600), "week": (7 * 24 * 3600, 3600)}
CACHE_SECONDS = 60
RETRY_SECONDS = 15        # after a failure, wait this long before asking again
TIMEOUT_SECONDS = 8.0
MAX_BYTES = 1_000_000    # a week is about 20 kB; more than this isn't our answer

Fetch = Callable[[dict[str, Any]], Awaitable[Any]]


class HistoryUnavailable(Exception):
    """Prometheus didn't give a usable answer (the reason is in the log)."""


def queries(selector: str, unit: str, step: int) -> dict[str, str]:
    """`max` merges the series a pod restart or a new container leaves behind."""
    labels = ",".join(x for x in (selector.strip().strip(","), f'unit="{unit}"') if x)
    return {
        "water": f"max by (body) (avg_over_time(jandy_water_temperature{{{labels}}}[{step}s]))",
        "air": f"max(avg_over_time(jandy_air_temperature{{{labels}}}[{step}s]))",
    }


def _points(result: dict[str, Any]) -> list[list[float]]:
    out = []
    for t, v in result["values"]:
        value = float(v)
        if math.isfinite(value):
            out.append([int(float(t)), round(value, 1)])
    return out


def _plain(body: bytes, encoding: str) -> bytes:
    """Undo gzip from a proxy that compresses anyway, under the same size limit."""
    if encoding.strip().lower() in ("", "identity"):
        return body
    if encoding.strip().lower() != "gzip":
        raise ValueError("the answer is compressed in a way this can't read")
    try:
        out = zlib.decompressobj(31).decompress(body, MAX_BYTES + 1)
    except zlib.error:
        raise ValueError("the answer is damaged") from None
    if len(out) > MAX_BYTES:
        raise ValueError("the answer is too big")
    return out


def _reason(body: bytes) -> str:
    """What Prometheus says is wrong with a query (a mistyped selector). Only its own error
    field: another server's page could repeat the request, password included."""
    try:
        said = json.loads(body)
        return f": {str(said['error'])[:200]!r}" if said["status"] == "error" and said["errorType"] else ""
    except (ValueError, KeyError, TypeError):
        return ""


def _matrix(raw: Any) -> list[dict[str, Any]]:
    if raw["status"] != "success" or raw["data"]["resultType"] != "matrix":
        raise ValueError("not a range query result")
    return raw["data"]["result"]


class History:
    def __init__(self, url: str = "", selector: str = "", *, fetch: Fetch | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._url = url.strip().rstrip("/")
        if self._url and not self._url.startswith(("http://", "https://")):
            # Not logged as typed: it may hold a password.
            log.error("PROMETHEUS_URL must start with http:// or https://; "
                      "the page shows no temperature history")
            self._url = ""
        self._selector = selector
        self._fetch = fetch or self._query_range
        self._clock = clock
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        # (range, unit) -> (use until, answer; None = it failed)
        self._cache: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> History:
        return cls(environ.get("PROMETHEUS_URL", ""), environ.get("PROMETHEUS_SELECTOR", ""))

    @property
    def enabled(self) -> bool:
        return bool(self._url)

    async def _query_range(self, params: dict[str, Any]) -> Any:
        # httpx's timeout is per read; bound the whole request too, since others wait on it.
        async with asyncio.timeout(TIMEOUT_SECONDS + 2), httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            # Read raw and uncompressed, and stop early: parsing a huge answer would hold up
            # the whole app, pool controls included.
            body = bytearray()
            async with client.stream("GET", f"{self._url}/api/v1/query_range", params=params,
                                     headers={"Accept-Encoding": "identity"}) as r:
                async for chunk in r.aiter_raw(65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise ValueError("the answer is too big")
        if r.status_code != 200:
            raise ValueError(f"HTTP {r.status_code}{_reason(body)}")
        return json.loads(_plain(body, r.headers.get("content-encoding", "")))

    async def get(self, name: str, unit: str) -> dict[str, Any]:
        """The history for one of RANGES. Raises HistoryUnavailable."""
        key = (name, unit)
        # Phones asking together share one query; a slow range doesn't hold up the other.
        async with self._locks.setdefault(key, asyncio.Lock()):
            now = self._clock()
            hit = self._cache.get(key)
            if hit is None or now >= hit[0]:
                try:
                    answer = await self._load(name, unit, int(now))
                    hit = (self._clock() + CACHE_SECONDS, answer)
                except Exception as exc:  # noqa: BLE001 - whatever it was, the page only needs "no"
                    # httpx puts the URL (and any password in it) in some messages.
                    why = str(exc) if isinstance(exc, ValueError) else ""
                    log.warning("temperature history failed: %s %s", type(exc).__name__, why)
                    # From now, not from before the wait: whoever queued up behind a
                    # Prometheus that hangs must not each wait for it again.
                    hit = (self._clock() + RETRY_SECONDS, None)
                self._cache[key] = hit
        if hit[1] is None:
            raise HistoryUnavailable
        return hit[1]

    async def _load(self, name: str, unit: str, end: int) -> dict[str, Any]:
        span, step = RANGES[name]
        start = end - span
        q = queries(self._selector, unit, step)
        water, air = await asyncio.gather(*(
            self._fetch({"query": q[k], "start": start, "end": end, "step": step})
            for k in ("water", "air")))
        series: dict[str, list[list[float]]] = {"pool": [], "spa": [], "air": []}
        for r in _matrix(water):
            body = r["metric"].get("body")
            if body in ("pool", "spa"):
                series[body] = _points(r)
        for r in _matrix(air):
            series["air"] = _points(r)
        return {"range": name, "unit": unit, "start": start, "end": end, "step": step, "series": series}
