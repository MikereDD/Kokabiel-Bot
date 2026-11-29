"""Permanent import performance and isolation regressions."""

from __future__ import annotations

import asyncio
import copy
import csv
import tempfile
import unittest

from pathlib import Path

from models import SearchResult

from imports import db_preview
from imports.merge import build_import_plan
from imports.parse import parse_import
from imports.resolve import resolve_import_plan

from tests.test_import_db_apply import create_database
from tests.test_import_selective import resolution, resolved


class SyntheticMetadata:
    """Deterministic metadata without network access."""

    def __init__(self, delay=0.0):
        self.delay = delay
        self.calls = 0
        self.active = 0
        self.peak_active = 0

    async def lookup_result(
        self, media_type, tmdb_id
    ):
        raise AssertionError(
            "Unexpected direct lookup"
        )

    async def find_by_imdb(
        self, imdb_id, limit=8
    ):
        self.calls += 1
        self.active += 1

        self.peak_active = max(
            self.peak_active,
            self.active,
        )

        try:
            if self.delay:
                await asyncio.sleep(self.delay)

            identifier = int(
                imdb_id.removeprefix("tt")
            )

            title = f"Benchmark Film {identifier}"

            return [
                SearchResult(
                    media_type="movie",
                    tmdb_id=identifier,
                    title=title,
                    original_title=title,
                    year="2020",
                    overview="",
                    poster_path=None,
                )
            ]

        finally:
            self.active -= 1

    async def find_by_tvdb(
        self, tvdb_id, limit=8
    ):
        raise AssertionError(
            "Unexpected TVDB request"
        )

    async def search_movie(
        self, query, limit=8
    ):
        raise AssertionError(
            "Unexpected title fallback"
        )

    async def search_tv(
        self, query, limit=8
    ):
        raise AssertionError(
            "Unexpected TV search"
        )

    async def search_multi(
        self, query, limit=8
    ):
        raise AssertionError(
            "Unexpected multi-search"
        )

def write_export(path, count):
    with path.open(
        "x",
        encoding="utf-8",
        newline="",
    ) as handle:

        writer = csv.writer(handle)

        writer.writerow([
            "Const",
            "Your Rating",
            "Date Rated",
            "Title",
            "URL",
            "Title Type",
            "Year",
        ])

        for index in range(count):
            identifier = 1000000 + index
            imdb_id = f"tt{identifier}"

            row = [
                imdb_id,
                8,
                "2026-01-01",
                f"Benchmark Film {identifier}",
                f"https://www.imdb.com/title/{imdb_id}/",
                "movie",
                2020,
            ]

            writer.writerow(row)

            # Include exact duplicates in every workload.
            if index % 10 == 0:
                writer.writerow(row)

class ImportOptimizationTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="kokabiel-optimization-"
        )
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)

    def make_plan(self, count):
        path = self.root / "ratings.csv"

        write_export(path, count)

        return build_import_plan(parse_import(path))

    async def test_resolver_preserves_order_and_request_bound(self):
        plan = self.make_plan(40)
        metadata = SyntheticMetadata(delay=0.01)

        before = set(asyncio.all_tasks())

        result = await resolve_import_plan(plan, metadata)

        self.assertEqual(result.resolved_count, 40)
        self.assertEqual(result.review_count, 0)
        self.assertEqual(result.unresolved_count, 0)
        self.assertEqual(metadata.calls, 40)
        self.assertEqual(metadata.peak_active, 4)
        self.assertEqual(metadata.active, 0)

        self.assertEqual(
            [item.plan_item for item in result.items],
            list(plan.items),
        )

        self.assertEqual(set(asyncio.all_tasks()), before)

    async def test_resolver_cancellation_drains_owned_tasks(self):
        plan = self.make_plan(40)
        metadata = SyntheticMetadata(delay=0.25)

        before = set(asyncio.all_tasks())

        task = asyncio.create_task(
            resolve_import_plan(plan, metadata)
        )

        try:
            async with asyncio.timeout(5):
                while metadata.active < 4:
                    if task.done():
                        await task
                        self.fail("Resolver completed prematurely.")

                    await asyncio.sleep(0.001)

            task.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await task

            self.assertEqual(metadata.active, 0)
            self.assertEqual(set(asyncio.all_tasks()), before)

        finally:
            if not task.done():
                task.cancel()

            await asyncio.gather(
                task,
                return_exceptions=True,
            )

    async def test_preview_snapshot_isolation(self):
        database = self.root / "synthetic.db"
        create_database(database)

        snapshot = db_preview.load_existing_user_snapshot(
            database, 20
        )

        preserved = copy.deepcopy(snapshot)

        source = resolution(
            resolved("movie", 100, "Film A", rating=8.0),
            resolved("tv", 200, "Series A", status="completed"),
            resolved(
                "episode", 200, "Series A",
                season=1, episode=1,
            ),
            resolved(
                "episode", 200, "Series A",
                season=1, episode=2,
            ),
            resolved(
                "tv", 300, "Conflicting A",
                imdb_id="tt1000300",
            ),
            resolved(
                "tv", 301, "Conflicting B",
                imdb_id="tt1000300",
            ),
        )

        first = db_preview.build_database_preview(
            source, snapshot
        )

        second = db_preview.build_database_preview(
            source, snapshot
        )

        self.assertEqual(first, second)
        self.assertEqual(snapshot, preserved)
        self.assertGreaterEqual(first.review_count, 2)

    async def test_preview_matches_copy_based_reference(self):
        database = self.root / "synthetic.db"
        create_database(database)

        snapshot = db_preview.load_existing_user_snapshot(
            database, 20
        )

        plan = self.make_plan(100)

        source = await resolve_import_plan(
            plan, SyntheticMetadata()
        )

        conflicts = db_preview.canonical_identity_conflicts(
            source.items
        )

        counts = {}

        for item in source.items:
            if item.status != "resolved" or item.resolved is None:
                continue

            key = db_preview._canonical_key(item)
            counts[key] = counts.get(key, 0) + 1

        working = copy.deepcopy(snapshot)
        expected = []

        for index, item in enumerate(source.items):
            if index in conflicts:
                planned = db_preview._canonical_conflict_preview_item(
                    item, conflicts[index]
                )
            else:
                planned = db_preview._preview_item(
                    item, working, counts
                )

            expected.append(planned)

            if not planned.needs_review:
                working = db_preview._snapshot_after_preview_item(
                    working, planned
                )

        preserved = copy.deepcopy(snapshot)

        actual = db_preview.build_database_preview(
            source, snapshot
        )

        self.assertEqual(actual.items, tuple(expected))
        self.assertEqual(snapshot, preserved)
        self.assertEqual(actual.review_count, 0)

    async def test_resolver_coalesces_shared_identity_requests(self):
        from dataclasses import replace

        plan = self.make_plan(1)
        item = plan.items[0]

        repeated = replace(
            plan,
            items=(item,) * 40,
            raw_record_count=item.source_record_count * 40,
        )

        metadata = SyntheticMetadata(delay=0.01)

        result = await resolve_import_plan(
            repeated, metadata
        )

        self.assertEqual(result.resolved_count, 40)
        self.assertEqual(result.review_count, 0)
        self.assertEqual(metadata.calls, 1)
        self.assertEqual(metadata.active, 0)
        self.assertEqual(len(result.items), 40)

