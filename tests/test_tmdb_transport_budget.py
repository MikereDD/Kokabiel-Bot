"""Permanent coverage promoted from accepted R4 verification."""

from __future__ import annotations

import unittest

import asyncio

import csv

import json

import sys

import tempfile

import traceback

from pathlib import Path

from collections import Counter

from imports.merge import build_import_plan

from imports.parse import parse_import

from imports.resolve import resolve_import_plan

from tmdb import TmdbClient, TmdbError

class FakeResponse:
    def __init__(
        self,
        session,
        path,
        status,
        payload,
    ):
        self.session = session
        self.path = path
        self.status = status
        self.payload = payload

    async def __aenter__(self):
        self.session.active += 1

        self.session.peak_active = max(
            self.session.peak_active,
            self.session.active,
        )

        self.session.starts.append(
            (
                asyncio.get_running_loop().time(),
                self.path,
            )
        )

        return self

    async def __aexit__(
        self,
        exc_type,
        exc,
        traceback,
    ):
        self.session.active -= 1

    async def json(self, *, content_type=None):
        if self.session.delay:
            await asyncio.sleep(
                self.session.delay
            )

        if isinstance(
            self.payload,
            BaseException,
        ):
            raise self.payload

        return self.payload

class FakeSession:
    """No actual HTTP session or network access."""

    def __init__(self, delay=0.25):
        self.delay = delay
        self.active = 0
        self.peak_active = 0

        self.starts = []
        self.calls = Counter()
        self.responses = {}

    def get(
        self,
        url,
        *,
        headers,
        params,
    ):
        if not (headers['Authorization'] == 'Bearer synthetic-test-token'):
            raise AssertionError()

        if not (headers['Accept'] == 'application/json'):
            raise AssertionError()

        if not (params['language'] == 'en-US'):
            raise AssertionError()

        if not (url.startswith('https://api.themoviedb.org/3/')):
            raise AssertionError()

        path = url.split("/3", 1)[1]

        self.calls[path] += 1

        if path in self.responses:
            status, payload = self.responses[path]

        elif path.startswith("/find/tt"):
            identifier = int(
                path.rsplit("/tt", 1)[1]
            )

            if not (params['external_source'] == 'imdb_id'):
                raise AssertionError()

            status = 200
            payload = {
                "movie_results": [
                    {
                        "id": identifier,
                        "title": f"Film {identifier}",
                        "original_title": f"Film {identifier}",
                        "release_date": "2020-01-01",
                    }
                ],
                "tv_results": [],
            }

        elif path == "/search/movie":
            status = 200
            payload = {
                "results": [
                    {
                        "id": 900,
                        "title": "Ordinary command film",
                        "release_date": "2020-01-01",
                    }
                ],
            }

        else:
            status = 200
            payload = {"path": path}

        return FakeResponse(
            self,
            path,
            status,
            payload,
        )

def make_client(session):
    return TmdbClient(
        session,
        "synthetic-test-token",
    )

def assert_pacing(session):
    gaps = [
        right[0] - left[0]
        for left, right in zip(
            session.starts,
            session.starts[1:],
        )
    ]

    if not (all((gap >= 0.049 for gap in gaps))):
        raise AssertionError(gaps)

    return min(gaps) if gaps else None

def make_plan(root, name, first_id, count):
    path = root / name

    with path.open(
        "x",
        encoding="utf-8",
        newline="",
    ) as handle:
        writer = csv.writer(handle)

        writer.writerow([
            "Const",
            "Your Rating",
            "Date Rated",
            "Title",
            "URL",
            "Title Type",
            "Year",
        ])

        for identifier in range(
            first_id,
            first_id + count,
        ):
            imdb = f"tt{identifier}"

            writer.writerow([
                imdb,
                8,
                "2026-01-01",
                f"Film {identifier}",
                f"https://www.imdb.com/title/{imdb}/",
                "movie",
                2020,
            ])

    return build_import_plan(
        parse_import(path)
    )

