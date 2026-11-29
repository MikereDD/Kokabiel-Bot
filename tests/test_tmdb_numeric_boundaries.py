"""Permanent coverage promoted from accepted R4 verification."""

from __future__ import annotations

import unittest

import ast

import asyncio

import json

import math

import sys

from collections import Counter

from datetime import datetime, timezone

from email.utils import format_datetime

from pathlib import Path

from tmdb import (
    MAX_RETRY_AFTER_SECONDS,
    TmdbClient,
    TmdbError,
    _retry_after_seconds,
)

from tests.test_tmdb_transport_budget import FakeSession, FakeResponse

class NumericHeaderSession(FakeSession):
    def __init__(self, value):
        super().__init__(delay=0)

        self.value = value

        self.responses["/limited"] = (
            429,
            {"status_message": "Rate limited"},
        )

    def get(self, url, *, headers, params):
        response = super().get(
            url,
            headers=headers,
            params=params,
        )

        response.headers = {
            "Retry-After": self.value
        }

        return response

def verify_numeric_boundaries():
    maximum = MAX_RETRY_AFTER_SECONDS

    if not (maximum == 604800):
        raise AssertionError()

    cases = (
        ("0", 0),
        ("120", 120),
        (" 30 ", 30),
        ("000120", 120),
        ("0" * 5000 + "120", 120),
        (str(maximum - 1), maximum - 1),
        (str(maximum), maximum),
        (str(maximum + 1), None),
        ("9" * 100, None),
        ("9" * 400, None),
        ("9" * 5000, None),
        ("Infinity", None),
        ("NaN", None),
        ("-5", None),
        ("1.5", None),
        ("1e3", None),
        (None, None),
        ("", None),
        (" ", None),
        ("invalid date", None),
        ("１２３", None),
    )

    for value, expected in cases:
        actual = _retry_after_seconds(value)

        if not (actual == expected):
            raise AssertionError((repr(value)[:100], actual, expected))

        if not (actual is None or math.isfinite(actual)):
            raise AssertionError()

    return {
        "cases": len(cases),
        "maximum_seconds": maximum,
        "nonfinite_values_accepted": 0,
        "oversized_delays_accepted": 0,
    }

def verify_date_boundaries():
    now = datetime(
        2026, 1, 1,
        tzinfo=timezone.utc,
    ).timestamp()

    maximum = MAX_RETRY_AFTER_SECONDS

    cases = (
        (-60, 0),
        (0, 0),
        (60, 60),
        (maximum - 1, maximum - 1),
        (maximum, maximum),
        (maximum + 1, None),
        (365 * 86400, None),
    )

    for offset, expected in cases:
        value = format_datetime(
            datetime.fromtimestamp(
                now + offset,
                timezone.utc,
            ),
            usegmt=True,
        )

        actual = _retry_after_seconds(
            value,
            now=now,
        )

        if not (actual == expected):
            raise AssertionError((value, actual, expected))

    valid = format_datetime(
        datetime.fromtimestamp(
            now + 60,
            timezone.utc,
        ),
        usegmt=True,
    )

    for clock in (
        float("inf"),
        float("-inf"),
        float("nan"),
    ):
        if not (_retry_after_seconds(valid, now=clock) is None):
            raise AssertionError()

    return {
        "date_cases": len(cases),
        "invalid_clock_cases": 3,
        "nonfinite_values_accepted": 0,
    }

async def expect_429(operation):
    try:
        await operation

    except TmdbError as exc:
        if not (exc.status_code == 429):
            raise AssertionError()
        if not (not exc.is_not_found):
            raise AssertionError()

        return

    raise AssertionError(
        "Expected HTTP 429"
    )

async def verify_transport_boundaries():
    cases = (
        ("9" * 100, 5),
        ("9" * 400, 5),
        ("9" * 5000, 5),
        ("604801", 5),
        ("604800", 604800),
        ("60", 60),
    )

    loop = asyncio.get_running_loop()

    for value, expected in cases:
        session = NumericHeaderSession(value)

        client = TmdbClient(
            session,
            "synthetic-test-token",
        )

        started = loop.time()

        await expect_429(
            client._get("/limited")
        )

        if not (math.isfinite(client._blocked_until)):
            raise AssertionError()

        if not (client._blocked_until >= started + expected):
            raise AssertionError()

        if not (client._blocked_until <= loop.time() + expected):
            raise AssertionError()

        await expect_429(
            client._get("/blocked")
        )

        if not (session.calls['/limited'] == 1):
            raise AssertionError()
        if not (session.calls['/blocked'] == 0):
            raise AssertionError()
        if not (session.active == 0):
            raise AssertionError()

    return {
        "http_429_cases": len(cases),
        "finite_deadlines": len(cases),
        "automatic_retries": 0,
        "blocked_requests_sent": 0,
    }

async def verify_recovery():
    session = NumericHeaderSession(
        "9" * 5000
    )

    client = TmdbClient(
        session,
        "synthetic-test-token",
    )

    # Shorten the fallback only for this test.
    client._rate_limit_fallback_seconds = 0.15

    before = set(asyncio.all_tasks())

    await expect_429(
        client._get("/limited")
    )

    if not (math.isfinite(client._blocked_until)):
        raise AssertionError()

    await expect_429(
        client._get("/blocked")
    )

    if not (session.calls['/blocked'] == 0):
        raise AssertionError()

    loop = asyncio.get_running_loop()

    await asyncio.sleep(
        max(
            0,
            client._blocked_until - loop.time(),
        ) + 0.02
    )

    session.delay = 0.25

    actual = await asyncio.gather(*[
        client._get(
            f"/recovered/{index}"
        )
        for index in range(4)
    ])

    if not (len(actual) == 4):
        raise AssertionError()
    if not (session.peak_active == 4):
        raise AssertionError()
    if not (session.active == 0):
        raise AssertionError()
    if not (session.calls['/limited'] == 1):
        raise AssertionError()
    if not (set(asyncio.all_tasks()) == before):
        raise AssertionError()

    return {
        "oversized_header_recovery": True,
        "recovered_concurrency": 4,
        "remaining_tasks": 0,
    }

class TmdbNumericBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_numeric_boundaries(self):
        verify_numeric_boundaries()

    async def test_date_boundaries(self):
        verify_date_boundaries()

    async def test_transport_boundaries(self):
        await verify_transport_boundaries()

    async def test_recovery(self):
        await verify_recovery()

