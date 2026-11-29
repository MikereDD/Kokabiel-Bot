"""Regression coverage for canonical identity protection during review."""

from __future__ import annotations

import unittest
from dataclasses import replace

from imports.resolve import ResolutionCandidate
from imports.review import (
    ReviewDecision,
    ReviewDecisionError,
    candidate_selectable,
    recalculate_reviewed_import,
)
from imports.selective import build_selective_import_preview
from tests.test_import_selective import (
    empty_snapshot,
    resolution,
    resolved,
    unresolved,
)


def ambiguous_series():
    original = unresolved(
        media_type="tv",
        title="Ambiguous Series",
    )

    return replace(
        original,
        status="needs_review",
        method="title_year",
        candidates=(
            ResolutionCandidate(
                media_type="tv",
                tmdb_id=200,
                title="Series A",
                year="2020",
            ),
            ResolutionCandidate(
                media_type="tv",
                tmdb_id=201,
                title="Series B",
                year="2020",
            ),
        ),
    )


def with_tracker_claim(item):
    return replace(
        item,
        plan_item=replace(
            item.plan_item,
            proposed=replace(
                item.plan_item.proposed,
                simkl_id=500,
            ),
        ),
    )


def verified_selection(item, index):
    return replace(
        item,
        status="resolved",
        method="tmdb_id",
        resolved=item.candidates[index],
        candidates=item.candidates,
        reason=(
            "Explicitly selected and reverified TMDB identity."
        ),
    )


class CanonicalReviewBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = empty_snapshot()

        self.unrelated = resolved(
            "movie", 100, "Unrelated Film"
        )

    def conflicting_preview(self):
        first = resolved(
            "tv", 200, "Series A",
            imdb_id="tt1000001",
            status="completed",
        )

        second = resolved(
            "tv", 201, "Series B",
            imdb_id="tt1000001",
            simkl_id=500,
            status="completed",
        )

        episode = resolved(
            "episode", 201, "Series B",
            simkl_id=500,
            season=1,
            episode=1,
        )

        return build_selective_import_preview(
            resolution(
                first,
                second,
                episode,
                self.unrelated,
            ),
            self.snapshot,
        )

    def selection_preview(self):
        ambiguous = with_tracker_claim(
            ambiguous_series()
        )

        linked = resolved(
            "episode", 201, "Series B",
            simkl_id=500,
            season=1,
            episode=1,
        )

        selective = build_selective_import_preview(
            resolution(
                ambiguous,
                linked,
                self.unrelated,
            ),
            self.snapshot,
        )

        return ambiguous, selective

    def recalculate(
        self,
        selective,
        decisions=(),
        verified=None,
    ):
        return recalculate_reviewed_import(
            selective.full,
            decisions,
            self.snapshot,
            selective=selective,
            verified_selections=(
                {} if verified is None else verified
            ),
        )

    def assert_only_unrelated(self, result):
        self.assertEqual(result.eligible.review_count, 0)

        self.assertEqual(
            tuple(
                item.resolution
                for item in result.eligible.items
            ),
            (self.unrelated,),
        )

        self.assertEqual(
            result.eligible.raw_record_count, 1
        )

        self.assertEqual(
            result.eligible.episode_add_count, 0
        )

        self.assertEqual(
            result.eligible.rating_add_count, 0
        )

        self.assertEqual(
            result.eligible.media_add_count, 1
        )

        self.assertEqual(
            result.eligible.state_add_count, 1
        )

    def test_recalculation_preserves_canonical_blockers(self):
        selective = self.conflicting_preview()

        self.assertEqual(selective.full.review_count, 3)

        result = self.recalculate(selective)

        self.assertEqual(
            result.remaining_review, (0, 1, 2)
        )

        self.assertEqual(
            result.excluded_indexes, (0, 1, 2)
        )

        self.assertEqual(
            result.excluded_raw_record_count, 3
        )

        self.assert_only_unrelated(result)

    def test_skipping_one_member_does_not_release_component(self):
        selective = self.conflicting_preview()

        result = self.recalculate(
            selective,
            (ReviewDecision(0),),
        )

        self.assertEqual(result.explicitly_skipped, (0,))
        self.assertEqual(result.remaining_review, (1, 2))
        self.assertEqual(result.dependency_excluded, ())
        self.assertEqual(result.excluded_indexes, (0, 1, 2))
        self.assertEqual(result.excluded_raw_record_count, 3)

        self.assert_only_unrelated(result)

    def test_skipping_all_members_preserves_exact_accounting(self):
        selective = self.conflicting_preview()

        result = self.recalculate(
            selective,
            tuple(
                ReviewDecision(index)
                for index in range(3)
            ),
        )

        self.assertEqual(
            result.explicitly_skipped, (0, 1, 2)
        )

        self.assertEqual(result.remaining_review, ())
        self.assertEqual(result.dependency_excluded, ())
        self.assertEqual(result.excluded_raw_record_count, 3)

        self.assert_only_unrelated(result)

    def test_resolved_conflict_cannot_be_manually_reselected(self):
        selective = self.conflicting_preview()

        for index in range(3):
            with self.subTest(index=index):
                self.assertFalse(
                    candidate_selectable(
                        selective.full.items[index], 0
                    )
                )

                with self.assertRaises(ReviewDecisionError):
                    self.recalculate(
                        selective,
                        (ReviewDecision(index, 0),),
                    )

    def test_manual_selection_can_create_canonical_conflict(self):
        ambiguous, selective = self.selection_preview()

        self.assertTrue(
            candidate_selectable(
                selective.full.items[0], 0
            )
        )

        verified = verified_selection(ambiguous, 0)

        result = self.recalculate(
            selective,
            (ReviewDecision(0, 0),),
            {0: verified},
        )

        self.assertEqual(result.verified_selections, (0,))
        self.assertEqual(result.remaining_review, (0, 1))
        self.assertEqual(result.excluded_indexes, (0, 1))
        self.assertEqual(result.excluded_raw_record_count, 2)

        self.assert_only_unrelated(result)

    def test_consistent_selection_can_release_valid_component(self):
        ambiguous, selective = self.selection_preview()

        self.assertTrue(
            candidate_selectable(
                selective.full.items[0], 1
            )
        )

        verified = verified_selection(ambiguous, 1)

        result = self.recalculate(
            selective,
            (ReviewDecision(0, 1),),
            {0: verified},
        )

        self.assertEqual(result.verified_selections, (0,))
        self.assertEqual(result.remaining_review, ())
        self.assertEqual(result.excluded_indexes, ())
        self.assertEqual(result.eligible.review_count, 0)
        self.assertEqual(result.eligible.raw_record_count, 3)
        self.assertEqual(result.eligible.episode_add_count, 1)

    def test_selection_cannot_remove_original_identifier_claims(self):
        ambiguous = with_tracker_claim(
            ambiguous_series()
        )

        selective = build_selective_import_preview(
            resolution(ambiguous, self.unrelated),
            self.snapshot,
        )

        verified = verified_selection(ambiguous, 0)

        forged = replace(
            verified,
            plan_item=replace(
                verified.plan_item,
                proposed=replace(
                    verified.plan_item.proposed,
                    simkl_id=None,
                ),
            ),
        )

        with self.assertRaises(ReviewDecisionError):
            self.recalculate(
                selective,
                (ReviewDecision(0, 0),),
                {0: forged},
            )

    def test_selection_cannot_remove_original_candidates(self):
        ambiguous = ambiguous_series()

        selective = build_selective_import_preview(
            resolution(ambiguous, self.unrelated),
            self.snapshot,
        )

        verified = verified_selection(ambiguous, 0)

        forged = replace(
            verified,
            candidates=(verified.resolved,),
        )

        with self.assertRaises(ReviewDecisionError):
            self.recalculate(
                selective,
                (ReviewDecision(0, 0),),
                {0: forged},
            )


if __name__ == "__main__":
    unittest.main()
