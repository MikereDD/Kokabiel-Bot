# Changelog

## 0.3.0 — Interactive Tracker Import Review & Personal Library Integrity

### Added

- Interactive private review of unresolved, ambiguous and conflicting tracker records.
- Fresh verification of eligible manual identity selections.
- Individual and bulk exclusion of undecided review blockers.
- Recalculation of the reviewed import preview against current personal state.
- Separate reviewed-import approval bound to the exact eligible preview.
- Canonical identity reconciliation across Simkl, Trakt, IMDb and Letterboxd.
- Dependency-aware isolation of conflicting identifiers and unverified episode mappings.
- Private delivery of protected personal menus for authorized group members.
- Explicit, replay-resistant Add and Remove watchlist actions.

### Changed

- Series watchlists and viewing progress are independently managed.
- Episode, season and series progress changes preserve explicit watchlist membership.
- Existing personal state is reconciled regardless of whether it originated from manual activity or a previous import.
- Metadata resolution uses bounded asynchronous processing and shared request coordination.
- Review recalculation avoids unnecessary repeated snapshot copying.

### Fixed

- Conflicting canonical identity claims cannot bypass reviewed or selective import safeguards.
- Stale, duplicate and superseded watchlist actions cannot reverse the intended selection.
- Protected personal actions revalidate authorization after metadata resolution.
- Revoked authorization after callback acknowledgement cannot trigger a second acknowledgement in the corrected paths.
- TMDB HTTP status classification survives applicable response-body transport failures.
- Rate-limit cooldown and request budgets remain coordinated across client replacement.

### Security and integrity

- Preserve user isolation, existing personal ratings and verified episode history.
- Retain transactional application, verified backups, stale-preview rejection and rollback.
- Retain import journals and transactional undo for eligible personal changes.
- Preserve other users' personal records and shared media metadata.
- Keep ordinary member access separate from owner privileges.
- Reject protected member interactions when current membership cannot be verified.

### Validation

- 909 permanent regression tests across 72 modules.
- Native ARM: 909/909 normal and 909/909 optimized executions passed.
- Independent x86_64: 909/909 normal and 909/909 optimized executions passed.
- All nine tracked correction dispositions independently closed.
- 17 final independent acceptance checks passed in repeated normal and optimized runs.
- 33 authorization revocation cases passed in both execution modes.
- Five deliberately reintroduced defects detected in normal and optimized execution.
- No new material findings in the final independent confirmation.

### Compatibility

- Includes private member import and transactional undo improvements developed under 0.2.1.
- No additional database schema change is required by interactive import review.
- Upgrades from 0.2.0 include the additive import journal migration introduced during 0.2.1 development.
- Existing tracker formats, external configuration and supported Linux runtime are retained.
- Controlled deployment and live Telegram acceptance are required separately.

## 0.2.1 — 2026-11-25

### Added

- Private tracker imports initiated by members of explicitly authorized groups.
- Current Telegram membership verification and user-bound private activation.
- Expiring member import sessions without general private-command access.
- Private import history, pagination, cancellation, and return-to-upload navigation.
- Persistent import journals containing exact personal before-and-after records.
- Transactional undo with explicit confirmation and verified database backups.
- Partial undo that preserves titles modified after import.

### Fixed

- Preserve valid import sessions during competing database writes.
- Provide retry feedback instead of misleading authorization failures.
- Permit identity-bound cancellation of idle import sessions.
- Preserve undo eligibility when viewing unchanged television progress.
- Retain journal invalidation when personal viewing state genuinely changes.

### Security and integrity

- Keep member import authorization separate from owner privileges.
- Serialize import and undo database writers.
- Reject stale approvals and cross-user batch access.
- Preserve shared metadata and unrelated members' personal records.
- Add journal tables, triggers, and indexes without rewriting existing records.

### Compatibility

- Existing owner-private import access remains supported.
- Existing tracker formats and selective import approval remain supported.
- Imports completed before journal support cannot be automatically undone.
- Member imports require verifiable membership in an explicitly allowed group.

## 0.2.0 — 2026-11-25

### Personal Media Library and Release Intelligence

#### Added

- Interactive personal library with complete pagination.
- Film, television and documentary category filters.
- Personal rating, watchlist and viewing-progress navigation.
- Regional film release dates, series premieres and upcoming episodes.
- Distinct continuing, ended and canceled lifecycle information.
- Persistent region-scoped release metadata cache.
- Personal upcoming release schedule with 7, 30 and 90-day windows.
- Bounded asynchronous single-batch and multi-batch metadata refresh.
- Refresh-all progress reporting in the release schedule.
- Visible tracker import processing feedback.

