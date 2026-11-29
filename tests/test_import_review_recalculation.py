from __future__ import annotations

import unittest

from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from imports.db_preview import (
    ExistingPersonalState,
    ExistingRating,
)
from imports.review import (
    ReviewDecision,
    ReviewDecisionError,
    bulk_skip_review_records,
    recalculate_reviewed_import,
    verify_review_selections,
)
from imports.resolve import ResolutionCandidate
from imports.selective import build_selective_import_preview

from tests.test_import_selective import (
    empty_snapshot,
    resolution,
    resolved,
    unresolved,
)


def ambiguous(**fields):
    record = unresolved(
        media_type="movie",
        title="Ambiguous Film",
        **fields,
    )

    return replace(
        record,
        status="needs_review",
        candidates=(
            ResolutionCandidate(
                media_type="movie",
                tmdb_id=900,
                title="Candidate Film",
                year="2020",
            ),
        ),
    )


def fresh_result():
    return NS(
        media_type="movie",
        tmdb_id=900,
        title="Candidate Film",
        original_title="Candidate Film",
        year="2020",
    )


def fake_tmdb():
    return NS(
        lookup_result=AsyncMock(
            return_value=fresh_result()
        ),
        find_by_imdb=AsyncMock(
            return_value=[fresh_result()]
        ),
        find_by_tvdb=AsyncMock(
            return_value=[]
        ),
    )


class RecalculationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = empty_snapshot()

        self.selective = build_selective_import_preview(
            resolution(
                resolved("movie", 100, "Verified Film"),
                resolved(
                    "tv", 200, "Series",
                    status="dropped",
                    record_count=3,
                ),
                resolved(
                    "episode", 200, "Series",
                    season=1,
                    episode=1,
                ),
                unresolved(
                    media_type="movie",
                    title="Missing Film",
                ),
            ),
            self.snapshot,
        )

        self.original = self.selective.full

    def calculate(
        self,
        decisions=(),
        snapshot=None,
        verified=None,
    ):
        return recalculate_reviewed_import(
            self.original,
            decisions,
            snapshot or self.snapshot,
            selective=self.selective,
            verified_selections=verified or {},
        )

    def test_bulk_skip_does_not_require_individual_review(self):
        decisions = bulk_skip_review_records(
            self.original,
            (),
            selective=self.selective,
        )

        self.assertEqual(
            decisions,
            (
                ReviewDecision(1),
                ReviewDecision(3),
            ),
        )

    def test_skipped_parent_does_not_release_episodes(self):
        result = self.calculate(
            (ReviewDecision(1),)
        )

        self.assertEqual(result.explicitly_skipped, (1,))
        self.assertEqual(result.dependency_excluded, (2,))
        self.assertEqual(result.remaining_review, (3,))
        self.assertEqual(result.eligible.episode_add_count, 0)

    def test_bulk_skip_preserves_unrelated_verified_changes(self):
        decisions = bulk_skip_review_records(
            self.original,
            (),
            selective=self.selective,
        )

        result = self.calculate(decisions)

        self.assertEqual(result.remaining_review, ())
        self.assertEqual(result.eligible.media_add_count, 1)
        self.assertTrue(result.has_changes)

    def test_exact_source_accounting(self):
        result = self.calculate(
            (
                ReviewDecision(1),
                ReviewDecision(3),
            )
        )

        self.assertEqual(
            result.eligible.raw_record_count, 1
        )

        self.assertEqual(
            result.excluded_raw_record_count, 5
        )

        self.assertEqual(
            result.eligible.raw_record_count
            + result.excluded_raw_record_count,
            self.original.raw_record_count,
        )

    def test_current_database_state_prevents_duplicate_import(self):
        snapshot = replace(
            self.snapshot,
            states={
                ("movie", 100): ExistingPersonalState(
                    watchlist=False,
                    viewing_status="watched",
                    updated_at="2026-01-01",
                ),
            },
            media=frozenset({("movie", 100)}),
        )

        result = self.calculate(snapshot=snapshot)

        self.assertFalse(result.has_changes)
        self.assertEqual(result.eligible.media_add_count, 0)

    def test_other_user_snapshot_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate(
                snapshot=replace(
                    self.snapshot,
                    user_id=999,
                )
            )

    def test_duplicate_decisions_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate(
                (
                    ReviewDecision(1),
                    ReviewDecision(1),
                )
            )

    def test_forged_unrelated_exclusion_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate((ReviewDecision(0),))

    def test_no_decisions_matches_existing_selective_engine(self):
        result = self.calculate()

        self.assertEqual(
            result.eligible,
            self.selective.eligible,
        )

    def test_original_preview_and_snapshot_remain_unchanged(self):
        before = self.original

        self.calculate((ReviewDecision(1),))

        self.assertIs(self.selective.full, before)
        self.assertEqual(self.snapshot.states, {})
        self.assertEqual(self.snapshot.ratings, {})
        self.assertEqual(self.snapshot.episodes, {})

    def test_all_excluded_is_safe_noop(self):
        selective = build_selective_import_preview(
            resolution(
                unresolved(
                    media_type="movie",
                    title="Missing",
                )
            ),
            self.snapshot,
        )

        result = recalculate_reviewed_import(
            selective.full,
            (ReviewDecision(0),),
            self.snapshot,
            selective=selective,
            verified_selections={},
        )

        self.assertEqual(result.eligible.items, ())
        self.assertFalse(result.has_changes)
        self.assertEqual(result.excluded_raw_record_count, 1)


class CandidateVerificationTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        self.snapshot = empty_snapshot()

        self.selective = build_selective_import_preview(
            resolution(ambiguous()),
            self.snapshot,
        )

        self.original = self.selective.full
        self.decisions = (ReviewDecision(0, 0),)
        self.tmdb = fake_tmdb()

    async def verify(self):
        return await verify_review_selections(
            self.original,
            self.decisions,
            selective=self.selective,
            tmdb=self.tmdb,
        )

    def calculate(self, verified, snapshot=None):
        return recalculate_reviewed_import(
            self.original,
            self.decisions,
            snapshot or self.snapshot,
            selective=self.selective,
            verified_selections=verified,
        )

    async def test_selected_identity_is_freshly_verified(self):
        verified = await self.verify()

        self.tmdb.lookup_result.assert_awaited_once_with(
            "movie", 900
        )

        result = self.calculate(verified)

        self.assertEqual(result.verified_selections, (0,))
        self.assertEqual(result.eligible.review_count, 0)
        self.assertEqual(
            result.eligible.items[0].tmdb_id, 900
        )

    async def test_missing_verification_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate({})

    async def test_changed_tmdb_identity_rejected(self):
        self.tmdb.lookup_result.return_value.tmdb_id = 901

        with self.assertRaisesRegex(
            ReviewDecisionError,
            "Selected TMDB identity changed",
        ) as caught:
            await self.verify()

        self.assertIn(
            "start a new import",
            str(caught.exception),
        )

    async def test_changed_candidate_metadata_rejected(self):
        self.tmdb.lookup_result.return_value.title = "Changed"

        with self.assertRaisesRegex(
            ReviewDecisionError,
            "Selected TMDB metadata changed",
        ) as caught:
            await self.verify()

        self.assertIn(
            "re-upload the export",
            str(caught.exception),
        )


    async def test_changed_release_year_requires_fresh_import(self):
        self.tmdb.lookup_result.return_value.year = "2021"

        with self.assertRaisesRegex(
            ReviewDecisionError,
            "Selected TMDB metadata changed",
        ) as caught:
            await self.verify()

        self.assertIn(
            "re-upload the export",
            str(caught.exception),
        )

    async def test_changed_media_namespace_is_identity_failure(self):
        self.tmdb.lookup_result.return_value.media_type = "tv"

        with self.assertRaisesRegex(
            ReviewDecisionError,
            "Selected TMDB identity changed",
        ) as caught:
            await self.verify()

        self.assertIn(
            "start a new import",
            str(caught.exception),
        )

    async def test_metadata_drift_does_not_mutate_original_candidate(self):
        original = self.original.items[0].resolution
        candidate = original.candidates[0]

        self.tmdb.lookup_result.return_value.title = "Renamed Film"

        for _ in range(3):
            with self.assertRaisesRegex(
                ReviewDecisionError,
                "re-upload the export",
            ):
                await self.verify()

        self.assertIs(
            self.original.items[0].resolution,
            original,
        )

        self.assertEqual(
            original.candidates[0],
            candidate,
        )

        self.assertEqual(candidate.title, "Candidate Film")

        self.assertEqual(
            self.tmdb.lookup_result.await_count,
            3,
        )

    async def test_metadata_failure_remains_excluded_in_batch(self):
        from imports.review import verify_review_selection_batch

        self.tmdb.lookup_result.return_value.title = "Renamed Film"

        outcome = await verify_review_selection_batch(
            self.original,
            self.decisions,
            selective=self.selective,
            tmdb=self.tmdb,
        )

        self.assertEqual(outcome.verified_indexes, ())
        self.assertEqual(outcome.failed_indexes, (0,))

        self.assertIn(
            "re-upload the export",
            outcome.failures[0].reason,
        )

        result = self.calculate(outcome)

        self.assertEqual(result.remaining_review, (0,))
        self.assertEqual(result.eligible.items, ())
        self.assertEqual(result.explicitly_skipped, ())
        self.assertFalse(result.has_changes)

    async def test_missing_candidate_has_actionable_recovery(self):
        from tmdb import TmdbError

        self.tmdb.lookup_result.side_effect = TmdbError(
            "Synthetic missing identity.",
            status_code=404,
        )

        with self.assertRaisesRegex(
            ReviewDecisionError,
            "no longer exists",
        ) as caught:
            await self.verify()

        self.assertIn(
            "start a new import",
            str(caught.exception),
        )

    async def test_bulk_skip_preserves_selected_candidate(self):
        decisions = bulk_skip_review_records(
            self.original,
            self.decisions,
            selective=self.selective,
        )

        self.assertEqual(decisions, self.decisions)

    async def test_verified_candidate_retains_existing_rating(self):
        selective = build_selective_import_preview(
            resolution(ambiguous(rating=9.0)),
            self.snapshot,
        )

        verified = await verify_review_selections(
            selective.full,
            self.decisions,
            selective=selective,
            tmdb=self.tmdb,
        )

        snapshot = replace(
            self.snapshot,
            ratings={
                ("movie", 900): ExistingRating(
                    rating=5,
                    rated_at="2026-01-01",
                ),
            },
        )

        result = recalculate_reviewed_import(
            selective.full,
            self.decisions,
            snapshot,
            selective=selective,
            verified_selections=verified,
        )

        self.assertEqual(result.remaining_review, (0,))
        self.assertEqual(result.eligible.items, ())
        self.assertFalse(result.has_changes)

    async def test_external_identifier_mismatch_rejected(self):
        selective = build_selective_import_preview(
            resolution(
                ambiguous(imdb_id="tt1234567")
            ),
            self.snapshot,
        )

        self.tmdb.find_by_imdb.return_value = []

        with self.assertRaises(ReviewDecisionError):
            await verify_review_selections(
                selective.full,
                self.decisions,
                selective=selective,
                tmdb=self.tmdb,
            )

    async def test_forged_verified_source_record_rejected(self):
        verified = await self.verify()

        item = verified[0]

        verified[0] = replace(
            item,
            plan_item=replace(
                item.plan_item,
                proposed=replace(
                    item.plan_item.proposed,
                    rating=10.0,
                ),
            ),
        )

        with self.assertRaises(ReviewDecisionError):
            self.calculate(verified)

    async def test_selected_canonical_duplicate_remains_blocked(self):
        selective = build_selective_import_preview(
            resolution(
                ambiguous(),
                resolved(
                    "movie", 900, "Candidate Film"
                ),
            ),
            self.snapshot,
        )

        verified = await verify_review_selections(
            selective.full,
            self.decisions,
            selective=selective,
            tmdb=self.tmdb,
        )

        result = recalculate_reviewed_import(
            selective.full,
            self.decisions,
            self.snapshot,
            selective=selective,
            verified_selections=verified,
        )

        self.assertEqual(result.eligible.items, ())
        self.assertEqual(result.remaining_review, (0, 1))



class BatchVerificationTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        from imports.review import verify_review_selection_batch

        self.verify_batch = verify_review_selection_batch
        self.snapshot = empty_snapshot()

        first = ambiguous()
        second = ambiguous()

        second = replace(
            second,
            plan_item=replace(
                second.plan_item,
                key="synthetic-second",
                proposed=replace(
                    second.plan_item.proposed,
                    title="Second Film",
                    imdb_id="tt2222222",
                ),
            ),
            candidates=tuple(
                replace(
                    candidate,
                    title="Second Film",
                    tmdb_id=candidate.tmdb_id + 100,
                )
                for candidate in second.candidates
            ),
        )

        self.selective = build_selective_import_preview(
            resolution(first, second),
            self.snapshot,
        )

        self.original = self.selective.full

        self.decisions = (
            ReviewDecision(0, 0),
            ReviewDecision(1, 0),
        )

    async def run_batch(self, side_effect, decisions=None):
        from unittest.mock import patch

        with patch(
            "imports.review.verify_selected_candidate",
            side_effect=side_effect,
        ) as verify:
            result = await self.verify_batch(
                self.original,
                self.decisions if decisions is None else decisions,
                selective=self.selective,
                tmdb=object(),
            )

        return result, verify


    def verified_item(self, index):
        prior = self.original.items[index].resolution

        return replace(
            prior,
            status="resolved",
            method="tmdb_id",
            resolved=prior.candidates[0],
            candidates=prior.candidates,
            reason="Explicitly selected and reverified TMDB identity.",
        )

    def outcome(self, verified=(), failed=()):
        from imports.review import (
            SelectionVerificationFailure,
            SelectionVerificationResult,
        )

        return SelectionVerificationResult(
            verified=tuple(
                (index, self.verified_item(index))
                for index in verified
            ),
            failures=tuple(
                SelectionVerificationFailure(
                    item_index=index,
                    reason="Synthetic identity mismatch.",
                )
                for index in failed
            ),
        )

    def calculate_batch(self, outcome):
        return recalculate_reviewed_import(
            self.original,
            self.decisions,
            self.snapshot,
            selective=self.selective,
            verified_selections=outcome,
        )

    def test_partial_verification_recalculates_safe_subset(self):
        outcome = self.outcome(verified=(0,), failed=(1,))
        result = self.calculate_batch(outcome)

        self.assertEqual(result.verified_selections, (0,))
        self.assertEqual(result.remaining_review, (1,))
        self.assertEqual(result.explicitly_skipped, ())
        self.assertEqual(
            result.verification_failures,
            outcome.failures,
        )
        self.assertEqual(
            tuple(item.tmdb_id for item in result.eligible.items),
            (900,),
        )
        self.assertEqual(result.eligible.review_count, 0)

        self.assertEqual(
            result.eligible.raw_record_count
            + result.excluded_raw_record_count,
            self.original.raw_record_count,
        )

    def test_all_failed_verification_produces_no_eligible_changes(self):
        outcome = self.outcome(failed=(0, 1))
        result = self.calculate_batch(outcome)

        self.assertEqual(result.verified_selections, ())
        self.assertEqual(result.remaining_review, (0, 1))
        self.assertEqual(result.eligible.items, ())
        self.assertFalse(result.has_changes)

    def test_all_successful_structured_outcomes_match_strict_mapping(self):
        outcome = self.outcome(verified=(0, 1))

        structured = self.calculate_batch(outcome)
        strict = self.calculate_batch(
            outcome.verified_mapping()
        )

        self.assertEqual(structured, strict)

    def test_missing_outcome_is_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate_batch(
                self.outcome(verified=(0,))
            )

    def test_overlapping_success_and_failure_is_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate_batch(
                self.outcome(
                    verified=(0, 1),
                    failed=(1,),
                )
            )

    def test_duplicate_verified_outcome_is_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate_batch(
                self.outcome(
                    verified=(0, 0),
                    failed=(1,),
                )
            )

    def test_duplicate_failed_outcome_is_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate_batch(
                self.outcome(
                    verified=(0,),
                    failed=(1, 1),
                )
            )

    def test_unknown_failed_index_is_rejected(self):
        with self.assertRaises(ReviewDecisionError):
            self.calculate_batch(
                self.outcome(
                    verified=(0,),
                    failed=(99,),
                )
            )

    def test_forged_successful_identity_is_rejected(self):
        outcome = self.outcome(verified=(0,), failed=(1,))

        forged = replace(
            self.verified_item(0),
            plan_item=self.original.items[1].resolution.plan_item,
        )

        outcome = replace(
            outcome,
            verified=((0, forged),),
        )

        with self.assertRaises(ReviewDecisionError):
            self.calculate_batch(outcome)

    async def test_success_before_failure_is_preserved(self):
        good = self.original.items[0].resolution

        result, verify = await self.run_batch([
            good,
            ReviewDecisionError("Synthetic identity mismatch."),
        ])

        self.assertEqual(result.verified_indexes, (0,))
        self.assertEqual(result.failed_indexes, (1,))
        self.assertEqual(result.verified_mapping(), {0: good})
        self.assertEqual(verify.await_count, 2)
        self.assertEqual(
            result.failures[0].reason,
            "Synthetic identity mismatch.",
        )

    async def test_failure_before_success_does_not_abort_batch(self):
        good = self.original.items[1].resolution

        result, verify = await self.run_batch([
            ReviewDecisionError("Synthetic missing identity."),
            good,
        ])

        self.assertEqual(result.verified_indexes, (1,))
        self.assertEqual(result.failed_indexes, (0,))
        self.assertEqual(result.verified_mapping(), {1: good})
        self.assertEqual(verify.await_count, 2)

    async def test_all_failed_selections_are_reported(self):
        result, verify = await self.run_batch([
            ReviewDecisionError("First failure."),
            ReviewDecisionError("Second failure."),
        ])

        self.assertEqual(result.verified_indexes, ())
        self.assertEqual(result.failed_indexes, (0, 1))
        self.assertEqual(result.verified_mapping(), {})
        self.assertEqual(verify.await_count, 2)

    async def test_explicit_exclusion_does_not_require_verification(self):
        good = self.original.items[1].resolution

        result, verify = await self.run_batch(
            [good],
            decisions=(
                ReviewDecision(0),
                ReviewDecision(1, 0),
            ),
        )

        self.assertEqual(result.verified_indexes, (1,))
        self.assertEqual(result.failed_indexes, ())
        self.assertEqual(verify.await_count, 1)

    async def test_duplicate_decisions_still_fail_closed(self):
        from unittest.mock import patch

        with patch(
            "imports.review.verify_selected_candidate"
        ) as verify:
            with self.assertRaises(ReviewDecisionError):
                await self.verify_batch(
                    self.original,
                    (ReviewDecision(0, 0), ReviewDecision(0, 0)),
                    selective=self.selective,
                    tmdb=object(),
                )

            verify.assert_not_called()

    async def test_service_failure_is_not_an_identity_failure(self):
        from tmdb import TmdbError

        with self.assertRaises(TmdbError):
            await self.run_batch([
                self.original.items[0].resolution,
                TmdbError("Synthetic outage.", status_code=503),
            ])

    async def test_unexpected_exception_propagates(self):
        with self.assertRaises(RuntimeError):
            await self.run_batch([
                RuntimeError("Synthetic internal failure."),
            ])

    async def test_cancellation_propagates(self):
        import asyncio

        with self.assertRaises(asyncio.CancelledError):
            await self.run_batch([
                asyncio.CancelledError(),
            ])



