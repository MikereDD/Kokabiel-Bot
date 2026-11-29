"""Permanent coverage promoted from accepted R4 verification."""

from __future__ import annotations

import unittest

import asyncio

import ast

import sys

from collections import Counter

from pathlib import Path

from types import SimpleNamespace

from unittest.mock import AsyncMock, patch

from tmdb import TmdbClient, TmdbError

from handlers import owner

from handlers.import_tasks import ImportTaskManager

from handlers.import_tasks import IMPORT_TASK_MANAGER_KEY

from telegram.constants import ChatType

from tests.test_tmdb_transport_budget import FakeSession, FakeResponse

class Session(FakeSession):
    def __init__(self):
        super().__init__(delay=0.25)
        self.closed = False
        self.close = AsyncMock()

async def expect_429(operation):
    try:
        await operation
    except TmdbError as exc:
        if not (exc.status_code == 429):
            raise AssertionError()
        if not (not exc.is_not_found):
            raise AssertionError()
    else:
        raise AssertionError("Expected HTTP 429")

async def test_shared_budget():
    session = Session()

    first = TmdbClient(session, "synthetic-test-token")
    second = TmdbClient(
        session,
        "synthetic-test-token",
        request_budget=first.request_budget,
    )

    if not (first.request_budget is second.request_budget):
        raise AssertionError()

    await asyncio.gather(*[
        client._get(f"/shared/{index}")
        for index in range(12)
        for client in (
            first if index % 2 == 0 else second,
        )
    ])

    if not (session.peak_active == 4):
        raise AssertionError()
    if not (session.active == 0):
        raise AssertionError()

    gaps = [
        right[0] - left[0]
        for left, right in zip(
            session.starts,
            session.starts[1:],
        )
    ]

    if not (min(gaps) >= 0.049):
        raise AssertionError()

    first._record_rate_limit("60")

    if not (first._blocked_until == second._blocked_until):
        raise AssertionError()

    await expect_429(second._get("/blocked"))
    if not (session.calls['/blocked'] == 0):
        raise AssertionError()

    print("PASS: Two clients share aggregate capacity and pacing.")
    print("PASS: Cooldown survives client replacement.")

def config(**changes):
    values = dict(
        bot_token="synthetic-bot-token",
        tmdb_bearer_token="synthetic-test-token",
        database_path=Path("/synthetic/database.db"),
        log_path=Path("/synthetic/kokabiel.log"),
        log_level="INFO",
        local_bot_api_url=None,
        local_bot_api_file_url=None,
        owner_user_ids={1},
        allowed_chat_ids=set(),
        language="en-US",
        region="US",
        include_adult=False,
    )

    values.update(changes)
    return SimpleNamespace(**values)

async def test_reload():
    session = Session()
    current = TmdbClient(session, "synthetic-test-token")

    original_settings = config()
    new_settings = config(region="GB")

    manager = ImportTaskManager()

    application = SimpleNamespace(
        running=True,
        bot_data={
            IMPORT_TASK_MANAGER_KEY: manager,
            "settings": original_settings,
            "tmdb": current,
            "http_session": session,
        },
    )

    context = SimpleNamespace(
        application=application,
        user_data={},
    )

    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(
            id=1,
            type=ChatType.PRIVATE,
        ),
        effective_message=SimpleNamespace(
            reply_text=AsyncMock(),
        ),
    )

    active = asyncio.create_task(
        current._get("/existing-operation")
    )

    try:
        async with asyncio.timeout(5):
            while session.active == 0:
                if active.done():
                    await active
                    raise AssertionError(
                        "Request ended prematurely"
                    )
                await asyncio.sleep(0.001)

            current._record_rate_limit("60")

            with (
                patch.object(
                    owner,
                    "_require_owner",
                    new=AsyncMock(return_value=True),
                ),
                patch.object(
                    owner,
                    "load_settings",
                    return_value=new_settings,
                ),
                patch.object(owner, "configure_logging"),
                patch.object(
                    owner.aiohttp,
                    "ClientSession",
                    side_effect=AssertionError(
                        "Reload created a second HTTP session"
                    ),
                ),
            ):
                await owner.reload_config(update, context)

            replacement = application.bot_data["tmdb"]

            if not (replacement is not current):
                raise AssertionError()
            if not (application.bot_data['settings'] is new_settings):
                raise AssertionError()
            if not (application.bot_data['http_session'] is session):
                raise AssertionError()
            if not (replacement.request_budget is current.request_budget):
                raise AssertionError()
            if not (replacement._region == 'GB'):
                raise AssertionError()

            session.close.assert_not_called()

            await expect_429(
                replacement._get("/blocked-after-reload")
            )

            if not (session.calls['/blocked-after-reload'] == 0):
                raise AssertionError()

            if not (await active == {'path': '/existing-operation'}):
                raise AssertionError()

            # Failed reload must leave published settings
            # and metadata resources unchanged.
            with (
                patch.object(
                    owner,
                    "_require_owner",
                    new=AsyncMock(return_value=True),
                ),
                patch.object(
                    owner,
                    "load_settings",
                    return_value=config(region="CA"),
                ),
                patch.object(
                    owner,
                    "configure_logging",
                    side_effect=OSError("Synthetic logging failure"),
                ),
                patch.object(owner.LOGGER, "exception"),
            ):
                await owner.reload_config(update, context)

            if not (application.bot_data['tmdb'] is replacement):
                raise AssertionError()
            if not (application.bot_data['settings'] is new_settings):
                raise AssertionError()
            if not (application.bot_data['http_session'] is session):
                raise AssertionError()

            session.close.assert_not_called()

    finally:
        if not active.done():
            active.cancel()

        await asyncio.gather(
            active,
            return_exceptions=True,
        )

    if not (session.active == 0):
        raise AssertionError()

    print("PASS: Actual reload handler preserves HTTP session.")
    print("PASS: Existing in-flight metadata operation completes.")
    print("PASS: Replacement client inherits active cooldown.")
    print("PASS: Failed reload preserves published resources.")

class TmdbLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_budget(self):
        await test_shared_budget()

    async def test_reload(self):
        await test_reload()