#### Changed

- Personal progress groups films, television series and documentaries
  before pagination.
- Released episode totals can be retrieved for the visible page.
- Media cards include available release information.
- Import application and release metadata refresh are mutually exclusive.

#### Fixed

- Library state refreshes after watched and watchlist changes,
  invalidating previously issued action buttons.
- Future-dated release metadata can recover after clock correction.
- Persistent metadata failures no longer repeatedly monopolize batches
  while the same refresh worker remains active.
- Personal library timestamp sorting handles mixed formats and offsets.

#### Database

- Adds the `release_cache` table without replacing existing personal
  viewing records.
- Existing tracker imports, ratings and episode history are retained.

### Tracker Imports and Core Improvements

#### Added

- Native IMDb, Letterboxd, Trakt, and Simkl tracker imports.
- Private import previews with explicit approval.
- Selective approval of verified records and dependency exclusion.
- Conservative TMDB identity resolution with per-import caching.
- Transactional database application and verified pre-import backups.
- Supervised background import execution with bounded concurrency.

- Repository-level source license notice, security policy, and third-party attribution documentation for public GitHub publication.
- Explicit JustWatch attribution when streaming-provider availability is displayed.
- Media-aware classification for films, documentary films, TV series, limited series, documentary series, and documentary limited series.
- Classification-specific output cards with series status, season count, episode count, episode runtime, network/platform, and original-run dates.
- Personal watchlists and viewing state keyed by Telegram user ID and media identity.
- Personal movie and documentary-film watched status.
- Personal TV, miniseries, and documentary-series episode progress.
- Individual episode toggles, season-wide controls, mark-all-released, Watching, Caught up, Completed, and clear-progress actions.
- Owner-bound personal rating and progress menus.
- `/mywatchlist`, `/myprogress`, `/suggestions`, and `/mysuggestions`.
- Group suggestions with per-member attribution and duplicate-title aggregation.
- Aggregated group watchlist based on members' personal watchlists.
- Automatic migration of legacy group catalog entries and recommendations.
- TMDB details and season caches to limit repeated API calls during progress selection.
- Owner-only command authorization through `OWNER_USER_IDS`.
- `/adminhelp`, `/whoami`, `/groups`, `/leave`, `/leavechat`, `/status`, `/reload`, `/restart`, and `/shutdown`.

#### Changed

- Reorganized Telegram handlers under `handlers/` and artwork under `assets/` so the repository layout matches the runtime imports and asset paths.
- Revamped the project README for standalone GitHub publication and deployment.
- Expanded `.gitignore` coverage for runtime data, private configuration, credentials, build output, editor files, and local archives.
- Shared media cards now use neutral controls that make sense to every member.
- `Recommend` is now `Suggest to Group`.
- `/watched` now shows the requesting member's watched, caught-up, and completed titles.
- Ratings remain individual while the card displays the calculated group average.
- Ongoing series automatically return from Caught up to Watching when new released episodes appear.
- Owner callbacks bypass the normal group allowlist while still requiring an owner ID.
- Logging reconfiguration closes replaced handlers cleanly.

#### Fixed

- Order-dependent verification of imported series and episode history.
- Import session recovery following failed Telegram message delivery.
- Duplicate confirmation and stale-session authorization safeguards.
- Unnecessary backup creation for stale previews and semantic no-ops.
- Backup collision handling and cooperative backup deadlines.
- SQLite connection cleanup.
- Group command responsiveness during active imports.
- Graceful owner restart and shutdown during import processing.
- Unverified Simkl anime episode numbering now requires review.
- Import no-op messages distinguish current database state from
  proof of a previous transaction.

## 0.1 — 2026-07-28

### Added

- Official Kokabiel identity: **Film, TV & Documentary Guide**.
- Direct-script Telegram bot foundation using `kokabiel.py`.
- TMDB film, TV, documentary, and combined search.
- Same-title disambiguation with paginated inline buttons.
- Poster-based media cards with trailer, IMDb, TMDB, and watch-provider links.
- SQLite catalog foundation.
- Per-member 1–10 ratings and recommendations.
- Random selection from the watchlist.
- External private configuration under `~/bots/config/`.
- Explicit command-only privacy boundary.
- `/about` credits card with the required TMDB notice and approved logo assets.
