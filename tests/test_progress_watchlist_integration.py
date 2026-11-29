"""End-to-end progress-menu watchlist regression coverage."""

import asyncio
import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from database import Database
from handlers import callbacks, common
from tests import test_personal_menu_privacy as fixtures
from tests.test_import_db_apply import create_database
from tmdb import TmdbClient


class ProgressWatchlistIntegrationTests(
    unittest.IsolatedAsyncioTestCase
):

    async def asyncSetUp(self):
        fixtures.PersonalMenuPrivacyTests.setUp(self)

        self.directory = tempfile.TemporaryDirectory(
            prefix="kokabiel-watchlist-integration-"
        )
        self.addCleanup(self.directory.cleanup)

        self.path = Path(
            self.directory.name
        ) / "synthetic.db"

        create_database(self.path)

        self.db = Database(self.path)

        self.details = TmdbClient(
            None, "synthetic"
        )._parse_details(
            "tv",
            {
                "id": 200,
                "name": "Synthetic Series",
                "first_air_date": "2020-01-01",
                "status": "Returning Series",
            },
        )

        self.context.application.bot_data.update({
            "database": self.db,
            "tmdb": NS(
                details=AsyncMock(
                    return_value=self.details,
                ),
                released_episode_keys=AsyncMock(
                    return_value={(1, 1), (1, 2)},
                ),
            ),
        })

        await self.db.set_series_status(
            self.group.id,
            self.details,
            self.user.id,
            self.user.full_name,
            "watching",
        )

        await self.db.set_episode_watched(
            self.group.id,
            self.details,
            self.user.id,
            self.user.full_name,
            1,
            1,
            True,
        )

        await self.db.rate(
            self.group.id,
            self.details,
            self.user.id,
            self.user.full_name,
            8,
        )

        await self.db.toggle_watchlist(
            self.group.id,
            self.details,
            54321,
            "Other Member",
        )

        await common.send_private_menu_text(
            self.update,
            self.context,
            "Synthetic progress menu",
        )

        fixtures.PersonalMenuPrivacyTests.enter_private_menu(
            self
        )

        self.before = await self.state()
        self.original_rows = self.preserved_rows()

        self.assertEqual(
            self.before.viewing_status,
            "watching",
        )
        self.assertFalse(self.before.watchlist)
        self.assertEqual(
            self.before.watched_episodes, 1
        )

    async def state(self):
        return await self.db.user_state(
            self.group.id,
            self.user.id,
            "tv",
            self.details.tmdb_id,
        )

    def preserved_rows(self):
        with closing(
            sqlite3.connect(self.path)
        ) as connection:
            return (
                connection.execute(
                    "SELECT * FROM ratings "
                    "ORDER BY user_id, media_type, tmdb_id"
                ).fetchall(),
                connection.execute(
                    "SELECT * FROM episode_progress "
                    "ORDER BY user_id, tmdb_id, "
                    "season_number, episode_number"
                ).fetchall(),
                connection.execute(
                    "SELECT * FROM user_media_state "
                    "WHERE user_id != ? "
                    "ORDER BY user_id, media_type, tmdb_id",
                    (self.user.id,),
                ).fetchall(),
            )

    async def assert_preserved(self, enabled):
        state = await self.state()

        self.assertEqual(state.watchlist, enabled)

        self.assertEqual(
            state.viewing_status,
            self.before.viewing_status,
        )

        self.assertEqual(
            state.watched_episodes,
            self.before.watched_episodes,
        )

        self.assertEqual(
            self.preserved_rows(),
            self.original_rows,
        )

    async def press(self, data):
        self.update.callback_query.data = data

        await callbacks.callback_router(
            self.update,
            self.context,
        )

    def rendered_action(self):
        markup = self.message.edit_text.await_args.kwargs[
            "reply_markup"
        ]

        buttons = [
            button
            for row in markup.inline_keyboard
            for button in row
            if button.callback_data.startswith(
                "prog|watchlist|"
            )
        ]

        self.assertEqual(len(buttons), 1)

        button = buttons[0]

        self.assertLessEqual(
            len(button.callback_data.encode()),
            64,
        )

        return button.text, button.callback_data

    async def open_progress(self):
        await self.press(
            f"prog|open|200|{self.user.id}"
        )

        return self.rendered_action()

    async def test_add_persists_through_actual_refresh(self):
        label, add = await self.open_progress()

        self.assertEqual(
            label, "➕ Add to My Watchlist"
        )

        await self.press(add)

        await self.assert_preserved(True)

        label, remove = self.rendered_action()

        self.assertEqual(
            label, "➖ Remove from My Watchlist"
        )

        self.assertNotEqual(add, remove)

        await self.open_progress()
        await self.assert_preserved(True)

    async def test_remove_preserves_viewing_progress(self):
        _, add = await self.open_progress()
        await self.press(add)

        _, remove = self.rendered_action()
        await self.press(remove)

        await self.assert_preserved(False)

        label, _ = self.rendered_action()

        self.assertEqual(
            label, "➕ Add to My Watchlist"
        )

    async def test_duplicate_add_is_rejected(self):
        _, add = await self.open_progress()

        await self.press(add)
        await self.press(add)

        await self.assert_preserved(True)

        self.update.callback_query.answer.assert_awaited_with(
            "This progress menu is outdated. Reopen it.",
            show_alert=True,
        )

    async def test_duplicate_remove_is_rejected(self):
        _, add = await self.open_progress()
        await self.press(add)

        _, remove = self.rendered_action()

        await self.press(remove)
        await self.press(remove)

        await self.assert_preserved(False)

    async def test_superseded_menu_is_rejected(self):
        _, old = await self.open_progress()
        _, current = await self.open_progress()

        self.assertNotEqual(old, current)

        await self.press(old)
        await self.assert_preserved(False)

        await self.press(current)
        await self.assert_preserved(True)

    async def test_old_toggle_format_is_rejected(self):
        await self.open_progress()

        await self.press(
            f"prog|watchlist|200|{self.user.id}"
        )

        await self.assert_preserved(False)

    async def test_forged_intention_is_rejected(self):
        _, add = await self.open_progress()

        parts = add.split("|")
        self.assertEqual(parts[4], "1")

        parts[4] = "0"

        await self.press("|".join(parts))

        await self.assert_preserved(False)

        await self.press(add)
        await self.assert_preserved(True)

    async def test_membership_revoked_during_lookup(self):
        _, add = await self.open_progress()

        async def revoked_lookup(*args, **kwargs):
            self.member.status = "left"
            return self.details

        self.context.application.bot_data[
            "tmdb"
        ].details.side_effect = revoked_lookup

        await self.press(add)
        await self.assert_preserved(False)

    async def test_concurrent_duplicate_actions(self):
        _, add = await self.open_progress()

        entered = asyncio.Event()
        proceed = asyncio.Event()
        arrivals = 0

        async def controlled_lookup(*args, **kwargs):
            nonlocal arrivals

            arrivals += 1

            if arrivals == 2:
                entered.set()

            await proceed.wait()

            return self.details

        client = self.context.application.bot_data[
            "tmdb"
        ]

        client.details.side_effect = controlled_lookup

        self.update.callback_query.data = add

        tasks = [
            asyncio.create_task(
                callbacks.callback_router(
                    self.update,
                    self.context,
                )
            )
            for _ in range(2)
        ]

        try:
            await asyncio.wait_for(
                entered.wait(), timeout=3
            )
            proceed.set()

            await asyncio.wait_for(
                asyncio.gather(*tasks),
                timeout=5,
            )
        finally:
            proceed.set()

            for task in tasks:
                if not task.done():
                    task.cancel()

            await asyncio.gather(
                *tasks,
                return_exceptions=True,
            )

        await self.assert_preserved(True)

        responses = [
            call.args[0]
            for call in
            self.update.callback_query.answer.await_args_list
            if call.args
        ]

        self.assertEqual(
            responses.count("Added to your watchlist."),
            1,
        )

        self.assertEqual(
            responses.count(
                "This progress menu is outdated. Reopen it."
            ),
            1,
        )
