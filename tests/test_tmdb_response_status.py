"""HTTP classification survives response-body failures."""

import asyncio
import unittest

import aiohttp

from tmdb import TmdbClient, TmdbError


class BrokenResponse:

    def __init__(self, status, error):
        self.status = status
        self.error = error
        self.headers = {"Retry-After": "30"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, **kwargs):
        raise self.error


class BrokenSession:

    def __init__(self, response):
        self.response = response
        self.calls = 0

    def get(self, *args, **kwargs):
        self.calls += 1
        return self.response


class TmdbResponseStatusTests(
    unittest.IsolatedAsyncioTestCase
):

    async def test_http_status_survives_body_failure(self):
        for status in (404, 429, 500, 503):
            for error_type in (
                TimeoutError,
                aiohttp.ClientPayloadError,
            ):
                with self.subTest(
                    status=status,
                    error=error_type.__name__,
                ):
                    client = TmdbClient(
                        BrokenSession(
                            BrokenResponse(
                                status,
                                error_type("Synthetic failure"),
                            )
                        ),
                        "synthetic",
                    )

                    with self.assertRaises(TmdbError) as caught:
                        await client._get("/synthetic")

                    self.assertEqual(
                        caught.exception.status_code,
                        status,
                    )

                    self.assertIsInstance(
                        caught.exception.__cause__,
                        error_type,
                    )

    async def test_429_body_failure_preserves_cooldown(self):
        session = BrokenSession(
            BrokenResponse(
                429,
                aiohttp.ClientPayloadError("Synthetic failure"),
            )
        )

        client = TmdbClient(session, "synthetic")

        with self.assertRaises(TmdbError) as first:
            await client._get("/synthetic")

        self.assertEqual(
            first.exception.status_code, 429
        )

        with self.assertRaises(TmdbError) as second:
            await client._get("/synthetic-again")

        self.assertEqual(
            second.exception.status_code, 429
        )

        self.assertEqual(session.calls, 1)

    async def test_success_status_keeps_transport_classification(self):
        for error_type in (
            TimeoutError,
            aiohttp.ClientPayloadError,
        ):
            with self.subTest(error=error_type.__name__):
                client = TmdbClient(
                    BrokenSession(
                        BrokenResponse(
                            200,
                            error_type("Synthetic failure"),
                        )
                    ),
                    "synthetic",
                )

                with self.assertRaises(TmdbError) as caught:
                    await client._get("/synthetic")

                self.assertIsNone(
                    caught.exception.status_code
                )

    async def test_body_cancellation_is_not_swallowed(self):
        client = TmdbClient(
            BrokenSession(
                BrokenResponse(
                    503,
                    asyncio.CancelledError(),
                )
            ),
            "synthetic",
        )

        with self.assertRaises(asyncio.CancelledError):
            await client._get("/synthetic")
