"""Isolated canonical authorization and execution integration tests."""

from __future__ import annotations

import sqlite3
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

from handlers import imports as workflow

from imports.db_preview import load_existing_user_snapshot
from imports.review import (
    ReviewDecision,
    recalculate_reviewed_import,
)
from imports.selective import build_selective_import_preview

from tests import test_import_review_apply as review_apply_fixture
from tests.test_import_selective import (
    resolution,
    resolved,
)


class CanonicalExecutionTests(review_apply_fixture.ReviewedImportApplyTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()

        # Supply the application dependency required by
        # real reviewed recalculation. Remote calls are
        # forbidden for these synthetic scenarios.
        from types import SimpleNamespace

        self.isolated_tmdb = SimpleNamespace(
            lookup_result=AsyncMock(
                side_effect=AssertionError(
                    "Unexpected remote TMDB lookup."
                )
            ),
            find_by_imdb=AsyncMock(
                side_effect=AssertionError(
                    "Unexpected remote IMDb lookup."
                )
            ),
            find_by_tvdb=AsyncMock(
                side_effect=AssertionError(
                    "Unexpected remote TVDB lookup."
                )
            ),
        )

        assert "tmdb" not in self.application.bot_data

        self.application.bot_data["tmdb"] = (
            self.isolated_tmdb
        )

        self.addCleanup(
            self.isolated_tmdb.lookup_result.assert_not_called
        )

        self.addCleanup(
            self.isolated_tmdb.find_by_imdb.assert_not_called
        )

        self.addCleanup(
            self.isolated_tmdb.find_by_tvdb.assert_not_called
        )

        self.assertEqual(
            self.db.resolve().parent,
            self.root.resolve(),
        )

        self.assertEqual(
            self.db.name,
            "synthetic.db",
        )

        self.assertEqual(
            Path(self.config.database_path).resolve(),
            self.db.resolve(),
        )

        self.assertTrue(
            self.db.is_relative_to(self.root)
        )

        self.source = resolution(
            resolved(
                "tv", 200, "Series A",
                imdb_id="tt1000001",
                status="completed",
                rating=9.0,
            ),
            resolved(
                "tv", 201, "Series B",
                imdb_id="tt1000001",
                simkl_id=500,
                status="completed",
                rating=7.0,
            ),
            resolved(
                "episode", 201, "Series B",
                simkl_id=500,
                season=1,
                episode=1,
            ),
            resolved(
                "movie", 100, "Verified Film",
                rating=8.0,
            ),
        )

        self.snapshot = load_existing_user_snapshot(
            self.db, 20
        )

        self.selective = build_selective_import_preview(
            self.source,
            self.snapshot,
        )

        self.assertEqual(
            self.selective.full.review_count, 3
        )

        self.assertEqual(
            self.selective.dependency_excluded_count, 0
        )

        self.assertEqual(
            self.selective.excluded_raw_record_count, 3
        )

        self.assertEqual(
            self.selective.eligible.raw_record_count, 1
        )

        for item in self.selective.excluded:
            self.assertTrue(item.needs_review)
            self.assertFalse(item.has_changes)

            self.assertIn(
                "canonical_identity_conflict",
                {notice.code for notice in item.notices},
            )

        self.reviewed = recalculate_reviewed_import(
            self.selective.full,
            (),
            self.snapshot,
            selective=self.selective,
            verified_selections={},
        )

        self.assertEqual(
            self.reviewed.remaining_review, (0, 1, 2)
        )

        self.assertEqual(
            self.reviewed.excluded_indexes, (0, 1, 2)
        )

        self.set_pending(
            replace(
                self.pending,
                state="ready",
                preview=self.selective.full,
                review_selective=self.selective,
                review_decisions=(),
                reviewed_preview=None,
            )
        )

    def assert_database_untouched(self):
        self.writer.assert_not_called()
        self.assert_no_import()

        for table in (
            "media",
            "ratings",
            "episode_progress",
            "import_title_changes",
        ):
            self.assertEqual(
                self.rows(f"SELECT COUNT(*) FROM {table}"),
                [(0,)],
            )

    def assert_safe_import(self):
        self.writer.assert_called_once()

        approved = self.writer.call_args.args[0]

        self.assertEqual(approved.review_count, 0)
        self.assertEqual(approved.raw_record_count, 1)

        self.assertEqual(
            tuple(item.tmdb_id for item in approved.items),
            (100,),
        )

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
            self.rows(
                "SELECT user_id, tmdb_id FROM user_media_state"
            ),
            [(20, 100)],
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
            [(1,)],
        )

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

        self.assertIsNone(self.current())

    async def prepare_canonical_review(self):
        await self.click("review")

        reviewing = self.current()

        self.assertIsNotNone(reviewing)
        self.assertEqual(reviewing.state, "reviewing")

        await self.click(
            "review_recalculate",
            token=reviewing.token,
        )

        result = self.current()

        self.assertIsNotNone(result)
        self.assertEqual(result.state, "review_result")
        self.assertNotEqual(result.token, reviewing.token)

        self.assertEqual(
            result.reviewed_preview.excluded_indexes,
            (0, 1, 2),
        )

        self.assertEqual(
            result.reviewed_preview.eligible.raw_record_count,
            1,
        )

        self.assert_database_untouched()

        return reviewing, result

    async def test_canonical_full_import_is_rejected(self):
        await self.click("apply")

        self.assert_database_untouched()

    async def test_canonical_selective_confirmation_isolated(self):
        old_token = self.pending.token

        await self.click("apply_verified")

        self.assert_database_untouched()

        await self.click("prepare_verified")

        current = self.current()

        self.assertIsNotNone(current)
        self.assertEqual(current.state, "verified_ready")
        self.assertNotEqual(current.token, old_token)

        self.assertEqual(
            tuple(item.tmdb_id for item in current.preview.items),
            (100,),
        )

        self.assert_database_untouched()

        await self.click(
            "apply_verified",
            token=old_token,
        )

        self.assert_database_untouched()

        await self.click(
            "apply",
            token=current.token,
        )

        self.assert_database_untouched()

        await self.click(
            "apply_reviewed",
            token=current.token,
        )

        self.assert_database_untouched()

        await self.click(
            "apply_verified",
            token=current.token,
        )

        self.assert_safe_import()

        await self.click(
            "apply_verified",
            token=current.token,
        )

        self.assert_safe_import()

    async def test_canonical_reviewed_confirmation_isolated(self):
        old_token = self.pending.token

        reviewing, result = await self.prepare_canonical_review()

        for token in (old_token, reviewing.token):
            await self.click(
                "apply_reviewed",
                token=token,
            )

            self.assert_database_untouched()

        for action in ("apply", "apply_verified"):
            await self.click(
                action,
                token=result.token,
            )

            self.assert_database_untouched()

        await self.click(
            "apply_reviewed",
            token=result.token,
        )

        self.assertIs(
            self.writer.call_args.args[0],
            result.reviewed_preview.eligible,
        )

        self.assert_safe_import()

        await self.click(
            "apply_reviewed",
            token=result.token,
        )

        self.assert_safe_import()

    async def test_canonical_review_resume_invalidates_approval(self):
        _, result = await self.prepare_canonical_review()

        await self.click(
            "review_resume",
            token=result.token,
        )

        current = self.current()

        self.assertEqual(current.state, "reviewing")
        self.assertIsNone(current.reviewed_preview)
        self.assertNotEqual(current.token, result.token)

        await self.click(
            "apply_reviewed",
            token=result.token,
        )

        self.assert_database_untouched()

        await self.click(
            "apply_reviewed",
            token=current.token,
        )

        self.assert_database_untouched()

    async def test_canonical_skip_cannot_release_dependencies(self):
        await self.click("review")

        reviewing = self.current()

        await self.click(
            "review_skip_0",
            token=reviewing.token,
        )

        skipped = self.current()

        self.assertEqual(
            skipped.review_decisions,
            (ReviewDecision(0),),
        )

        await self.click(
            "review_recalculate",
            token=skipped.token,
        )

        result = self.current()

        self.assertEqual(result.state, "review_result")

        self.assertEqual(
            result.reviewed_preview.explicitly_skipped,
            (0,),
        )

        self.assertEqual(
            result.reviewed_preview.remaining_review,
            (1, 2),
        )

        self.assertEqual(
            result.reviewed_preview.excluded_indexes,
            (0, 1, 2),
        )

        self.assert_database_untouched()

        await self.click(
            "apply_reviewed",
            token=result.token,
        )

        self.assert_safe_import()

    async def test_canonical_cross_user_approval_rejected(self):
        _, result = await self.prepare_canonical_review()

        self.update.effective_user.id = 99
        self.update.effective_chat.id = 99

        try:
            await self.click(
                "apply_reviewed",
                token=result.token,
            )

            self.assert_database_untouched()

        finally:
            self.update.effective_user.id = 20
            self.update.effective_chat.id = 20

        await self.click(
            "apply_reviewed",
            token=result.token,
        )

        self.assert_safe_import()



def load_tests(loader, standard_tests, pattern):
    """Discover only the six canonical integration regressions."""

    names = sorted(
        name
        for name in CanonicalExecutionTests.__dict__
        if name.startswith("test_canonical_")
    )

    if len(names) != 6:
        raise AssertionError(
            "Unexpected canonical execution test inventory."
        )

    return unittest.TestSuite(
        CanonicalExecutionTests(name)
        for name in names
    )


if __name__ == "__main__":
    unittest.main()
