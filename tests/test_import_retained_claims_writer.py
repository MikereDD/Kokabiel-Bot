"""Verify retained source identity conflicts at the final writer."""

from __future__ import annotations

import unittest

from dataclasses import replace

from imports.db_apply import ImportPreviewStaleError
from imports.db_preview import build_database_preview

from imports.selective import (
    build_selective_import_preview,
)

from tests import test_import_canonical_writer as fixture
from tests import test_import_canonical_preview as canonical


class RetainedClaimsWriterTests(
    fixture.CanonicalWriterBoundaryTests
):
    def retained_source(self, field, values):
        conflict_class = canonical.ImportConflict

        left_claim = {}
        right_claim = {}

        if field != "tmdb_id":
            if field == "imdb_id":
                left_claim[field] = values[0]
                right_claim[field] = values[1]
            else:
                left_claim[field] = int(values[0])
                right_claim[field] = int(values[1])

        left = fixture.resolved(
            "tv",
            900,
            "First Series",
            status="completed",
            rating=9.0,
            **left_claim,
        )

        right = fixture.resolved(
            "tv",
            200,
            "Second Series",
            status="completed",
            rating=7.0,
            **right_claim,
        )

        bridge = fixture.resolved(
            "tv",
            700,
            "Unresolved Bridge",
        )

        bridge = replace(
            bridge,
            status="needs_review",
            resolved=None,
            candidates=(),
            plan_item=replace(
                bridge.plan_item,
                conflicts=(
                    conflict_class(
                        field=field,
                        values=values,
                        message=(
                            "Synthetic retained identity conflict."
                        ),
                    ),
                ),
            ),
        )

        unrelated = fixture.resolved(
            "movie",
            100,
            "Verified Film",
            rating=8.0,
        )

        return fixture.resolution(
            left,
            bridge,
            right,
            unrelated,
        )

    def assert_retained_claim_rejected(
        self,
        field,
        values,
    ):
        source = self.retained_source(
            field,
            values,
        )

        preview = build_database_preview(
            source,
            self.snapshot(),
        )

        self.assertEqual(
            preview.review_count,
            3,
        )

        for item in preview.items[:3]:
            self.assertTrue(item.needs_review)
            self.assertFalse(item.has_changes)

            self.assertIn(
                "canonical_identity_conflict",
                {
                    notice.code
                    for notice in item.notices
                },
            )

        self.assertIn(
            "source_conflict_" + field,
            {
                notice.code
                for notice in preview.items[1].notices
            },
        )

        forged = self.strip_review_notices(preview)

        self.assertEqual(
            forged.review_count,
            0,
        )

        # Attempt to force actual writes for both
        # contradictory resolved titles.
        items = list(forged.items)

        for index, rating in (
            (0, 9),
            (2, 7),
        ):
            items[index] = replace(
                items[index],
                media_action="add",
                state_action="add",
                after_status="completed",
                rating_action="add",
                proposed_rating=rating,
            )

        forged = replace(
            forged,
            items=tuple(items),
        )

        self.assertEqual(
            forged.review_count,
            0,
        )

        self.assertEqual(
            forged.items[1].resolution.plan_item
            .conflicts[0].values,
            values,
        )

        self.assert_rejected_without_mutation(
            forged,
            ImportPreviewStaleError,
        )

        # Positive control: the unrelated verified
        # film must remain importable.
        selective = build_selective_import_preview(
            source,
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

        print(
            f"PASS: Retained {field} claims enforced "
            "at the transactional writer."
        )

    def test_retained_writer_imdb(self):
        self.assert_retained_claim_rejected(
            "imdb_id",
            ("tt1000001", "tt1000002"),
        )

    def test_retained_writer_tmdb(self):
        self.assert_retained_claim_rejected(
            "tmdb_id",
            ("900", "200"),
        )

    def test_retained_writer_tvdb(self):
        self.assert_retained_claim_rejected(
            "tvdb_id",
            ("500", "600"),
        )

    def test_retained_writer_simkl(self):
        self.assert_retained_claim_rejected(
            "simkl_id",
            ("500", "600"),
        )

    def test_retained_writer_trakt(self):
        self.assert_retained_claim_rejected(
            "trakt_id",
            ("500", "600"),
        )



def load_tests(loader, standard_tests, pattern):
    """Discover only this module's new writer boundary tests."""

    names = sorted(
        name
        for name in RetainedClaimsWriterTests.__dict__
        if name.startswith('test_retained_writer_')
    )

    return unittest.TestSuite(
        RetainedClaimsWriterTests(name)
        for name in names
    )


if __name__ == "__main__":
    unittest.main()
