from __future__ import annotations

import asyncio

from dataclasses import dataclass
from typing import Literal, Protocol

from imports.merge import (
    ImportPlan,
    ImportPlanItem,
)
from models import MediaType, SearchResult
from tmdb import TmdbError


ResolutionStatus = Literal[
    "resolved",
    "needs_review",
    "unresolved",
]

ResolutionMethod = Literal[
    "tmdb_id",
    "imdb_id",
    "tvdb_id",
    "title_year",
]


class ResolutionTmdb(Protocol):
    async def lookup_result(
        self,
        media_type: MediaType,
        tmdb_id: int,
    ) -> SearchResult: ...

    async def find_by_imdb(
        self,
        imdb_id: str,
        limit: int = 8,
    ) -> list[SearchResult]: ...

    async def find_by_tvdb(
        self,
        tvdb_id: int,
        limit: int = 8,
    ) -> list[SearchResult]: ...

    async def search_movie(
        self,
        query: str,
        limit: int = 8,
    ) -> list[SearchResult]: ...

    async def search_tv(
        self,
        query: str,
        limit: int = 8,
    ) -> list[SearchResult]: ...

    async def search_multi(
        self,
        query: str,
        limit: int = 8,
    ) -> list[SearchResult]: ...


@dataclass(frozen=True, slots=True)
class ResolutionCandidate:
    media_type: MediaType
    tmdb_id: int
    title: str
    year: str


@dataclass(frozen=True, slots=True)
class ResolvedImportItem:
    plan_item: ImportPlanItem
    status: ResolutionStatus
    method: ResolutionMethod | None
    resolved: ResolutionCandidate | None
    candidates: tuple[ResolutionCandidate, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class ResolutionPreview:
    source: str
    raw_record_count: int
    items: tuple[ResolvedImportItem, ...]

    @property
    def resolved_count(self) -> int:
        return sum(
            item.status == "resolved"
            for item in self.items
        )

    @property
    def review_count(self) -> int:
        return sum(
            item.status == "needs_review"
            for item in self.items
        )

    @property
    def unresolved_count(self) -> int:
        return sum(
            item.status == "unresolved"
            for item in self.items
        )


IDENTITY_CONFLICT_FIELDS = frozenset(
    {
        "media_type",
        "title",
        "year",
        "tmdb_id",
        "imdb_id",
        "tvdb_id",
        "trakt_id",
        "simkl_id",
    }
)


class _CoalescingMetadata:
    """Import-scoped request coalescing for the experiment."""

    def __init__(self, client, limit):
        self.client = client
        self.semaphore = asyncio.Semaphore(limit)
        self.requests = {}

    async def _perform(self, name, args, kwargs):
        async with self.semaphore:
            return await getattr(
                self.client,
                name,
            )(*args, **kwargs)

    async def _request(self, name, *args, **kwargs):
        key = (
            name,
            args,
            tuple(sorted(kwargs.items())),
        )

        task = self.requests.get(key)

        if task is None:
            task = asyncio.create_task(
                self._perform(
                    name,
                    args,
                    kwargs,
                )
            )

            self.requests[key] = task

        return await asyncio.shield(task)

    async def lookup_result(self, media_type, tmdb_id):
        return await self._request(
            "lookup_result",
            media_type,
            tmdb_id,
        )

    async def find_by_imdb(self, imdb_id, limit=8):
        return await self._request(
            "find_by_imdb",
            imdb_id,
            limit=limit,
        )

    async def find_by_tvdb(self, tvdb_id, limit=8):
        return await self._request(
            "find_by_tvdb",
            tvdb_id,
            limit=limit,
        )

    async def search_movie(self, query, limit=8):
        return await self._request(
            "search_movie",
            query,
            limit=limit,
        )

    async def search_tv(self, query, limit=8):
        return await self._request(
            "search_tv",
            query,
            limit=limit,
        )

    async def search_multi(self, query, limit=8):
        return await self._request(
            "search_multi",
            query,
            limit=limit,
        )

    async def close(self):
        tasks = tuple(self.requests.values())

        for task in tasks:
            if not task.done():
                task.cancel()

        if tasks:
            await asyncio.gather(
                *tasks,
                return_exceptions=True,
            )


class _HardenedMetadata(_CoalescingMetadata):
    """Coalesce outstanding requests without retaining successful tasks."""

    def __init__(self, client, limit):
        super().__init__(client, limit)

        self.peak_registry = 0
        self.registry_before_close = None

    async def _request(self, name, *args, **kwargs):
        key = (
            name,
            args,
            tuple(sorted(kwargs.items())),
        )

        task = self.requests.get(key)

        if task is None:
            task = asyncio.create_task(
                self._perform(
                    name,
                    args,
                    kwargs,
                )
            )

            self.requests[key] = task

            self.peak_registry = max(
                self.peak_registry,
                len(self.requests),
            )

        try:
            return await asyncio.shield(task)

        finally:
            # Successful responses and confirmed 404s are
            # immediately cached by the existing resolver.
            #
            # There is no intervening await between returning
            # this response and the caller's cache assignment.
            #
            # Keep outstanding tasks and unexpected failures
            # registered until supervised cleanup.
            if (
                task.done()
                and not task.cancelled()
                and self.requests.get(key) is task
            ):
                error = task.exception()

                if (
                    error is None
                    or (
                        name == "lookup_result"
                        and isinstance(error, TmdbError)
                        and error.is_not_found
                    )
                ):
                    self.requests.pop(key)

    async def close(self):
        self.registry_before_close = len(
            self.requests
        )

        await super().close()

        self.requests.clear()


async def _drain_owned_tasks(tasks, metadata):
    for task in tasks:
        if not task.done():
            task.cancel()

    try:
        await asyncio.gather(
            *tasks,
            return_exceptions=True,
        )

    finally:
        await metadata.close()


async def _protected_cleanup(tasks, metadata):
    """Finish cleanup despite additional parent cancellation."""

    cleanup = asyncio.create_task(
        _drain_owned_tasks(
            tasks,
            metadata,
        )
    )

    interrupted = False

    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)

        except asyncio.CancelledError:
            interrupted = True

    # Retrieve and propagate any cleanup failure.
    cleanup.result()

    if interrupted:
        raise asyncio.CancelledError


