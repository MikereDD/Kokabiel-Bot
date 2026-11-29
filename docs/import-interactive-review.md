# Interactive Import Review

## Purpose

Interactive review allows a user to examine unresolved,
ambiguous and conflicting tracker records before approving
an import.

Supported tracker sources remain:

- Simkl
- Trakt
- IMDb
- Letterboxd

The review workflow is private and session-bound.

## User workflow

1. Request `/import`.
2. Upload the original tracker export privately.
3. Wait for source analysis and identity resolution.
4. Open Review when records require attention.
5. Browse identity conflicts, unresolved records, other
   blockers and associated excluded records.
6. Select an available identity candidate or skip a record.
7. Optionally skip all undecided review-required records.
8. Recalculate Import Preview.
9. Inspect the eligible records and planned changes.
10. Explicitly approve Import Reviewed Records.

Continue Reviewing invalidates the previous approval and
returns to the original review decisions.

Cancel Import discards the idle session without importing
its pending records.

## Identity safety

Manual identity selection is restricted to eligible movie
and television records with candidates already present
in the original resolution.

Selections require fresh TMDB lookup verification.

Supplied canonical identifiers cannot be replaced with
different identities through review selection.

Supplied IMDb and TVDB identifiers must remain consistent
with the selected identity.

Unverified episode mappings and conflicting source claims
cannot be bypassed through manual candidate selection.

A selected identity may remain excluded if other records
in its dependency component still require review.

## Exclusions

Individual exclusions are provisional review decisions.

Bulk exclusion skips undecided review blockers while
preserving previously selected candidates.

Dependency components are evaluated before records are
removed from the planned import.

Related records may therefore be excluded together.
This intentionally prevents unsafe release of episode
history or conflicting identity claims.

Remaining unresolved conflicts are excluded from the
recalculated eligible subset.

## Incremental reconciliation

Recalculation reads the current user's database state.

Existing watched titles, watchlist entries, ratings and
episode history are considered regardless of whether
they originated from manual activity or an earlier import.

Existing ratings are not silently overwritten.

Episode progress is additive and does not invent
unverified viewing history.

Source-record accounting distinguishes original records,
eligible records and excluded records.

Merged record accounting is displayed separately.

If no eligible changes remain, an approval button is
not offered.

## Authorization and application

Review actions require the matching private user session.

Regular members remain subject to the authorized-group
membership and session expiration requirements.

Navigation and recalculation rotate callback tokens.

The reviewed approval action is separate from ordinary
and selective import approvals.

Both owners and members require a supervised writer
reservation for reviewed imports.

The exact recalculated eligible preview is passed to
the existing transactional import writer.

The original unfiltered preview cannot authorize the
reviewed import.

The writer preserves existing backup, stale-preview,
transactional rollback and journal requirements.

## Undo

Completed reviewed imports use the existing import
journal and Import History workflow.

Undo applies only to eligible personal changes in the
selected user's import batch.

Later manual activity is protected by the existing
invalidation rules.

Shared media catalog entries are retained.

Imports completed before journal support cannot be
automatically reversed.

## Limitations

Review decisions are held in memory for the current
session and are not preserved across a bot restart.

Manual selection does not repair arbitrary external
identifier conflicts or unverified episode mappings.

Dependency exclusions are deliberately conservative.

A large export may contain no eligible changes after
existing-state reconciliation and dependency exclusions.

No database schema change is required by this feature.
