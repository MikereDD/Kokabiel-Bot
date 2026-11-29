"""Controlled transaction failure boundaries for canonical imports."""

from __future__ import annotations

import sqlite3
import unittest

from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

from imports import db_apply

from imports.db_apply import (
    ImportPreviewStaleError,
    ImportVerificationError,
)

from imports.selective import (
    build_selective_import_preview,
)

from tests import test_import_canonical_writer as fixture


class TransactionBoundaryTests(
    fixture.CanonicalWriterBoundaryTests
):
    def safe_preview(self):
        selective = build_selective_import_preview(
            self.source,
            self.snapshot(),
        )

        approved = selective.eligible

        self.assertEqual(approved.review_count, 0)
        self.assertEqual(approved.raw_record_count, 1)
        self.assertEqual(approved.media_add_count, 1)
        self.assertEqual(approved.state_add_count, 1)
        self.assertEqual(approved.rating_add_count, 1)

        return approved

    def canonical_notice(self):
        full = self.full_preview()

        return next(
            notice
            for notice in full.items[0].notices
            if notice.code == "canonical_identity_conflict"
        )

    def assert_unchanged(self, before):
        self.assertEqual(
            self.database_dump(),
            before,
        )

        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"),
            [],
        )

        for table in (
            "media",
            "user_media_state",
            "ratings",
            "episode_progress",
            "import_batches",
            "import_title_changes",
        ):
            self.assertEqual(
                self.rows(
                    f"SELECT COUNT(*) FROM {table}"
                ),
                [(0,)],
            )

    def assert_preserved_backup(self, before):
        self.assertTrue(self.backup.is_file())

        with closing(
            sqlite3.connect(
                f"{self.backup.as_uri()}?mode=ro",
                uri=True,
            )
        ) as connection:
            self.assertEqual(
                tuple(connection.iterdump()),
                before,
            )

            self.assertEqual(
                connection.execute(
                    "PRAGMA integrity_check"
                ).fetchall(),
                [("ok",)],
            )

    def test_boundary_post_backup_validation(self):
        approved = self.safe_preview()
        notice = self.canonical_notice()

        before = self.database_dump()
        before_bytes = self.db.read_bytes()

        original_builder = db_apply.build_database_preview
        calls = []

        def controlled_builder(*args, **kwargs):
            result = original_builder(*args, **kwargs)
            calls.append(result)

            if len(calls) == 2:
                # Simulate a newly rejected validation
                # result after real backup creation.
                self.assertTrue(self.backup.is_file())

                return replace(
                    result,
                    items=(
                        replace(
                            result.items[0],
                            notices=(
                                *result.items[0].notices,
                                notice,
                            ),
                        ),
                    ),
                )

            return result

        with (
            patch.object(
                db_apply,
                "build_database_preview",
                side_effect=controlled_builder,
            ),
            patch.object(
                db_apply,
                "_create_verified_backup",
                wraps=db_apply._create_verified_backup,
            ) as backup_creator,
            patch.object(
                db_apply,
                "_apply_item",
                wraps=db_apply._apply_item,
            ) as writer,
        ):
            with self.assertRaises(
                ImportPreviewStaleError
            ):
                self.apply(approved)

            backup_creator.assert_called_once()
            writer.assert_not_called()

        self.assertEqual(len(calls), 2)

        self.assert_unchanged(before)

        self.assertEqual(
            self.db.read_bytes(),
            before_bytes,
        )

        self.assertFalse(self.backup.exists())

        print(
            "PASS: Post-backup validation rejected "
            "before any mutation."
        )

    def test_boundary_precommit_validation(self):
        approved = self.safe_preview()
        notice = self.canonical_notice()

        before = self.database_dump()

        original_builder = db_apply.build_database_preview
        calls = []

        def controlled_builder(*args, **kwargs):
            result = original_builder(*args, **kwargs)
            calls.append(result)

            if len(calls) == 3:
                # The real writer has performed its SQL
                # operations inside the open transaction.
                self.assertTrue(self.backup.is_file())

                return replace(
                    result,
                    items=(
                        replace(
                            result.items[0],
                            notices=(
                                *result.items[0].notices,
                                notice,
                            ),
                        ),
                    ),
                )

            return result

        with (
            patch.object(
                db_apply,
                "build_database_preview",
                side_effect=controlled_builder,
            ),
            patch.object(
                db_apply,
                "_apply_item",
                wraps=db_apply._apply_item,
            ) as writer,
            patch.object(
                db_apply,
                "record_completed_import",
                wraps=db_apply.record_completed_import,
            ) as journal,
        ):
            with self.assertRaises(
                ImportVerificationError
            ):
                self.apply(approved)

            writer.assert_called_once()
            journal.assert_not_called()

        self.assertEqual(len(calls), 3)

        self.assert_unchanged(before)
        self.assert_preserved_backup(before)

        print(
            "PASS: Pre-commit rejection rolled back "
            "all catalog and personal-state changes."
        )

    def test_boundary_journal_failure_rolls_back(self):
        approved = self.safe_preview()

        before = self.database_dump()

        original_journal = db_apply.record_completed_import
        journal_observed = []

        def controlled_journal(
            connection, *args, **kwargs
        ):
            original_journal(
                connection, *args, **kwargs
            )

            # Establish that the journal was actually
            # inserted before injecting the failure.
            self.assertTrue(connection.in_transaction)

            batch_count = connection.execute(
                "SELECT COUNT(*) FROM import_batches"
            ).fetchone()[0]

            change_count = connection.execute(
                "SELECT COUNT(*) FROM import_title_changes"
            ).fetchone()[0]

            self.assertEqual(batch_count, 1)
            self.assertEqual(change_count, 1)

            journal_observed.append(
                (batch_count, change_count)
            )

            raise ImportVerificationError(
                "Synthetic failure after journal insertion."
            )

        with (
            patch.object(
                db_apply,
                "record_completed_import",
                side_effect=controlled_journal,
            ) as journal,
            patch.object(
                db_apply,
                "_apply_item",
                wraps=db_apply._apply_item,
            ) as writer,
        ):
            with self.assertRaisesRegex(
                ImportVerificationError,
                "Synthetic failure after journal insertion",
            ):
                self.apply(approved)

            writer.assert_called_once()
            journal.assert_called_once()

        self.assertEqual(
            journal_observed,
            [(1, 1)],
        )

        self.assert_unchanged(before)
        self.assert_preserved_backup(before)

        print(
            "PASS: Journal and imported data "
            "rolled back atomically."
        )



def load_tests(loader, standard_tests, pattern):
    """Discover only this module's new writer boundary tests."""

    names = sorted(
        name
        for name in TransactionBoundaryTests.__dict__
        if name.startswith('test_boundary_')
    )

    return unittest.TestSuite(
        TransactionBoundaryTests(name)
        for name in names
    )


if __name__ == "__main__":
    unittest.main()
