# Kokabiel v0.3.0 — Live Acceptance Checklist

Run these tests only after an authorized controlled deployment.

Prefer a dedicated test group, approved test accounts and
a disposable database. Preserve the existing production
database and personal activity.

Record the deployed commit, version, runtime environment,
test date and individual PASS, FAIL or NOT TESTED outcomes.

Do not interpret an unavailable test as a passing result.
Never include credentials or private tracker records in
shared acceptance evidence.

## 1. Card classification

Search one example of each available type:

```text
/movie They Live
/tv Silo
/tv Chernobyl
/documentary The Act of Killing
/documentary Planet Earth III
```

Confirm that cards identify the production as Film, Documentary Film, TV Series, Limited Series, Documentary Series, or Documentary Limited Series and that series cards show seasons/episodes rather than treating the production like one movie.

## 2. Personal watchlist

1. Member A taps **My Watchlist** on a title.
2. Run `/mywatchlist` as Member A and confirm the title appears.
3. Run `/mywatchlist` as Member B and confirm it does not appear unless Member B also added it.
4. Run `/watchlist` and confirm the title appears once with the correct member count.

## 3. Movie watched status

1. Tap **Mark watched** on a movie or documentary film.
2. Run `/watched` and confirm it appears only for that member.
3. Tap **Mark watched** again and confirm the personal watched status is removed.

## 4. Series progress

1. Tap **My Progress** on a TV series, miniseries, or documentary series.
2. Confirm another member cannot operate that personal menu.
3. Open **Choose a season**.
4. Toggle one released episode.
5. Confirm `/myprogress` shows the title and episode count.
6. Mark a whole season watched.
7. Use **Mark all released watched**.
8. Confirm an ongoing show becomes **Caught up** and an ended/miniseries title becomes **Completed**.
9. Clear one season and then clear all progress.

## 5. Ratings

1. Member A taps **Rate** and selects a score.
2. Member B confirms they cannot operate Member A's rating menu.
3. Member B rates the same title.
4. Search the title again and confirm the group average reflects both ratings.

## 6. Group suggestions

1. Member A taps **Suggest to Group**.
2. Member B suggests the same title.
3. Run `/suggestions` and confirm the title appears once with two members.
4. Run `/mysuggestions` for both members.
5. Have Member A tap **Suggest to Group** again and confirm only Member A's suggestion is removed.

## 7. Migration check

Confirm the title previously stored in the old group watchlist was assigned to the member who originally added it rather than being marked for the entire group.


## 8. Private personal menu authorization

- [ ] An authorized member opens My Library privately.
- [ ] My Watchlist, Watched, My Progress, My Ratings,
      My Releases and My Suggestions deliver personal content privately.
- [ ] Group Rate and My Progress buttons open the requesting user's menu.
- [ ] Another member cannot operate that user's personal menu.
- [ ] A closed or superseded menu cannot authorize a mutation.
- [ ] Unauthorized or unverifiable members receive no protected content.
- [ ] Ordinary members cannot execute owner-only commands.
- [ ] An empty explicit allowlist does not authorize protected member menus.

## 9. Watchlist independence

Use an approved test title and record the initial state.

For watching, caught-up and completed series, verify explicit
watchlist membership survives:

- [ ] Mark episode watched.
- [ ] Mark episode unwatched.
- [ ] Mark season watched.
- [ ] Clear season progress.
- [ ] Mark all released episodes watched.
- [ ] Set Watching.
- [ ] Clear progress.
- [ ] Refresh and reopen the progress menu.
- [ ] Automatic status recalculation where reproducible.

Confirm that episode history and viewing status remain correct.

- [ ] Intentional Remove from My Watchlist removes membership only.
- [ ] Ratings and another member's state remain unchanged.
- [ ] Stale or duplicate Add and Remove buttons cannot reverse intent.

Record automatic recalculation as NOT TESTED if a suitable
newly released episode cannot be observed.

## 10. Interactive tracker review

Use synthetic or explicitly approved tracker exports.

- [ ] Authorized private upload and preview.
- [ ] Unresolved and ambiguous records are accessible for review.
- [ ] Conflicting canonical identities remain blocked.
- [ ] Eligible manual identity selection is verified.
- [ ] Individual skip and bulk exclusion work.
- [ ] Recalculation reflects current personal state.
- [ ] Excluded dependencies cannot be imported accidentally.
- [ ] Continue Reviewing invalidates the prior approval.
- [ ] The exact reviewed preview requires explicit confirmation.
- [ ] Cancellation does not erase existing library activity.
- [ ] Repeated and overlapping imports preserve verified activity.
- [ ] Conflicting existing ratings are not silently overwritten.
- [ ] Another member's personal state remains unchanged.

## 11. Import history and undo

- [ ] A successful test import appears in Import History.
- [ ] Undo displays eligible and retained title counts.
- [ ] Explicit confirmation is required.
- [ ] Subsequent manual changes are preserved.
- [ ] Other users and shared catalog records remain unaffected.
- [ ] Verified backups remain private.
- [ ] No-op reapplication does not duplicate personal records.

## 12. Telegram delivery boundaries

### R6-08 — Private activation eligibility

- [ ] Authorized member with an established DM can initiate import.
- [ ] With an approved account lacking an established DM, observe
      actual activation-link delivery eligibility.
- [ ] Any delivered activation link is bound to the intended user.
- [ ] Unavailable private activation does not disclose personal
      import information publicly.

Record the actual Telegram permission and administrator
conditions. Do not assume ephemeral delivery is universally
available.

### R6-10 — Neutral public fallback

- [ ] Personal menu delivery failure produces only appropriate
      neutral feedback where fallback is applicable.
- [ ] Shared cards do not disclose individual ratings, progress,
      import details or other private information through fallback.

### R6c-I1 — Acknowledgement and revocation

Where safely reproducible using approved test accounts:

- [ ] Revocation before authorization prevents the protected action.
- [ ] Revocation after a group toast prevents private delivery.
- [ ] An already-acknowledged group denial does not overwrite the card.
- [ ] An already-acknowledged private denial uses neutral replacement
      when Telegram permits editing.
- [ ] Previously authorized writes are not incorrectly reversed.
- [ ] Logs contain no duplicate callback acknowledgement errors.

Do not create artificial production races by modifying application
code, interfering with live database transactions or disrupting
unrelated members.

If exact timing cannot be reproduced safely, record the scenario
as NOT TESTED and reference the independent simulated acceptance.

## 13. Deployment and runtime acceptance

- [ ] Deployed version reports v0.3.0.
- [ ] Deployed commit matches the approved release integration commit.
- [ ] Startup succeeds without unexpected exceptions.
- [ ] Existing database integrity and foreign-key consistency pass.
- [ ] Previously stored personal activity is preserved.
- [ ] Expected discovery and personal commands are responsive.
- [ ] TMDB metadata retrieval works.
- [ ] Configuration and credentials remain outside the repository.
- [ ] Graceful lifecycle controls behave as expected.
- [ ] No unexpected Telegram, SQLite or resource-lifecycle errors appear.
- [ ] Rollback evidence remains available.

## 14. Owner acceptance record

Record the actual outcome of every required scenario.

Any failed or untested required case needs an explicit
disposition before public release authorization.

Development regression and independent simulated acceptance
do not replace this live acceptance record.
