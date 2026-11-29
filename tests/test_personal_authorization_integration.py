"""Personal authorization feedback and mutation boundaries."""

import sqlite3
import unittest

from contextlib import closing
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from handlers import callbacks, common
from handlers import library
from handlers import commands
from handlers.import_tasks import IMPORT_TASK_MANAGER_KEY
from tests import test_progress_watchlist_integration as fixtures


class PersonalAuthorizationIntegrationTests(
    unittest.IsolatedAsyncioTestCase
):

    async def asyncSetUp(self):
        await fixtures.ProgressWatchlistIntegrationTests.asyncSetUp(
            self
        )

        self.client = self.context.application.bot_data[
            "tmdb"
        ]

        self.private_message = self.message

        self.group_message = NS(
            chat=self.group,
            message_id=202,
            sender_chat=None,
            api_kwargs={},
            reply_text=AsyncMock(),
        )

        self.db_snapshot = self.snapshot()

    state = fixtures.ProgressWatchlistIntegrationTests.state

    preserved_rows = (
        fixtures.ProgressWatchlistIntegrationTests.preserved_rows
    )

    def snapshot(self):
        with closing(
            sqlite3.connect(self.path)
        ) as connection:
            return tuple(
                connection.execute(
                    f"SELECT * FROM {table} ORDER BY rowid"
                ).fetchall()
                for table in (
                    "user_media_state",
                    "ratings",
                    "episode_progress",
                )
            )

    def enter_group(self):
        self.update.effective_chat = self.group
        self.update.effective_message = self.group_message
        self.update.callback_query.message = self.group_message

    def enter_private(self):
        self.update.effective_chat = self.private
        self.update.effective_message = self.private_message
        self.update.callback_query.message = self.private_message

    async def press(self, data):
        self.update.callback_query.data = data

        await callbacks.callback_router(
            self.update,
            self.context,
        )

    def assert_unchanged(self):
        self.assertEqual(
            self.snapshot(),
            self.db_snapshot,
        )

    async def test_empty_allowlist_rate_feedback(self):
        self.enter_group()
        self.settings.allowed_chat_ids.clear()

        self.context.bot.send_message.reset_mock()
        self.client.details.reset_mock()

        await self.press("act|rate|t|200")

        self.update.callback_query.answer.assert_awaited_with(
            common.PERSONAL_MENU_UNAVAILABLE,
            show_alert=True,
        )

        self.client.details.assert_not_awaited()
        self.context.bot.send_message.assert_not_awaited()

        self.assert_unchanged()

    async def test_empty_allowlist_progress_feedback(self):
        self.enter_group()
        self.settings.allowed_chat_ids.clear()

        self.context.bot.send_message.reset_mock()
        self.client.details.reset_mock()

        await self.press("act|progress|t|200")

        self.update.callback_query.answer.assert_awaited_with(
            common.PERSONAL_MENU_UNAVAILABLE,
            show_alert=True,
        )

        self.client.details.assert_not_awaited()
        self.context.bot.send_message.assert_not_awaited()

        self.assert_unchanged()

    async def test_empty_allowlist_library_command_feedback(self):
        self.enter_group()
        self.settings.allowed_chat_ids.clear()

        self.update.callback_query = None

        self.context.bot.send_message.reset_mock()

        await library.open_library(
            self.update,
            self.context,
        )

        self.group_message.reply_text.assert_awaited_with(
            common.PERSONAL_MENU_UNAVAILABLE
        )

        self.context.bot.send_message.assert_not_awaited()

        self.assert_unchanged()

    async def test_empty_allowlist_suggestions_feedback(self):
        self.enter_group()
        self.settings.allowed_chat_ids.clear()

        self.update.callback_query = None

        self.context.bot.send_message.reset_mock()

        await commands.mysuggestions(
            self.update,
            self.context,
        )

        self.group_message.reply_text.assert_awaited_with(
            common.PERSONAL_MENU_UNAVAILABLE
        )

        self.context.bot.send_message.assert_not_awaited()

        self.assert_unchanged()

    async def test_authorized_group_rate_delivered_privately(self):
        self.enter_group()

        self.context.bot.send_message.reset_mock()

        await self.press("act|rate|t|200")

        self.context.bot.send_message.assert_awaited_once()

        delivery = (
            self.context.bot.send_message.await_args.kwargs
        )

        self.assertEqual(
            delivery["chat_id"],
            self.user.id,
        )

        self.assertIn(
            "Choose a score",
            delivery["text"],
        )

        self.assert_unchanged()

    async def test_rating_revocation_during_metadata(self):
        async def revoked(*args, **kwargs):
            self.member.status = "left"
            return self.details

        self.client.details.side_effect = revoked

        await self.press(
            f"score|10|t|200|{self.user.id}"
        )

        self.assert_unchanged()

        self.update.callback_query.answer.assert_awaited_with(
            "This personal menu has expired or is unavailable.",
            show_alert=True,
        )

    async def test_clear_progress_revocation_during_metadata(self):
        async def revoked(*args, **kwargs):
            self.member.status = "left"
            return self.details

        self.client.details.side_effect = revoked

        await self.press(
            f"prog|clear|200|{self.user.id}"
        )

        self.assert_unchanged()

    async def test_mark_all_revocation_during_released_lookup(self):
        async def revoked(*args, **kwargs):
            self.member.status = "left"
            return {(1, 1), (1, 2)}

        self.client.released_episode_keys.side_effect = revoked

        await self.press(
            f"prog|all|200|{self.user.id}"
        )

        self.assert_unchanged()

    async def test_set_watching_allowlist_revoked(self):
        async def revoked(*args, **kwargs):
            self.settings.allowed_chat_ids.clear()
            return self.details

        self.client.details.side_effect = revoked

        await self.press(
            f"prog|watching|200|{self.user.id}"
        )

        self.assert_unchanged()

    async def test_refresh_revocation_during_metadata(self):
        async def revoked(*args, **kwargs):
            self.member.status = "left"
            return {(1, 1)}

        self.client.released_episode_keys.side_effect = revoked

        self.message.edit_text.reset_mock()

        await self.press(
            f"prog|open|200|{self.user.id}"
        )

        self.message.edit_text.assert_not_awaited()

        self.assert_unchanged()

    async def test_library_watchlist_revocation(self):
        async def revoked(*args, **kwargs):
            self.member.status = "left"
            return self.details

        self.client.details.side_effect = revoked

        await callbacks._action(
            self.update,
            self.context,
            "watchlist",
            "t",
            200,
        )

        self.assert_unchanged()

    async def test_writer_activated_during_metadata(self):
        manager = NS(
            writer_count=0,
            is_current_writer=lambda: False,
        )

        self.context.application.bot_data[
            IMPORT_TASK_MANAGER_KEY
        ] = manager

        async def writer_started(*args, **kwargs):
            manager.writer_count = 1
            return self.details

        self.client.details.side_effect = writer_started

        await self.press(
            f"score|10|t|200|{self.user.id}"
        )

        self.assert_unchanged()

        self.update.callback_query.answer.assert_awaited_with(
            "An import is being applied. "
            "Please try this action again shortly.",
            show_alert=True,
        )

    async def test_closed_member_menu_cannot_mutate(self):
        await self.press(
            f"menu|close|{self.user.id}"
        )

        self.message.delete.assert_awaited_once()

        self.assertIsNone(
            common.personal_menu_origin(
                self.update,
                self.context,
            )
        )

        await self.press(
            f"score|10|t|200|{self.user.id}"
        )

        self.assert_unchanged()

    async def test_closed_watchlist_token_invalidated(self):
        await self.press(
            f"prog|open|200|{self.user.id}"
        )

        markup = self.message.edit_text.await_args.kwargs[
            "reply_markup"
        ]

        action = next(
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
            if button.callback_data.startswith(
                "prog|watchlist|"
            )
        )

        await self.press(
            f"menu|close|{self.user.id}"
        )

        self.assertFalse(
            self.context.user_data.get(
                callbacks.PROGRESS_WATCHLIST_TOKENS
            )
        )

        await self.press(action)

        self.assert_unchanged()
