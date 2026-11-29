"""Detect contradictory canonical identities within an import.

Strong identity relationships are intentionally separate from
conservative review-exclusion dependencies.

This module performs no network requests or database writes.
"""

from __future__ import annotations

from imports.resolve import ResolvedImportItem


CanonicalIdentity = tuple[str, int]
StrongIdentityKey = tuple[str, str, str]


def _strong_identity_keys(
    item: ResolvedImportItem,
) -> set[StrongIdentityKey]:
    """Return explicit source identity claims and the resolved identity.

    Titles and unselected candidates are not identity proof.
    Tracker-specific identifiers remain source-scoped.
    """

    record = item.plan_item.proposed

    if (
        record.episode_mapping_unverified
        and record.source != "simkl"
        and record.media_type in {"episode", "season"}
    ):
        return set()

    if record.media_type == "movie":
        namespace = "movie"
    elif record.media_type in {"tv", "season", "episode"}:
        namespace = "tv"
    elif item.resolved is not None:
        namespace = item.resolved.media_type
    else:
        # Unknown records without a resolved canonical identity
        # must not assert equivalence across media namespaces.
        return set()

    keys: set[StrongIdentityKey] = set()

    def add(field, value):
        if value is None:
            return

        normalized = str(value).strip().casefold()

        if not normalized:
            return

        keys.add((namespace, field, normalized))

    for field in ("tmdb_id", "imdb_id", "tvdb_id"):
        add(field, getattr(record, field))

    for field in ("trakt_id", "simkl_id"):
        add(
            f"{record.source}:{field}",
            getattr(record, field),
        )

    # The merge planner retains conflicting identity claims
    # even when its proposed record contains only one value.
    # Preserve those relationships for conflict detection.
    # These claims never authorize a canonical identity.
    for conflict in item.plan_item.conflicts:
        field = conflict.field

        if field in {"tmdb_id", "imdb_id", "tvdb_id"}:
            for value in conflict.values:
                add(field, value)

        elif field in {"trakt_id", "simkl_id"}:
            for value in conflict.values:
                add(f"{record.source}:{field}", value)

    if (
        item.status == "resolved"
        and item.resolved is not None
    ):
        keys.add((
            item.resolved.media_type,
            "tmdb_id",
            str(item.resolved.tmdb_id),
        ))

    return keys


def canonical_identity_conflicts(
    items: tuple[ResolvedImportItem, ...],
) -> dict[int, tuple[CanonicalIdentity, ...]]:
    """Return every record in a contradictory strong-identity component.

    A component is contradictory when its resolved records establish
    more than one distinct canonical identity.

    Relationships can be transitive. Unresolved records with explicit
    identity claims can connect components, but unselected candidates
    and title similarity cannot establish canonical equivalence.

    The input is immutable and output ordering is deterministic.
    """

    parents = list(range(len(items)))
    sizes = [1] * len(items)

    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]

        return index

    def union(left, right):
        left = find(left)
        right = find(right)

        if left == right:
            return

        if sizes[left] < sizes[right]:
            left, right = right, left

        parents[right] = left
        sizes[left] += sizes[right]

    owners: dict[StrongIdentityKey, int] = {}

    for index, item in enumerate(items):
        for key in _strong_identity_keys(item):
            previous = owners.setdefault(key, index)
            union(index, previous)

    identities: dict[int, set[CanonicalIdentity]] = {}

    for index, item in enumerate(items):
        if (
            item.status != "resolved"
            or item.resolved is None
        ):
            continue

        canonical = (
            item.resolved.media_type,
            item.resolved.tmdb_id,
        )

        identities.setdefault(
            find(index), set()
        ).add(canonical)

    contradictory = {
        component: tuple(sorted(values))
        for component, values in identities.items()
        if len(values) > 1
    }

    return {
        index: contradictory[find(index)]
        for index in range(len(items))
        if find(index) in contradictory
    }
