"""Regression protection for parent-series identity mapping."""

from __future__ import annotations

import json
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from imports.db_preview import (
    ExistingUserSnapshot,
    build_database_preview,
)
from imports.identity import canonical_identity_conflicts
from imports.merge import analyze_import
from imports.parse import (
    _parse_imdb_csv,
    _trakt_record,
)
from imports.resolve import resolve_import_plan
from tests.test_import_identity import resolved


PARENT = {
    "title": "Example Show",
    "year": 2020,
    "ids": {
        "tmdb": 200,
        "imdb": "tt1000001",
        "tvdb": 300,
        "trakt": 400,
    },
}

EPISODE = {
    "title": "Example Episode",
    "season": 1,
    "number": 2,
    "ids": {
        "tmdb": 900,
        "imdb": "tt1000002",
        "tvdb": 901,
        "trakt": 902,
    },
}

SEASON = {
    "number": 1,
    "ids": {
        "tmdb": 800,
        "tvdb": 801,
        "trakt": 802,
    },
}


def trakt(item, mode="history"):
    return _trakt_record(
        item,
        mode=mode,
        source_file="watched-history.json",
    )


class ParentMappingParserTests(unittest.TestCase):

    def test_trakt_orphan_episode_requires_review(self):
        for show in (None, False, "invalid", []):
            with self.subTest(show=show):
                record = trakt({
                    "show": show,
                    "episode": EPISODE,
                })

                self.assertTrue(
                    record.episode_mapping_unverified
                )
                self.assertEqual(record.media_type, "episode")
                self.assertEqual(record.tmdb_id, 900)
                self.assertEqual(record.imdb_id, "tt1000002")
                self.assertEqual(record.season, 1)
                self.assertEqual(record.episode, 2)
                self.assertTrue(record.watched)

    def test_trakt_orphan_season_requires_review(self):
        record = trakt(
            {
                "season": SEASON,
                "rating": 8,
            },
            mode="rating",
        )

        self.assertTrue(
            record.episode_mapping_unverified
        )
        self.assertEqual(record.media_type, "season")
        self.assertEqual(record.tmdb_id, 800)
        self.assertEqual(record.season, 1)
        self.assertEqual(record.rating, 8)

    def test_trakt_episode_preserves_parent_identity(self):
        record = trakt({
            "show": PARENT,
            "episode": EPISODE,
        })

        self.assertFalse(
            record.episode_mapping_unverified
        )
        self.assertEqual(record.tmdb_id, 200)
        self.assertEqual(record.imdb_id, "tt1000001")
        self.assertEqual(record.tvdb_id, 300)
        self.assertEqual(record.trakt_id, 400)
        self.assertEqual(record.title, "Example Show")

    def test_trakt_season_preserves_parent_identity(self):
        record = trakt(
            {
                "show": PARENT,
                "season": SEASON,
                "rating": 8,
            },
            mode="rating",
        )

        self.assertFalse(
            record.episode_mapping_unverified
        )
        self.assertEqual(record.tmdb_id, 200)
        self.assertEqual(record.tvdb_id, 300)
        self.assertEqual(record.trakt_id, 400)

    def test_trakt_season_zero_preserved(self):
        record = trakt({
            "show": PARENT,
            "episode": {
                **EPISODE,
                "season": 0,
                "number": 1,
            },
        })

        self.assertFalse(
            record.episode_mapping_unverified
        )
        self.assertEqual(record.season, 0)
        self.assertEqual(record.episode, 1)
        self.assertEqual(record.tmdb_id, 200)

    def test_imdb_episode_requires_parent_review(self):
        data = (
            "Const,Title,Title Type,Year,Your Rating\n"
            "tt1000002,Example Episode,TV Episode,2020,8\n"
        ).encode("utf-8")

        records = _parse_imdb_csv(
            data,
            "ratings.csv",
        )

        self.assertEqual(len(records), 1)

        record = records[0]

        self.assertEqual(record.media_type, "episode")
        self.assertEqual(record.imdb_id, "tt1000002")
        self.assertTrue(
            record.episode_mapping_unverified
        )
        self.assertEqual(record.rating, 8)

    def test_imdb_series_retains_normal_mapping(self):
        data = (
            "Const,Title,Title Type,Year,Your Rating\n"
            "tt1000001,Example Show,TV Series,2020,8\n"
        ).encode("utf-8")

        record = _parse_imdb_csv(
            data,
            "ratings.csv",
        )[0]

        self.assertEqual(record.media_type, "tv")
        self.assertEqual(record.imdb_id, "tt1000001")
        self.assertFalse(
            record.episode_mapping_unverified
        )

    def test_orphan_claims_cannot_bridge_parent_identities(self):
        for source in ("trakt", "imdb"):
            with self.subTest(source=source):
                bridge = resolved(
                    900,
                    source=source,
                    media_type="episode",
                    imdb_id="tt1000001",
                    tvdb_id=300,
                    season=1,
                    episode=2,
                    episode_mapping_unverified=True,
                )

                bridge = replace(
                    bridge,
                    status="needs_review",
                    resolved=None,
                )

                records = (
                    resolved(
                        900,
                        imdb_id="tt1000001",
                    ),
                    bridge,
                    resolved(200, tvdb_id=300),
                )

                self.assertEqual(
                    canonical_identity_conflicts(records),
                    {},
                )

    def test_simkl_anime_retains_parent_relationships(self):
        bridge = resolved(
            900,
            source="simkl",
            media_type="episode",
            imdb_id="tt1000001",
            tvdb_id=300,
            season=1,
            episode=2,
            episode_mapping_unverified=True,
        )

        bridge = replace(
            bridge,
            status="needs_review",
            resolved=None,
        )

        records = (
            resolved(900, imdb_id="tt1000001"),
            bridge,
            resolved(200, tvdb_id=300),
        )

        conflict = (("tv", 200), ("tv", 900))

        self.assertEqual(
            canonical_identity_conflicts(records),
            {
                0: conflict,
                1: conflict,
                2: conflict,
            },
        )


