from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from time import monotonic
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from telegram.constants import ChatType

from handlers import imports as workflow
from handlers.import_access import ImportOrigin
from handlers.import_tasks import (
    IMPORT_TASK_MANAGER_KEY,
    ImportTaskManager,
    dispatch_callback,
)
from handlers.import_review import render_review_result
from imports.db_apply import apply_database_import
from imports.db_preview import load_existing_user_snapshot
from imports.review import (
    bulk_skip_review_records,
    recalculate_reviewed_import,
)
from imports.selective import build_selective_import_preview

from tests.test_import_db_apply import create_database
from tests.test_import_selective import (
    resolution,
    resolved,
    unresolved,
)


class ReviewedImportApplyTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        self.db = self.root / "synthetic.db"

        create_database(self.db)

        self.source = resolution(
            resolved("movie", 100, "Verified Film", rating=8.0),
            resolved(
                "tv", 200, "Excluded Series",
                status="dropped",
            ),
            resolved(
                "episode", 200, "Excluded Series",
                season=1,
                episode=1,
            ),
            unresolved(
                media_type="movie",
                title="Missing Film",
            ),
        )

        snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        self.selective = build_selective_import_preview(
            self.source,
            snapshot,
        )

        decisions = bulk_skip_review_records(
            self.selective.full,
            (),
            selective=self.selective,
        )

        self.reviewed = recalculate_reviewed_import(
            self.selective.full,
            decisions,
            snapshot,
            selective=self.selective,
            verified_selections={},
        )

        self.pending = workflow.PendingImport(
            token="a" * 32,
            user_id=20,
            user_name="Synthetic Member",
            chat_id=20,
            state="review_result",
            preview=self.selective.full,
            origin=ImportOrigin(20, -100123),
            expires_at=monotonic() + 3600,
            review_selective=self.selective,
            review_decisions=decisions,
            reviewed_preview=self.reviewed,
        )

        self.manager = ImportTaskManager()
        self.tasks = []

        def create_task(coroutine, **kwargs):
            task = asyncio.create_task(coroutine)
            self.tasks.append(task)
            return task

        self.application = NS(
            running=True,
            bot_data={
                IMPORT_TASK_MANAGER_KEY: self.manager,
            },
            create_task=create_task,
        )

        self.context = NS(
            application=self.application,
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

        self.config = NS(
            database_path=self.db,
            owner_user_ids={1},
        )

        self.access = AsyncMock(return_value="allowed")

        for patcher in (
            patch.object(
                workflow,
                "_session_import_allowed",
                new=self.access,
            ),
            patch.object(
                workflow,
                "settings",
                return_value=self.config,
            ),
            patch(
                "handlers.import_tasks.settings",
                return_value=self.config,
            ),
            patch.object(
                workflow,
                "apply_database_import",
                wraps=apply_database_import,
            ),
        ):
            value = patcher.start()
            self.addCleanup(patcher.stop)

        self.writer = workflow.apply_database_import

    async def asyncTearDown(self):
        await self.manager.drain()

    def current(self):
        return self.context.user_data.get(
            workflow.IMPORT_SESSION_KEY
        )

    async def click(
        self,
        action,
        token=None,
        *,
        supervised=True,
    ):
        if token is None:
            token = self.pending.token

        self.query.data = f"imp|{action}|{token}"

        if supervised:
            await dispatch_callback(
                self.update,
                self.context,
                workflow.import_callback_router,
            )

            if self.tasks:
                await asyncio.gather(*self.tasks)
                self.tasks.clear()
                await asyncio.sleep(0)

        else:
            await workflow.import_callback_router(
                self.update,
                self.context,
            )

    def rows(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    def assert_no_import(self):
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(0,)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM user_media_state"),
            [(0,)],
        )

    async def test_reviewed_approval_writes_only_eligible_subset(self):
        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        approved = self.writer.call_args.args[0]

        self.assertIs(approved, self.reviewed.eligible)

        self.assertEqual(
            self.rows(
                "SELECT tmdb_id FROM media ORDER BY tmdb_id"
            ),
            [(100,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating FROM ratings"
            ),
            [(20, 8)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM episode_progress"),
            [(0,)],
        )

        self.assertIsNone(self.current())

    async def test_reviewed_import_creates_journal_and_backup(self):
        await self.click("apply_reviewed")

        self.assertEqual(
            self.rows(
                "SELECT user_id, origin_group_id "
                "FROM import_batches"
            ),
            [(20, -100123)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM import_title_changes"
            ),
            [(1,)],
        )

        backups = list(self.root.rglob("preimport-*.db"))

        self.assertEqual(len(backups), 1)

        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(
                backup.execute(
                    "PRAGMA integrity_check"
                ).fetchone(),
                ("ok",),
            )

            self.assertEqual(
                backup.execute(
                    "SELECT COUNT(*) FROM user_media_state"
                ).fetchone(),
                (0,),
            )

    async def test_reviewed_approval_cannot_be_replayed(self):
        await self.click("apply_reviewed")
        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

    async def test_ordinary_and_verified_actions_are_rejected(self):
        for action in (
            "apply",
            "apply_verified",
            "prepare_verified",
        ):
            await self.click(action)

        self.writer.assert_not_called()
        self.assert_no_import()
        self.assertIs(self.current(), self.pending)

    async def test_wrong_confirmation_token_rejected(self):
        await self.click(
            "apply_reviewed", token="wrong"
        )

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_wrong_user_rejected(self):
        self.update.effective_user.id = 99
        self.update.effective_chat.id = 99

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_unreserved_member_cannot_apply(self):
        await self.click(
            "apply_reviewed",
            supervised=False,
        )

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_unreserved_owner_cannot_apply(self):
        self.config.owner_user_ids = {20}

        self.pending = replace(
            self.pending,
            origin=None,
            expires_at=None,
        )

        self.context.user_data[
            workflow.IMPORT_SESSION_KEY
        ] = self.pending

        await self.click(
            "apply_reviewed",
            supervised=False,
        )

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_revocation_before_writer_prevents_import(self):
        self.access.side_effect = [
            "allowed",
            "denied",
        ]

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_shutdown_rejects_reviewed_writer(self):
        self.manager.close()

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()
        self.assertIs(self.current(), self.pending)

    async def test_cancel_does_not_write(self):
        await self.click("cancel")

        self.writer.assert_not_called()
        self.assert_no_import()
        self.assertIsNone(self.current())

    async def test_empty_reviewed_subset_has_no_approval_button(self):
        result = replace(
            self.reviewed,
            eligible=replace(
                self.reviewed.eligible,
                raw_record_count=0,
                items=(),
            ),
        )

        text, keyboard = render_review_result(
            result, self.pending.token
        )

        callbacks = {
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        }

        self.assertNotIn(
            f"imp|apply_reviewed|{self.pending.token}",
            callbacks,
        )

        self.assertIn(
            "No eligible changes remain",
            text,
        )




    def set_pending(self, pending):
        self.pending = pending

        self.context.user_data[
            workflow.IMPORT_SESSION_KEY
        ] = pending

    async def test_complete_reviewed_import_and_undo(self):
        before = load_existing_user_snapshot(
            self.db, 20
        )

        await self.click("apply_reviewed")

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        batch_id = self.rows(
            "SELECT batch_id FROM import_batches"
        )[0][0]

        self.set_pending(
            replace(
                self.pending,
                token="b" * 32,
                state="awaiting_upload",
                preview=None,
                review_selective=None,
                review_decisions=(),
                reviewed_preview=None,
            )
        )

        await self.click("history")

        self.assertEqual(
            self.current().state, "undo_history"
        )

        await self.click(
            f"undo_{batch_id}",
            token=self.current().token,
        )

        self.assertEqual(
            self.current().state, "undo_ready"
        )

        await self.click(
            "undo_apply",
            token=self.current().token,
        )

        self.assertIsNone(self.current())

        after = load_existing_user_snapshot(
            self.db, 20
        )

        self.assertEqual(after.states, before.states)
        self.assertEqual(after.ratings, before.ratings)
        self.assertEqual(after.episodes, before.episodes)

        # Shared catalog entries are deliberately retained.

        self.assertEqual(
            self.rows("SELECT tmdb_id FROM media"),
            [(100,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM import_batches "
                "WHERE undone_at IS NOT NULL"
            ),
            [(1,)],
        )

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"),
            [],
        )

    async def test_repeat_reviewed_import_is_idempotent(self):
        await self.click("apply_reviewed")

        before = load_existing_user_snapshot(
            self.db, 20
        )

        snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        selective = build_selective_import_preview(
            self.source, snapshot
        )

        decisions = bulk_skip_review_records(
            selective.full,
            (),
            selective=selective,
        )

        reviewed = recalculate_reviewed_import(
            selective.full,
            decisions,
            snapshot,
            selective=selective,
            verified_selections={},
        )

        self.assertFalse(reviewed.has_changes)

        self.set_pending(
            replace(
                self.pending,
                token="b" * 32,
                preview=selective.full,
                review_selective=selective,
                review_decisions=decisions,
                reviewed_preview=reviewed,
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            load_existing_user_snapshot(self.db, 20),
            before,
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assertEqual(
            len(list(self.root.rglob("preimport-*.db"))),
            1,
        )

    async def test_stale_reviewed_preview_preserves_manual_rating(self):
        # A separate legitimate write changes the state after
        # the reviewed confirmation was produced.

        snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        manual = build_selective_import_preview(
            resolution(
                resolved(
                    "movie", 100, "Verified Film",
                    rating=5.0,
                ),
            ),
            snapshot,
        ).eligible

        apply_database_import(
            manual,
            database_path=self.db,
            backup_path=self.root / "prior-change.db",
            user_name="Synthetic Member",
            chat_id=20,
        )

        before = load_existing_user_snapshot(
            self.db, 20
        )

        await self.click("apply_reviewed")

        self.assertEqual(
            load_existing_user_snapshot(self.db, 20),
            before,
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating FROM ratings"
            ),
            [(20, 5)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assertIsNone(self.current())

        self.assertIn(
            "database changed",
            self.query.edit_message_text.await_args.args[0],
        )

    async def test_concurrent_reviewed_confirmations_write_once(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def acknowledgement(*args, **kwargs):
            if args and args[0] == "Applying approved import…":
                entered.set()
                await release.wait()

        self.query.answer.side_effect = acknowledgement

        self.query.data = (
            f"imp|apply_reviewed|{self.pending.token}"
        )

        await dispatch_callback(
            self.update,
            self.context,
            workflow.import_callback_router,
        )

        try:
            await asyncio.wait_for(
                entered.wait(), timeout=5
            )

            self.assertEqual(
                self.manager.writer_count, 1
            )

            await dispatch_callback(
                self.update,
                self.context,
                workflow.import_callback_router,
            )

            self.assertEqual(
                self.manager.writer_count, 1
            )

            self.writer.assert_not_called()

        finally:
            release.set()

            if self.tasks:
                await asyncio.gather(*self.tasks)
                self.tasks.clear()
                await asyncio.sleep(0)

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

    async def test_other_user_personal_state_survives_reviewed_import(self):
        snapshot = load_existing_user_snapshot(
            self.db, 99
        )

        other = build_selective_import_preview(
            resolution(
                resolved(
                    "movie", 100, "Verified Film",
                    rating=4.0,
                ),
            ),
            snapshot,
        ).eligible

        apply_database_import(
            other,
            database_path=self.db,
            backup_path=self.root / "other-user.db",
            user_name="Other Synthetic Member",
            chat_id=99,
        )

        other_before = load_existing_user_snapshot(
            self.db, 99
        )

        # Recalculate because the shared catalog now exists.

        snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        selective = build_selective_import_preview(
            self.source, snapshot
        )

        decisions = bulk_skip_review_records(
            selective.full,
            (),
            selective=selective,
        )

        reviewed = recalculate_reviewed_import(
            selective.full,
            decisions,
            snapshot,
            selective=selective,
            verified_selections={},
        )

        self.set_pending(
            replace(
                self.pending,
                token="b" * 32,
                preview=selective.full,
                review_selective=selective,
                review_decisions=decisions,
                reviewed_preview=reviewed,
            )
        )

        await self.click("apply_reviewed")

        self.assertEqual(
            load_existing_user_snapshot(self.db, 99),
            other_before,
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating FROM ratings "
                "ORDER BY user_id"
            ),
            [(20, 8), (99, 4)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM media"),
            [(1,)],
        )

    async def test_supervised_owner_can_apply_reviewed_import(self):
        self.config.owner_user_ids = {20}

        self.set_pending(
            replace(
                self.pending,
                origin=None,
                expires_at=None,
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows(
                "SELECT user_id, origin_group_id "
                "FROM import_batches"
            ),
            [(20, None)],
        )

        self.assertIsNone(self.current())




    async def test_return_to_review_invalidates_approval(self):
        old_token = self.pending.token

        await self.click("review_resume")

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertIsNone(current.reviewed_preview)
        self.assertNotEqual(current.token, old_token)

        await self.click(
            "apply_reviewed",
            token=old_token,
        )

        await self.click(
            "apply_reviewed",
            token=current.token,
        )

        self.writer.assert_not_called()
        self.assert_no_import()
        self.assertIs(self.current(), current)

    async def test_original_preview_cannot_authorize_reviewed_write(self):
        self.set_pending(
            replace(
                self.pending,
                state="ready",
                reviewed_preview=None,
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_missing_reviewed_result_is_rejected(self):
        self.set_pending(
            replace(
                self.pending,
                reviewed_preview=None,
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_mismatched_original_preview_is_rejected(self):
        self.set_pending(
            replace(
                self.pending,
                preview=replace(self.pending.preview),
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_cross_user_reviewed_subset_is_rejected(self):
        reviewed = replace(
            self.reviewed,
            eligible=replace(
                self.reviewed.eligible,
                user_id=99,
            ),
        )

        self.set_pending(
            replace(
                self.pending,
                reviewed_preview=reviewed,
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_cross_source_reviewed_subset_is_rejected(self):
        reviewed = replace(
            self.reviewed,
            eligible=replace(
                self.reviewed.eligible,
                source="different-source",
            ),
        )

        self.set_pending(
            replace(
                self.pending,
                reviewed_preview=reviewed,
            )
        )

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_group_cannot_approve_reviewed_import(self):
        self.update.effective_chat.type = ChatType.SUPERGROUP

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_malformed_reviewed_callbacks_are_rejected(self):
        for action in (
            "",
            "apply_reviewed_extra",
            "apply_reviewed|extra",
            "review_pick_-1_0",
            "review_skip_999999",
        ):
            with self.subTest(action=action):
                await self.click(action)

        self.writer.assert_not_called()
        self.assert_no_import()
        self.assertIs(self.current(), self.pending)

    async def test_competing_writer_preserves_reviewed_confirmation(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        other_pending = replace(
            self.pending,
            user_id=99,
            chat_id=99,
            token="c" * 32,
        )

        other_context = NS(
            application=self.application,
            user_data={
                workflow.IMPORT_SESSION_KEY: other_pending,
            },
        )

        async def hold_writer(update, context):
            entered.set()
            await release.wait()

        error = self.manager.submit(
            self.update,
            other_context,
            hold_writer,
            other_pending,
            writer=True,
        )

        self.assertIsNone(error)

        try:
            await asyncio.wait_for(
                entered.wait(),
                timeout=5,
            )

            self.query.data = (
                f"imp|apply_reviewed|{self.pending.token}"
            )

            await dispatch_callback(
                self.update,
                self.context,
                workflow.import_callback_router,
            )

            self.assertEqual(
                self.manager.writer_count, 1
            )

            self.assertIs(self.current(), self.pending)
            self.writer.assert_not_called()
            self.assert_no_import()

        finally:
            release.set()

            if self.tasks:
                await asyncio.gather(*self.tasks)
                self.tasks.clear()
                await asyncio.sleep(0)

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

    async def test_failed_acknowledgement_prevents_reviewed_write(self):
        async def fail_ack(*args, **kwargs):
            if args and args[0] == "Applying approved import…":
                raise RuntimeError("Synthetic acknowledgement failure")

        self.query.answer.side_effect = fail_ack

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()
        self.assertIsNone(self.current())



    async def prepare_mixed_review(
        self,
        *,
        expected_remaining=(1,),
        expected_dependencies=(2,),
        expected_eligible=(100, 900),
    ):
        from imports.resolve import ResolutionCandidate
        from imports.review import ReviewDecision
        from tmdb import TmdbError

        good = replace(
            unresolved(
                media_type="movie",
                title="Selected Film",
                rating=7.0,
            ),
            status="needs_review",
            method="title_year",
            candidates=(
                ResolutionCandidate(
                    media_type="movie",
                    tmdb_id=900,
                    title="Selected Film",
                    year="2020",
                ),
            ),
        )

        bad = replace(
            unresolved(
                media_type="tv",
                title="Unavailable Series",
            ),
            status="needs_review",
            method="title_year",
            candidates=(
                ResolutionCandidate(
                    media_type="tv",
                    tmdb_id=200,
                    title="Unavailable Series",
                    year="2020",
                ),
            ),
        )

        self.source = resolution(
            good,
            bad,
            resolved(
                "episode",
                200,
                "Unavailable Series",
                season=1,
                episode=1,
            ),
            resolved(
                "movie",
                100,
                "Verified Film",
                rating=8.0,
            ),
        )

        snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        selective = build_selective_import_preview(
            self.source, snapshot
        )

        self.set_pending(
            replace(
                self.pending,
                token="a" * 32,
                state="reviewing",
                preview=selective.full,
                review_selective=selective,
                review_decisions=(
                    ReviewDecision(0, 0),
                    ReviewDecision(1, 0),
                ),
                reviewed_preview=None,
                review_failures=(),
            )
        )

        async def lookup(media_type, tmdb_id):
            if (media_type, tmdb_id) == ("movie", 900):
                return NS(
                    media_type="movie",
                    tmdb_id=900,
                    title="Selected Film",
                    original_title="Selected Film",
                    year="2020",
                )

            if (media_type, tmdb_id) == ("tv", 200):
                raise TmdbError(
                    "Synthetic missing identity.",
                    status_code=404,
                )

            raise AssertionError(
                f"Unexpected identity: {media_type}/{tmdb_id}"
            )

        fake = NS(
            lookup_result=AsyncMock(side_effect=lookup),
            find_by_imdb=AsyncMock(return_value=[]),
            find_by_tvdb=AsyncMock(return_value=[]),
        )

        before = load_existing_user_snapshot(self.db, 20)

        with patch.object(
            workflow, "tmdb", return_value=fake
        ):
            await self.click(
                "review_recalculate",
                token=self.current().token,
            )

        self.assertEqual(fake.lookup_result.await_count, 2)
        self.writer.assert_not_called()

        self.assertEqual(
            load_existing_user_snapshot(self.db, 20),
            before,
        )

        current = self.current()
        self.assertIsNotNone(current)
        self.assertEqual(current.state, "review_result")

        result = current.reviewed_preview

        self.assertEqual(result.verified_selections, (0,))
        self.assertEqual(
            result.remaining_review,
            expected_remaining,
        )
        self.assertEqual(
            result.dependency_excluded,
            expected_dependencies,
        )
        self.assertEqual(result.explicitly_skipped, ())
        self.assertEqual(
            result.excluded_indexes,
            tuple(sorted(
                set(expected_remaining)
                | set(expected_dependencies)
            )),
        )
        self.assertEqual(result.eligible.review_count, 0)

        self.assertEqual(
            {item.tmdb_id for item in result.eligible.items},
            set(expected_eligible),
        )

        self.assertEqual(
            result.eligible.raw_record_count
            + result.excluded_raw_record_count,
            result.original.raw_record_count,
        )

        self.assertEqual(
            len(result.verification_failures), 1
        )

        self.assertEqual(
            result.verification_failures[0].item_index,
            1,
        )

        self.assertIn(
            "no longer exists",
            result.verification_failures[0].reason,
        )

        self.set_pending(current)

        return result

    async def test_mixed_verification_imports_only_safe_subset(self):
        result = await self.prepare_mixed_review()

        self.assert_no_import()

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertIs(
            self.writer.call_args.args[0],
            result.eligible,
        )

        self.assertEqual(
            self.rows(
                "SELECT tmdb_id FROM media ORDER BY tmdb_id"
            ),
            [(100,), (900,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating "
                "FROM ratings ORDER BY rating"
            ),
            [(20, 7), (20, 8)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM episode_progress"),
            [(0,)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_title_changes"),
            [(2,)],
        )

        self.assertEqual(
            len(list(self.root.rglob("preimport-*.db"))),
            1,
        )

        self.assertIsNone(self.current())

    async def test_mixed_verification_cancel_never_writes(self):
        await self.prepare_mixed_review()

        await self.click("cancel")

        self.writer.assert_not_called()
        self.assert_no_import()

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM media"),
            [(0,)],
        )

        self.assertIsNone(self.current())

    async def test_mixed_verification_repeat_is_idempotent(self):
        await self.prepare_mixed_review()
        await self.click("apply_reviewed")

        before = load_existing_user_snapshot(self.db, 20)

        self.writer.reset_mock()

        repeated = await self.prepare_mixed_review()

        self.assertFalse(repeated.has_changes)

        await self.click("apply_reviewed")

        self.writer.assert_not_called()

        self.assertEqual(
            load_existing_user_snapshot(self.db, 20),
            before,
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assertEqual(
            len(list(self.root.rglob("preimport-*.db"))),
            1,
        )

    async def test_mixed_verification_import_can_be_undone(self):
        before = load_existing_user_snapshot(self.db, 20)

        await self.prepare_mixed_review()
        await self.click("apply_reviewed")

        batch_id = self.rows(
            "SELECT batch_id FROM import_batches"
        )[0][0]

        self.set_pending(
            replace(
                self.pending,
                token="b" * 32,
                state="awaiting_upload",
                preview=None,
                review_selective=None,
                review_decisions=(),
                reviewed_preview=None,
                review_failures=(),
            )
        )

        await self.click("history")

        self.assertEqual(
            self.current().state, "undo_history"
        )

        await self.click(
            f"undo_{batch_id}",
            token=self.current().token,
        )

        self.assertEqual(
            self.current().state, "undo_ready"
        )

        await self.click(
            "undo_apply",
            token=self.current().token,
        )

        after = load_existing_user_snapshot(self.db, 20)

        self.assertEqual(after.states, before.states)
        self.assertEqual(after.ratings, before.ratings)
        self.assertEqual(after.episodes, before.episodes)

        self.assertEqual(
            self.rows(
                "SELECT tmdb_id FROM media ORDER BY tmdb_id"
            ),
            [(100,), (900,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM import_batches "
                "WHERE undone_at IS NOT NULL"
            ),
            [(1,)],
        )

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"),
            [],
        )

        self.assertIsNone(self.current())



    def seed_personal_history(self, user_id, *items):
        snapshot = load_existing_user_snapshot(
            self.db, user_id
        )

        selective = build_selective_import_preview(
            resolution(*items),
            snapshot,
        )

        self.assertEqual(selective.full.review_count, 0)
        self.assertEqual(selective.excluded, ())

        preview = selective.eligible

        self.assertEqual(preview.review_count, 0)
        self.assertEqual(len(preview.items), len(items))
        self.assertTrue(any(
            item.has_changes for item in preview.items
        ))

        apply_database_import(
            preview,
            database_path=self.db,
            backup_path=(
                self.root / f"seed-user-{user_id}.db"
            ),
            user_name=f"Synthetic User {user_id}",
            chat_id=user_id,
        )

    async def test_mixed_verification_preserves_conflicting_rating(self):
        self.seed_personal_history(
            20,
            resolved(
                "movie", 900, "Selected Film",
                rating=5.0,
            ),
        )

        before = load_existing_user_snapshot(self.db, 20)

        result = await self.prepare_mixed_review(
            expected_remaining=(0, 1),
            expected_dependencies=(2,),
            expected_eligible=(100,),
        )

        self.assertEqual(result.verified_selections, (0,))
        self.assertIn(0, result.excluded_indexes)

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating "
                "FROM ratings ORDER BY rating"
            ),
            [(20, 5), (20, 8)],
        )

        after = load_existing_user_snapshot(self.db, 20)

        self.assertEqual(
            after.ratings[("movie", 900)],
            before.ratings[("movie", 900)],
        )

        self.assertEqual(
            after.states[("movie", 900)],
            before.states[("movie", 900)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM episode_progress"),
            [(0,)],
        )

        self.assertIsNone(self.current())

    async def test_mixed_verification_preserves_existing_episode_history(self):
        self.seed_personal_history(
            20,
            resolved(
                "tv", 200, "Unavailable Series",
                status="watching",
            ),
            resolved(
                "episode", 200, "Unavailable Series",
                season=1,
                episode=1,
            ),
        )

        before = load_existing_user_snapshot(self.db, 20)

        self.assertTrue(before.episodes)

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM episode_progress"),
            [(1,)],
        )

        await self.prepare_mixed_review()
        await self.click("apply_reviewed")

        after = load_existing_user_snapshot(self.db, 20)

        self.assertEqual(after.episodes, before.episodes)

        self.assertEqual(
            after.states[("tv", 200)],
            before.states[("tv", 200)],
        )

        self.assertEqual(
            self.rows(
                "SELECT tmdb_id FROM media ORDER BY tmdb_id"
            ),
            [(100,), (200,), (900,)],
        )

        self.assertIsNone(self.current())

    async def test_mixed_verification_preserves_other_user_state(self):
        self.seed_personal_history(
            99,
            resolved(
                "movie", 900, "Selected Film",
                rating=4.0,
            ),
            resolved(
                "tv", 200, "Unavailable Series",
                status="watching",
            ),
            resolved(
                "episode", 200, "Unavailable Series",
                season=1,
                episode=1,
            ),
        )

        before = load_existing_user_snapshot(self.db, 99)

        self.assertTrue(before.episodes)
        self.assertIn(("tv", 200), before.states)
        self.assertIn(("movie", 900), before.ratings)

        await self.prepare_mixed_review()
        await self.click("apply_reviewed")

        after = load_existing_user_snapshot(self.db, 99)

        self.assertEqual(after.states, before.states)
        self.assertEqual(after.ratings, before.ratings)
        self.assertEqual(after.episodes, before.episodes)

        personal = load_existing_user_snapshot(self.db, 20)

        self.assertNotIn(("tv", 200), personal.states)
        self.assertFalse(personal.episodes)

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating FROM ratings "
                "ORDER BY user_id, rating"
            ),
            [(20, 7), (20, 8), (99, 4)],
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"),
            [],
        )

        self.assertIsNone(self.current())

    async def test_mixed_verification_retains_existing_identical_rating(self):
        self.seed_personal_history(
            20,
            resolved(
                "movie", 900, "Selected Film",
                rating=7.0,
            ),
        )

        before = load_existing_user_snapshot(self.db, 20)

        result = await self.prepare_mixed_review()

        self.assertTrue(result.has_changes)

        await self.click("apply_reviewed")

        after = load_existing_user_snapshot(self.db, 20)

        self.assertEqual(
            after.ratings[("movie", 900)],
            before.ratings[("movie", 900)],
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, rating "
                "FROM ratings ORDER BY rating"
            ),
            [(20, 7), (20, 8)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM media"),
            [(2,)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM user_media_state"),
            [(2,)],
        )

        self.assertIsNone(self.current())



    async def prepare_external_pipeline(
        self,
        *,
        identifier="imdb",
        consistent=False,
        unique=False,
        unrelated=False,
        linked_episode=False,
    ):
        from imports.models import NormalizedImportRecord
        from imports.merge import build_import_plan
        from imports.parse import ParsedImport
        from imports.resolve import resolve_import_plan
        from imports.review import ReviewDecision

        claims = (
            {"imdb_id": "tt500"}
            if identifier == "imdb"
            else {"tvdb_id": 500}
        )

        records = [
            NormalizedImportRecord(
                source="simkl",
                media_type="tv",
                title="Show",
                year=2020,
                status="watching",
                **claims,
            )
        ]

        if unrelated:
            records.append(
                NormalizedImportRecord(
                    source="simkl",
                    media_type="movie",
                    title="Independent Film",
                    year=2020,
                    tmdb_id=100,
                    watched=True,
                    rating=8.0,
                )
            )

        if linked_episode:
            records.append(
                NormalizedImportRecord(
                    source="simkl",
                    media_type="episode",
                    title="Show",
                    year=2020,
                    tmdb_id=900,
                    season=1,
                    episode=1,
                    watched=True,
                    **claims,
                )
            )

        good = NS(
            media_type="tv",
            tmdb_id=900,
            title="Show",
            original_title="Show",
            year="2020",
        )

        second_title = (
            "Show" if consistent else "Different Show"
        )

        second_year = (
            "2020" if consistent else "1987"
        )

        second = NS(
            media_type="tv",
            tmdb_id=901,
            title=second_title,
            original_title=second_title,
            year=second_year,
        )

        film = NS(
            media_type="movie",
            tmdb_id=100,
            title="Independent Film",
            original_title="Independent Film",
            year="2020",
        )

        matches = (
            [second] if unique else [good, second]
        )

        async def lookup(media_type, tmdb_id):
            identities = {
                ("tv", 900): good,
                ("tv", 901): second,
                ("movie", 100): film,
            }

            return identities[(media_type, tmdb_id)]

        fake = NS(
            lookup_result=AsyncMock(side_effect=lookup),
            find_by_imdb=AsyncMock(
                return_value=(
                    matches if identifier == "imdb" else []
                )
            ),
            find_by_tvdb=AsyncMock(
                return_value=(
                    matches if identifier == "tvdb" else []
                )
            ),
            search_movie=AsyncMock(return_value=[]),
            search_tv=AsyncMock(return_value=[]),
            search_multi=AsyncMock(return_value=[]),
        )

        parsed = ParsedImport(
            source="simkl",
            records=tuple(records),
            source_files=("synthetic.json",),
        )

        plan = build_import_plan(parsed)

        self.source = await resolve_import_plan(
            plan, fake
        )

        snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        selective = build_selective_import_preview(
            self.source,
            snapshot,
        )

        parents = [
            index
            for index, item in enumerate(selective.full.items)
            if item.resolution.plan_item.proposed.media_type
                == "tv"
        ]

        self.assertEqual(len(parents), 1)

        parent_index = parents[0]
        parent = selective.full.items[parent_index]

        self.assertTrue(parent.needs_review)

        self.assertEqual(
            parent.resolution.status,
            "needs_review",
        )

        self.assertEqual(
            parent.resolution.method,
            f"{identifier}_id",
        )

        candidates = [
            index
            for index, candidate
            in enumerate(parent.resolution.candidates)
            if candidate.tmdb_id == 901
        ]

        self.assertEqual(len(candidates), 1)

        self.set_pending(
            replace(
                self.pending,
                state="reviewing",
                token="a" * 32,
                preview=selective.full,
                review_selective=selective,
                review_decisions=(),
                reviewed_preview=None,
                review_failures=(),
            )
        )

        await self.click(
            f"review_pick_{parent_index}_{candidates[0]}",
            token=self.current().token,
        )

        self.assertEqual(
            self.current().review_decisions,
            (
                ReviewDecision(
                    parent_index,
                    candidates[0],
                ),
            ),
        )

        self.assert_no_import()

        with patch.object(
            workflow,
            "tmdb",
            return_value=fake,
        ):
            await self.click(
                "review_recalculate",
                token=self.current().token,
            )

        current = self.current()

        self.assertIsNotNone(current)
        self.assertEqual(current.state, "review_result")

        result = current.reviewed_preview

        self.writer.assert_not_called()
        self.assert_no_import()

        self.assertEqual(
            load_existing_user_snapshot(self.db, 20),
            snapshot,
        )

        self.assertEqual(
            result.original.raw_record_count,
            len(records),
        )

        self.assertEqual(
            result.eligible.raw_record_count
            + result.excluded_raw_record_count,
            len(records),
        )

        if consistent:
            self.assertEqual(
                result.verified_selections,
                (parent_index,),
            )

            self.assertEqual(
                result.verification_failures,
                (),
            )

            self.assertNotIn(
                parent_index,
                result.excluded_indexes,
            )
        else:
            self.assertEqual(
                result.verified_selections,
                (),
            )

            self.assertIn(
                parent_index,
                result.remaining_review,
            )

            self.assertEqual(
                len(result.verification_failures),
                1,
            )

            failure = result.verification_failures[0]

            self.assertEqual(
                failure.item_index,
                parent_index,
            )

            self.assertIn(
                "conflicts with the supplied title or release year",
                failure.reason,
            )

            self.assertIn(
                "correct the export and re-upload",
                failure.reason,
            )

            self.assertEqual(
                current.review_failures,
                result.verification_failures,
            )

            self.assertEqual(
                result.explicitly_skipped,
                (),
            )

        self.set_pending(current)

        return result

    async def test_real_pipeline_rejects_conflicting_imdb_candidate(self):
        result = await self.prepare_external_pipeline()

        self.assertFalse(result.has_changes)
        self.assertEqual(result.eligible.items, ())

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM media"),
            [(0,)],
        )

    async def test_real_pipeline_accepts_consistent_imdb_candidate(self):
        result = await self.prepare_external_pipeline(
            consistent=True,
        )

        self.assertTrue(result.has_changes)

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows(
                "SELECT media_type, tmdb_id, "
                "viewing_status FROM user_media_state"
            ),
            [("tv", 901, "watching")],
        )

        self.assertEqual(
            self.rows(
                "SELECT tmdb_id, title, year FROM media"
            ),
            [(901, "Show", "2020")],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assertIsNone(self.current())

    async def test_real_pipeline_rejects_conflicting_tvdb_candidate(self):
        result = await self.prepare_external_pipeline(
            identifier="tvdb",
        )

        self.assertEqual(result.eligible.items, ())
        self.assertFalse(result.has_changes)

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_real_pipeline_rejects_unique_conflicting_candidate(self):
        result = await self.prepare_external_pipeline(
            unique=True,
        )

        self.assertEqual(result.eligible.items, ())
        self.assertFalse(result.has_changes)

        await self.click("apply_reviewed")

        self.writer.assert_not_called()
        self.assert_no_import()

    async def test_real_pipeline_imports_unrelated_verified_identity(self):
        result = await self.prepare_external_pipeline(
            unrelated=True,
        )

        self.assertTrue(result.has_changes)

        self.assertEqual(
            tuple(
                item.tmdb_id
                for item in result.eligible.items
            ),
            (100,),
        )

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows("SELECT tmdb_id FROM media"),
            [(100,)],
        )

        self.assertEqual(
            self.rows("SELECT user_id, rating FROM ratings"),
            [(20, 8)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_title_changes"),
            [(1,)],
        )

        self.assertIsNone(self.current())

    async def test_real_pipeline_conflict_blocks_linked_episode(self):
        result = await self.prepare_external_pipeline(
            unrelated=True,
            linked_episode=True,
        )

        self.assertEqual(
            len(result.dependency_excluded),
            1,
        )

        linked = result.original.items[
            result.dependency_excluded[0]
        ]

        self.assertEqual(
            linked.resolution.plan_item.proposed.media_type,
            "episode",
        )

        self.assertEqual(
            result.eligible.episode_add_count,
            0,
        )

        await self.click("apply_reviewed")

        self.writer.assert_called_once()

        self.assertEqual(
            self.rows("SELECT tmdb_id FROM media"),
            [(100,)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM episode_progress"),
            [(0,)],
        )

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"),
            [],
        )

        self.assertIsNone(self.current())


if __name__ == "__main__":
    unittest.main()
