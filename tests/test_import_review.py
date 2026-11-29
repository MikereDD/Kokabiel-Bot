from __future__ import annotations

import asyncio
import unittest

from dataclasses import replace
from time import monotonic
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from telegram.constants import ChatType

from handlers import imports as workflow
from handlers.import_access import ImportOrigin
from handlers.import_review import (
    ReviewDecision,
    render_review_result,
    candidate_selectable,
    render_review,
    review_categories,
    update_review_decisions,
)
from imports.resolve import ResolutionCandidate
from imports.review import (
    ReviewDecisionError,
    recalculate_reviewed_import,
)
from imports.selective import build_selective_import_preview

from tests.test_import_selective import (
    empty_snapshot,
    resolution,
    resolved,
    unresolved,
)


def selection(user_id=20):
    unknown = [
        unresolved(
            media_type="movie",
            title=f"Missing Film {number}",
        )
        for number in range(12)
    ]

    ambiguous = replace(
        unresolved(
            media_type="tv",
            title="Ambiguous Series",
        ),
        status="needs_review",
        candidates=(
            ResolutionCandidate(
                media_type="tv",
                tmdb_id=900,
                title="Candidate Series",
                year="2020",
            ),
        ),
    )

    return build_selective_import_preview(
        resolution(
            resolved("movie", 100, "Verified Film"),
            ambiguous,
            *unknown,
        ),
        replace(empty_snapshot(), user_id=user_id),
    )


def actions(keyboard):
    return {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    }


class ReviewInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.selective = selection()
        self.preview = self.selective.full
        self.token = "a" * 32

    def render(self, action):
        text, keyboard = render_review(
            self.preview,
            action,
            self.token,
            selective=self.selective,
        )

        self.assertLessEqual(
            len(text.encode("utf-16-le")) // 2,
            4096,
        )

        for callback in actions(keyboard):
            self.assertLessEqual(
                len(callback.encode("utf-8")), 64
            )

            self.assertNotIn("|apply", callback)

        return text, keyboard

    def test_review_categories_account_for_blockers(self):
        groups = review_categories(
            self.preview, self.selective
        )

        self.assertEqual(len(groups["identity"]), 1)
        self.assertEqual(len(groups["unresolved"]), 12)

        self.assertEqual(
            sum(len(groups[key]) for key in (
                "identity", "unresolved", "other"
            )),
            self.preview.review_count,
        )

    def test_home_displays_eligible_changes(self):
        text, keyboard = self.render("review")

        self.assertIn("Items requiring review: 13", text)
        self.assertIn("Eligible changed items: 1", text)

        self.assertIn(
            f"imp|review_page_u_0|{self.token}",
            actions(keyboard),
        )

    def test_pagination_reaches_all_records(self):
        first, first_keyboard = self.render(
            "review_page_unresolved_0"
        )

        last, last_keyboard = self.render(
            "review_page_unresolved_2"
        )

        self.assertIn("Page 1 of 3", first)
        self.assertIn("Page 3 of 3", last)

        self.assertIn(
            f"imp|review_page_u_1|{self.token}",
            actions(first_keyboard),
        )

        self.assertIn(
            f"imp|review_item_u_11_0|{self.token}",
            actions(last_keyboard),
        )

    def test_record_detail_lists_candidate(self):
        text, _ = self.render(
            "review_item_identity_0_0"
        )

        self.assertIn("Candidate Series", text)
        self.assertIn("TMDB ID: 900", text)

    def test_invalid_pages_and_categories_rejected(self):
        for action in (
            "review_page_unknown_0",
            "review_page_unresolved_-1",
            "review_page_unresolved_999999",
            "review_page_unresolved_000000000",
            "review_page_unresolved_١",
            "review_item_identity_99_0",
            "review_item_identity_0_99",
            "review_apply",
        ):
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    self.render(action)

    def test_linked_dependency_has_own_category(self):
        selective = build_selective_import_preview(
            resolution(
                resolved(
                    "tv", 200, "Excluded Series",
                    status="dropped",
                ),
                resolved(
                    "episode", 200, "Excluded Series",
                    season=1,
                    episode=1,
                ),
            ),
            empty_snapshot(),
        )

        groups = review_categories(
            selective.full, selective
        )

        self.assertTrue(groups["linked"])

        text, _ = render_review(
            selective.full,
            "review",
            self.token,
            selective=selective,
        )

        self.assertIn("Eligible changed items: 0", text)
        self.assertIn("No eligible changes remain", text)


class ReviewNavigationTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        self.selective = selection()

        self.pending = workflow.PendingImport(
            token="original",
            user_id=20,
            user_name="Synthetic Member",
            chat_id=20,
            state="ready",
            preview=self.selective.full,
            origin=ImportOrigin(20, -100123),
            expires_at=monotonic() + 3600,
            review_selective=self.selective,
        )

        self.context = NS(
            user_data={
                workflow.IMPORT_SESSION_KEY: self.pending,
            },
        )

        self.query = NS(
            data="",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )

        self.update = NS(
            effective_user=NS(id=20, is_bot=False),
            effective_chat=NS(
                id=20,
                type=ChatType.PRIVATE,
            ),
            callback_query=self.query,
        )

        self.access = AsyncMock(return_value="allowed")
        self.writer = Mock(
            side_effect=AssertionError(
                "Review must not reach writer."
            )
        )

        for patcher in (
            patch.object(
                workflow,
                "_session_import_allowed",
                new=self.access,
            ),
            patch.object(
                workflow,
                "apply_database_import",
                new=self.writer,
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def current(self):
        return self.context.user_data.get(
            workflow.IMPORT_SESSION_KEY
        )

    async def click(self, action, token=None):
        if token is None:
            token = self.current().token

        self.query.data = f"imp|{action}|{token}"

        await workflow.import_callback_router(
            self.update,
            self.context,
        )

        self.writer.assert_not_called()

    async def test_navigation_preserves_exact_preview(self):
        await self.click("review")

        self.assertEqual(self.current().state, "reviewing")
        self.assertNotEqual(self.current().token, "original")

        await self.click("review_page_unresolved_1")
        await self.click("review_item_unresolved_5_0")
        await self.click("review_back")

        current = self.current()

        self.assertEqual(current.state, "ready")
        self.assertIs(current.preview, self.pending.preview)
        self.assertIs(current.origin, self.pending.origin)
        self.assertEqual(
            current.expires_at, self.pending.expires_at
        )

        markup = (
            self.query.edit_message_text
            .await_args.kwargs["reply_markup"]
        )

        self.assertIn(
            f"imp|prepare_verified|{current.token}",
            actions(markup),
        )

    async def test_old_navigation_token_rejected(self):
        await self.click("review")

        current = self.current()

        self.query.edit_message_text.reset_mock()

        await self.click(
            "review_page_unresolved_0",
            token="original",
        )

        self.assertIs(self.current(), current)
        self.query.edit_message_text.assert_not_awaited()

    async def test_review_state_cannot_apply(self):
        await self.click("review")

        current = self.current()

        for action in (
            "apply", "apply_verified", "prepare_verified"
        ):
            await self.click(action)

            self.assertIs(self.current(), current)

    async def test_wrong_user_cannot_view(self):
        self.update.effective_user.id = 99
        self.update.effective_chat.id = 99

        await self.click("review")

        self.assertIs(self.current(), self.pending)
        self.query.edit_message_text.assert_not_awaited()

    async def test_group_callback_cannot_view(self):
        self.update.effective_chat.type = ChatType.SUPERGROUP

        await self.click("review")

        self.assertIs(self.current(), self.pending)
        self.query.edit_message_text.assert_not_awaited()

    async def test_membership_revoked_before_delivery(self):
        self.access.side_effect = [
            "allowed",
            "denied",
        ]

        await self.click("review")

        self.assertIsNone(self.current())

        message = (
            self.query.edit_message_text
            .await_args.args[0]
        )

        self.assertNotIn("Missing Film", message)
        self.assertIn("authorization is unavailable", message)

    async def test_delivery_failure_invalidates_session(self):
        self.query.edit_message_text.side_effect = (
            RuntimeError("Synthetic delivery failure")
        )

        await self.click("review")

        self.assertIsNone(self.current())

    async def test_invalid_page_preserves_session(self):
        await self.click("review")

        current = self.current()
        self.query.edit_message_text.reset_mock()

        await self.click("review_page_unresolved_99")

        self.assertIs(self.current(), current)
        self.query.edit_message_text.assert_not_awaited()

    async def test_cancel_review_discards_session(self):
        await self.click("review")
        await self.click("cancel")

        self.assertIsNone(self.current())




    async def test_skip_decision_is_private_and_provisional(self):
        await self.click("review")
        await self.click("review_skip_2")

        self.assertEqual(
            self.current().review_decisions,
            (ReviewDecision(2),),
        )

        self.assertIs(
            self.current().preview,
            self.pending.preview,
        )

        self.assertEqual(self.current().state, "reviewing")

    async def test_candidate_selection_records_exact_index(self):
        await self.click("review")
        await self.click("review_pick_1_0")

        self.assertEqual(
            self.current().review_decisions,
            (ReviewDecision(1, 0),),
        )

        self.assertIs(
            self.current().preview,
            self.pending.preview,
        )

        self.assertIn(
            "Selected TMDB ID: 900",
            self.query.edit_message_text.await_args.args[0],
        )

    async def test_invalid_candidate_preserves_session(self):
        await self.click("review")

        before = self.current()

        await self.click("review_pick_1_99")

        self.assertIs(self.current(), before)

    async def test_draft_decisions_cannot_bypass_confirmation(self):
        await self.click("review")
        await self.click("review_skip_2")

        before = self.current()

        for action in (
            "apply",
            "apply_verified",
            "prepare_verified",
            "review_back",
        ):
            await self.click(action)

            self.assertIs(self.current(), before)

    async def test_reset_restores_original_preview_navigation(self):
        await self.click("review")
        await self.click("review_skip_2")
        await self.click("review_reset")

        self.assertEqual(
            self.current().review_decisions, ()
        )

        await self.click("review_back")

        self.assertEqual(self.current().state, "ready")
        self.assertIs(
            self.current().preview,
            self.pending.preview,
        )


class ReviewDecisionTests(unittest.TestCase):
    def setUp(self):
        self.selective = selection()
        self.preview = self.selective.full

    def decide(self, action, decisions=()):
        return update_review_decisions(
            self.preview,
            action,
            decisions,
            selective=self.selective,
        )

    def test_large_review_callbacks_fit_telegram_limit(self):
        source = resolution(*[
            unresolved(
                media_type="movie",
                title=f"Missing Film {index}",
            )
            for index in range(799)
        ])

        selective = build_selective_import_preview(
            source, empty_snapshot()
        )

        for action in (
            "review_page_u_159",
            "review_item_u_798_0",
        ):
            text, keyboard = render_review(
                selective.full,
                action,
                "a" * 32,
                selective=selective,
            )

            self.assertLessEqual(
                len(text.encode("utf-16-le")) // 2, 4096
            )

            for callback in actions(keyboard):
                self.assertLessEqual(
                    len(callback.encode("utf-8")), 64
                )

    def test_skip_does_not_modify_original_preview(self):
        before = self.preview

        decisions, _ = self.decide("review_skip_2")

        self.assertEqual(decisions, (ReviewDecision(2),))
        self.assertEqual(self.selective.full, before)
        self.assertEqual(before.review_count, 13)

    def test_candidate_selection_is_reversible(self):
        decisions, _ = self.decide("review_pick_1_0")

        self.assertEqual(decisions, (ReviewDecision(1, 0),))

        decisions, _ = self.decide(
            "review_clear_1", decisions
        )

        self.assertEqual(decisions, ())

    def test_unverified_episode_candidate_cannot_be_selected(self):
        item = self.preview.items[1]

        record = replace(
            item.resolution.plan_item.proposed,
            media_type="episode",
            season=1,
            episode=1,
            episode_mapping_unverified=True,
        )

        item = replace(
            item,
            resolution=replace(
                item.resolution,
                plan_item=replace(
                    item.resolution.plan_item,
                    proposed=record,
                ),
            ),
        )

        self.assertFalse(candidate_selectable(item, 0))

    def test_conflicting_canonical_id_cannot_be_replaced(self):
        item = self.preview.items[1]

        record = replace(
            item.resolution.plan_item.proposed,
            tmdb_id=123456,
        )

        item = replace(
            item,
            resolution=replace(
                item.resolution,
                plan_item=replace(
                    item.resolution.plan_item,
                    proposed=record,
                ),
            ),
        )

        self.assertFalse(candidate_selectable(item, 0))


    def _external_fallback(self, field, value):
        item = self.preview.items[1]

        record = replace(
            item.resolution.plan_item.proposed,
            imdb_id=None,
            tvdb_id=None,
        )

        record = replace(record, **{field: value})

        return replace(
            item.resolution,
            method="title_year",
            plan_item=replace(
                item.resolution.plan_item,
                proposed=record,
            ),
        )

    def test_imdb_fallback_candidate_cannot_be_selected(self):
        source = resolution(
            self._external_fallback("imdb_id", "tt404")
        )

        selective = build_selective_import_preview(
            source, empty_snapshot()
        )

        self.assertFalse(
            candidate_selectable(selective.full.items[0], 0)
        )

    def test_tvdb_fallback_candidate_cannot_be_selected(self):
        fallback = self._external_fallback("tvdb_id", 404)

        fallback = replace(
            fallback,
            plan_item=replace(
                fallback.plan_item,
                proposed=replace(
                    fallback.plan_item.proposed,
                    media_type="tv",
                ),
            ),
            candidates=tuple(
                replace(candidate, media_type="tv")
                for candidate in fallback.candidates
            ),
        )

        selective = build_selective_import_preview(
            resolution(fallback),
            empty_snapshot(),
        )

        self.assertFalse(
            candidate_selectable(selective.full.items[0], 0)
        )

    def test_fallback_candidate_remains_visible_without_selection(self):
        selective = build_selective_import_preview(
            resolution(
                self._external_fallback("imdb_id", "tt404")
            ),
            empty_snapshot(),
        )

        text, keyboard = render_review(
            selective.full,
            "review_item_i_0_0",
            "a" * 32,
            selective=selective,
        )

        self.assertIn("informational only", text)
        self.assertIn("TMDB candidate:", text)

        callbacks = actions(keyboard)

        self.assertFalse(any(
            "|review_pick_" in callback
            for callback in callbacks
        ))

        self.assertIn(
            f"imp|review_skip_0|{'a' * 32}",
            callbacks,
        )

    def test_forged_external_fallback_selection_rejected(self):
        selective = build_selective_import_preview(
            resolution(
                self._external_fallback("imdb_id", "tt404")
            ),
            empty_snapshot(),
        )

        with self.assertRaises(ValueError):
            update_review_decisions(
                selective.full,
                "review_pick_0_0",
                (),
                selective=selective,
            )

    def test_title_fallback_without_external_id_remains_selectable(self):
        fallback = self._external_fallback("imdb_id", None)

        selective = build_selective_import_preview(
            resolution(fallback),
            empty_snapshot(),
        )

        self.assertTrue(
            candidate_selectable(selective.full.items[0], 0)
        )

    def test_forged_decisions_rejected(self):
        for action in (
            "review_skip_0",
            "review_skip_999",
            "review_skip_-1",
            "review_pick_1_999",
            "review_pick_2_0",
            "review_pick_1_0_extra",
            "review_clear_999",
        ):
            with self.subTest(action=action):
                with self.assertRaises(ValueError):
                    self.decide(action)




class ReviewedPreviewTests(unittest.TestCase):
    def test_recalculated_preview_has_only_reviewed_approval(self):
        selective = selection()

        decisions = tuple(
            ReviewDecision(index)
            for index, item in enumerate(selective.full.items)
            if item.needs_review
        )

        result = recalculate_reviewed_import(
            selective.full,
            decisions,
            replace(empty_snapshot(), user_id=20),
            selective=selective,
            verified_selections={},
        )

        text, keyboard = render_review_result(
            result, "a" * 32
        )

        self.assertIn("Explicitly skipped: 13", text)
        self.assertIn("New catalog rows: 1", text)
        self.assertIn("No database changes", text)

        self.assertEqual(
            actions(keyboard),
            {
                f"imp|apply_reviewed|{'a' * 32}",
                f"imp|review_resume|{'a' * 32}",
                f"imp|cancel|{'a' * 32}",
            },
        )


class ReviewRecalculationNavigationTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        self.selective = selection()

        self.pending = workflow.PendingImport(
            token="original",
            user_id=20,
            user_name="Synthetic Member",
            chat_id=20,
            state="reviewing",
            preview=self.selective.full,
            origin=ImportOrigin(20, -100123),
            expires_at=monotonic() + 3600,
            review_selective=self.selective,
        )

        self.context = NS(
            user_data={
                workflow.IMPORT_SESSION_KEY: self.pending,
            },
        )

        self.query = NS(
            data="",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )

        self.update = NS(
            effective_user=NS(id=20, is_bot=False),
            effective_chat=NS(
                id=20,
                type=ChatType.PRIVATE,
            ),
            callback_query=self.query,
        )

        self.access = AsyncMock(return_value="allowed")
        self.verify = AsyncMock(return_value={})

        self.snapshot = Mock(
            return_value=replace(
                empty_snapshot(), user_id=20
            )
        )

        self.writer = Mock(
            side_effect=AssertionError(
                "Recalculation must never reach writer."
            )
        )

        for patcher in (
            patch.object(
                workflow,
                "_session_import_allowed",
                new=self.access,
            ),
            patch.object(
                workflow,
                "verify_review_selection_batch",
                new=self.verify,
            ),
            patch.object(
                workflow,
                "load_existing_user_snapshot",
                new=self.snapshot,
            ),
            patch.object(
                workflow,
                "settings",
                return_value=NS(
                    database_path="synthetic.db"
                ),
            ),
            patch.object(
                workflow,
                "tmdb",
                return_value=object(),
            ),
            patch.object(
                workflow,
                "apply_database_import",
                new=self.writer,
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def current(self):
        return self.context.user_data.get(
            workflow.IMPORT_SESSION_KEY
        )

    async def click(self, action, token=None):
        if token is None:
            token = self.current().token

        self.query.data = f"imp|{action}|{token}"

        await workflow.import_callback_router(
            self.update,
            self.context,
        )

        self.writer.assert_not_called()

    async def test_bulk_exclusion_then_recalculation(self):
        await self.click("review_skip_all")

        self.assertEqual(
            len(self.current().review_decisions), 13
        )

        await self.click("review_recalculate")

        current = self.current()

        self.assertEqual(current.state, "review_result")
        self.assertEqual(
            current.reviewed_preview.explicitly_skipped,
            tuple(range(1, 14)),
        )
        self.assertEqual(
            current.reviewed_preview.remaining_review, ()
        )
        self.assertTrue(
            current.reviewed_preview.has_changes
        )

        self.snapshot.assert_called_once_with(
            "synthetic.db", 20
        )

    async def test_result_preserves_original_preview(self):
        await self.click("review_recalculate")

        current = self.current()

        self.assertIs(
            current.preview, self.pending.preview
        )

        self.assertIs(
            current.origin, self.pending.origin
        )

        self.assertEqual(
            current.expires_at,
            self.pending.expires_at,
        )

        self.assertEqual(
            current.reviewed_preview.eligible.review_count,
            0,
        )

    async def test_result_cannot_apply_or_prepare(self):
        await self.click("review_recalculate")

        current = self.current()

        for action in (
            "apply",
            "apply_verified",
            "prepare_verified",
            "review_recalculate",
        ):
            await self.click(action)
            self.assertIs(self.current(), current)

    async def test_return_to_review_preserves_decisions(self):
        await self.click("review_skip_2")

        await self.click("review_recalculate")

        result_token = self.current().token

        await self.click("review_resume")

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertEqual(
            current.review_decisions,
            (ReviewDecision(2),),
        )
        self.assertIsNone(current.reviewed_preview)
        self.assertNotEqual(current.token, result_token)

    async def test_verification_failure_returns_to_review(self):
        self.verify.side_effect = ReviewDecisionError(
            "Synthetic verification failure."
        )

        await self.click("review_recalculate")

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertIsNone(current.reviewed_preview)
        self.snapshot.assert_not_called()

        self.assertIn(
            "could not be verified",
            self.query.edit_message_text.await_args.args[0],
        )


    async def test_recovery_authorization_exception_discards_session(self):
        self.verify.side_effect = ReviewDecisionError(
            "Synthetic verification failure."
        )

        self.access.side_effect = [
            "allowed",
            "allowed",
            RuntimeError("Synthetic authorization failure."),
        ]

        await self.click("review_recalculate")

        self.assertIsNone(self.current())
        self.snapshot.assert_not_called()
        self.writer.assert_not_called()

        self.assertIn(
            "Request /import again",
            self.query.edit_message_text.await_args.args[0],
        )

    async def test_recovery_authorization_cancellation_cleans_session(self):
        self.verify.side_effect = ReviewDecisionError(
            "Synthetic verification failure."
        )

        self.access.side_effect = [
            "allowed",
            "allowed",
            asyncio.CancelledError(),
        ]

        with self.assertRaises(asyncio.CancelledError):
            await self.click("review_recalculate")

        self.assertIsNone(self.current())
        self.snapshot.assert_not_called()
        self.writer.assert_not_called()

    async def test_recovery_exception_preserves_replacement_session(self):
        self.verify.side_effect = ReviewDecisionError(
            "Synthetic verification failure."
        )

        replacement = replace(
            self.pending,
            token="replacement-session",
        )

        calls = 0

        async def authorize(*args, **kwargs):
            nonlocal calls
            calls += 1

            if calls == 3:
                self.context.user_data[
                    workflow.IMPORT_SESSION_KEY
                ] = replacement

                raise RuntimeError(
                    "Synthetic replacement during authorization."
                )

            return "allowed"

        self.access.side_effect = authorize

        await self.click("review_recalculate")

        self.assertIs(self.current(), replacement)
        self.snapshot.assert_not_called()
        self.writer.assert_not_called()

    async def test_recovery_render_exception_discards_session(self):
        self.verify.side_effect = ReviewDecisionError(
            "Synthetic verification failure."
        )

        with patch.object(
            workflow,
            "render_review",
            side_effect=RuntimeError(
                "Synthetic recovery render failure."
            ),
        ):
            await self.click("review_recalculate")

        self.assertIsNone(self.current())
        self.snapshot.assert_not_called()
        self.writer.assert_not_called()

    async def test_recovery_delivery_cancellation_cleans_session(self):
        self.verify.side_effect = ReviewDecisionError(
            "Synthetic verification failure."
        )

        self.query.edit_message_text.side_effect = (
            asyncio.CancelledError()
        )

        with self.assertRaises(asyncio.CancelledError):
            await self.click("review_recalculate")

        self.assertIsNone(self.current())
        self.snapshot.assert_not_called()
        self.writer.assert_not_called()


    async def test_failed_selection_is_reported_and_excluded(self):
        from imports.review import (
            SelectionVerificationFailure,
            SelectionVerificationResult,
        )

        await self.click("review_pick_1_0")

        self.verify.return_value = SelectionVerificationResult(
            verified=(),
            failures=(
                SelectionVerificationFailure(
                    item_index=1,
                    reason="Synthetic identity mismatch.",
                ),
            ),
        )

        await self.click("review_recalculate")

        current = self.current()

        self.assertEqual(current.state, "review_result")
        result = current.reviewed_preview

        self.assertEqual(result.verified_selections, ())
        self.assertIn(1, result.remaining_review)
        self.assertIn(1, result.excluded_indexes)
        self.assertNotIn(1, result.explicitly_skipped)

        self.assertEqual(
            result.verification_failures,
            self.verify.return_value.failures,
        )

        text = self.query.edit_message_text.await_args.args[0]

        self.assertIn("Failed selections: 1", text)
        self.assertIn("Record 2:", text)
        self.assertIn("Synthetic identity mismatch.", text)
        self.assertIn("dependencies are excluded", text)
        self.assertLessEqual(
            len(text.encode("utf-16-le")) // 2,
            4096,
        )

        self.writer.assert_not_called()

    async def test_service_outage_preserves_draft_for_retry(self):
        from tmdb import TmdbError

        await self.click("review_pick_1_0")

        previous = self.current()

        self.verify.side_effect = TmdbError(
            "Synthetic outage.",
            status_code=503,
        )

        await self.click("review_recalculate")

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertEqual(
            current.review_decisions,
            previous.review_decisions,
        )
        self.assertIs(current.preview, previous.preview)
        self.assertIsNone(current.reviewed_preview)
        self.assertNotEqual(current.token, previous.token)

        text = self.query.edit_message_text.await_args.args[0]

        self.assertIn("temporarily unavailable", text)
        self.assertIn("draft decisions have been retained", text)

        self.snapshot.assert_not_called()
        self.writer.assert_not_called()

    async def test_failed_selection_can_be_cleared_after_result(self):
        from imports.review import (
            SelectionVerificationFailure,
            SelectionVerificationResult,
        )

        await self.click("review_pick_1_0")

        self.verify.return_value = SelectionVerificationResult(
            verified=(),
            failures=(
                SelectionVerificationFailure(
                    item_index=1,
                    reason="Synthetic identity mismatch.",
                ),
            ),
        )

        await self.click("review_recalculate")

        old_token = self.current().token

        await self.click("review_resume")
        await self.click("review_clear_1")

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertEqual(current.review_decisions, ())
        self.assertIsNone(current.reviewed_preview)
        self.assertNotEqual(current.token, old_token)

        await self.click("apply_reviewed", old_token)

        self.assertIs(self.current(), current)
        self.writer.assert_not_called()


    async def install_failed_selection(self):
        from imports.review import (
            SelectionVerificationFailure,
            SelectionVerificationResult,
        )

        await self.click("review_pick_1_0")

        failure = SelectionVerificationFailure(
            item_index=1,
            reason="Synthetic persistent identity failure.",
        )

        self.verify.return_value = SelectionVerificationResult(
            verified=(),
            failures=(failure,),
        )

        await self.click("review_recalculate")

        self.assertEqual(
            self.current().review_failures,
            (failure,),
        )

        return failure

    async def test_failure_details_survive_review_navigation(self):
        failure = await self.install_failed_selection()

        await self.click("review_resume")

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertIsNone(current.reviewed_preview)
        self.assertEqual(current.review_failures, (failure,))

        self.assertIn(
            "Failed identity selections: 1",
            self.query.edit_message_text.await_args.args[0],
        )

        await self.click("review_page_i_0")

        self.assertIn(
            "[Failed]",
            self.query.edit_message_text.await_args.args[0],
        )

        await self.click("review_item_i_0_0")

        text = self.query.edit_message_text.await_args.args[0]

        self.assertIn("Identity verification failed:", text)
        self.assertIn(failure.reason, text)

        self.assertEqual(
            self.current().review_failures,
            (failure,),
        )

        self.assertLessEqual(
            len(text.encode("utf-16-le")) // 2,
            4096,
        )

    async def test_clearing_failed_decision_removes_failure_details(self):
        await self.install_failed_selection()
        await self.click("review_resume")
        await self.click("review_clear_1")

        self.assertEqual(self.current().review_failures, ())
        self.assertEqual(self.current().review_decisions, ())

        self.assertNotIn(
            "Identity verification failed:",
            self.query.edit_message_text.await_args.args[0],
        )

    async def test_skipping_failed_decision_removes_failure_details(self):
        await self.install_failed_selection()
        await self.click("review_resume")
        await self.click("review_skip_1")

        self.assertEqual(self.current().review_failures, ())

        self.assertEqual(
            self.current().review_decisions,
            (ReviewDecision(1),),
        )

    async def test_reset_removes_all_failure_details(self):
        await self.install_failed_selection()
        await self.click("review_resume")
        await self.click("review_reset")

        self.assertEqual(self.current().review_failures, ())
        self.assertEqual(self.current().review_decisions, ())

    async def test_service_outage_retains_previous_failure_details(self):
        from tmdb import TmdbError

        failure = await self.install_failed_selection()

        await self.click("review_resume")

        self.verify.side_effect = TmdbError(
            "Synthetic outage.",
            status_code=503,
        )

        await self.click("review_recalculate")

        self.assertEqual(self.current().state, "reviewing")
        self.assertEqual(
            self.current().review_failures,
            (failure,),
        )

        self.assertIsNone(self.current().reviewed_preview)

    async def test_recalculation_replaces_previous_failure_details(self):
        from imports.review import (
            SelectionVerificationFailure,
            SelectionVerificationResult,
        )

        await self.install_failed_selection()
        await self.click("review_resume")

        fresh = SelectionVerificationFailure(
            item_index=1,
            reason="Fresh verification failure.",
        )

        self.verify.return_value = SelectionVerificationResult(
            verified=(),
            failures=(fresh,),
        )

        await self.click("review_recalculate")

        self.assertEqual(
            self.current().review_failures,
            (fresh,),
        )

        self.assertEqual(
            self.current().reviewed_preview.verification_failures,
            (fresh,),
        )

    async def test_unrelated_decision_preserves_failure_details(self):
        failure = await self.install_failed_selection()
        await self.click("review_resume")
        await self.click("review_skip_2")

        self.assertEqual(
            self.current().review_failures,
            (failure,),
        )

    async def test_revocation_during_verification_blocks_snapshot(self):
        self.access.side_effect = [
            "allowed", "allowed", "denied",
        ]

        await self.click("review_recalculate")

        self.assertIsNone(self.current())
        self.snapshot.assert_not_called()

    async def test_failed_delivery_never_arms_result(self):
        self.query.edit_message_text.side_effect = (
            RuntimeError("Synthetic delivery failure.")
        )

        await self.click("review_recalculate")

        self.assertIsNone(self.current())

    async def test_unreserved_reviewed_approval_cannot_write(self):
        await self.click("review_recalculate")

        current = self.current()

        await self.click("apply_reviewed")

        self.assertIs(self.current(), current)

    async def test_cancel_recalculated_result(self):
        await self.click("review_recalculate")
        await self.click("cancel")

        self.assertIsNone(self.current())



class LargeVerificationFailureTests(unittest.TestCase):
    FAILURE_COUNT = 799

    @classmethod
    def setUpClass(cls):
        from imports.review import (
            SelectionVerificationFailure,
            SelectionVerificationResult,
        )

        records = []

        for index in range(cls.FAILURE_COUNT):
            title = f"Synthetic Film {index:04d}"

            item = replace(
                unresolved(
                    media_type="movie",
                    title=title,
                ),
                status="needs_review",
                method="title_year",
                candidates=(
                    ResolutionCandidate(
                        media_type="movie",
                        tmdb_id=10000 + index,
                        title=title,
                        year="2020",
                    ),
                ),
            )

            records.append(item)

        records.append(
            resolved(
                "movie",
                100,
                "Independent Verified Film",
                rating=8.0,
            )
        )

        cls.snapshot = replace(
            empty_snapshot(),
            user_id=20,
        )

        cls.selective = build_selective_import_preview(
            resolution(*records),
            cls.snapshot,
        )

        cls.preview = cls.selective.full
        cls.token = "a" * 32

        cls.decisions = tuple(
            ReviewDecision(index, 0)
            for index in range(cls.FAILURE_COUNT)
        )

        cls.failures = tuple(
            SelectionVerificationFailure(
                item_index=index,
                reason=(
                    f"Failure-{index:04d}: "
                    + "🎬" * 200
                    + chr(10)
                    + chr(0)
                    + "Synthetic verification failure."
                ),
            )
            for index in range(cls.FAILURE_COUNT)
        )

        cls.result = recalculate_reviewed_import(
            cls.preview,
            cls.decisions,
            cls.snapshot,
            selective=cls.selective,
            verified_selections=SelectionVerificationResult(
                verified=(),
                failures=cls.failures,
            ),
        )

    def assert_telegram_limits(self, text, keyboard):
        self.assertLessEqual(
            len(text.encode("utf-16-le")) // 2,
            4096,
        )

        self.assertNotIn(chr(0), text)

        for callback in actions(keyboard):
            self.assertLessEqual(
                len(callback.encode("utf-8")),
                64,
            )

    def render(self, action):
        text, keyboard = render_review(
            self.preview,
            action,
            self.token,
            selective=self.selective,
            decisions=self.decisions,
            failures=self.failures,
        )

        self.assert_telegram_limits(text, keyboard)

        self.assertFalse(any(
            "|apply" in callback
            for callback in actions(keyboard)
        ))

        return text, keyboard

    def test_large_failure_inventory_exact_accounting(self):
        self.assertEqual(
            len(self.result.verification_failures),
            self.FAILURE_COUNT,
        )

        self.assertEqual(
            self.result.remaining_review,
            tuple(range(self.FAILURE_COUNT)),
        )

        self.assertEqual(
            self.result.explicitly_skipped,
            (),
        )

        self.assertEqual(
            self.result.verified_selections,
            (),
        )

        self.assertEqual(
            self.result.eligible.raw_record_count,
            1,
        )

        self.assertEqual(
            self.result.excluded_raw_record_count,
            self.FAILURE_COUNT,
        )

        self.assertEqual(
            self.result.eligible.review_count,
            0,
        )

        self.assertEqual(
            tuple(
                item.tmdb_id
                for item in self.result.eligible.items
            ),
            (100,),
        )

    def test_large_failure_home_and_result_fit_telegram_limits(self):
        text, _ = self.render("review")

        self.assertIn(
            f"Failed identity selections: {self.FAILURE_COUNT}",
            text,
        )

        text, keyboard = render_review_result(
            self.result,
            self.token,
        )

        self.assert_telegram_limits(text, keyboard)

        self.assertIn(
            f"Failed selections: {self.FAILURE_COUNT}",
            text,
        )

        self.assertIn(
            f"{self.FAILURE_COUNT - 5} additional failed selections",
            text,
        )

        self.assertIn(
            f"imp|review_resume|{self.token}",
            actions(keyboard),
        )

        self.assertIn(
            f"imp|apply_reviewed|{self.token}",
            actions(keyboard),
        )

    def test_all_failed_records_reachable_through_pagination(self):
        from handlers.import_review import PAGE_SIZE

        pages = (
            self.FAILURE_COUNT + PAGE_SIZE - 1
        ) // PAGE_SIZE

        discovered = set()

        for page in range(pages):
            text, keyboard = self.render(
                f"review_page_i_{page}"
            )

            expected_count = min(
                PAGE_SIZE,
                self.FAILURE_COUNT - page * PAGE_SIZE,
            )

            self.assertEqual(
                text.count("[Failed]"),
                expected_count,
            )

            for callback in actions(keyboard):
                action = callback.split("|")[1]

                if action.startswith("review_item_i_"):
                    parts = action.split("_")
                    index = int(parts[3])

                    discovered.add(index)

            if page + 1 < pages:
                self.assertIn(
                    f"imp|review_page_i_{page + 1}|{self.token}",
                    actions(keyboard),
                )

        self.assertEqual(
            discovered,
            set(range(self.FAILURE_COUNT)),
        )

        print(
            f"PASS: All {len(discovered)} failed records "
            f"reachable across {pages} pages."
        )

    def test_every_failed_record_has_its_own_safe_detail(self):
        maximum_units = 0
        maximum_callback_bytes = 0

        for index in range(self.FAILURE_COUNT):
            text, keyboard = self.render(
                f"review_item_i_{index}_0"
            )

            self.assertIn(
                "Identity verification failed:",
                text,
            )

            self.assertIn(
                f"Failure-{index:04d}:",
                text,
            )

            self.assertIn(
                f"imp|review_clear_{index}|{self.token}",
                actions(keyboard),
            )

            self.assertIn(
                f"imp|review_skip_{index}|{self.token}",
                actions(keyboard),
            )

            maximum_units = max(
                maximum_units,
                len(text.encode("utf-16-le")) // 2,
            )

            maximum_callback_bytes = max(
                maximum_callback_bytes,
                max(
                    len(callback.encode("utf-8"))
                    for callback in actions(keyboard)
                ),
            )

        print(
            f"PASS: {self.FAILURE_COUNT} individual "
            "failure detail screens verified."
        )

        print(
            f"Maximum detail size: {maximum_units} "
            "UTF-16 units."
        )

        print(
            f"Maximum callback size: "
            f"{maximum_callback_bytes} bytes."
        )


if __name__ == "__main__":
    unittest.main()