async def test_aggregate_concurrency():
    session = FakeSession()
    client = make_client(session)

    before = set(asyncio.all_tasks())

    results = await asyncio.gather(*[
        client._get(f"/synthetic/{index}")
        for index in range(12)
    ])

    if not (len(results) == 12):
        raise AssertionError()

    if not (results == [{'path': f'/synthetic/{index}'} for index in range(12)]):
        raise AssertionError()

    if not (session.peak_active == 4):
        raise AssertionError()
    if not (session.active == 0):
        raise AssertionError()
    if not (len(session.starts) == 12):
        raise AssertionError()
    if not (set(asyncio.all_tasks()) == before):
        raise AssertionError()

    return {
        "requests": len(session.starts),
        "aggregate_peak": session.peak_active,
        "minimum_start_gap_seconds": (
            assert_pacing(session)
        ),
        "remaining_active": session.active,
    }

async def test_imports_and_ordinary_command():
    session = FakeSession(delay=0.15)
    client = make_client(session)

    before = set(asyncio.all_tasks())

    with tempfile.TemporaryDirectory(
        prefix="kokabiel-transport-imports-"
    ) as temp:
        root = Path(temp)

        first = make_plan(
            root,
            "first.csv",
            1000000,
            20,
        )

        second = make_plan(
            root,
            "second.csv",
            2000000,
            20,
        )

        if not (len(first.items) == 20):
            raise AssertionError()
        if not (len(second.items) == 20):
            raise AssertionError()

        imports = [
            asyncio.create_task(
                resolve_import_plan(first, client)
            ),
            asyncio.create_task(
                resolve_import_plan(second, client)
            ),
        ]

        ordinary = None

        try:
            async with asyncio.timeout(10):
                while len(session.starts) < 2:
                    if any(
                        task.done()
                        for task in imports
                    ):
                        await asyncio.gather(*imports)

                        raise AssertionError(
                            "Import ended prematurely"
                        )

                    await asyncio.sleep(0.001)

                command_started = (
                    asyncio.get_running_loop().time()
                )

                ordinary = asyncio.create_task(
                    client.search_movie(
                        "Ordinary command film"
                    )
                )

                command_result = await ordinary

                command_elapsed = (
                    asyncio.get_running_loop().time()
                    - command_started
                )

                if not (len(command_result) == 1):
                    raise AssertionError()
                if not (command_result[0].tmdb_id == 900):
                    raise AssertionError()

                if not (not all((task.done() for task in imports))):
                    raise AssertionError()

                left, right = await asyncio.gather(
                    *imports
                )

            if not (left.resolved_count == 20):
                raise AssertionError()
            if not (right.resolved_count == 20):
                raise AssertionError()
            if not (left.review_count == 0):
                raise AssertionError()
            if not (right.review_count == 0):
                raise AssertionError()

            if not ({item.resolved.tmdb_id for item in left.items} == set(range(1000000, 1000020))):
                raise AssertionError()

            if not ({item.resolved.tmdb_id for item in right.items} == set(range(2000000, 2000020))):
                raise AssertionError()

        finally:
            owned = imports + (
                [ordinary]
                if ordinary is not None
                else []
            )

            for task in owned:
                if not task.done():
                    task.cancel()

            await asyncio.gather(
                *owned,
                return_exceptions=True,
            )

    if not (len(session.starts) == 41):
        raise AssertionError()
    if not (sum(session.calls.values()) == 41):
        raise AssertionError()

    if not (all((count == 1 for count in session.calls.values()))):
        raise AssertionError()

    if not (session.peak_active <= 4):
        raise AssertionError()
    if not (session.active == 0):
        raise AssertionError()

    if not (set(asyncio.all_tasks()) == before):
        raise AssertionError()

    command_index = next(
        index
        for index, (_, path) in enumerate(
            session.starts
        )
        if path == "/search/movie"
    )

    if not (command_index < 15):
        raise AssertionError()

    return {
        "simultaneous_imports": 2,
        "resolved_titles": 40,
        "ordinary_command_completed": True,
        "ordinary_command_seconds": command_elapsed,
        "ordinary_command_start_position": (
            command_index + 1
        ),
        "aggregate_requests": 41,
        "aggregate_peak": session.peak_active,
        "minimum_start_gap_seconds": (
            assert_pacing(session)
        ),
        "remaining_tasks": 0,
    }

