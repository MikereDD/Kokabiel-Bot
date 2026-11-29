"""Single callback acknowledgement across authorization boundaries."""

import unittest

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from telegram.error import BadRequest

from handlers.import_tasks import IMPORT_TASK_MANAGER_KEY
from tests import test_personal_authorization_integration as fixtures


class CallbackAcknowledgementIntegrationTests(
    unittest.IsolatedAsyncioTestCase
):

    asyncSetUp = (
        fixtures.PersonalAuthorizationIntegrationTests.asyncSetUp
    )

    state = fixtures.PersonalAuthorizationIntegrationTests.state

    preserved_rows = (
        fixtures.PersonalAuthorizationIntegrationTests.preserved_rows
    )

    snapshot = (
        fixtures.PersonalAuthorizationIntegrationTests.snapshot
    )

    enter_group = (
        fixtures.PersonalAuthorizationIntegrationTests.enter_group
    )

    press = fixtures.PersonalAuthorizationIntegrationTests.press

    def strict_acknowledgement(self, revoke):

        query = self.update.callback_query

        query.answer.reset_mock()

        self.acknowledged = False
        self.at_acknowledgement = None

        async def answer(*args, **kwargs):

            if self.acknowledged:
                raise BadRequest(
                    "Callback query already answered"
                )

            self.acknowledged = True

            self.at_acknowledgement = self.snapshot()

            revoke()

            return True

        query.answer.side_effect = answer

        self.message.edit_text.reset_mock()
        self.context.bot.send_message.reset_mock()

    def assert_single_acknowledgement(self):

        self.update.callback_query.answer.assert_awaited_once()

        self.assertTrue(self.acknowledged)

        self.assertIsNotNone(self.at_acknowledgement)

        self.assertEqual(
            self.snapshot(),
            self.at_acknowledgement,
            "Personal data changed after acknowledgement and revocation",
        )

    async def private_refresh_case(
        self,
        action,
        revoke,
        expected_notice,
        expected_status,
        expected_count,
    ):

        self.strict_acknowledgement(revoke)

        await self.press(
            f"prog|{action}|200|{self.user.id}"
        )

        self.assert_single_acknowledgement()

        state = await self.state()

        self.assertEqual(
            state.viewing_status,
            expected_status,
        )

        self.assertEqual(
            state.watched_episodes,
            expected_count,
        )

        self.message.edit_text.assert_awaited_once_with(
            text=expected_notice,
            reply_markup=None,
        )

        self.context.bot.send_message.assert_not_awaited()

        self.assertEqual(
            self.preserved_rows(),
            self.original_rows,
        ) if action == "watching" else None

    async def test_clear_progress_revoked_after_ack(self):

        await self.private_refresh_case(
            "clear",
            lambda: setattr(self.member, "status", "left"),
            "This personal menu has expired or is unavailable.",
            "none",
            0,
        )

    async def test_mark_all_revoked_after_ack(self):

        await self.private_refresh_case(
            "all",
            lambda: setattr(self.member, "status", "left"),
            "This personal menu has expired or is unavailable.",
            "caught_up",
            2,
        )

    async def test_set_watching_allowlist_removed_after_ack(self):

        await self.private_refresh_case(
            "watching",
            self.settings.allowed_chat_ids.clear,
            "This personal menu has expired or is unavailable.",
            "watching",
            1,
        )

    async def test_writer_activated_after_ack(self):

        manager = NS(
            writer_count=0,
            is_current_writer=lambda: False,
        )

        self.context.application.bot_data[
            IMPORT_TASK_MANAGER_KEY
        ] = manager

        await self.private_refresh_case(
            "watching",
            lambda: setattr(manager, "writer_count", 1),
            "An import is being applied. "
            "Please try this action again shortly.",
            "watching",
            1,
        )

    async def test_watchlist_add_revoked_after_ack(self):

        await self.press(
            f"prog|open|200|{self.user.id}"
        )

        markup = self.message.edit_text.await_args.kwargs[
            "reply_markup"
        ]

        add = next(
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
            if button.callback_data.startswith(
                "prog|watchlist|"
            )
        )

        self.assertEqual(add.split("|")[4], "1")

        self.strict_acknowledgement(
            lambda: setattr(self.member, "status", "left")
        )

        await self.press(add)

        self.assert_single_acknowledgement()

        state = await self.state()

        self.assertTrue(state.watchlist)
        self.assertEqual(state.viewing_status, "watching")
        self.assertEqual(state.watched_episodes, 1)

        self.assertEqual(
            self.preserved_rows(),
            self.original_rows,
        )

        self.message.edit_text.assert_awaited_once_with(
            text="This personal menu has expired or is unavailable.",
            reply_markup=None,
        )

    async def group_delivery_case(self, action, revoke):

        self.enter_group()

        self.group_message.edit_text = AsyncMock()

        self.strict_acknowledgement(revoke)

        await self.press(f"act|{action}|t|200")

        self.assert_single_acknowledgement()

        self.context.bot.send_message.assert_not_awaited()

        self.group_message.edit_text.assert_not_awaited()
        self.group_message.reply_text.assert_not_awaited()
        self.message.edit_text.assert_not_awaited()

        self.assertEqual(
            self.snapshot(),
            self.db_snapshot,
        )

    async def test_group_rate_membership_revoked_after_ack(self):

        await self.group_delivery_case(
            "rate",
            lambda: setattr(self.member, "status", "left"),
        )

    async def test_group_progress_membership_revoked_after_ack(self):

        await self.group_delivery_case(
            "progress",
            lambda: setattr(self.member, "status", "left"),
        )

    async def test_group_rate_allowlist_removed_after_ack(self):

        await self.group_delivery_case(
            "rate",
            self.settings.allowed_chat_ids.clear,
        )

    async def test_group_progress_allowlist_removed_after_ack(self):

        await self.group_delivery_case(
            "progress",
            self.settings.allowed_chat_ids.clear,
        )

    async def test_denial_edit_failure_does_not_answer_again(self):

        self.strict_acknowledgement(
            lambda: setattr(self.member, "status", "left")
        )

        self.message.edit_text.side_effect = BadRequest(
            "Message cannot be edited"
        )

        await self.press(
            f"prog|watching|200|{self.user.id}"
        )

        self.assert_single_acknowledgement()

        self.message.edit_text.assert_awaited_once()

        self.context.bot.send_message.assert_not_awaited()

    async def test_revocation_before_ack_still_blocks_mutation(self):

        async def revoked_lookup(*args, **kwargs):

            self.member.status = "left"

            return self.details

        self.client.details.side_effect = revoked_lookup

        self.update.callback_query.answer.reset_mock()

        await self.press(
            f"prog|clear|200|{self.user.id}"
        )

        self.update.callback_query.answer.assert_awaited_once_with(
            "This personal menu has expired or is unavailable.",
            show_alert=True,
        )

        self.assertEqual(
            self.snapshot(),
            self.db_snapshot,
        )