async def resolve_import_plan(plan: ImportPlan, tmdb: ResolutionTmdb) -> ResolutionPreview:
    """Resolve an import plan to canonical TMDB identities.

This is preview-only. It performs read-only TMDB queries and never writes
to Kokabiel's database or modifies the import plan."""
    workers = 4
    metadata = _HardenedMetadata(tmdb, workers)
    lookup_cache = {}
    imdb_cache = {}
    tvdb_cache = {}
    title_cache = {}
    items = iter(enumerate(plan.items))
    results = [None] * len(plan.items)

    async def worker():
        for index, item in items:
            results[index] = await _resolve_item(item, metadata, lookup_cache=lookup_cache, imdb_cache=imdb_cache, tvdb_cache=tvdb_cache, title_cache=title_cache)
    tasks = [asyncio.create_task(worker()) for _ in range(min(workers, len(plan.items)))]
    try:
        await asyncio.gather(*tasks)
        assert all((result is not None for result in results))
        return ResolutionPreview(source=plan.source, raw_record_count=plan.raw_record_count, items=tuple(results))
    finally:
        await _protected_cleanup(tasks, metadata)


async def _resolve_item(
    item: ImportPlanItem,
    tmdb: ResolutionTmdb,
    *,
    lookup_cache: dict[
        tuple[MediaType, int],
        SearchResult | None,
    ],
    imdb_cache: dict[str, tuple[SearchResult, ...]],
    tvdb_cache: dict[int, tuple[SearchResult, ...]],
    title_cache: dict[
        tuple[MediaType | None, str],
        tuple[SearchResult, ...],
    ],
) -> ResolvedImportItem:
    record = item.proposed

    if record.episode_mapping_unverified:
        if record.source == "simkl":
            reason = (
                "Simkl anime episode numbering has not "
                "been verified against TMDB. Episode "
                "history requires review."
            )
        else:
            reason = (
                "Parent-series identity has not been verified. "
                "Child identifiers cannot establish a series "
                "identity. Correct the export or skip this record."
            )

        return _review(
            item,
            reason=reason,
        )

    identity_conflicts = {
        conflict.field
        for conflict in item.conflicts
        if conflict.field
        in IDENTITY_CONFLICT_FIELDS
    }

    if identity_conflicts:
        return _review(
            item,
            reason=(
                "Source records contain conflicting identity data: "
                + ", ".join(
                    sorted(identity_conflicts)
                )
            ),
        )

    expected_type = _canonical_media_type(
        record.media_type
    )

    # A supplied TMDB ID is the strongest identity, but verify that it
    # actually exists in the expected TMDB namespace before accepting it.
    if record.tmdb_id is not None:
        if expected_type is None:
            return _review(
                item,
                method="tmdb_id",
                reason=(
                    "TMDB ID is present but the media type is unknown; "
                    "movie versus TV must be confirmed."
                ),
            )

        lookup_key = (
            expected_type,
            record.tmdb_id,
        )

        # Cache successful identities and confirmed HTTP 404 results
        # for this import only. Service failures must propagate.
        if lookup_key not in lookup_cache:
            try:
                lookup_cache[lookup_key] = (
                    await tmdb.lookup_result(
                        expected_type,
                        record.tmdb_id,
                    )
                )
            except TmdbError as exc:
                if not exc.is_not_found:
                    raise

                lookup_cache[lookup_key] = None

        result = lookup_cache[lookup_key]

        if result is None:
            return _unresolved(
                item,
                method="tmdb_id",
                reason=(
                    "Supplied TMDB ID was not found in the "
                    "expected media namespace."
                ),
            )

        if (
            result.media_type != expected_type
            or type(result.tmdb_id) is not int
            or result.tmdb_id != record.tmdb_id
        ):
            return _review(
                item,
                method="tmdb_id",
                reason=(
                    "TMDB lookup returned an unexpected "
                    "canonical identity."
                ),
            )

        if not _claimed_identity_consistent(
            item,
            result,
        ):
            return _review(
                item,
                method="tmdb_id",
                candidates=(result,),
                reason=(
                    "Supplied TMDB ID exists, but its title/year "
                    "conflicts with the export record."
                ),
            )

        external_conflict = await _verify_external_claims(
            item,
            result,
            tmdb,
            imdb_cache=imdb_cache,
            tvdb_cache=tvdb_cache,
        )

        if external_conflict is not None:
            return _review(
                item,
                method="tmdb_id",
                candidates=(result,),
                reason=external_conflict,
            )

        return _resolved(
            item,
            result,
            method="tmdb_id",
            reason="Supplied TMDB ID verified directly.",
        )

    # IMDb IDs are exact external identifiers. TMDB /find is preferable to
    # fuzzy title matching whenever one is available.
    if record.imdb_id:
        if record.imdb_id not in imdb_cache:
            imdb_cache[record.imdb_id] = tuple(
                await tmdb.find_by_imdb(
                    record.imdb_id,
                    limit=8,
                )
            )

        results = imdb_cache[record.imdb_id]

        candidates = _filter_type(
            results,
            expected_type,
        )

        if len(candidates) == 1:
            candidate = candidates[0]

            if not _claimed_identity_consistent(
                item,
                candidate,
            ):
                return _review(
                    item,
                    method="imdb_id",
                    candidates=(candidate,),
                    reason=(
                        "IMDb ID resolved uniquely, but the TMDB "
                        "title/year conflicts with the export record."
                    ),
                )

            external_conflict = await _verify_external_claims(
                item,
                candidate,
                tmdb,
                imdb_cache=imdb_cache,
                tvdb_cache=tvdb_cache,
            )

            if external_conflict is not None:
                return _review(
                    item,
                    method="imdb_id",
                    candidates=(candidate,),
                    reason=external_conflict,
                )

            return _resolved(
                item,
                candidate,
                method="imdb_id",
                reason="IMDb external ID resolved uniquely through TMDB.",
            )

        if len(candidates) > 1:
            return _review(
                item,
                method="imdb_id",
                candidates=candidates,
                reason=(
                    "IMDb external ID returned multiple compatible "
                    "TMDB identities."
                ),
            )

        # Do not automatically replace a supplied-but-unresolved IMDb ID
        # with a fuzzy title match. Search may assist manual review only.
        fallback = await _title_candidates(
            item,
            tmdb,
            expected_type,
            title_cache=title_cache,
        )

        if fallback:
            return _review(
                item,
                method="title_year",
                candidates=fallback,
                reason=(
                    "IMDb ID did not resolve through TMDB; title/year "
                    "matches are shown for manual review only."
                ),
            )

        return _unresolved(
            item,
            method="imdb_id",
            reason="IMDb ID did not resolve to a compatible TMDB identity.",
        )

    # TVDB identifiers refer to television identities, not movies.
    # A supplied external ID must not be bypassed by title auto-matching.
    if record.tvdb_id is not None:
        if record.tvdb_id not in tvdb_cache:
            tvdb_cache[record.tvdb_id] = tuple(
                await tmdb.find_by_tvdb(
                    record.tvdb_id,
                    limit=8,
                )
            )

        results = tvdb_cache[record.tvdb_id]

        candidates = tuple(
            candidate
            for candidate in _filter_type(
                results,
                expected_type,
            )
            if candidate.media_type == "tv"
        )

        if len(candidates) == 1:
            candidate = candidates[0]

            if not _claimed_identity_consistent(
                item,
                candidate,
            ):
                return _review(
                    item,
                    method="tvdb_id",
                    candidates=(candidate,),
                    reason=(
                        "TVDB ID resolved uniquely, but the TMDB "
                        "title/year conflicts with the export record."
                    ),
                )

            external_conflict = await _verify_external_claims(
                item,
                candidate,
                tmdb,
                imdb_cache=imdb_cache,
                tvdb_cache=tvdb_cache,
            )

            if external_conflict is not None:
                return _review(
                    item,
                    method="tvdb_id",
                    candidates=(candidate,),
                    reason=external_conflict,
                )

            return _resolved(
                item,
                candidate,
                method="tvdb_id",
                reason="TVDB external ID resolved uniquely through TMDB.",
            )

        if len(candidates) > 1:
            return _review(
                item,
                method="tvdb_id",
                candidates=candidates,
                reason=(
                    "TVDB external ID returned multiple compatible "
                    "TMDB identities."
                ),
            )

        fallback = await _title_candidates(
            item,
            tmdb,
            expected_type,
            title_cache=title_cache,
        )

        if fallback:
            return _review(
                item,
                method="title_year",
                candidates=fallback,
                reason=(
                    "TVDB ID did not resolve through TMDB; title/year "
                    "matches are shown for manual review only."
                ),
            )

        return _unresolved(
            item,
            method="tvdb_id",
            reason="TVDB ID did not resolve to a compatible TMDB identity.",
        )

    # No strong external identity exists. Title/year can auto-resolve only
    # when there is exactly one exact compatible result.
    candidates = await _title_candidates(
        item,
        tmdb,
        expected_type,
        title_cache=title_cache,
    )

    if not candidates:
        return _unresolved(
            item,
            method="title_year",
            reason="No compatible TMDB title/year candidates were found.",
        )

    exact = tuple(
        candidate
        for candidate in candidates
        if _exact_title_year_match(
            item,
            candidate,
        )
    )

    if len(exact) == 1:
        return _resolved(
            item,
            exact[0],
            method="title_year",
            reason="Unique exact title/year match.",
        )

    return _review(
        item,
        method="title_year",
        candidates=(
            exact
            if exact
            else candidates
        ),
        reason=(
            "Title/year search was not uniquely exact; "
            "manual confirmation is required."
        ),
    )


