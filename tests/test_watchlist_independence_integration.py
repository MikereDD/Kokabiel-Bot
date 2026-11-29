"""Explicit watchlist membership is independent of series progress."""

import sqlite3
import unittest

from contextlib import closing
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from tests import test_progress_watchlist_integration as fixtures
from tmdb import TmdbClient


class WatchlistIndependenceIntegrationTests(
    unittest.IsolatedAsyncioTestCase
):

    asyncSetUp = (
        fixtures.ProgressWatchlistIntegrationTests.asyncSetUp
    )

    state = fixtures.ProgressWatchlistIntegrationTests.state

    press = fixtures.ProgressWatchlistIntegrationTests.press

    preserved_rows = (
        fixtures.ProgressWatchlistIntegrationTests.preserved_rows
    )

    rendered_action = (
        fixtures.ProgressWatchlistIntegrationTests.rendered_action
    )

    open_progress = (
        fixtures.ProgressWatchlistIntegrationTests.open_progress
    )

    async def episode_keys(self):

        return await self.db.watched_episode_keys(
            self.group.id,
            self.user.id,
            200,
        )

    def protected_rows(self):

        with closing(sqlite3.connect(self.path)) as connection:

            return (
                connection.execute(
                    "SELECT * FROM ratings ORDER BY rowid"
                ).fetchall(),

                connection.execute(
                    "SELECT * FROM user_media_state "
                    "WHERE user_id != ? ORDER BY rowid",
                    (self.user.id,),
                ).fetchall(),

                connection.execute(
                    "SELECT * FROM episode_progress "
                    "WHERE user_id != ? ORDER BY rowid",
                    (self.user.id,),
                ).fetchall(),
            )

    async def prepare(self, initial):

        client = self.context.application.bot_data["tmdb"]

        self.details = TmdbClient(
            None, "synthetic"
        )._parse_details(
            "tv",
            {
                "id": 200,
                "name": "Synthetic Series",
                "first_air_date": "2020-01-01",
                "status": (
                    "Ended"
                    if initial == "completed"
                    else "Returning Series"
                ),
                "seasons": [
                    {
                        "id": 100,
                        "name": "Season 1",
                        "season_number": 1,
                        "episode_count": 2,
                        "air_date": "2020-01-01",
                    }
                ],
            },
        )

        client.details.return_value = self.details

        client.released_episode_keys.return_value = {
            (1, 1), (1, 2),
        }

        self.season = NS(
            season_number=1,
            name="Season 1",
            episodes=[
                NS(
                    season_number=1,
                    episode_number=number,
                    name=f"Episode {number}",
                    air_date=f"2020-01-0{number}",
                    overview="Synthetic episode",
                    runtime=45,
                )
                for number in (1, 2)
            ],
        )

        client.season_details = AsyncMock(
            return_value=self.season
        )

        identity = (
            self.group.id,
            self.details,
            self.user.id,
            self.user.full_name,
        )

        await self.db.clear_series_progress(*identity)

        await self.db.set_watchlist(
            *identity, enabled=False
        )

        keys = (
            {(1, 1)}
            if initial == "watching"
            else {(1, 1), (1, 2)}
        )

        await self.db.set_episode_keys(
            *identity,
            keys,
            enabled=True,
        )

        await self.db.sync_series_progress(
            *identity,
            {(1, 1), (1, 2)},
        )

        state = await self.state()

        self.assertEqual(state.viewing_status, initial)
        self.assertFalse(state.watchlist)

        # Use the actual rendered explicit Add callback.

        label, add = await self.open_progress()

        self.assertEqual(
            label, "➕ Add to My Watchlist"
        )

        self.assertEqual(add.split("|")[4], "1")

        await self.press(add)

        state = await self.state()

        self.assertTrue(state.watchlist)
        self.assertEqual(state.viewing_status, initial)

        self.assertEqual(await self.episode_keys(), keys)

        self.protected = self.protected_rows()

    async def operate(
        self,
        action,
        expected_keys,
        expected_status,
    ):

        self.update.callback_query.answer.reset_mock()
        self.message.edit_text.reset_mock()

        await self.press(action)

        self.update.callback_query.answer.assert_awaited_once()
        self.message.edit_text.assert_awaited_once()

        state = await self.state()

        self.assertTrue(
            state.watchlist,
            f"Watchlist membership removed by {action}",
        )

        self.assertEqual(
            await self.episode_keys(),
            expected_keys,
        )

        self.assertEqual(
            state.viewing_status,
            expected_status,
        )

        self.assertEqual(
            state.watched_episodes,
            len(expected_keys),
        )

        self.assertEqual(
            self.protected_rows(),
            self.protected,
        )

        # Reopen the actual progress menu and inspect its
        # rendered watchlist button and persisted state.

        label, remove = await self.open_progress()

        self.assertEqual(
            label, "➖ Remove from My Watchlist"
        )

        self.assertEqual(remove.split("|")[4], "0")

        state = await self.state()

        self.assertTrue(state.watchlist)

        self.assertEqual(
            await self.episode_keys(),
            expected_keys,
        )

        self.assertEqual(
            self.protected_rows(),
            self.protected,
        )

    async def verify_operation(self, initial, operation):

        await self.prepare(initial)

        uid = self.user.id

        complete = (
            "completed"
            if initial == "completed"
            else "caught_up"
        )

        current = await self.episode_keys()

        cases = {
            "episode_on": (
                f"prog|ep|200|1|2|{uid}|0",
                {(1, 1), (1, 2)},
                complete,
            ),
            "episode_off": (
                f"prog|ep|200|1|1|{uid}|0",
                current - {(1, 1)},
                "watching"
                if current - {(1, 1)}
                else "none",
            ),
            "season_all": (
                f"prog|sall|200|1|{uid}|0",
                {(1, 1), (1, 2)},
                complete,
            ),
            "season_clear": (
                f"prog|sclr|200|1|{uid}|0",
                set(),
                "none",
            ),
            "series_all": (
                f"prog|all|200|{uid}",
                {(1, 1), (1, 2)},
                complete,
            ),
            "watching": (
                f"prog|watching|200|{uid}",
                current,
                "watching",
            ),
            "clear": (
                f"prog|clear|200|{uid}",
                set(),
                "none",
            ),
            "refresh": (
                f"prog|open|200|{uid}",
                current,
                initial,
            ),
        }

        if operation == "episode_on":
            # Start with episode 2 unwatched, while retaining
            # the explicit watchlist membership.

            await self.db.set_episode_watched(
                self.group.id,
                self.details,
                self.user.id,
                self.user.full_name,
                1,
                2,
                False,
            )

        if operation == "watching":

            # A fully watched series is automatically
            # recalculated when the progress menu refreshes.
            # Verify the actual handler's resulting state.

            if current == {(1, 1), (1, 2)}:

                cases["watching"] = (
                    f"prog|watching|200|{uid}",
                    current,
                    complete,
                )

        await self.operate(*cases[operation])

    async def verify_intentional_removal(self, initial):

        await self.prepare(initial)

        keys = await self.episode_keys()
        before = await self.state()

        label, remove = await self.open_progress()

        self.assertEqual(
            label, "➖ Remove from My Watchlist"
        )

        await self.press(remove)

        state = await self.state()

        self.assertFalse(state.watchlist)

        self.assertEqual(
            state.viewing_status,
            before.viewing_status,
        )

        self.assertEqual(
            await self.episode_keys(),
            keys,
        )

        self.assertEqual(
            self.protected_rows(),
            self.protected,
        )

        label, add = await self.open_progress()

        self.assertEqual(
            label, "➕ Add to My Watchlist"
        )

        self.assertEqual(add.split("|")[4], "1")

    async def test_watching_episode_watched(self):
        await self.verify_operation("watching", "episode_on")

    async def test_watching_episode_unwatched(self):
        await self.verify_operation("watching", "episode_off")

    async def test_watching_season_all(self):
        await self.verify_operation("watching", "season_all")

    async def test_watching_season_clear(self):
        await self.verify_operation("watching", "season_clear")

    async def test_watching_series_all(self):
        await self.verify_operation("watching", "series_all")

    async def test_watching_set_watching(self):
        await self.verify_operation("watching", "watching")

    async def test_watching_clear_progress(self):
        await self.verify_operation("watching", "clear")

    async def test_watching_refresh(self):
        await self.verify_operation("watching", "refresh")

    async def test_watching_explicit_removal(self):
        await self.verify_intentional_removal("watching")

    async def test_caught_up_episode_watched(self):
        await self.verify_operation("caught_up", "episode_on")

    async def test_caught_up_episode_unwatched(self):
        await self.verify_operation("caught_up", "episode_off")

    async def test_caught_up_season_all(self):
        await self.verify_operation("caught_up", "season_all")

    async def test_caught_up_season_clear(self):
        await self.verify_operation("caught_up", "season_clear")

    async def test_caught_up_series_all(self):
        await self.verify_operation("caught_up", "series_all")

    async def test_caught_up_set_watching(self):
        await self.verify_operation("caught_up", "watching")

    async def test_caught_up_clear_progress(self):
        await self.verify_operation("caught_up", "clear")

    async def test_caught_up_refresh(self):
        await self.verify_operation("caught_up", "refresh")

    async def test_caught_up_explicit_removal(self):
        await self.verify_intentional_removal("caught_up")

    async def test_completed_episode_watched(self):
        await self.verify_operation("completed", "episode_on")

    async def test_completed_episode_unwatched(self):
        await self.verify_operation("completed", "episode_off")

    async def test_completed_season_all(self):
        await self.verify_operation("completed", "season_all")

    async def test_completed_season_clear(self):
        await self.verify_operation("completed", "season_clear")

    async def test_completed_series_all(self):
        await self.verify_operation("completed", "series_all")

    async def test_completed_set_watching(self):
        await self.verify_operation("completed", "watching")

    async def test_completed_clear_progress(self):
        await self.verify_operation("completed", "clear")

    async def test_completed_refresh(self):
        await self.verify_operation("completed", "refresh")

    async def test_completed_explicit_removal(self):
        await self.verify_intentional_removal("completed")
