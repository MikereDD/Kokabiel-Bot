"""Read-only recalculation of explicit import review decisions."""

from __future__ import annotations

from dataclasses import dataclass, replace

from imports.db_preview import (
    ExistingUserSnapshot,
    ImportDatabasePreview,
    build_database_preview,
)
from imports.resolve import (
    ResolutionCandidate,
    ResolutionPreview,
    ResolutionTmdb,
    _candidate,
    _claimed_identity_consistent,
)
from imports.selective import (
    SelectiveImportPreview,
    _dependency_components,
    build_selective_import_preview,
)
from tmdb import TmdbError


class ReviewDecisionError(ValueError):
    """A review decision is invalid or cannot be verified."""


@dataclass(frozen=True, slots=True)
class ReviewDecision:
    item_index: int
    candidate_index: int | None = None


@dataclass(frozen=True, slots=True)
class SelectionVerificationFailure:
    item_index: int
    reason: str


@dataclass(frozen=True, slots=True)
class SelectionVerificationResult:
    verified: tuple[tuple[int, object], ...]
    failures: tuple[SelectionVerificationFailure, ...]

    @property
    def verified_indexes(self) -> tuple[int, ...]:
        return tuple(index for index, _ in self.verified)

    @property
    def failed_indexes(self) -> tuple[int, ...]:
        return tuple(
            failure.item_index for failure in self.failures
        )

    def verified_mapping(self) -> dict:
        return dict(self.verified)


@dataclass(frozen=True, slots=True)
class ReviewedImportPreview:
    original: ImportDatabasePreview
    eligible: ImportDatabasePreview
    explicitly_skipped: tuple[int, ...]
    dependency_excluded: tuple[int, ...]
    remaining_review: tuple[int, ...]
    verified_selections: tuple[int, ...]
    verification_failures: tuple[
        SelectionVerificationFailure, ...
    ] = ()

    @property
    def excluded_indexes(self) -> tuple[int, ...]:
        return tuple(sorted(
            set(self.explicitly_skipped)
            | set(self.dependency_excluded)
            | set(self.remaining_review)
        ))

    @property
    def excluded_raw_record_count(self) -> int:
        return sum(
            self.original.items[index]
            .resolution.plan_item.source_record_count
            for index in self.excluded_indexes
        )

    @property
    def has_changes(self) -> bool:
        return any(
            item.has_changes
            for item in self.eligible.items
        )


def candidate_selectable(item, candidate_index):
    """Restrict manual selections to complete movie or TV identities."""

    resolution = item.resolution
    record = resolution.plan_item.proposed

    if (
        not item.needs_review
        or resolution.status != "needs_review"
        or resolution.plan_item.conflicts
        or record.episode_mapping_unverified
        or record.media_type not in {"movie", "tv"}
        or record.season is not None
        or record.episode is not None
        or type(candidate_index) is not int
        or not 0 <= candidate_index < len(resolution.candidates)
    ):
        return False

    # Title fallback does not establish a supplied external ID.
    # Keep these candidates visible for inspection, but do not
    # permit them to become provisional identity selections.
    if (
        resolution.method == "title_year"
        and (
            record.imdb_id
            or record.tvdb_id is not None
        )
    ):
        return False

    candidate = resolution.candidates[candidate_index]

    if (
        candidate.media_type != record.media_type
        or type(candidate.tmdb_id) is not int
        or candidate.tmdb_id <= 0
    ):
        return False

    if (
        record.tmdb_id is not None
        and record.tmdb_id != candidate.tmdb_id
    ):
        return False

    return True


def _original_resolution(preview):
    return ResolutionPreview(
        source=preview.source,
        raw_record_count=preview.raw_record_count,
        items=tuple(
            item.resolution
            for item in preview.items
        ),
    )


def _validate_accounting(resolution):
    counts = [
        item.plan_item.source_record_count
        for item in resolution.items
    ]

    if (
        any(type(count) is not int or count <= 0
            for count in counts)
        or sum(counts) != resolution.raw_record_count
    ):
        raise ReviewDecisionError(
            "Invalid source-record accounting."
        )


def _reviewable_indexes(
    original: ImportDatabasePreview,
    selective: SelectiveImportPreview,
):
    if selective.full != original:
        raise ReviewDecisionError(
            "Selective preview does not match original."
        )

    excluded = {id(item) for item in selective.excluded}

    return {
        index
        for index, item in enumerate(original.items)
        if item.needs_review or id(item) in excluded
    }


