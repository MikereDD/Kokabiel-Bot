"""Canonical identity protection at the database preview boundary."""

from __future__ import annotations

import unittest

from dataclasses import replace

from imports.db_preview import (
    ExistingPersonalState,
    ExistingRating,
    ExistingUserSnapshot,
    build_database_preview,
)
from imports.merge import ImportConflict
from imports.resolve import ResolutionPreview

from tests.test_import_identity import resolved


def snapshot():
    return ExistingUserSnapshot(
        user_id=1,
        states={},
        ratings={},
        episodes={},
        media=frozenset(),
    )


def preview(*items, existing=None):
    return build_database_preview(
        ResolutionPreview(
            source="simkl",
            raw_record_count=len(items),
            items=tuple(items),
        ),
        existing if existing is not None else snapshot(),
    )


def series(tmdb_id, **kwargs):
    return resolved(
        tmdb_id,
        status="completed",
        watched=True,
        rating=9,
        **kwargs,
    )


class CanonicalPreviewTests(unittest.TestCase):

    def assert_blocked(self, item):
        self.assertTrue(item.needs_review)
        self.assertFalse(item.has_changes)
        self.assertEqual(item.media_action, "none")
        self.assertEqual(item.state_action, "none")
        self.assertEqual(item.rating_action, "none")
        self.assertEqual(item.episode_additions, ())

        self.assertIn(
            "canonical_identity_conflict",
            {notice.code for notice in item.notices},
        )

    def test_shared_imdb_blocks_all_mutations(self):
        first = series(900, imdb_id="tt1000001")
        second = series(200, imdb_id="tt1000001")

        result = preview(first, second)

        self.assertEqual(result.review_count, 2)

        for item in result.items:
            self.assert_blocked(item)

        self.assertEqual(result.media_add_count, 0)
        self.assertEqual(result.state_add_count, 0)
        self.assertEqual(result.state_update_count, 0)
        self.assertEqual(result.rating_add_count, 0)
        self.assertEqual(result.episode_add_count, 0)

    def test_shared_tvdb_blocks_all_mutations(self):
        result = preview(
            series(900, tvdb_id=500),
            series(200, tvdb_id=500),
        )

        self.assertEqual(result.review_count, 2)

        for item in result.items:
            self.assert_blocked(item)

    def test_shared_tracker_id_blocks_all_mutations(self):
        for source, field in (
            ("simkl", "simkl_id"),
            ("trakt", "trakt_id"),
        ):
            with self.subTest(source=source):
                result = preview(
                    series(
                        900,
                        source=source,
                        **{field: 500},
                    ),
                    series(
                        200,
                        source=source,
                        **{field: 500},
                    ),
                )

                self.assertEqual(result.review_count, 2)

                for item in result.items:
                    self.assert_blocked(item)

    def test_transitive_conflict_blocks_entire_component(self):
        bridge = resolved(
            700,
            imdb_id="tt1000001",
            tvdb_id=500,
        )

        bridge = replace(
            bridge,
            status="needs_review",
            resolved=None,
            candidates=(),
        )

        result = preview(
            series(900, imdb_id="tt1000001"),
            bridge,
            series(200, tvdb_id=500),
        )

        self.assertEqual(result.review_count, 3)

        for item in result.items:
            self.assert_blocked(item)

    def test_retained_merge_claims_block_component(self):
        bridge = resolved(700)

        bridge = replace(
            bridge,
            status="needs_review",
            resolved=None,
            candidates=(),
            plan_item=replace(
                bridge.plan_item,
                conflicts=(
                    ImportConflict(
                        field="imdb_id",
                        values=("tt1000001", "tt1000002"),
                        message="Synthetic retained conflict.",
                    ),
                ),
            ),
        )

        result = preview(
            series(900, imdb_id="tt1000001"),
            bridge,
            series(200, imdb_id="tt1000002"),
        )

        self.assertEqual(result.review_count, 3)

        for item in result.items:
            self.assert_blocked(item)

        self.assertIn(
            "source_conflict_imdb_id",
            {
                notice.code
                for notice in result.items[1].notices
            },
        )

    def test_unrelated_verified_record_remains_eligible(self):
        result = preview(
            series(900, imdb_id="tt1000001"),
            series(200, imdb_id="tt1000001"),
            series(
                300,
                imdb_id="tt1000003",
                title="Unrelated Show",
            ),
        )

        self.assertEqual(result.review_count, 2)

        self.assert_blocked(result.items[0])
        self.assert_blocked(result.items[1])

        unrelated = result.items[2]

        self.assertFalse(unrelated.needs_review)
        self.assertTrue(unrelated.has_changes)
        self.assertEqual(unrelated.tmdb_id, 300)

        self.assertEqual(result.media_add_count, 1)
        self.assertEqual(result.state_add_count, 1)
        self.assertEqual(result.rating_add_count, 1)

    def test_original_resolution_evidence_preserved(self):
        records = (
            series(900, imdb_id="tt1000001"),
            series(200, imdb_id="tt1000001"),
        )

        result = preview(*records)

        for original, planned in zip(
            records,
            result.items,
            strict=True,
        ):
            self.assertIs(planned.resolution, original)
            self.assertEqual(original.status, "resolved")
            self.assertIsNotNone(original.resolved)
            self.assert_blocked(planned)

    def test_conflicting_episode_history_cannot_add_progress(self):
        result = preview(
            series(900, imdb_id="tt1000001"),
            resolved(
                200,
                imdb_id="tt1000001",
                media_type="episode",
                season=1,
                episode=2,
                watched=True,
            ),
        )

        self.assertEqual(result.review_count, 2)
        self.assertEqual(result.episode_add_count, 0)

        for item in result.items:
            self.assert_blocked(item)

    def test_consistent_series_and_episode_reconcile_normally(self):
        result = preview(
            series(900, imdb_id="tt1000001"),
            resolved(
                900,
                imdb_id="tt1000001",
                media_type="episode",
                season=1,
                episode=2,
                watched=True,
            ),
        )

        self.assertEqual(result.review_count, 0)
        self.assertEqual(result.media_add_count, 1)
        self.assertEqual(result.state_add_count, 1)
        self.assertEqual(result.rating_add_count, 1)
        self.assertEqual(result.episode_add_count, 1)

        self.assertEqual(
            result.items[1].episode_additions,
            ((1, 2),),
        )

    def test_existing_personal_state_remains_unchanged(self):
        existing = ExistingUserSnapshot(
            user_id=1,
            states={
                ("tv", 900): ExistingPersonalState(
                    watchlist=False,
                    viewing_status="watching",
                    updated_at="2026-01-01",
                )
            },
            ratings={
                ("tv", 900): ExistingRating(
                    rating=7,
                    rated_at="2026-01-01",
                )
            },
            episodes={
                900: frozenset({(1, 1)}),
            },
            media=frozenset({("tv", 900)}),
        )

        original_states = dict(existing.states)
        original_ratings = dict(existing.ratings)
        original_episodes = dict(existing.episodes)

        result = preview(
            series(900, imdb_id="tt1000001"),
            series(200, imdb_id="tt1000001"),
            existing=existing,
        )

        self.assertEqual(result.review_count, 2)

        for item in result.items:
            self.assert_blocked(item)

        self.assertEqual(existing.states, original_states)
        self.assertEqual(existing.ratings, original_ratings)
        self.assertEqual(existing.episodes, original_episodes)

    def test_movie_and_tv_namespaces_remain_distinct(self):
        result = preview(
            series(900, imdb_id="tt1000001"),
            resolved(
                900,
                media_type="movie",
                imdb_id="tt1000001",
                watched=True,
            ),
        )

        self.assertEqual(result.review_count, 0)
        self.assertEqual(result.media_add_count, 2)
        self.assertEqual(result.state_add_count, 2)

    def test_unselected_candidates_do_not_create_conflict(self):
        first = series(900)
        second = series(200)

        first = replace(
            first,
            candidates=(
                first.resolved,
                second.resolved,
            ),
        )

        result = preview(first, second)

        self.assertEqual(result.review_count, 0)
        self.assertEqual(result.media_add_count, 2)
        self.assertEqual(result.state_add_count, 2)

    def test_conflict_explanation_is_bounded(self):
        records = tuple(
            series(
                tmdb_id,
                imdb_id="tt1000001",
            )
            for tmdb_id in range(100, 200)
        )

        result = preview(*records)

        self.assertEqual(result.review_count, 100)

        for item in result.items:
            self.assert_blocked(item)

            notice = next(
                notice
                for notice in item.notices
                if notice.code == "canonical_identity_conflict"
            )

            self.assertLess(len(notice.message), 500)
            self.assertIn("+96 more", notice.message)


if __name__ == "__main__":
    unittest.main()
