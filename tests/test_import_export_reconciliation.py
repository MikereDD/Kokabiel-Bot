"""Cross-source export reconciliation through the actual import pipeline."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import unittest
import zipfile

from contextlib import closing
from copy import deepcopy

from tests import (
    test_import_incremental_reconciliation as fixture,
)

from tests import (
    test_import_simkl_json_pipeline as simkl_fixture,
)

from imports.db_preview import build_database_preview
from imports.selective import build_selective_import_preview


class IsolatedMetadata(simkl_fixture.CountingTmdb):
    def __init__(self):
        super().__init__()

        for identifier, title in (
            (100, "Existing Film"),
            (103, "New Film"),
            (104, "Another Film"),
        ):
            result = simkl_fixture.SearchResult(
                media_type="movie",
                tmdb_id=identifier,
                title=title,
                original_title=title,
                year="2020",
                overview="",
                poster_path=None,
            )

            self.catalog[("movie", identifier)] = result

            self.imdb[f"tt2000{identifier}"] = [
                result
            ]

    async def search_movie(self, query, limit=8):
        return [
            result
            for key, result in self.catalog.items()
            if key[0] == "movie"
            and result.title.casefold()
            == query.casefold()
        ][:limit]

    async def search_multi(self, query, limit=8):
        return [
            result
            for result in self.catalog.values()
            if result.title.casefold()
            == query.casefold()
        ][:limit]


class ExportReconciliationTests(
    fixture.IncrementalReconciliationTests
):
    def prepare_exports(self):
        # The existing Simkl fixture represents a completed
        # series with two explicit watched episodes.

        simkl_path = self.root / "watchlists.json"

        simkl_path.write_text(
            json.dumps(
                deepcopy(simkl_fixture.SIMKL_SERIES)
            ),
            encoding="utf-8",
        )

        show = {
            "title": "Example Show",
            "year": 2020,
            "ids": {
                "tmdb": 200,
                "imdb": "tt1000001",
                "tvdb": 300,
                "trakt": 400,
            },
        }

        def episode(number):
            return {
                "watched_at": "2026-01-01T00:00:00Z",
                "show": show,
                "episode": {
                    "season": 1,
                    "number": number,
                    "title": f"Episode {number}",
                    "ids": {
                        "trakt": 9000 + number,
                    },
                },
            }

        movie = {
            "title": "New Film",
            "year": 2020,
            "ids": {
                "tmdb": 103,
                "imdb": "tt2000103",
                "trakt": 4103,
            },
        }

        trakt_path = self.root / "trakt-export.zip"

        with zipfile.ZipFile(
            trakt_path,
            "w",
            zipfile.ZIP_DEFLATED,
        ) as archive:

            archive.writestr(
                "watched-history-1.json",
                json.dumps([
                    episode(2),
                    episode(3),
                    episode(3),
                    {
                        "watched_at": (
                            "2026-01-02T00:00:00Z"
                        ),
                        "movie": movie,
                    },
                ]),
            )

        imdb_path = self.root / "ratings.csv"

        imdb_path.write_text(
            "Const,Your Rating,Date Rated,Title,"
            "URL,Title Type,Year\n"
            "tt2000100,8,2026-01-03,Existing Film,"
            "https://www.imdb.com/title/tt2000100/,"
            "movie,2020\n"
            "tt2000103,9,2026-01-03,New Film,"
            "https://www.imdb.com/title/tt2000103/,"
            "movie,2020\n",
            encoding="utf-8",
        )

        letterboxd_path = self.root / "letterboxd.zip"

        with zipfile.ZipFile(
            letterboxd_path,
            "w",
            zipfile.ZIP_DEFLATED,
        ) as archive:

            archive.writestr(
                "watched.csv",
                "Date,Name,Year,Letterboxd URI\n"
                "2026-01-04,New Film,2020,"
                "https://boxd.it/example103\n"
                "2026-01-04,Another Film,2020,"
                "https://boxd.it/example104\n"
                "2026-01-04,Another Film,2020,"
                "https://boxd.it/example104\n",
            )

            archive.writestr(
                "ratings.csv",
                "Date,Name,Year,Letterboxd URI,Rating\n"
                "2026-01-04,New Film,2020,"
                "https://boxd.it/example103,4.5\n"
                "2026-01-04,Another Film,2020,"
                "https://boxd.it/example104,3.5\n",
            )

        return (
            ("simkl", simkl_path),
            ("trakt", trakt_path),
            ("imdb", imdb_path),
            ("letterboxd", letterboxd_path),
        )

    def resolve_export(self, name, path):
        plan = simkl_fixture.analyze_import(
            str(path)
        )

        self.assertEqual(plan.source, name)

        expected = {
            "simkl": (3, 3),
            "trakt": (4, 3),
            "imdb": (2, 2),
            "letterboxd": (5, 2),
        }[name]

        self.assertEqual(
            (
                plan.raw_record_count,
                len(plan.items),
            ),
            expected,
        )

        self.assertEqual(
            sum(
                item.source_record_count
                for item in plan.items
            ),
            plan.raw_record_count,
        )

        for item in plan.items:
            self.assertFalse(item.conflicts)

        metadata = IsolatedMetadata()

        resolution = asyncio.run(
            simkl_fixture.resolve_import_plan(
                plan,
                metadata,
            )
        )

        self.assertEqual(
            resolution.resolved_count,
            len(plan.items),
            msg=[
                (
                    item.plan_item.proposed.title,
                    item.status,
                    item.reason,
                )
                for item in resolution.items
            ],
        )

        self.assertEqual(resolution.review_count, 0)

        print(
            f"PASS: {name}: "
            f"{plan.raw_record_count} raw records, "
            f"{len(plan.items)} merged records, "
            f"{resolution.resolved_count} resolved."
        )

        return resolution

    def test_export_four_source_pipeline(self):
        # Represent a series independently marked complete
        # before importing tracker history.

        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                """
                UPDATE user_media_state
                SET viewing_status = 'completed'
                WHERE user_id = 20
                  AND media_type = 'tv'
                  AND tmdb_id = 200
                """
            )

        before = self.snapshot()
        other = self.other_personal()

        self.assertEqual(
            before.episodes[200],
            frozenset({(1, 1)}),
        )

        self.assertNotIn(
            ("tv", 200),
            before.ratings,
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(0,)],
        )

        exports = self.prepare_exports()

        expected_additions = {
            "simkl": (0, 0, 0, 1, 1),
            "trakt": (1, 1, 0, 1, 0),
            "imdb": (0, 0, 0, 0, 1),
            "letterboxd": (1, 1, 0, 0, 1),
        }

        for name, path in exports:
            resolution = self.resolve_export(
                name,
                path,
            )

            approved = build_database_preview(
                resolution,
                self.snapshot(),
            )

            self.assertEqual(
                approved.review_count,
                0,
                msg=[
                    (
                        item.resolution.plan_item
                        .proposed.title,
                        [
                            (notice.code, notice.message)
                            for notice in item.notices
                        ],
                    )
                    for item in approved.items
                    if item.needs_review
                ],
            )

            backup = self.root / f"export-{name}.db"

            result = self.apply(
                approved,
                backup=backup,
            )

            self.assertFalse(result.already_applied)

            self.assertEqual(
                self.counts(result),
                expected_additions[name],
                msg=f"Unexpected additions for {name}",
            )

            self.assertTrue(backup.is_file())

            self.assertEqual(
                self.other_personal(),
                other,
            )

            print(
                f"PASS: {name} exact database additions "
                f"{self.counts(result)}"
            )

        after = self.snapshot()

        self.assertEqual(
            after.episodes[200],
            frozenset({
                (1, 1),
                (1, 2),
                (1, 3),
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

        self.assertEqual(
            self.other_personal(),
            other,
        )

        before_replay = self.database_dump()

        # Repeat parsing, merging, resolution, preview
        # and application, not merely an old preview.

        for name, path in exports:
            resolution = self.resolve_export(
                name,
                path,
            )

            approved = build_database_preview(
                resolution,
                self.snapshot(),
            )

            self.assertEqual(approved.review_count, 0)
            self.assertEqual(
                (
                    approved.media_add_count,
                    approved.state_add_count,
                    approved.state_update_count,
                    approved.episode_add_count,
                    approved.rating_add_count,
                ),
                (0, 0, 0, 0, 0),
            )

            self.assertFalse(
                any(
                    item.has_changes
                    for item in approved.items
                )
            )

            backup = self.root / f"repeat-export-{name}.db"

            result = self.apply(
                approved,
                backup=backup,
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

            print(
                f"PASS: {name} complete pipeline replay "
                "is a database no-op."
            )

        self.assert_integrity()

        print(
            "PASS: Complete four-source export pipeline "
            "reconciled without duplicate or lost activity."
        )

    def test_export_conflicting_rating_isolated(self):
        before = self.snapshot()
        other = self.other_personal()

        path = self.root / "letterboxd-conflict.zip"

        with zipfile.ZipFile(
            path,
            "w",
            zipfile.ZIP_DEFLATED,
        ) as archive:

            archive.writestr(
                "watched.csv",
                "Date,Name,Year,Letterboxd URI\n"
                "2026-01-04,Existing Film,2020,"
                "https://boxd.it/example100\n"
                "2026-01-04,Another Film,2020,"
                "https://boxd.it/example104\n",
            )

            archive.writestr(
                "ratings.csv",
                "Date,Name,Year,Letterboxd URI,Rating\n"
                "2026-01-04,Existing Film,2020,"
                "https://boxd.it/example100,2.5\n"
                "2026-01-04,Another Film,2020,"
                "https://boxd.it/example104,3.5\n",
            )

        plan = simkl_fixture.analyze_import(str(path))

        self.assertEqual(plan.source, "letterboxd")
        self.assertEqual(plan.raw_record_count, 4)
        self.assertEqual(len(plan.items), 2)

        resolution = asyncio.run(
            simkl_fixture.resolve_import_plan(
                plan,
                IsolatedMetadata(),
            )
        )

        self.assertEqual(resolution.resolved_count, 2)

        selective = build_selective_import_preview(
            resolution,
            before,
        )

        self.assertEqual(selective.full.review_count, 1)
        self.assertEqual(selective.eligible.review_count, 0)
        self.assertEqual(
            selective.eligible.raw_record_count,
            2,
        )

        self.assertEqual(
            len(selective.eligible.items),
            1,
        )

        self.assertEqual(
            sum(
                item.source_record_count
                for item in plan.items
            ),
            4,
        )

        blocked = [
            item
            for item in selective.full.items
            if item.needs_review
        ]

        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0].tmdb_id, 100)

        self.assertIn(
            "rating_conflict",
            {
                notice.code
                for notice in blocked[0].notices
            },
        )

        self.assert_rejected_without_mutation(
            selective.full,
            fixture.ImportPreviewRejectedError,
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
            after.ratings[("movie", 104)].rating,
            7,
        )

        self.assertEqual(
            self.other_personal(),
            other,
        )

        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM import_batches"),
            [(1,)],
        )

        self.assert_integrity()

        print(
            "PASS: Actual export rating conflict "
            "isolated without overwriting personal data."
        )



def load_tests(loader, standard_tests, pattern):
    """Discover only the export reconciliation regressions."""

    names = sorted(
        name
        for name in ExportReconciliationTests.__dict__
        if name.startswith("test_export_")
    )

    assert len(names) == 2

    return unittest.TestSuite(
        ExportReconciliationTests(name)
        for name in names
    )


if __name__ == "__main__":
    unittest.main()