def validate_review_decisions(
    original,
    decisions,
    *,
    selective,
):
    """Validate decisions against the immutable original preview."""

    allowed = _reviewable_indexes(original, selective)
    validated = {}

    for decision in decisions:
        if not isinstance(decision, ReviewDecision):
            raise ReviewDecisionError(
                "Invalid review decision type."
            )

        index = decision.item_index

        if (
            type(index) is not int
            or index not in allowed
            or index in validated
        ):
            raise ReviewDecisionError(
                "Invalid or duplicate review record."
            )

        if (
            decision.candidate_index is not None
            and not candidate_selectable(
                original.items[index],
                decision.candidate_index,
            )
        ):
            raise ReviewDecisionError(
                "Candidate selection is not permitted."
            )

        validated[index] = decision

    return validated


def bulk_skip_review_records(
    original,
    decisions,
    *,
    selective,
):
    """Skip undecided review blockers without replacing selections."""

    validated = validate_review_decisions(
        original,
        decisions,
        selective=selective,
    )

    for index, item in enumerate(original.items):
        if item.needs_review:
            validated.setdefault(
                index,
                ReviewDecision(index),
            )

    return tuple(
        validated[index]
        for index in sorted(validated)
    )


async def verify_selected_candidate(
    item,
    candidate_index,
    tmdb: ResolutionTmdb,
):
    """Reverify a displayed candidate and supplied external IDs."""

    if not candidate_selectable(item, candidate_index):
        raise ReviewDecisionError(
            "Candidate is not eligible for manual selection."
        )

    original = item.resolution
    record = original.plan_item.proposed
    selected = original.candidates[candidate_index]

    try:
        result = await tmdb.lookup_result(
            selected.media_type,
            selected.tmdb_id,
        )

    except TmdbError as exc:
        if exc.is_not_found:
            raise ReviewDecisionError(
                "Selected identity no longer exists. "
                "Choose another available candidate, skip this "
                "record, or start a new import."
            ) from exc

        raise

    fresh = _candidate(result)

    if (
        fresh.media_type != selected.media_type
        or fresh.tmdb_id != selected.tmdb_id
    ):
        raise ReviewDecisionError(
            "Selected TMDB identity changed. "
            "Skip this record or start a new import "
            "to obtain fresh candidates."
        )

    if fresh != selected:
        raise ReviewDecisionError(
            "Selected TMDB metadata changed. "
            "Skip this record or re-upload the export "
            "to review updated candidates."
        )

    # A manual title selection cannot bypass a supplied
    # external identifier that resolves elsewhere or fails
    # to establish the selected canonical identity.

    identity = (
        selected.media_type,
        selected.tmdb_id,
    )

    if record.imdb_id:
        matches = await tmdb.find_by_imdb(
            record.imdb_id,
            limit=8,
        )

        if identity not in {
            (match.media_type, match.tmdb_id)
            for match in matches
        }:
            raise ReviewDecisionError(
                "Selected identity conflicts with supplied IMDb ID."
            )

    if record.tvdb_id is not None:
        if selected.media_type != "tv":
            raise ReviewDecisionError(
                "TVDB identifiers require a TV identity."
            )

        matches = await tmdb.find_by_tvdb(
            record.tvdb_id,
            limit=8,
        )

        if identity not in {
            (match.media_type, match.tmdb_id)
            for match in matches
        }:
            raise ReviewDecisionError(
                "Selected identity conflicts with supplied TVDB ID."
            )

    # External identifier membership alone does not establish
    # that a candidate agrees with the export's identity claims.
    # Reapply the same title/year policy used by the resolver.
    #
    # Title-only manual disambiguation remains available for
    # records that do not supply a strong identifier.

    if (
        record.tmdb_id is not None
        or record.imdb_id
        or record.tvdb_id is not None
    ):
        if not _claimed_identity_consistent(
            original.plan_item,
            result,
        ):
            raise ReviewDecisionError(
                "Selected identity conflicts with the supplied "
                "title or release year. Choose a consistent "
                "candidate, skip this record, or correct "
                "the export and re-upload."
            )

    # Preserve the source record and ALL original candidate
    # relationships. Selection must not remove dependency edges.

    return replace(
        original,
        status="resolved",
        method="tmdb_id",
        resolved=fresh,
        candidates=original.candidates,
        reason="Explicitly selected and reverified TMDB identity.",
    )


async def verify_review_selections(
    original,
    decisions,
    *,
    selective,
    tmdb: ResolutionTmdb,
):
    validated = validate_review_decisions(
        original,
        decisions,
        selective=selective,
    )

    verified = {}

    for index, decision in validated.items():
        if decision.candidate_index is not None:
            verified[index] = await verify_selected_candidate(
                original.items[index],
                decision.candidate_index,
                tmdb,
            )

    return verified


