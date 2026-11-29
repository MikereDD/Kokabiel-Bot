from __future__ import annotations

import unittest

from imports.models import NormalizedImportRecord
from imports.resolve import resolve_import_plan
from tests.test_import_resolution import (
    FakeTmdb,
    item,
    plan,
    result,
)
from tmdb import TmdbError


class TvdbTmdb(FakeTmdb):
    def __init__(self):
        super().__init__()
        self.tvdb = {}
        self.tvdb_calls = 0
        self.imdb_calls = 0
        self.lookup_calls = 0

    async def find_by_tvdb(
        self,
        tvdb_id,
        limit=8,
    ):
        self.tvdb_calls += 1

        value = self.tvdb.get(tvdb_id, [])

        if isinstance(value, Exception):
            raise value

        return value[:limit]

    async def find_by_imdb(
        self,
        imdb_id,
        limit=8,
    ):
        self.imdb_calls += 1
        return await super().find_by_imdb(imdb_id, limit)

    async def lookup_result(
        self,
        media_type,
        tmdb_id,
    ):
        self.lookup_calls += 1
        return await super().lookup_result(
            media_type,
            tmdb_id,
        )


def tvdb_plan(**overrides):
    values = {
        "source": "simkl",
        "media_type": "tv",
        "title": "Example Show",
        "year": 2020,
        "tvdb_id": 300,
    }

    values.update(overrides)

    return plan(
        item(
            NormalizedImportRecord(**values)
        )
    )


class ImportTvdbResolutionTests(
    unittest.IsolatedAsyncioTestCase
):
    async def test_unique_tvdb_identity_resolves(self):
        tmdb = TvdbTmdb()
        tmdb.tvdb[300] = [
            result("tv", 200, "Example Show", 2020)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.resolved_count, 1)
        self.assertEqual(preview.items[0].method, "tvdb_id")
        self.assertEqual(preview.items[0].resolved.tmdb_id, 200)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_tvdb_title_mismatch_requires_review(self):
        tmdb = TvdbTmdb()
        tmdb.tvdb[300] = [
            result("tv", 200, "Different Show", 2020)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.review_count, 1)
        self.assertIsNone(preview.items[0].resolved)

    async def test_tvdb_year_mismatch_requires_review(self):
        tmdb = TvdbTmdb()
        tmdb.tvdb[300] = [
            result("tv", 200, "Example Show", 2021)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.review_count, 1)

    async def test_ambiguous_tvdb_identity_requires_review(self):
        tmdb = TvdbTmdb()
        tmdb.tvdb[300] = [
            result("tv", 200, "Example Show", 2020),
            result("tv", 201, "Example Show", 2020),
        ]

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.review_count, 1)
        self.assertIsNone(preview.items[0].resolved)

    async def test_missing_tvdb_does_not_autoresolve_title(self):
        tmdb = TvdbTmdb()
        tmdb.tv["Example Show"] = [
            result("tv", 200, "Example Show", 2020)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.resolved_count, 0)
        self.assertEqual(preview.review_count, 1)

    async def test_missing_tvdb_without_candidates_is_unresolved(self):
        tmdb = TvdbTmdb()

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.unresolved_count, 1)
        self.assertEqual(preview.items[0].method, "tvdb_id")
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_incompatible_media_type_cannot_resolve(self):
        tmdb = TvdbTmdb()
        tmdb.tvdb[300] = [
            result("movie", 200, "Example Show", 2020)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(),
            tmdb,
        )

        self.assertEqual(preview.resolved_count, 0)
        self.assertEqual(tmdb.tvdb_calls, 1)


    async def test_tmdb_retains_precedence(self):
        tmdb = TvdbTmdb()
        canonical = result(
            "tv", 200, "Example Show", 2020
        )
        tmdb.lookup[("tv", 200)] = canonical

        # Missing secondary identity cannot be ignored.
        blocked = await resolve_import_plan(
            tvdb_plan(tmdb_id=200), tmdb
        )

        self.assertEqual(blocked.resolved_count, 0)
        self.assertEqual(blocked.review_count, 1)
        self.assertIsNone(blocked.items[0].resolved)
        self.assertIn("TVDB ID", blocked.items[0].reason)
        self.assertEqual(tmdb.tvdb_calls, 1)

        # Precedence remains when both identifiers agree.
        tmdb.tvdb[300] = [canonical]

        preview = await resolve_import_plan(
            tvdb_plan(tmdb_id=200), tmdb
        )

        self.assertEqual(preview.resolved_count, 1)
        self.assertEqual(preview.items[0].method, "tmdb_id")
        self.assertEqual(preview.items[0].resolved.tmdb_id, 200)
        self.assertEqual(tmdb.tvdb_calls, 2)
        self.assertEqual(tmdb.lookup_calls, 2)


    async def test_imdb_retains_precedence(self):
        tmdb = TvdbTmdb()
        canonical = result(
            "tv", 200, "Example Show", 2020
        )
        tmdb.imdb["tt1000001"] = [canonical]

        blocked = await resolve_import_plan(
            tvdb_plan(imdb_id="tt1000001"), tmdb
        )

        self.assertEqual(blocked.resolved_count, 0)
        self.assertEqual(blocked.review_count, 1)
        self.assertIsNone(blocked.items[0].resolved)
        self.assertIn("TVDB ID", blocked.items[0].reason)
        self.assertEqual(tmdb.tvdb_calls, 1)

        tmdb.tvdb[300] = [canonical]

        preview = await resolve_import_plan(
            tvdb_plan(imdb_id="tt1000001"), tmdb
        )

        self.assertEqual(preview.resolved_count, 1)
        self.assertEqual(preview.items[0].method, "imdb_id")
        self.assertEqual(preview.items[0].resolved.tmdb_id, 200)
        self.assertEqual(tmdb.tvdb_calls, 2)
        self.assertEqual(tmdb.imdb_calls, 2)
        self.assertEqual(tmdb.lookup_calls, 0)

    async def test_tvdb_service_failure_aborts_resolution(self):
        tmdb = TvdbTmdb()
        tmdb.tvdb[300] = TmdbError(
            "Synthetic rate limit",
            status_code=429,
        )

        with self.assertRaises(TmdbError):
            await resolve_import_plan(
                tvdb_plan(),
                tmdb,
            )