async def _verify_external_claims(
    item: ImportPlanItem,
    candidate: SearchResult,
    tmdb: ResolutionTmdb,
    *,
    imdb_cache: dict[str, tuple[SearchResult, ...]],
    tvdb_cache: dict[int, tuple[SearchResult, ...]],
) -> str | None:
    """Require every supplied verifiable external ID to support
    the proposed canonical identity.

    A missing or contradictory result requires review.
    Service failures propagate. Caches are scoped to one import.
    """
    record = item.proposed
    canonical = (
        candidate.media_type,
        candidate.tmdb_id,
    )

    if record.imdb_id:
        if record.imdb_id not in imdb_cache:
            imdb_cache[record.imdb_id] = tuple(
                await tmdb.find_by_imdb(
                    record.imdb_id,
                    limit=8,
                )
            )

        matches = imdb_cache[record.imdb_id]

        if not any(
            (match.media_type, match.tmdb_id) == canonical
            for match in matches
        ):
            return (
                "Supplied IMDb ID does not verify the "
                "proposed TMDB identity. Correct the export "
                "or skip this record."
            )

    if record.tvdb_id is not None:
        if candidate.media_type != "tv":
            return (
                "Supplied TVDB ID is incompatible with "
                "the proposed movie identity."
            )

        if record.tvdb_id not in tvdb_cache:
            tvdb_cache[record.tvdb_id] = tuple(
                await tmdb.find_by_tvdb(
                    record.tvdb_id,
                    limit=8,
                )
            )

        matches = tvdb_cache[record.tvdb_id]

        if not any(
            (match.media_type, match.tmdb_id) == canonical
            for match in matches
        ):
            return (
                "Supplied TVDB ID does not verify the "
                "proposed TMDB identity. Correct the export "
                "or skip this record."
            )

    return None


