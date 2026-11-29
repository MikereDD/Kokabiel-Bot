"""Personal menu delivery, authorization and state preservation."""

import tempfile
from contextlib import closing
import unittest

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from telegram.constants import ChatType
from telegram.error import Forbidden

from database import Database
from handlers import callbacks, common
from keyboards import progress_menu_keyboard
from tests.test_import_db_apply import create_database
from tmdb import TmdbClient


class PersonalMenuPrivacyTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.user = NS(
            id=12345,
            full_name="Synthetic Member",
            username=None,
            is_bot=False,
        )

        self.group = NS(
            id=-100123456,
            type=ChatType.SUPERGROUP,
            title="Synthetic Group",
            username=None,
        )

        self.private = NS(
            id=self.user.id,
            type=ChatType.PRIVATE,
        )

        self.message = NS(
            chat=self.private,
            message_id=101,
            api_kwargs={},
            edit_text=AsyncMock(),
            delete=AsyncMock(),
        )

        self.member = NS(
            user=self.user,
            status="member",
        )

        self.settings = NS(
            owner_user_ids={99999},
            allowed_chat_ids={self.group.id},
        )

        self.context = NS(
            user_data={},
            application=NS(
                bot_data={"settings": self.settings},
            ),
            bot=NS(
                send_message=AsyncMock(
                    return_value=self.message,
                ),
                get_chat_member=AsyncMock(
                    return_value=self.member,
                ),
                _post=AsyncMock(),
            ),
        )

        self.update = NS(
            effective_user=self.user,
            effective_chat=self.group,
            effective_message=NS(
                chat=self.group,
                sender_chat=None,
            ),
            callback_query=NS(
                answer=AsyncMock(),
                message=self.message,
            ),
        )

    async def deliver(self):
        return await common.send_private_menu_text(
            self.update,
            self.context,
            "Synthetic confidential progress",
        )

    def enter_private_menu(self):
        self.update.effective_chat = self.private
        self.update.effective_message = self.message
        self.update.callback_query.message = self.message

    async def test_personal_content_sent_only_to_member(self):
        result = await self.deliver()

        self.assertIs(result, self.message)

        call = self.context.bot.send_message
        call.assert_awaited_once()

        self.assertEqual(
            call.await_args.kwargs["chat_id"],
            self.user.id,
        )

        self.assertEqual(
            call.await_args.kwargs["text"],
            "Synthetic confidential progress",
        )

        self.enter_private_menu()

        self.assertEqual(
            common.personal_chat_id(
                self.update, self.context
            ),
            self.group.id,
        )

    async def test_failed_dm_never_exposes_personal_content(self):
        self.context.bot.send_message.side_effect = [
            Forbidden("Bot blocked"),
            NS(),
        ]

        self.assertIsNone(await self.deliver())

        calls = self.context.bot.send_message.await_args_list

        self.assertEqual(len(calls), 2)

        self.assertEqual(
            calls[0].kwargs["chat_id"],
            self.user.id,
        )

        self.assertEqual(
            calls[1].kwargs["chat_id"],
            self.group.id,
        )

        self.assertEqual(
            calls[1].kwargs["text"],
            common.PRIVATE_MENU_INSTRUCTION,
        )

        self.assertNotIn(
            "Synthetic confidential progress",
            calls[1].kwargs["text"],
        )

        self.assertFalse(
            self.context.user_data.get(
                common.PERSONAL_ORIGINS_KEY
            )
        )

    async def test_authorized_private_callback(self):
        await self.deliver()
        self.enter_private_menu()

        self.assertTrue(
            await common.allowed(
                self.update,
                self.context,
                personal_menu=True,
            )
        )

    async def test_revoked_member_callback_rejected(self):
        await self.deliver()
        self.enter_private_menu()

        self.member.status = "left"

        self.assertFalse(
            await common.allowed(
                self.update,
                self.context,
                personal_menu=True,
            )
        )

    async def test_removed_group_callback_rejected(self):
        await self.deliver()
        self.enter_private_menu()

        self.settings.allowed_chat_ids.clear()

        self.assertFalse(
            await common.allowed(
                self.update,
                self.context,
                personal_menu=True,
            )
        )

    async def test_unbound_message_rejected(self):
        await self.deliver()
        self.enter_private_menu()

        self.message.message_id += 1

        self.assertFalse(
            await common.allowed(
                self.update,
                self.context,
                personal_menu=True,
            )
        )

    async def test_private_access_does_not_enable_general_commands(self):
        await self.deliver()
        self.enter_private_menu()

        self.assertFalse(
            await common.allowed(
                self.update,
                self.context,
            )
        )

    async def test_nested_menu_inherits_origin(self):
        await self.deliver()
        self.enter_private_menu()

        nested = NS(
            chat=self.private,
            message_id=102,
        )

        self.context.bot.send_message.return_value = nested

        result = await common.send_private_menu_text(
            self.update,
            self.context,
            "Nested progress menu",
        )

        self.assertIs(result, nested)

        self.update.callback_query.message = nested

        self.assertEqual(
            common.personal_chat_id(
                self.update, self.context
            ),
            self.group.id,
        )

        self.assertTrue(
            await common.allowed(
                self.update,
                self.context,
                personal_menu=True,
            )
        )

    async def test_group_personal_edit_and_delete_rejected(self):
        self.message.chat = self.group

        with self.assertRaises(ValueError):
            await common.edit_personal_text(
                self.context,
                self.message,
                self.user.id,
                "Confidential information",
            )

        with self.assertRaises(ValueError):
            await common.delete_personal_message(
                self.context,
                self.message,
                self.user.id,
            )

        self.message.edit_text.assert_not_awaited()
        self.message.delete.assert_not_awaited()
        self.context.bot._post.assert_not_awaited()

    async def test_old_group_progress_callback_rejected(self):
        self.update.callback_query.data = (
            f"prog|watchlist|200|{self.user.id}"
        )

        await callbacks.callback_router(
            self.update, self.context
        )

        self.update.callback_query.answer.assert_awaited_once_with(
            "Reopen this menu privately.",
            show_alert=True,
        )

        self.context.bot.send_message.assert_not_awaited()

    async def test_unauthorized_group_delivery_rejected(self):
        self.settings.allowed_chat_ids.clear()

        self.assertIsNone(await self.deliver())

        self.context.bot.send_message.assert_not_awaited()

    async def test_wrong_private_receiver_rejected(self):
        await self.deliver()
        self.enter_private_menu()

        self.private.id += 1

        self.assertFalse(
            await common.allowed(
                self.update,
                self.context,
                personal_menu=True,
            )
        )