class TvdbClientContractTests(
    unittest.IsolatedAsyncioTestCase
):
    async def test_tvdb_endpoint_returns_only_series_identities(self):
        from tmdb import TmdbClient

        class StubClient(TmdbClient):
            def __init__(self):
                self.calls = []

            async def _get(self, path, **params):
                self.calls.append((path, params))

                return {
                    "tv_results": [
                        {
                            "id": 200,
                            "name": "Example Show",
                            "original_name": "Example Show",
                            "first_air_date": "2020-01-01",
                            "overview": "",
                        }
                    ],
                    "movie_results": [
                        {
                            "id": 999,
                            "title": "Wrong Movie",
                        }
                    ],
                    "tv_season_results": [
                        {"id": 888}
                    ],
                    "tv_episode_results": [
                        {"id": 777}
                    ],
                }

        client = StubClient()

        results = await client.find_by_tvdb(300)

        self.assertEqual(
            client.calls,
            [
                (
                    "/find/300",
                    {"external_source": "tvdb_id"},
                )
            ],
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].media_type, "tv")
        self.assertEqual(results[0].tmdb_id, 200)
        self.assertEqual(results[0].year, "2020")




class CrossIdentifierResolutionTests(
    unittest.IsolatedAsyncioTestCase
):
    def fixture(self):
        tmdb = TvdbTmdb()

        canonical = result(
            "tv", 200, "Example Show", 2020
        )
        other = result(
            "tv", 201, "Example Show", 2020
        )

        tmdb.lookup[("tv", 200)] = canonical
        tmdb.lookup[("tv", 201)] = other

        tmdb.imdb["tt1000001"] = [canonical]
        tmdb.tvdb[300] = [canonical]

        return tmdb, canonical, other

    def assert_blocked(self, preview, reason):
        self.assertEqual(preview.resolved_count, 0)
        self.assertEqual(preview.review_count, 1)
        self.assertEqual(preview.unresolved_count, 0)
        self.assertIsNone(preview.items[0].resolved)
        self.assertIn(reason, preview.items[0].reason)

    def assert_resolved(self, preview, method):
        self.assertEqual(preview.resolved_count, 1)
        self.assertEqual(preview.review_count, 0)

        resolved = preview.items[0]

        self.assertEqual(resolved.method, method)
        self.assertEqual(resolved.resolved.media_type, "tv")
        self.assertEqual(resolved.resolved.tmdb_id, 200)

    async def test_tmdb_and_imdb_agree(self):
        tmdb, _, _ = self.fixture()

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
                tvdb_id=None,
            ),
            tmdb,
        )

        self.assert_resolved(preview, "tmdb_id")
        self.assertEqual(tmdb.lookup_calls, 1)
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 0)

    async def test_all_three_identifiers_agree(self):
        tmdb, _, _ = self.fixture()

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
            ),
            tmdb,
        )

        self.assert_resolved(preview, "tmdb_id")
        self.assertEqual(tmdb.lookup_calls, 1)
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_tmdb_and_imdb_disagree(self):
        tmdb, _, other = self.fixture()
        tmdb.imdb["tt1000001"] = [other]

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
                tvdb_id=None,
            ),
            tmdb,
        )

        self.assert_blocked(preview, "IMDb ID")
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(
            preview.items[0].candidates[0].tmdb_id,
            200,
        )

    async def test_tmdb_and_tvdb_disagree(self):
        tmdb, _, other = self.fixture()
        tmdb.tvdb[300] = [other]

        preview = await resolve_import_plan(
            tvdb_plan(tmdb_id=200),
            tmdb,
        )

        self.assert_blocked(preview, "TVDB ID")
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_imdb_and_tvdb_disagree(self):
        tmdb, _, other = self.fixture()
        tmdb.tvdb[300] = [other]

        preview = await resolve_import_plan(
            tvdb_plan(imdb_id="tt1000001"),
            tmdb,
        )

        self.assert_blocked(preview, "TVDB ID")
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_third_identifier_disagreement_blocks(self):
        tmdb, _, other = self.fixture()
        tmdb.tvdb[300] = [other]

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
            ),
            tmdb,
        )

        self.assert_blocked(preview, "TVDB ID")
        self.assertEqual(tmdb.lookup_calls, 1)
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_missing_secondary_imdb_blocks(self):
        tmdb, _, _ = self.fixture()
        tmdb.imdb.clear()

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
                tvdb_id=None,
            ),
            tmdb,
        )

        self.assert_blocked(preview, "IMDb ID")
        self.assertEqual(tmdb.imdb_calls, 1)

    async def test_external_cross_namespace_match_blocks(self):
        tmdb, _, _ = self.fixture()

        tmdb.imdb["tt1000001"] = [
            result("movie", 200, "Example Show", 2020)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
                tvdb_id=None,
            ),
            tmdb,
        )

        self.assert_blocked(preview, "IMDb ID")

    async def test_tvdb_cross_namespace_match_blocks(self):
        tmdb, _, _ = self.fixture()

        tmdb.tvdb[300] = [
            result("movie", 200, "Example Show", 2020)
        ]

        preview = await resolve_import_plan(
            tvdb_plan(tmdb_id=200),
            tmdb,
        )

        self.assert_blocked(preview, "TVDB ID")

    async def test_direct_lookup_wrong_id_blocks(self):
        tmdb, _, other = self.fixture()
        tmdb.lookup[("tv", 200)] = other

        preview = await resolve_import_plan(
            tvdb_plan(tmdb_id=200),
            tmdb,
        )

        self.assert_blocked(
            preview, "unexpected canonical identity"
        )
        self.assertEqual(preview.items[0].candidates, ())
        self.assertEqual(tmdb.tvdb_calls, 0)

    async def test_direct_lookup_wrong_namespace_blocks(self):
        tmdb, _, _ = self.fixture()

        tmdb.lookup[("tv", 200)] = result(
            "movie", 200, "Example Show", 2020
        )

        preview = await resolve_import_plan(
            tvdb_plan(tmdb_id=200),
            tmdb,
        )

        self.assert_blocked(
            preview, "unexpected canonical identity"
        )
        self.assertEqual(tmdb.tvdb_calls, 0)

    async def test_movie_with_tvdb_claim_blocks(self):
        tmdb, _, _ = self.fixture()

        tmdb.lookup[("movie", 200)] = result(
            "movie", 200, "Example Show", 2020
        )

        preview = await resolve_import_plan(
            tvdb_plan(
                media_type="movie",
                tmdb_id=200,
            ),
            tmdb,
        )

        self.assert_blocked(
            preview, "incompatible with the proposed movie"
        )
        self.assertEqual(tmdb.tvdb_calls, 0)

    async def test_original_title_remains_valid(self):
        tmdb, _, _ = self.fixture()

        translated = result(
            "tv", 200, "Translated Show", 2020,
            original_title="Example Show",
        )

        tmdb.lookup[("tv", 200)] = translated
        tmdb.imdb["tt1000001"] = [translated]
        tmdb.tvdb[300] = [translated]

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
            ),
            tmdb,
        )

        self.assert_resolved(preview, "tmdb_id")

    async def test_missing_year_remains_valid(self):
        tmdb, _, _ = self.fixture()

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
                year=None,
            ),
            tmdb,
        )

        self.assert_resolved(preview, "tmdb_id")

    async def test_conflicting_year_still_blocks(self):
        tmdb, _, _ = self.fixture()

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
                year=2021,
            ),
            tmdb,
        )

        self.assert_blocked(preview, "title/year")

    async def test_explicit_tmdb_in_ambiguous_external_sets(self):
        tmdb, canonical, other = self.fixture()

        tmdb.imdb["tt1000001"] = [other, canonical]
        tmdb.tvdb[300] = [canonical, other]

        preview = await resolve_import_plan(
            tvdb_plan(
                tmdb_id=200,
                imdb_id="tt1000001",
            ),
            tmdb,
        )

        self.assert_resolved(preview, "tmdb_id")
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_ambiguous_imdb_remains_reviewable(self):
        tmdb, canonical, other = self.fixture()
        tmdb.imdb["tt1000001"] = [canonical, other]

        preview = await resolve_import_plan(
            tvdb_plan(imdb_id="tt1000001"),
            tmdb,
        )

        self.assert_blocked(preview, "multiple compatible")
        self.assertEqual(len(preview.items[0].candidates), 2)

    async def test_secondary_service_errors_propagate(self):
        from unittest.mock import AsyncMock

        for field in ("imdb", "tvdb"):
            for status in (401, 429, 503):
                with self.subTest(field=field, status=status):
                    tmdb, _, _ = self.fixture()

                    error = TmdbError(
                        "Synthetic secondary service failure",
                        status_code=status,
                    )

                    setattr(
                        tmdb,
                        f"find_by_{field}",
                        AsyncMock(side_effect=error),
                    )

                    with self.assertRaises(TmdbError) as caught:
                        await resolve_import_plan(
                            tvdb_plan(
                                tmdb_id=200,
                                imdb_id="tt1000001",
                            ),
                            tmdb,
                        )

                    self.assertIs(caught.exception, error)

    async def test_cross_identifier_cache_shared_by_episodes(self):
        from dataclasses import replace

        tmdb, _, _ = self.fixture()

        original = tvdb_plan(
            tmdb_id=200,
            imdb_id="tt1000001",
        )

        parent = original.items[0]

        episodes = tuple(
            replace(
                parent,
                key=f"episode:1:{number}",
                proposed=replace(
                    parent.proposed,
                    media_type="episode",
                    season=1,
                    episode=number,
                    watched=True,
                ),
            )
            for number in (1, 2, 3)
        )

        incoming = replace(
            original,
            raw_record_count=4,
            items=(parent, *episodes),
        )

        preview = await resolve_import_plan(incoming, tmdb)

        self.assertEqual(preview.resolved_count, 4)
        self.assertEqual(preview.raw_record_count, 4)
        self.assertEqual(tmdb.lookup_calls, 1)
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_cached_external_identity_checked_per_record(self):
        from dataclasses import replace

        tmdb, _, _ = self.fixture()

        original = tvdb_plan(
            tmdb_id=200,
            imdb_id="tt1000001",
        )

        first = original.items[0]

        second = replace(
            first,
            key="contradictory-episode",
            proposed=replace(
                first.proposed,
                media_type="episode",
                tmdb_id=201,
                season=1,
                episode=1,
                watched=True,
            ),
        )

        incoming = replace(
            original,
            raw_record_count=2,
            items=(first, second),
        )

        preview = await resolve_import_plan(incoming, tmdb)

        self.assertEqual(preview.resolved_count, 1)
        self.assertEqual(preview.review_count, 1)
        self.assertEqual(preview.items[0].resolved.tmdb_id, 200)
        self.assertIsNone(preview.items[1].resolved)
        self.assertIn("IMDb ID", preview.items[1].reason)
        self.assertEqual(tmdb.lookup_calls, 2)
        self.assertEqual(tmdb.imdb_calls, 1)
        self.assertEqual(tmdb.tvdb_calls, 1)

    async def test_negative_secondary_cache_is_import_scoped(self):
        tmdb, canonical, _ = self.fixture()
        tmdb.imdb.clear()

        incoming = tvdb_plan(
            tmdb_id=200,
            imdb_id="tt1000001",
        )

        first = await resolve_import_plan(incoming, tmdb)

        self.assert_blocked(first, "IMDb ID")

        tmdb.imdb["tt1000001"] = [canonical]

        second = await resolve_import_plan(incoming, tmdb)

        self.assert_resolved(second, "tmdb_id")
        self.assertEqual(tmdb.imdb_calls, 2)
        self.assertEqual(tmdb.lookup_calls, 2)
        self.assertEqual(tmdb.tvdb_calls, 1)


if __name__ == "__main__":
    unittest.main()
