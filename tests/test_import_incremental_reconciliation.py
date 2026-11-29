"""Incremental reconciliation against independently recorded data."""

from __future__ import annotations

import sqlite3
import unittest

from contextlib import closing
from dataclasses import replace

from imports.db_apply import (
    ImportPreviewRejectedError,
    ImportPreviewStaleError,
    apply_database_import,
)

from imports.db_preview import (
    build_database_preview,
    load_existing_user_snapshot,
)

from imports.selective import (
    build_selective_import_preview,
)

from tests import test_import_canonical_writer as fixture


class IncrementalReconciliationTests(
    fixture.CanonicalWriterBoundaryTests
):
    def setUp(self):
        super().setUp()

        self.seed_manual_activity()

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(0,)],
        )

        self.assertEqual(
            self.rows(
                "SELECT COUNT(*) FROM import_title_changes"
            ),
            [(0,)],
        )

    def seed_manual_activity(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")

            db.executemany(
                """
                INSERT INTO media (
                    media_type,
                    tmdb_id,
                    title,
                    year,
                    media_class
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    ("movie", 100, "Existing Film", "2020", "film"),
                    ("movie", 101, "Watchlisted Film", "2020", "film"),
                    ("movie", 102, "Unrelated Film", "2020", "film"),
                    ("tv", 100, "Separate Series", "2020", "tv_series"),
                    ("tv", 200, "Existing Series", "2020", "tv_series"),
                ),
            )

            db.executemany(
                """
                INSERT INTO user_media_state (
                    user_id,
                    media_type,
                    tmdb_id,
                    user_name,
                    watchlist,
                    viewing_status,
                    last_chat_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (20, "movie", 100, "Member", 0, "watched", 20),
                    (20, "movie", 101, "Member", 1, "none", 20),
                    (20, "movie", 102, "Member", 0, "watched", 20),
                    (20, "tv", 200, "Member", 0, "watching", 20),
                    (99, "movie", 100, "Other", 0, "watched", 99),
                    (99, "tv", 200, "Other", 0, "watching", 99),
                ),
            )

            db.executemany(
                """
                INSERT INTO ratings (
                    user_id,
                    media_type,
                    tmdb_id,
                    user_name,
                    rating
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    (20, "movie", 100, "Member", 8),
                    (20, "movie", 102, "Member", 6),
                    (99, "movie", 100, "Other", 4),
                ),
            )

            db.executemany(
                """
                INSERT INTO episode_progress (
                    user_id,
                    tmdb_id,
                    season_number,
                    episode_number
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    (20, 200, 1, 1),
                    (99, 200, 1, 5),
                ),
            )

    def source(self, name, *items):
        adapted = []

        for item in items:
            plan = item.plan_item

            proposed = replace(
                plan.proposed,
                source=name,
            )

            adapted.append(
                replace(
                    item,
                    plan_item=replace(
                        plan,
                        proposed=proposed,
                    ),
                )
            )

        return replace(
            fixture.resolution(*adapted),
            source=name,
        )

    def make_source(self, name, *items):
        # The inherited fixture assigns an instance attribute
        # named source, so construct through the class method.
        return IncrementalReconciliationTests.source(
            self, name, *items
        )

    def import_source(self, source, label):
        approved = build_database_preview(
            source,
            self.snapshot(),
        )

        self.assertEqual(approved.review_count, 0)

        backup = self.root / f"{label}.db"

        result = self.apply(
            approved,
            backup=backup,
        )

        return result, backup

    def counts(self, result):
        return (
            result.media_added,
            result.states_added,
            result.states_updated,
            result.episodes_added,
            result.ratings_added,
        )

    def other_personal(self):
        snapshot = load_existing_user_snapshot(
            self.db, 99
        )

        return (
            snapshot.states,
            snapshot.ratings,
            snapshot.episodes,
        )

    def assert_integrity(self):
        self.assertEqual(
            self.rows("PRAGMA integrity_check"),
            [("ok",)],
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"),
            [],
        )

    def test_incremental_four_source_sequence(self):
        before = self.snapshot()
        other = self.other_personal()

        simkl = self.make_source(
            "simkl",
            fixture.resolved(
                "movie", 100, "Existing Film",
                rating=8.0,
            ),
            fixture.resolved(
                "tv", 200, "Existing Series",
                status="watching",
            ),
            fixture.resolved(
                "episode", 200, "Existing Series",
                season=1, episode=1,
            ),
            fixture.resolved(
                "episode", 200, "Existing Series",
                season=1, episode=2,
            ),
        )

        trakt = self.make_source(
            "trakt",
            fixture.resolved(
                "tv", 200, "Existing Series",
                status="watching",
            ),
            fixture.resolved(
                "episode", 200, "Existing Series",
                season=1, episode=2,
            ),
            fixture.resolved(
                "episode", 200, "Existing Series",
                season=1, episode=3,
            ),
            fixture.resolved(
                "movie", 103, "New Film",
                rating=9.0,
            ),
        )

        imdb = self.make_source(
            "imdb",
            fixture.resolved(
                "movie", 100, "Alternate Film Title",
                rating=8.0,
            ),
            fixture.resolved(
                "movie", 103, "New Film",
                rating=9.0,
            ),
            fixture.resolved(
                "tv", 100, "Separate Series",
                status="watching",
            ),
        )

        letterboxd = self.make_source(
            "letterboxd",
            fixture.resolved(
                "movie", 100, "Existing Film",
                rating=8.0,
            ),
            fixture.resolved(
                "movie", 104, "Another Film",
                rating=7.0,
            ),
        )

        sources = (
            ("simkl", simkl, (0, 0, 0, 1, 0)),
            ("trakt", trakt, (1, 1, 0, 1, 1)),
            ("imdb", imdb, (0, 1, 0, 0, 0)),
            ("letterboxd", letterboxd, (1, 1, 0, 0, 1)),
        )

        for name, source, expected in sources:
            with self.subTest(source=name):
                result, backup = self.import_source(
                    source,
                    f"first-{name}",
                )

                self.assertFalse(result.already_applied)
                self.assertEqual(
                    self.counts(result),
                    expected,
                )

                self.assertTrue(backup.is_file())
                self.assertEqual(
                    self.other_personal(),
                    other,
                )

                print(
                    f"PASS: {name} exact incremental additions "
                    f"{expected}"
                )

        after = self.snapshot()

        self.assertEqual(
            after.episodes[200],
            frozenset({
                (1, 1), (1, 2), (1, 3),
            }),
        )

        for key in (
            ("movie", 100),
            ("movie", 101),
            ("movie", 102),
            ("tv", 200),
        ):
            self.assertEqual(
                after.states[key],
                before.states[key],
            )

        for key in (
            ("movie", 100),
            ("movie", 102),
        ):
            self.assertEqual(
                after.ratings[key],
                before.ratings[key],
            )

        self.assertIn(("movie", 100), after.states)
        self.assertIn(("tv", 100), after.states)

        self.assertEqual(
            after.ratings[("movie", 103)].rating,
            9,
        )

        self.assertEqual(
            after.ratings[("movie", 104)].rating,
            7,
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM media"),
            [(7,)],
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(4,)],
        )

        before_replay = self.database_dump()

        for name, source, _ in sources:
            with self.subTest(repeated_source=name):
                result, backup = self.import_source(
                    source,
                    f"repeat-{name}",
                )

                self.assertTrue(result.already_applied)
                self.assertEqual(
                    self.counts(result),
                    (0, 0, 0, 0, 0),
                )

                self.assertIsNone(result.backup_path)
                self.assertFalse(backup.exists())

        self.assertEqual(
            self.database_dump(),
            before_replay,
        )

        self.assertEqual(self.other_personal(), other)
        self.assert_integrity()

        print(
            "PASS: Four-source reconciliation and "
            "four-source replay preserved personal activity."
        )

    def test_incremental_rating_conflict_isolated(self):
        before = self.snapshot()
        other = self.other_personal()

        source = self.make_source(
            "letterboxd",
            fixture.resolved(
                "movie", 100, "Existing Film",
                rating=5.0,
            ),
            fixture.resolved(
                "movie", 105, "Unrelated New Film",
                rating=9.0,
            ),
        )

        selective = build_selective_import_preview(
            source,
            before,
        )

        self.assertEqual(selective.full.review_count, 1)
        self.assertEqual(selective.eligible.review_count, 0)
        self.assertEqual(
            selective.eligible.raw_record_count,
            1,
        )

        self.assertIn(
            "rating_conflict",
            {
                notice.code
                for notice in selective.full.items[0].notices
            },
        )

        self.assert_rejected_without_mutation(
            selective.full,
            ImportPreviewRejectedError,
        )

        result = self.apply(selective.eligible)

        self.assertEqual(
            self.counts(result),
            (1, 1, 0, 0, 1),
        )

        after = self.snapshot()

        self.assertEqual(
            after.ratings[("movie", 100)],
            before.ratings[("movie", 100)],
        )

        self.assertEqual(
            after.ratings[("movie", 105)].rating,
            9,
        )

        self.assertEqual(self.other_personal(), other)

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assert_integrity()

        print(
            "PASS: Existing manual rating retained; "
            "unrelated new record imported."
        )

    def test_incremental_stale_manual_rating_rejected(self):
        source = self.make_source(
            "imdb",
            fixture.resolved(
                "movie", 101, "Watchlisted Film",
                rating=9.0,
            ),
        )

        approved = build_database_preview(
            source,
            self.snapshot(),
        )

        self.assertEqual(approved.review_count, 0)
        self.assertEqual(approved.rating_add_count, 1)

        # Independent personal activity after approval.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                """
                INSERT INTO ratings (
                    user_id, media_type, tmdb_id,
                    user_name, rating
                ) VALUES (20, 'movie', 101, 'Member', 6)
                """
            )

        before = self.snapshot()

        self.assert_rejected_without_mutation(
            approved,
            ImportPreviewStaleError,
        )

        self.assertEqual(self.snapshot(), before)

        self.assertEqual(
            before.ratings[("movie", 101)].rating,
            6,
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(0,)],
        )

        self.assert_integrity()

        print(
            "PASS: Stale approval cannot overwrite "
            "intervening independent personal activity."
        )



def load_tests(loader, standard_tests, pattern):
    """Discover only the incremental reconciliation regressions."""

    names = sorted(
        name
        for name in IncrementalReconciliationTests.__dict__
        if name.startswith("test_incremental_")
    )

    assert len(names) == 3

    return unittest.TestSuite(
        IncrementalReconciliationTests(name)
        for name in names
    )


if __name__ == "__main__":
    unittest.main()