async def _title_candidates(
    item: ImportPlanItem,
    tmdb: ResolutionTmdb,
    expected_type: MediaType | None,
    *,
    title_cache: dict[
        tuple[MediaType | None, str],
        tuple[SearchResult, ...],
    ],
) -> tuple[SearchResult, ...]:
    record = item.proposed

    if not record.title:
        return ()

    # IMDb episode rows can contain an episode title rather than a parent
    # series title. Never auto-search those as if they were TV series.
    if (
        record.source == "imdb"
        and record.media_type == "episode"
    ):
        return ()

    # Preserve the exact query and media namespace. Empty results
    # are cached as well, but exceptions are never cached.
    cache_key = (
        expected_type,
        record.title,
    )

    if cache_key in title_cache:
        return title_cache[cache_key]

    if expected_type == "movie":
        results = await tmdb.search_movie(
            record.title,
            limit=8,
        )

    elif expected_type == "tv":
        results = await tmdb.search_tv(
            record.title,
            limit=8,
        )

    else:
        results = await tmdb.search_multi(
            record.title,
            limit=8,
        )

    title_cache[cache_key] = tuple(results[:8])

    return title_cache[cache_key]


def _canonical_media_type(
    media_type: str,
) -> MediaType | None:
    if media_type == "movie":
        return "movie"

    if media_type in {
        "tv",
        "season",
        "episode",
    }:
        return "tv"

    return None


