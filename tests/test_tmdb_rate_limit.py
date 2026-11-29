"""Permanent coverage promoted from accepted R4 verification."""

from __future__ import annotations

import unittest

import ast

import asyncio

import json

import sys

import traceback

from pathlib import Path

from collections import Counter

from datetime import datetime, timezone

from email.utils import format_datetime

from tmdb import (
    TmdbClient,
    TmdbError,
    _retry_after_seconds,
)

from tests.test_tmdb_transport_budget import FakeSession, FakeResponse

class RateLimitSession(FakeSession):
    def __init__(self, delay=0):
        super().__init__(delay=delay)

        self.response_headers = {}
        self.body_gates = {}
        self.body_entered = {}

    def get(self, url, *, headers, params):
        response = super().get(
            url,
            headers=headers,
            params=params,
        )

        path = response.path

        response.headers = (
            self.response_headers.get(path, {})
        )

        if path in self.body_gates:
            original_json = response.json

            async def gated_json(*args, **kwargs):
                self.body_entered[path].set()

                await self.body_gates[path].wait()

                return await original_json(
                    *args,
                    **kwargs,
                )

            response.json = gated_json

        return response

def make_client(session):
    return TmdbClient(
        session,
        "synthetic-test-token",
    )

async def expect_status(operation, status):
    try:
        await operation

    except TmdbError as exc:
        if not (exc.status_code == status):
            raise AssertionError()
        if not (exc.is_not_found is (status == 404)):
            raise AssertionError()

        return exc

    raise AssertionError(
        f"Expected HTTP {status} failure"
    )

async def test_retry_after_parser():
    if not (_retry_after_seconds('120') == 120):
        raise AssertionError()
    if not (_retry_after_seconds(' 30 ') == 30):
        raise AssertionError()
    if not (_retry_after_seconds('0') == 0):
        raise AssertionError()

    now = datetime(
        2026, 1, 1,
        tzinfo=timezone.utc,
    ).timestamp()

    future = format_datetime(
        datetime.fromtimestamp(
            now + 60,
            timezone.utc,
        ),
        usegmt=True,
    )

    past = format_datetime(
        datetime.fromtimestamp(
            now - 60,
            timezone.utc,
        ),
        usegmt=True,
    )

    if not (_retry_after_seconds(future, now=now) == 60):
        raise AssertionError()

    if not (_retry_after_seconds(past, now=now) == 0):
        raise AssertionError()

    invalid = (
        None,
        "",
        " ",
        "-5",
        "1.5",
        "NaN",
        "Infinity",
        "invalid date",
        "1e3",
    )

    for value in invalid:
        if not (_retry_after_seconds(value, now=now) is None):
            raise AssertionError(value)

    return {
        "valid_cases": 5,
        "invalid_cases": len(invalid),
    }

async def test_server_delay_and_fallback():
    cases = (
        ("12", 12.0),
        ("0", 5.0),
        ("invalid", 5.0),
        (None, 5.0),
    )

    loop = asyncio.get_running_loop()

    for value, minimum in cases:
        session = RateLimitSession()
        client = make_client(session)

        session.responses["/limited"] = (
            429,
            {"status_message": "Rate limited"},
        )

        if value is not None:
            session.response_headers["/limited"] = {
                "Retry-After": value
            }

        started = loop.time()

        await expect_status(
            client._get("/limited"),
            429,
        )

        if not (client._blocked_until >= started + minimum):
            raise AssertionError()

        if not (client._blocked_until <= loop.time() + minimum):
            raise AssertionError()

        await expect_status(
            client._get("/blocked"),
            429,
        )

        if not (session.calls['/limited'] == 1):
            raise AssertionError()
        if not (session.calls['/blocked'] == 0):
            raise AssertionError()
        if not (session.active == 0):
            raise AssertionError()

    return {
        "cooldown_policy_cases": len(cases),
        "automatic_retries": 0,
        "blocked_requests_sent": 0,
    }

async def test_http_date_integration():
    session = RateLimitSession()
    client = make_client(session)

    from time import time

    target = int(time()) + 30

    session.responses["/limited"] = (
        429,
        {"status_message": "Rate limited"},
    )

    session.response_headers["/limited"] = {
        "Retry-After": format_datetime(
            datetime.fromtimestamp(
                target,
                timezone.utc,
            ),
            usegmt=True,
        )
    }

    started = asyncio.get_running_loop().time()

    await expect_status(
        client._get("/limited"),
        429,
    )

    delay = client._blocked_until - started

    if not (28 <= delay <= 31):
        raise AssertionError(delay)

    await expect_status(
        client._get("/blocked"),
        429,
    )

    if not (session.calls['/blocked'] == 0):
        raise AssertionError()

    return {
        "http_date_honored": True,
        "recorded_delay_seconds": delay,
    }