class ExternalIdentityConsistencyTests(
    unittest.IsolatedAsyncioTestCase
):
    def prepare(
        self,
        *,
        media_type="movie",
        title="Candidate Film",
        year=2020,
        method="imdb_id",
        **claims,
    ):
        candidate = ResolutionCandidate(
            media_type=media_type,
            tmdb_id=900,
            title="Candidate Film",
            year="2020",
        )

        item = unresolved(
            media_type=media_type,
            title=title,
            **claims,
        )

        item = replace(
            item,
            status="needs_review",
            method=method,
            candidates=(candidate,),
            plan_item=replace(
                item.plan_item,
                proposed=replace(
                    item.plan_item.proposed,
                    year=year,
                ),
            ),
        )

        self.snapshot = empty_snapshot()

        self.selective = build_selective_import_preview(
            resolution(item),
            self.snapshot,
        )

        self.original = self.selective.full
        self.decisions = (ReviewDecision(0, 0),)

        fresh = NS(
            media_type=media_type,
            tmdb_id=900,
            title="Candidate Film",
            original_title="Original Film",
            year="2020",
        )

        self.tmdb = NS(
            lookup_result=AsyncMock(return_value=fresh),
            find_by_imdb=AsyncMock(return_value=[fresh]),
            find_by_tvdb=AsyncMock(return_value=[fresh]),
        )

    async def verify(self):
        return await verify_review_selections(
            self.original,
            self.decisions,
            selective=self.selective,
            tmdb=self.tmdb,
        )

    async def assert_identity_conflict(self):
        with self.assertRaisesRegex(
            ReviewDecisionError,
            "conflicts with the supplied title or release year",
        ) as caught:
            await self.verify()

        self.assertIn(
            "correct the export and re-upload",
            str(caught.exception),
        )

    async def test_imdb_membership_cannot_override_title_conflict(self):
        self.prepare(
            imdb_id="tt1234567",
            title="Different Film",
        )

        await self.assert_identity_conflict()

        self.tmdb.find_by_imdb.assert_awaited_once_with(
            "tt1234567", limit=8
        )

    async def test_imdb_membership_cannot_override_year_conflict(self):
        self.prepare(
            imdb_id="tt1234567",
            year=1990,
        )

        await self.assert_identity_conflict()

    async def test_tvdb_membership_cannot_override_title_conflict(self):
        self.prepare(
            media_type="tv",
            method="tvdb_id",
            tvdb_id=12345,
            title="Different Series",
        )

        await self.assert_identity_conflict()

        self.tmdb.find_by_tvdb.assert_awaited_once_with(
            12345, limit=8
        )

    async def test_tvdb_membership_cannot_override_year_conflict(self):
        self.prepare(
            media_type="tv",
            method="tvdb_id",
            tvdb_id=12345,
            year=1990,
        )

        await self.assert_identity_conflict()

    async def test_direct_tmdb_id_cannot_override_title_conflict(self):
        self.prepare(
            method="tmdb_id",
            tmdb_id=900,
            title="Different Film",
        )

        await self.assert_identity_conflict()

    async def test_direct_tmdb_id_cannot_override_year_conflict(self):
        self.prepare(
            method="tmdb_id",
            tmdb_id=900,
            year=1990,
        )

        await self.assert_identity_conflict()

    async def test_consistent_external_identity_remains_selectable(self):
        self.prepare(imdb_id="tt1234567")

        verified = await self.verify()

        self.assertEqual(tuple(verified), (0,))
        self.assertEqual(
            verified[0].resolved.tmdb_id,
            900,
        )

    async def test_original_language_title_is_accepted(self):
        self.prepare(
            imdb_id="tt1234567",
            title="Original Film",
        )

        verified = await self.verify()

        self.assertEqual(tuple(verified), (0,))

    async def test_normalized_title_is_accepted(self):
        self.prepare(
            imdb_id="tt1234567",
            title="  CANDIDATE   FILM  ",
        )

        verified = await self.verify()

        self.assertEqual(tuple(verified), (0,))

    async def test_missing_source_year_does_not_prevent_verification(self):
        self.prepare(
            imdb_id="tt1234567",
            year=None,
        )

        verified = await self.verify()

        self.assertEqual(tuple(verified), (0,))

    async def test_title_only_manual_disambiguation_is_preserved(self):
        self.prepare(
            method="title_year",
            title="Alternate Export Title",
        )

        verified = await self.verify()

        self.assertEqual(tuple(verified), (0,))

        self.tmdb.find_by_imdb.assert_not_called()
        self.tmdb.find_by_tvdb.assert_not_called()

    async def test_external_identity_conflict_stays_excluded(self):
        from imports.review import verify_review_selection_batch

        self.prepare(
            imdb_id="tt1234567",
            title="Different Film",
        )

        outcome = await verify_review_selection_batch(
            self.original,
            self.decisions,
            selective=self.selective,
            tmdb=self.tmdb,
        )

        self.assertEqual(outcome.verified_indexes, ())
        self.assertEqual(outcome.failed_indexes, (0,))

        result = recalculate_reviewed_import(
            self.original,
            self.decisions,
            self.snapshot,
            selective=self.selective,
            verified_selections=outcome,
        )

        self.assertEqual(result.remaining_review, (0,))
        self.assertEqual(result.explicitly_skipped, ())
        self.assertEqual(result.eligible.items, ())
        self.assertFalse(result.has_changes)


if __name__ == "__main__":
    unittest.main()