class ParentMappingPipelineTests(
    unittest.IsolatedAsyncioTestCase
):

    async def test_orphan_trakt_history_cannot_plan_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "watched-history.json"

            path.write_text(
                json.dumps([{
                    "episode": EPISODE,
                    "watched_at": "2026-01-01T00:00:00Z",
                }]),
                encoding="utf-8",
            )

            plan = analyze_import(str(path))

        self.assertEqual(plan.raw_record_count, 1)
        self.assertTrue(
            plan.items[0].proposed.episode_mapping_unverified
        )

        # No metadata calls should be attempted.
        tmdb = Mock()

        resolution = await resolve_import_plan(
            plan,
            tmdb,
        )

        self.assertEqual(resolution.resolved_count, 0)
        self.assertEqual(resolution.review_count, 1)
        self.assertIsNone(resolution.items[0].resolved)
        self.assertIn(
            "Parent-series identity",
            resolution.items[0].reason,
        )

        self.assertEqual(tmdb.mock_calls, [])

        preview = build_database_preview(
            resolution,
            ExistingUserSnapshot(
                user_id=1,
                states={},
                ratings={},
                episodes={},
                media=frozenset(),
            ),
        )

        self.assertEqual(preview.review_count, 1)
        self.assertEqual(preview.media_add_count, 0)
        self.assertEqual(preview.state_add_count, 0)
        self.assertEqual(preview.state_update_count, 0)
        self.assertEqual(preview.episode_add_count, 0)
        self.assertEqual(preview.rating_add_count, 0)