async def test_cooldown_before_body():
    session = RateLimitSession()
    client = make_client(session)

    session.responses["/limited"] = (
        429,
        ValueError("Malformed error body"),
    )

    session.body_gates["/limited"] = (
        asyncio.Event()
    )

    session.body_entered["/limited"] = (
        asyncio.Event()
    )

    before = set(asyncio.all_tasks())

    first = asyncio.create_task(
        client._get("/limited")
    )

    try:
        async with asyncio.timeout(5):
            await session.body_entered[
                "/limited"
            ].wait()

            if not (not first.done()):
                raise AssertionError()
            if not (client._blocked_until > asyncio.get_running_loop().time()):
                raise AssertionError()

            await expect_status(
                client._get("/ordinary-command"),
                429,
            )

            if not (session.calls['/ordinary-command'] == 0):
                raise AssertionError()

            session.body_gates[
                "/limited"
            ].set()

            await expect_status(first, 429)

    finally:
        session.body_gates["/limited"].set()

        if not first.done():
            first.cancel()

        await asyncio.gather(
            first,
            return_exceptions=True,
        )

    if not (session.active == 0):
        raise AssertionError()
    if not (set(asyncio.all_tasks()) == before):
        raise AssertionError()

    return {
        "cooldown_before_body_completion": True,
        "malformed_error_status_preserved": True,
        "ordinary_request_blocked": True,
        "remaining_tasks": 0,
    }

async def test_queued_requests_and_recovery():
    session = RateLimitSession(delay=0.005)
    client = make_client(session)

    # Shorten only the synthetic fallback to
    # exercise actual monotonic deadline expiry.
    client._rate_limit_fallback_seconds = 0.25

    session.responses["/limited"] = (
        429,
        {"status_message": "Rate limited"},
    )

    before = set(asyncio.all_tasks())

    first = asyncio.create_task(
        client._get("/limited")
    )

    queued = [
        asyncio.create_task(
            client._get(
                f"/queued/{index}"
            )
        )
        for index in range(10)
    ]

    owned = [first, *queued]

    try:
        async with asyncio.timeout(5):
            outcomes = await asyncio.gather(
                *owned,
                return_exceptions=True,
            )

            if not (all((isinstance(result, TmdbError) and result.status_code == 429 for result in outcomes))):
                raise AssertionError()

            if not (len(session.starts) == 1):
                raise AssertionError()

            if not (session.calls['/limited'] == 1):
                raise AssertionError()

            for index in range(10):
                if not (session.calls[f'/queued/{index}'] == 0):
                    raise AssertionError()

            await expect_status(
                client._get("/still-blocked"),
                429,
            )

            if not (session.calls['/still-blocked'] == 0):
                raise AssertionError()

            loop = asyncio.get_running_loop()

            await asyncio.sleep(
                max(
                    0,
                    client._blocked_until
                    - loop.time(),
                ) + 0.02
            )

            session.delay = 0.25
            session.peak_active = 0

            recovered = await asyncio.gather(*[
                client._get(
                    f"/recovered/{index}"
                )
                for index in range(4)
            ])

            if not (len(recovered) == 4):
                raise AssertionError()
            if not (session.peak_active == 4):
                raise AssertionError()

    finally:
        for task in owned:
            if not task.done():
                task.cancel()

        await asyncio.gather(
            *owned,
            return_exceptions=True,
        )

    if not (session.active == 0):
        raise AssertionError()
    if not (set(asyncio.all_tasks()) == before):
        raise AssertionError()

    return {
        "queued_requests_prevented": 10,
        "automatic_retries": 0,
        "fresh_requests_after_expiry": 4,
        "recovered_concurrency": 4,
        "remaining_tasks": 0,
    }

async def test_cooldown_never_shortens():
    session = RateLimitSession()
    client = make_client(session)

    loop = asyncio.get_running_loop()

    client._record_rate_limit("60")

    original = client._blocked_until

    if not (original >= loop.time() + 59):
        raise AssertionError()

    client._record_rate_limit("1")

    if not (client._blocked_until == original):
        raise AssertionError()

    client._record_rate_limit(None)

    if not (client._blocked_until == original):
        raise AssertionError()

    client._record_rate_limit("120")

    if not (client._blocked_until > original):
        raise AssertionError()

    await expect_status(
        client._get("/blocked"),
        429,
    )

    if not (not session.starts):
        raise AssertionError()

    return {
        "shorter_delay_rejected": True,
        "fallback_did_not_shorten": True,
        "longer_delay_extended": True,
        "network_requests": 0,
    }

async def test_non_rate_limit_errors():
    cases = (
        (
            404,
            {"status_message": "Missing"},
        ),
        (
            403,
            {"status_message": "Forbidden"},
        ),
        (
            503,
            {"status_message": "Unavailable"},
        ),
    )

    for status, payload in cases:
        session = RateLimitSession()
        client = make_client(session)

        session.responses["/error"] = (
            status,
            payload,
        )

        session.response_headers["/error"] = {
            "Retry-After": "60"
        }

        await expect_status(
            client._get("/error"),
            status,
        )

        if not (client._blocked_until == 0):
            raise AssertionError()

        result = await client._get(
            "/unrelated"
        )

        if not (result == {'path': '/unrelated'}):
            raise AssertionError()

        if not (session.active == 0):
            raise AssertionError()

    return {
        "non_429_error_cases": len(cases),
        "unrelated_requests_preserved": True,
        "false_cooldowns": 0,
    }

class TmdbRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_after_parser(self):
        await test_retry_after_parser()

    async def test_server_delay_and_fallback(self):
        await test_server_delay_and_fallback()

    async def test_http_date_integration(self):
        await test_http_date_integration()

    async def test_cooldown_before_body(self):
        await test_cooldown_before_body()

    async def test_queued_requests_and_recovery(self):
        await test_queued_requests_and_recovery()

    async def test_cooldown_never_shortens(self):
        await test_cooldown_never_shortens()

    async def test_non_rate_limit_errors(self):
        await test_non_rate_limit_errors()