async def test_http_error_contract():
    cases = (
        (
            404,
            {"status_message": "Missing"},
            True,
        ),
        (
            429,
            {"status_message": "Rate limited"},
            False,
        ),
        (
            503,
            {"status_message": "Unavailable"},
            False,
        ),
        (
            429,
            ValueError("Malformed error body"),
            False,
        ),
    )

    for index, (
        status,
        payload,
        missing,
    ) in enumerate(cases):
        # Each independent HTTP error requires a fresh
        # client because HTTP 429 activates shared cooldown.
        session = FakeSession(delay=0)
        client = make_client(session)

        path = f"/error/{index}"

        session.responses[path] = (
            status,
            payload,
        )

        try:
            await client._get(path)

        except TmdbError as exc:
            if not (exc.status_code == status):
                raise AssertionError()
            if not (exc.is_not_found is missing):
                raise AssertionError()

        else:
            raise AssertionError(
                "HTTP error did not propagate"
            )

        if not (session.calls[path] == 1):
            raise AssertionError()

    if not (session.active == 0):
        raise AssertionError()

    return {
        "http_error_cases": len(cases),
        "status_codes_preserved": True,
        "negative_cache_distinction_preserved": True,
        "automatic_retries": 0,
    }

async def test_malformed_response_contract():
    session = FakeSession(delay=0)
    client = make_client(session)

    session.responses["/malformed"] = (
        200,
        ValueError("Malformed JSON"),
    )

    session.responses["/unexpected"] = (
        200,
        ["Not a dictionary"],
    )

    session.responses["/timeout"] = (
        200,
        TimeoutError("Synthetic timeout"),
    )

    for path, message in (
        (
            "/malformed",
            "TMDB returned malformed JSON.",
        ),
        (
            "/unexpected",
            "TMDB returned an unexpected response.",
        ),
        (
            "/timeout",
            "TMDB request timed out.",
        ),
    ):
        try:
            await client._get(path)

        except TmdbError as exc:
            if not (str(exc) == message):
                raise AssertionError()
            if not (exc.status_code is None):
                raise AssertionError()

        else:
            raise AssertionError(
                "Malformed response was accepted"
            )

    if not (session.active == 0):
        raise AssertionError()

    return {
        "rejected_responses": 3,
        "original_error_messages_preserved": True,
        "remaining_active": 0,
    }

async def test_cancellation_and_permit_recovery():
    session = FakeSession(delay=0.25)
    client = make_client(session)

    before = set(asyncio.all_tasks())

    tasks = [
        asyncio.create_task(
            client._get(f"/cancel/{index}")
        )
        for index in range(12)
    ]

    try:
        async with asyncio.timeout(5):
            while session.active < 4:
                await asyncio.sleep(0.001)

            # Cancel one active request and all
            # requests still queued at this point.
            cancelled = [
                tasks[0],
                *tasks[4:],
            ]

            for task in cancelled:
                task.cancel()

            outcomes = await asyncio.gather(
                *cancelled,
                return_exceptions=True,
            )

            if not (all((isinstance(result, asyncio.CancelledError) for result in outcomes))):
                raise AssertionError()

            await asyncio.gather(
                *tasks[1:4]
            )

            if not (session.active == 0):
                raise AssertionError()

            for index in range(4, 12):
                if not (session.calls[f'/cancel/{index}'] == 0):
                    raise AssertionError()

            session.peak_active = 0

            # Prove no permits or pacing lock were lost.
            recovered = await asyncio.gather(*[
                client._get(
                    f"/recovery/{index}"
                )
                for index in range(4)
            ])

            if not (len(recovered) == 4):
                raise AssertionError()
            if not (session.peak_active == 4):
                raise AssertionError()
            if not (session.active == 0):
                raise AssertionError()

    finally:
        for task in tasks:
            if not task.done():
                task.cancel()

        await asyncio.gather(
            *tasks,
            return_exceptions=True,
        )

    if not (set(asyncio.all_tasks()) == before):
        raise AssertionError()

    return {
        "cancelled_operations": 9,
        "queued_requests_prevented": 8,
        "recovered_concurrency": session.peak_active,
        "remaining_active": 0,
        "remaining_tasks": 0,
    }

class TmdbTransportBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_aggregate_concurrency(self):
        await test_aggregate_concurrency()

    async def test_imports_and_ordinary_command(self):
        await test_imports_and_ordinary_command()

    async def test_http_error_contract(self):
        await test_http_error_contract()

    async def test_malformed_response_contract(self):
        await test_malformed_response_contract()

    async def test_cancellation_and_permit_recovery(self):
        await test_cancellation_and_permit_recovery()

