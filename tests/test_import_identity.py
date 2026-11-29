"""Regression tests for strong canonical identity relationships."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import permutations
from time import perf_counter

from imports.identity import canonical_identity_conflicts
from imports.models import NormalizedImportRecord
from imports.resolve import (
    ResolutionCandidate,
    ResolvedImportItem,
)
from tests.test_import_resolution import item


def resolved(
    tmdb_id,
    *,
    media_type="tv",
    source="simkl",
    title="Example Show",
    **claims,
):
    record = NormalizedImportRecord(
        source=source,
        media_type=media_type,
        title=title,
        year=2020,
        **claims,
    )

    canonical_type = (
        "tv"
        if media_type in {"tv", "season", "episode"}
        else media_type
    )

    candidate = ResolutionCandidate(
        canonical_type,
        tmdb_id,
        title,
        "2020",
    )

    return ResolvedImportItem(
        plan_item=item(record),
        status="resolved",
        method="tmdb_id",
        resolved=candidate,
        candidates=(candidate,),
        reason="Synthetic verified identity.",
    )


CONFLICT = (("tv", 200), ("tv", 900))


class CanonicalIdentityTests(unittest.TestCase):

    def assert_conflicts(self, records, expected):
        original = tuple(records)

        actual = canonical_identity_conflicts(original)

        self.assertEqual(actual, expected)
        self.assertEqual(
            canonical_identity_conflicts(original),
            actual,
        )

    def test_shared_imdb_parent_and_episode(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(
                    200,
                    media_type="episode",
                    imdb_id="tt100",
                    season=1,
                    episode=1,
                ),
            ),
            {0: CONFLICT, 1: CONFLICT},
        )

    def test_shared_tvdb(self):
        self.assert_conflicts(
            (
                resolved(900, tvdb_id=500),
                resolved(200, tvdb_id=500),
            ),
            {0: CONFLICT, 1: CONFLICT},
        )

    def test_shared_simkl(self):
        self.assert_conflicts(
            (
                resolved(900, simkl_id=500),
                resolved(200, simkl_id=500),
            ),
            {0: CONFLICT, 1: CONFLICT},
        )

    def test_shared_trakt(self):
        self.assert_conflicts(
            (
                resolved(
                    900, source="trakt", trakt_id=500
                ),
                resolved(
                    200, source="trakt", trakt_id=500
                ),
            ),
            {0: CONFLICT, 1: CONFLICT},
        )

    def test_matching_titles_are_not_identity_proof(self):
        self.assert_conflicts(
            (
                resolved(900),
                resolved(200),
            ),
            {},
        )

    def test_convergent_parent_and_episode(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(
                    900,
                    media_type="episode",
                    imdb_id="tt100",
                    season=1,
                    episode=1,
                ),
            ),
            {},
        )

    def test_movie_and_tv_namespaces_are_distinct(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(
                    900,
                    media_type="movie",
                    imdb_id="tt100",
                ),
            ),
            {},
        )

    def test_transitive_strong_identity_relationship(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(
                    900,
                    imdb_id="tt100",
                    tvdb_id=500,
                ),
                resolved(200, tvdb_id=500),
            ),
            {
                0: CONFLICT,
                1: CONFLICT,
                2: CONFLICT,
            },
        )

    def test_unrelated_identity_remains_independent(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(200, imdb_id="tt100"),
                resolved(300, imdb_id="tt300"),
            ),
            {0: CONFLICT, 1: CONFLICT},
        )

    def test_unresolved_claims_connect_components(self):
        bridge = replace(
            resolved(
                900,
                imdb_id="tt100",
                tvdb_id=500,
            ),
            status="needs_review",
            resolved=None,
        )

        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                bridge,
                resolved(200, tvdb_id=500),
            ),
            {
                0: CONFLICT,
                1: CONFLICT,
                2: CONFLICT,
            },
        )

    def test_unselected_candidates_do_not_connect(self):
        first = resolved(900, imdb_id="tt100")
        second = resolved(200, imdb_id="tt200")

        first = replace(
            first,
            candidates=(
                first.resolved,
                second.resolved,
            ),
        )

        self.assert_conflicts(
            (first, second),
            {},
        )

    def test_tracker_identifiers_are_source_scoped(self):
        self.assert_conflicts(
            (
                resolved(
                    900,
                    source="simkl",
                    simkl_id=500,
                ),
                resolved(
                    200,
                    source="trakt",
                    simkl_id=500,
                ),
            ),
            {},
        )

    def test_canonical_identity_connects_equivalent_records(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(900, tvdb_id=500),
                resolved(200, tvdb_id=500),
            ),
            {
                0: CONFLICT,
                1: CONFLICT,
                2: CONFLICT,
            },
        )

    def test_empty_input(self):
        self.assert_conflicts((), {})

    def test_record_order_does_not_change_conflicts(self):
        records = (
            resolved(900, imdb_id="tt100"),
            resolved(
                900,
                imdb_id="tt100",
                tvdb_id=500,
            ),
            resolved(200, tvdb_id=500),
            resolved(300, imdb_id="tt300"),
        )

        for order in permutations(range(4)):
            with self.subTest(order=order):
                incoming = tuple(
                    records[index]
                    for index in order
                )

                expected = {
                    position: CONFLICT
                    for position, original in enumerate(order)
                    if original != 3
                }

                self.assert_conflicts(
                    incoming,
                    expected,
                )

    def test_multiple_conflicting_components(self):
        second_conflict = (
            ("tv", 400),
            ("tv", 500),
        )

        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                resolved(400, tvdb_id=800),
                resolved(200, imdb_id="tt100"),
                resolved(500, tvdb_id=800),
                resolved(300),
            ),
            {
                0: CONFLICT,
                1: second_conflict,
                2: CONFLICT,
                3: second_conflict,
            },
        )

    def test_imdb_identifier_normalization(self):
        self.assert_conflicts(
            (
                resolved(900, imdb_id=" TT100 "),
                resolved(200, imdb_id="tt100"),
            ),
            {0: CONFLICT, 1: CONFLICT},
        )

    def test_unknown_unresolved_does_not_bridge_namespaces(self):
        unknown = replace(
            resolved(
                900,
                media_type="unknown",
                imdb_id="tt100",
                tvdb_id=500,
            ),
            status="needs_review",
            resolved=None,
        )

        self.assert_conflicts(
            (
                resolved(
                    900,
                    media_type="movie",
                    imdb_id="tt100",
                ),
                unknown,
                resolved(200, tvdb_id=500),
            ),
            {},
        )

    def test_identifier_systems_do_not_collide(self):
        self.assert_conflicts(
            (
                resolved(900, tvdb_id=500),
                resolved(200, simkl_id=500),
                resolved(300, trakt_id=500),
            ),
            {},
        )

    def test_large_import_isolates_conflicting_records(self):
        count = 15000

        records = tuple(
            resolved(
                index + 10000,
                title=f"Independent Show {index}",
                imdb_id=f"tt{index + 1000000}",
            )
            for index in range(count)
        )

        records += (
            resolved(900, imdb_id="tt100"),
            resolved(
                200,
                media_type="episode",
                imdb_id="tt100",
                season=1,
                episode=1,
            ),
        )

        started = perf_counter()

        actual = canonical_identity_conflicts(records)

        elapsed = perf_counter() - started

        self.assertEqual(
            actual,
            {
                count: CONFLICT,
                count + 1: CONFLICT,
            },
        )

        print(
            "IDENTITY SCALE:",
            f"records={len(records)}",
            f"conflicting_records={len(actual)}",
            f"elapsed={elapsed:.6f}s",
        )



    def conflict_bridge(self, field, values, **claims):
        from imports.merge import ImportConflict

        bridge = resolved(900, **claims)

        return replace(
            bridge,
            status="needs_review",
            resolved=None,
            plan_item=replace(
                bridge.plan_item,
                conflicts=(
                    ImportConflict(
                        field=field,
                        values=tuple(values),
                        message="Synthetic retained conflict.",
                    ),
                ),
            ),
        )

    def test_retained_imdb_claims_connect_components(self):
        bridge = self.conflict_bridge(
            "imdb_id",
            ("tt100", "tt200"),
            imdb_id="tt100",
        )

        self.assert_conflicts(
            (
                resolved(900, imdb_id="tt100"),
                bridge,
                resolved(200, imdb_id="tt200"),
            ),
            {
                0: CONFLICT,
                1: CONFLICT,
                2: CONFLICT,
            },
        )

    def test_retained_tmdb_claims_connect_components(self):
        bridge = self.conflict_bridge(
            "tmdb_id",
            ("900", "200"),
        )

        self.assert_conflicts(
            (
                resolved(900),
                bridge,
                resolved(200),
            ),
            {
                0: CONFLICT,
                1: CONFLICT,
                2: CONFLICT,
            },
        )

    def test_retained_tvdb_claims_connect_components(self):
        bridge = self.conflict_bridge(
            "tvdb_id",
            ("500", "600"),
            tvdb_id=500,
        )

        self.assert_conflicts(
            (
                resolved(900, tvdb_id=500),
                bridge,
                resolved(200, tvdb_id=600),
            ),
            {
                0: CONFLICT,
                1: CONFLICT,
                2: CONFLICT,
            },
        )

    def test_retained_tracker_claims_connect_components(self):
        for field in ("simkl_id", "trakt_id"):
            with self.subTest(field=field):
                bridge = self.conflict_bridge(
                    field,
                    ("500", "600"),
                    **{field: 500},
                )

                self.assert_conflicts(
                    (
                        resolved(900, **{field: 500}),
                        bridge,
                        resolved(200, **{field: 600}),
                    ),
                    {
                        0: CONFLICT,
                        1: CONFLICT,
                        2: CONFLICT,
                    },
                )

    def test_retained_title_claims_do_not_connect(self):
        bridge = self.conflict_bridge(
            "title",
            ("First Show", "Second Show"),
        )

        self.assert_conflicts(
            (
                resolved(900, title="First Show"),
                bridge,
                resolved(200, title="Second Show"),
            ),
            {},
        )

    def test_retained_rating_claims_do_not_connect(self):
        bridge = self.conflict_bridge(
            "rating",
            ("5", "9"),
        )

        self.assert_conflicts(
            (
                resolved(900, rating=5),
                bridge,
                resolved(200, rating=9),
            ),
            {},
        )

    def test_conflict_claims_do_not_establish_resolution(self):
        bridge = self.conflict_bridge(
            "tmdb_id",
            ("900", "200"),
        )

        self.assert_conflicts(
            (bridge,),
            {},
        )

        self.assert_conflicts(
            (
                resolved(900),
                bridge,
            ),
            {},
        )

    def test_retained_claims_preserve_tracker_source_scope(self):
        bridge = self.conflict_bridge(
            "simkl_id",
            ("500", "600"),
        )

        self.assert_conflicts(
            (
                resolved(
                    900,
                    source="simkl",
                    simkl_id=500,
                ),
                bridge,
                resolved(
                    200,
                    source="trakt",
                    simkl_id=600,
                ),
            ),
            {},
        )


if __name__ == "__main__":
    unittest.main()
