"""Shared by the JSON API and the FHIR endpoints: keys, rate limit, database, request log."""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict, deque
from typing import Annotated

import psycopg
from fastapi import Header, HTTPException, Request
from psycopg.rows import dict_row

from ethhealth.config import get_settings
from ethhealth.gold.serving import libpq_dsn


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class RateLimiter:
    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, partner: str, per_minute: int) -> bool:
        now, q = time.monotonic(), self.hits[partner]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_minute:
            return False
        q.append(now)
        return True


limiter = RateLimiter()


def connect() -> psycopg.Connection:
    s = get_settings()
    if not s.serving_api_dsn:
        raise HTTPException(503, "API database connection is not configured")
    return psycopg.connect(libpq_dsn(s.serving_api_dsn.get_secret_value()), row_factory=dict_row)


def log_request(partner: str | None, request: Request, status: int, rows: int | None) -> None:
    try:
        with connect() as conn:
            conn.execute(
                "INSERT INTO api.request_log (partner_id, path, query, status, rows)"
                " VALUES (%s, %s, %s, %s, %s)",
                (partner, request.url.path, request.url.query or None, status, rows),
            )
    except Exception:  # logging must never take the API down
        pass


def partner(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> str:
    if not x_api_key:
        log_request(None, request, 401, None)
        raise HTTPException(401, "missing X-API-Key header")
    with connect() as conn:
        row = conn.execute(
            "SELECT partner_id FROM api.partners WHERE key_hash = %s AND active",
            (hash_key(x_api_key),),
        ).fetchone()
    if row is None:
        log_request(None, request, 401, None)
        raise HTTPException(401, "invalid or revoked API key")
    pid = row["partner_id"]
    if not limiter.allow(pid, get_settings().api_rate_limit_per_minute):
        log_request(pid, request, 429, None)
        raise HTTPException(429, "rate limit exceeded; retry in a minute")
    return pid