def _filter_type(
    results: list[SearchResult] | tuple[SearchResult, ...],
    expected_type: MediaType | None,
) -> tuple[SearchResult, ...]:
    if expected_type is None:
        return tuple(results)

    return tuple(
        result
        for result in results
        if result.media_type == expected_type
    )


def _exact_title_year_match(
    item: ImportPlanItem,
    candidate: SearchResult,
) -> bool:
    record = item.proposed

    if not record.title:
        return False

    wanted = _normalize_title(
        record.title
    )

    titles = {
        _normalize_title(
            candidate.title
        ),
        _normalize_title(
            candidate.original_title
        ),
    }

    if wanted not in titles:
        return False

    # Title alone is not strong enough for automatic identity resolution.
    # Remakes, re-releases and similarly named titles must remain reviewable.
    if record.year is None:
        return False

    return candidate.year == str(
        record.year
    )


def _claimed_identity_consistent(
    item: ImportPlanItem,
    candidate: SearchResult,
) -> bool:
    record = item.proposed

    if record.title:
        wanted = _normalize_title(
            record.title
        )

        candidate_titles = {
            _normalize_title(
                candidate.title
            ),
            _normalize_title(
                candidate.original_title
            ),
        }

        if wanted not in candidate_titles:
            return False

    if (
        record.year is not None
        and candidate.year != str(
            record.year
        )
    ):
        return False

    return True


def _normalize_title(
    value: str,
) -> str:
    return " ".join(
        value.casefold().split()
    )


def _candidate(
    result: SearchResult,
) -> ResolutionCandidate:
    return ResolutionCandidate(
        media_type=result.media_type,
        tmdb_id=result.tmdb_id,
        title=result.title,
        year=result.year,
    )


def _resolved(
    item: ImportPlanItem,
    result: SearchResult,
    *,
    method: ResolutionMethod,
    reason: str,
) -> ResolvedImportItem:
    candidate = _candidate(result)

    return ResolvedImportItem(
        plan_item=item,
        status="resolved",
        method=method,
        resolved=candidate,
        candidates=(candidate,),
        reason=reason,
    )


def _review(
    item: ImportPlanItem,
    *,
    reason: str,
    method: ResolutionMethod | None = None,
    candidates=(),
) -> ResolvedImportItem:
    converted = tuple(
        _candidate(candidate)
        for candidate in candidates
    )

    return ResolvedImportItem(
        plan_item=item,
        status="needs_review",
        method=method,
        resolved=None,
        candidates=converted,
        reason=reason,
    )


def _unresolved(
    item: ImportPlanItem,
    *,
    method: ResolutionMethod,
    reason: str,
) -> ResolvedImportItem:
    return ResolvedImportItem(
        plan_item=item,
        status="unresolved",
        method=method,
        resolved=None,
        candidates=(),
        reason=reason,
    )