class MappingNamespaceTests(unittest.TestCase):

    def test_incomplete_parent_objects_require_review(self):
        cases = (
            {},
            {"ids": {}},
            {"title": "Example Show"},
            {"title": "Example Show", "year": 2020},
            {"ids": {"tmdb": "invalid", "imdb": "invalid"}},
            {"ids": {"tmdb": 0, "tvdb": 0}},
            {"ids": {"trakt": 400}},
        )

        for show in cases:
            for child in (
                {"episode": EPISODE},
                {"season": SEASON},
            ):
                with self.subTest(show=show, child=child):
                    record = trakt({
                        "show": show,
                        **child,
                    })

                    self.assertTrue(
                        record.episode_mapping_unverified
                    )

    def test_partial_verifiable_parent_remains_supported(self):
        for ids in (
            {"tmdb": 200},
            {"imdb": "tt1000001"},
            {"tvdb": 300},
        ):
            with self.subTest(ids=ids):
                record = trakt({
                    "show": {
                        "title": "Example Show",
                        "ids": ids,
                    },
                    "episode": EPISODE,
                })

                self.assertFalse(
                    record.episode_mapping_unverified
                )

    def test_child_and_parent_merge_keys_are_distinct(self):
        from imports.merge import _record_key

        parent = trakt({
            "show": {
                **PARENT,
                "ids": {"tmdb": 900},
            },
            "episode": EPISODE,
        })

        orphan = trakt({"episode": EPISODE})

        self.assertEqual(parent.tmdb_id, orphan.tmdb_id)

        self.assertNotEqual(
            _record_key(parent, index=0),
            _record_key(orphan, index=1),
        )

    def test_unverified_children_do_not_merge_by_title(self):
        from imports.merge import _record_key

        orphan = trakt({"episode": EPISODE})

        orphan = replace(
            orphan,
            tmdb_id=None,
            imdb_id=None,
            tvdb_id=None,
            trakt_id=None,
        )

        self.assertNotEqual(
            _record_key(orphan, index=0),
            _record_key(orphan, index=1),
        )

    def test_orphan_dependency_isolated(self):
        from imports.selective import (
            _dependency_components,
            _dependency_keys,
        )

        parent = resolved(
            900,
            source="trakt",
            media_type="episode",
            season=1,
            episode=2,
        )

        orphan = replace(
            parent,
            status="needs_review",
            resolved=None,
            plan_item=replace(
                parent.plan_item,
                proposed=replace(
                    parent.plan_item.proposed,
                    tmdb_id=900,
                    episode_mapping_unverified=True,
                ),
            ),
        )

        self.assertEqual(
            _dependency_keys(orphan),
            set(),
        )

        components = _dependency_components(
            (parent, orphan)
        )

        self.assertNotEqual(
            components[0],
            components[1],
        )

    def test_simkl_anime_dependency_preserved(self):
        from imports.selective import (
            _dependency_components,
            _dependency_keys,
        )

        parent = resolved(
            900,
            source="simkl",
            imdb_id="tt1000001",
        )

        anime = resolved(
            900,
            source="simkl",
            media_type="episode",
            imdb_id="tt1000001",
            season=1,
            episode=2,
            episode_mapping_unverified=True,
        )

        anime = replace(
            anime,
            status="needs_review",
            resolved=None,
        )

        self.assertTrue(_dependency_keys(anime))

        components = _dependency_components(
            (parent, anime)
        )

        self.assertEqual(
            components[0],
            components[1],
        )


class NamespaceIsolationPipelineTests(
    unittest.IsolatedAsyncioTestCase
):

    async def test_orphan_does_not_block_unrelated_series(self):
        from imports.selective import (
            build_selective_import_preview,
        )
        from models import SearchResult
        from unittest.mock import AsyncMock

        payload = [
            {
                "show": {
                    "title": "Example Show",
                    "year": 2020,
                    "ids": {"tmdb": 900},
                },
                "episode": EPISODE,
                "watched_at": "2026-01-01T00:00:00Z",
            },
            {
                "episode": EPISODE,
                "watched_at": "2026-01-02T00:00:00Z",
            },
        ]

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "watched-history.json"
            path.write_text(
                json.dumps(payload),
                encoding="utf-8",
            )

            plan = analyze_import(str(path))

        self.assertEqual(plan.raw_record_count, 2)
        self.assertEqual(len(plan.items), 2)

        tmdb = Mock()

        tmdb.lookup_result = AsyncMock(
            return_value=SearchResult(
                media_type="tv",
                tmdb_id=900,
                title="Example Show",
                original_title="Example Show",
                year="2020",
                overview="",
                poster_path=None,
            )
        )

        resolution = await resolve_import_plan(
            plan,
            tmdb,
        )

        self.assertEqual(resolution.resolved_count, 1)
        self.assertEqual(resolution.review_count, 1)

        tmdb.lookup_result.assert_awaited_once_with(
            "tv", 900
        )

        blocked = next(
            item
            for item in resolution.items
            if item.status != "resolved"
        )

        self.assertTrue(
            blocked.plan_item.proposed.episode_mapping_unverified
        )

        self.assertIn(
            "Parent-series identity",
            blocked.reason,
        )

        mapping_conflicts = [
            conflict
            for conflict in blocked.plan_item.conflicts
            if conflict.field == "episode_mapping"
        ]

        self.assertEqual(len(mapping_conflicts), 1)

        self.assertIn(
            "Parent-series identity",
            mapping_conflicts[0].message,
        )

        self.assertNotIn(
            "Simkl",
            mapping_conflicts[0].message,
        )

        selective = build_selective_import_preview(
            resolution,
            ExistingUserSnapshot(
                user_id=1,
                states={},
                ratings={},
                episodes={},
                media=frozenset(),
            ),
        )

        self.assertEqual(
            selective.full.review_count,
            1,
        )

        self.assertIsNotNone(selective.eligible)

        eligible = selective.eligible

        self.assertEqual(eligible.raw_record_count, 1)
        self.assertEqual(eligible.review_count, 0)
        self.assertEqual(eligible.media_add_count, 1)
        self.assertEqual(eligible.episode_add_count, 1)

        self.assertEqual(
            {
                episode
                for item in eligible.items
                for episode in item.episode_additions
            },
            {(1, 2)},
        )


if __name__ == "__main__":
    unittest.main()