class ProgressWatchlistTests(unittest.IsolatedAsyncioTestCase):

    async def test_watchlist_button_states(self):
        details = NS(
            tmdb_id=200,
            series_status="ongoing",
        )

        for enabled, label in (
            (False, "➕ Add to My Watchlist"),
            (True, "➖ Remove from My Watchlist"),
        ):
            keyboard = progress_menu_keyboard(
                details,
                9876543210,
                watchlisted=enabled,
            )

            buttons = [
                button
                for row in keyboard.inline_keyboard
                for button in row
            ]

            self.assertTrue(
                all(
                    len(button.callback_data.encode()) <= 64
                    for button in buttons
                )
            )

            selected = [
                button for button in buttons
                if button.callback_data.startswith(
                    "prog|watchlist|"
                )
            ]

            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0].text, label)

    async def test_real_watchlist_preserves_personal_state(self):
        with tempfile.TemporaryDirectory(
            prefix="kokabiel-r5b-"
        ) as directory:
            path = Path(directory) / "synthetic.db"

            create_database(path)

            db = Database(path)

            details = TmdbClient(
                None, "synthetic"
            )._parse_details(
                "tv",
                {
                    "id": 200,
                    "name": "Synthetic Series",
                    "first_air_date": "2020-01-01",
                },
            )

            await db.set_series_status(
                -100123,
                details,
                20,
                "Synthetic Member",
                "watching",
            )

            await db.set_episode_watched(
                -100123,
                details,
                20,
                "Synthetic Member",
                1,
                1,
                True,
            )

            await db.rate(
                -100123,
                details,
                20,
                "Synthetic Member",
                8,
            )

            await db.toggle_watchlist(
                -100123,
                details,
                21,
                "Other Member",
            )

            before = await db.user_state(
                -100123, 20, "tv", 200
            )

            other = await db.user_state(
                -100123, 21, "tv", 200
            )

            import sqlite3

            def preserved_rows():
                with closing(sqlite3.connect(path)) as connection:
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
                    )

            original_rows = preserved_rows()

            self.assertFalse(before.watchlist)
            self.assertEqual(before.watched_episodes, 1)

            for expected in (True, False):
                result = await db.toggle_watchlist(
                    -100123,
                    details,
                    20,
                    "Synthetic Member",
                )

                self.assertEqual(result, expected)

                state = await db.user_state(
                    -100123, 20, "tv", 200
                )

                self.assertEqual(state.watchlist, expected)

                self.assertEqual(
                    state.viewing_status,
                    before.viewing_status,
                )

                self.assertEqual(
                    state.watched_episodes,
                    before.watched_episodes,
                )

                self.assertEqual(
                    await db.user_state(
                        -100123, 21, "tv", 200
                    ),
                    other,
                )

                self.assertEqual(
                    preserved_rows(),
                    original_rows,
                )