async def verify_review_selection_batch(
    original,
    decisions,
    *,
    selective,
    tmdb: ResolutionTmdb,
) -> SelectionVerificationResult:
    """Isolate candidate failures without weakening decision validation.

    Structural decision errors, TMDB service failures and cancellation
    propagate to the supervised session recovery path.
    """

    validated = validate_review_decisions(
        original,
        decisions,
        selective=selective,
    )

    verified = []
    failures = []

    for index, decision in sorted(validated.items()):
        if decision.candidate_index is None:
            continue

        try:
            item = await verify_selected_candidate(
                original.items[index],
                decision.candidate_index,
                tmdb,
            )
        except ReviewDecisionError as exc:
            failures.append(
                SelectionVerificationFailure(
                    item_index=index,
                    reason=str(exc),
                )
            )
        else:
            verified.append((index, item))

    return SelectionVerificationResult(
        verified=tuple(verified),
        failures=tuple(failures),
    )


def recalculate_reviewed_import(
    original: ImportDatabasePreview,
    decisions: tuple[ReviewDecision, ...],
    snapshot: ExistingUserSnapshot,
    *,
    selective: SelectiveImportPreview,
    verified_selections: dict | SelectionVerificationResult,
) -> ReviewedImportPreview:
    """Replan the approved subset without writing to SQLite."""

    if original.user_id != snapshot.user_id:
        raise ReviewDecisionError(
            "Review snapshot belongs to another user."
        )

    original_resolution = _original_resolution(original)

    _validate_accounting(original_resolution)

    validated = validate_review_decisions(
        original,
        decisions,
        selective=selective,
    )

    skipped = {
        index
        for index, decision in validated.items()
        if decision.candidate_index is None
    }

    selected = {
        index
        for index, decision in validated.items()
        if decision.candidate_index is not None
    }

    failures = ()

    if isinstance(
        verified_selections,
        SelectionVerificationResult,
    ):
        outcome = verified_selections
        failures = outcome.failures

        verified_indexes = outcome.verified_indexes
        failed_indexes = outcome.failed_indexes

        if (
            any(
                type(index) is not int
                for index in verified_indexes + failed_indexes
            )
            or len(set(verified_indexes)) != len(verified_indexes)
            or len(set(failed_indexes)) != len(failed_indexes)
            or set(verified_indexes) & set(failed_indexes)
            or set(verified_indexes) | set(failed_indexes) != selected
        ):
            raise ReviewDecisionError(
                "Invalid verification outcome accounting."
            )

        verified_selections = outcome.verified_mapping()
        failed = set(failed_indexes)

    else:
        failed = set()

    successful = selected - failed

    if set(verified_selections) != successful:
        raise ReviewDecisionError(
            "Every selection requires fresh identity verification."
        )

    updated_items = list(original_resolution.items)

    for index in sorted(successful):
        decision = validated[index]

        prior = original_resolution.items[index]
        verified = verified_selections[index]

        candidate = prior.candidates[
            decision.candidate_index
        ]

        expected = replace(
            prior,
            status="resolved",
            method="tmdb_id",
            resolved=candidate,
            candidates=prior.candidates,
            reason="Explicitly selected and reverified TMDB identity.",
        )

        if verified != expected:
            raise ReviewDecisionError(
                "Verified selection changed its original source record."
            )

        updated_items[index] = verified

    updated = replace(
        original_resolution,
        items=tuple(updated_items),
    )

    # Build the dependency graph BEFORE any explicit exclusions.
    # Candidate selection retains all original candidate links.

    components = _dependency_components(updated.items)

    full = build_database_preview(
        updated,
        snapshot,
    )

    remaining = {
        index
        for index, item in enumerate(full.items)
        if item.needs_review and index not in skipped
    }

    remaining.update(failed)

    blocked = {
        components[index]
        for index in skipped | remaining
    }

    excluded = {
        index
        for index, component in enumerate(components)
        if component in blocked
    }

    dependencies = excluded - skipped - remaining

    included = tuple(
        item
        for index, item in enumerate(updated.items)
        if index not in excluded
    )

    subset = ResolutionPreview(
        source=updated.source,
        raw_record_count=sum(
            item.plan_item.source_record_count
            for item in included
        ),
        items=included,
    )

    _validate_accounting(subset)

    # Rebuild all database actions against the fresh snapshot.
    # Never reuse actions calculated for the full import.

    eligible = build_database_preview(
        subset,
        snapshot,
    )

    if eligible.review_count:
        raise ReviewDecisionError(
            "Replanned subset still requires review."
        )

    result = ReviewedImportPreview(
        original=original,
        eligible=eligible,
        explicitly_skipped=tuple(sorted(skipped)),
        dependency_excluded=tuple(sorted(dependencies)),
        remaining_review=tuple(sorted(remaining)),
        verified_selections=tuple(sorted(successful)),
        verification_failures=failures,
    )

    if (
        eligible.raw_record_count
        + result.excluded_raw_record_count
        != original.raw_record_count
    ):
        raise ReviewDecisionError(
            "Reviewed import source accounting failed."
        )

    if (
        len(eligible.items)
        + len(result.excluded_indexes)
        != len(original.items)
    ):
        raise ReviewDecisionError(
            "Reviewed import item accounting failed."
        )

    return result
