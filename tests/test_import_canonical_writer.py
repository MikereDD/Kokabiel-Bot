"""Adversarial verification of canonical identity enforcement at apply."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from imports import db_apply
from imports.db_apply import (
    ImportPreviewRejectedError,
    ImportPreviewStaleError,
    apply_database_import,
)
from imports.db_preview import (
    build_database_preview,
    load_existing_user_snapshot,
)
from imports.selective import build_selective_import_preview
from imports.review import (
    ReviewDecision,
    recalculate_reviewed_import,
)

from tests.test_import_db_apply import create_database
from tests.test_import_selective import (
    resolution,
    resolved,
)


class CanonicalWriterBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="kokabiel-canonical-writer-"
        )

        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name).resolve()
        self.db = self.root / "synthetic.db"
        self.backup = self.root / "synthetic-backup.db"

        self.assertTrue(
            self.db.is_relative_to(self.root)
        )

        create_database(self.db)

        self.user_id = 20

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

    def snapshot(self):
        return load_existing_user_snapshot(
            self.db,
            self.user_id,
        )

    def full_preview(self):
        preview = build_database_preview(
            self.source,
            self.snapshot(),
        )

        self.assertEqual(preview.review_count, 3)

        for item in preview.items[:3]:
            self.assertTrue(item.needs_review)
            self.assertFalse(item.has_changes)

            self.assertIn(
                "canonical_identity_conflict",
                {notice.code for notice in item.notices},
            )

        return preview

    def database_dump(self):
        with closing(
            sqlite3.connect(
                f"{self.db.as_uri()}?mode=ro",
                uri=True,
            )
        ) as connection:
            return tuple(connection.iterdump())

    def rows(self, sql):
        with closing(
            sqlite3.connect(
                f"{self.db.as_uri()}?mode=ro",
                uri=True,
            )
        ) as connection:
            return connection.execute(sql).fetchall()

    def apply(self, approved, backup=None):
        destination = (
            self.backup if backup is None else backup
        )

        self.assertTrue(
            destination.resolve().is_relative_to(
                self.root
            )
        )

        return apply_database_import(
            approved,
            database_path=self.db,
            backup_path=destination,
            user_name="Synthetic User",
            chat_id=self.user_id,
        )

    def strip_review_notices(self, preview):
        forged = replace(
            preview,
            items=tuple(
                replace(
                    item,
                    notices=tuple(
                        notice
                        for notice in item.notices
                        if notice.severity != "review"
                    ),
                )
                for item in preview.items
            ),
        )

        self.assertEqual(forged.review_count, 0)

        self.assertEqual(
            tuple(
                item.resolution
                for item in forged.items
            ),
            tuple(
                item.resolution
                for item in preview.items
            ),
        )

        return forged

    def assert_rejected_without_mutation(
        self,
        preview,
        expected_exception,
        backup=None,
    ):
        destination = (
            self.backup if backup is None else backup
        )

        self.assertFalse(destination.exists())

        before_dump = self.database_dump()
        before_bytes = self.db.read_bytes()

        with (
            patch.object(
                db_apply,
                "_apply_item",
                wraps=db_apply._apply_item,
            ) as writer,
            patch.object(
                db_apply,
                "_create_verified_backup",
                wraps=db_apply._create_verified_backup,
            ) as backup_creator,
        ):
            with self.assertRaises(
                expected_exception
            ):
                self.apply(preview, destination)

            writer.assert_not_called()
            backup_creator.assert_not_called()

        self.assertEqual(
            self.database_dump(),
            before_dump,
        )

        self.assertEqual(
            self.db.read_bytes(),
            before_bytes,
        )

        self.assertFalse(destination.exists())

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

    def assert_safe_film_import(self, result):
        self.assertFalse(result.already_applied)

        self.assertEqual(result.media_added, 1)
        self.assertEqual(result.states_added, 1)
        self.assertEqual(result.states_updated, 0)
        self.assertEqual(result.episodes_added, 0)
        self.assertEqual(result.ratings_added, 1)

        self.assertEqual(
            self.rows(
                "SELECT media_type, tmdb_id FROM media"
            ),
            [("movie", 100)],
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, tmdb_id, rating FROM ratings"
            ),
            [(20, 100, 8)],
        )

        self.assertEqual(
            self.rows(
                "SELECT user_id, tmdb_id "
                "FROM user_media_state"
            ),
            [(20, 100)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM episode_progress"
            ),
            [(0,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM import_batches"
            ),
            [(1,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM import_title_changes"
            ),
            [(1,)],
        )

        self.assertTrue(self.backup.is_file())

        with closing(
            sqlite3.connect(
                f"{self.backup.as_uri()}?mode=ro",
                uri=True,
            )
        ) as connection:
            self.assertEqual(
                connection.execute(
                    "PRAGMA integrity_check"
                ).fetchall(),
                [("ok",)],
            )

            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM media"
                ).fetchall(),
                [(0,)],
            )

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

    def test_original_conflicting_preview_rejected(self):
        preview = self.full_preview()

        self.assert_rejected_without_mutation(
            preview,
            ImportPreviewRejectedError,
        )

    def test_removed_review_notices_cannot_bypass_writer(self):
        forged = self.strip_review_notices(
            self.full_preview()
        )

        self.assert_rejected_without_mutation(
            forged,
            ImportPreviewStaleError,
        )

    def test_forged_catalog_state_and_rating_actions_rejected(self):
        preview = self.strip_review_notices(
            self.full_preview()
        )

        items = list(preview.items)

        items[0] = replace(
            items[0],
            media_action="add",
            state_action="add",
            after_status="completed",
            rating_action="add",
            proposed_rating=9,
        )

        forged = replace(
            preview,
            items=tuple(items),
        )

        self.assertEqual(forged.review_count, 0)
        self.assertTrue(forged.items[0].has_changes)

        self.assert_rejected_without_mutation(
            forged,
            ImportPreviewStaleError,
        )

    def test_forged_episode_parent_actions_rejected(self):
        preview = self.strip_review_notices(
            self.full_preview()
        )

        items = list(preview.items)

        items[2] = replace(
            items[2],
            media_action="add",
            state_action="add",
            episode_additions=((1, 1),),
        )

        forged = replace(
            preview,
            items=tuple(items),
        )

        self.assertEqual(forged.review_count, 0)
        self.assertEqual(forged.episode_add_count, 1)

        self.assert_rejected_without_mutation(
            forged,
            ImportPreviewStaleError,
        )

    def test_conflicting_noop_cannot_be_recognized_as_replay(self):
        preview = self.strip_review_notices(
            self.full_preview()
        )

        items = tuple(
            replace(
                item,
                media_action="none",
                state_action="none",
                rating_action="none",
                episode_additions=(),
            )
            for item in preview.items
        )

        forged = replace(
            preview,
            items=items,
        )

        self.assertEqual(forged.review_count, 0)

        self.assertFalse(
            any(item.has_changes for item in forged.items)
        )

        self.assert_rejected_without_mutation(
            forged,
            ImportPreviewStaleError,
        )

    def test_conflicting_replay_rejected_after_safe_import(self):
        selective = build_selective_import_preview(
            self.source,
            self.snapshot(),
        )

        self.assert_safe_film_import(
            self.apply(selective.eligible)
        )

        forged = self.strip_review_notices(
            self.full_preview()
        )

        self.assert_rejected_without_mutation(
            forged,
            ImportPreviewStaleError,
            backup=self.root / "forged-replay-backup.db",
        )

    def test_valid_selective_subset_and_replay(self):
        selective = build_selective_import_preview(
            self.source,
            self.snapshot(),
        )

        self.assertEqual(
            selective.eligible.review_count,
            0,
        )

        self.assertEqual(
            selective.eligible.raw_record_count,
            1,
        )

        self.assert_safe_film_import(
            self.apply(selective.eligible)
        )

        before = self.database_dump()

        replay_backup = self.root / "replay-backup.db"

        replay = self.apply(
            selective.eligible,
            backup=replay_backup,
        )

        self.assertTrue(replay.already_applied)
        self.assertIsNone(replay.backup_path)
        self.assertFalse(replay_backup.exists())

        self.assertEqual(
            self.database_dump(),
            before,
        )

    def test_valid_reviewed_subset_remains_writable(self):
        snapshot = self.snapshot()

        selective = build_selective_import_preview(
            self.source,
            snapshot,
        )

        reviewed = recalculate_reviewed_import(
            selective.full,
            (ReviewDecision(0),),
            snapshot,
            selective=selective,
            verified_selections={},
        )

        self.assertEqual(
            reviewed.excluded_indexes,
            (0, 1, 2),
        )

        self.assertEqual(
            reviewed.eligible.review_count,
            0,
        )

        self.assertEqual(
            reviewed.eligible.raw_record_count,
            1,
        )

        self.assert_safe_film_import(
            self.apply(reviewed.eligible)
        )



if __name__ == "__main__":
    unittest.main()
