"""Read-only, bounded navigation of import review records."""

from __future__ import annotations

import unicodedata

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from imports.db_preview import ImportDatabasePreview
from imports.selective import SelectiveImportPreview
from imports.review import (
    ReviewDecision,
    ReviewedImportPreview,
    SelectionVerificationFailure,
    candidate_selectable,
    bulk_skip_review_records,
)


PAGE_SIZE = 5
DETAIL_PAGE_SIZE = 6

CATEGORIES = (
    ("identity", "Identity review"),
    ("unresolved", "Unresolved records"),
    ("other", "Other blocking conflicts"),
    ("linked", "Associated excluded records"),
)


CATEGORY_CODES = {
    "identity": "i",
    "unresolved": "u",
    "other": "o",
    "linked": "l",
}

CODE_CATEGORIES = {
    code: name
    for name, code in CATEGORY_CODES.items()
}


def _clean(value, limit=120):
    if value is None:
        return "Unknown"

    text = "".join(
        " " if unicodedata.category(char).startswith("C")
        else char
        for char in str(value)
    )

    text = " ".join(text.split())

    if not text:
        return "Unknown"

    if len(text) > limit:
        return text[:limit - 1] + "…"

    return text


def _button(label, action, token):
    data = f"imp|{action}|{token}"

    if len(data.encode("utf-8")) > 64:
        raise ValueError("Review callback exceeds Telegram limit.")

    return InlineKeyboardButton(
        label,
        callback_data=data,
    )


def _number(value):
    if (
        not value.isascii()
        or not value.isdecimal()
        or len(value) > 6
    ):
        raise ValueError("Invalid review page or record.")

    return int(value)


def review_categories(preview, selective=None):
    groups = {
        name: []
        for name, _ in CATEGORIES
    }

    linked = set()

    if (
        isinstance(selective, SelectiveImportPreview)
        and selective.full == preview
    ):
        linked = {
            id(item)
            for item in selective.excluded
            if not item.needs_review
        }

    for item in preview.items:
        if item.needs_review:
            status = item.resolution.status

            if status == "needs_review":
                groups["identity"].append(item)
            elif status == "unresolved":
                groups["unresolved"].append(item)
            else:
                groups["other"].append(item)

        elif id(item) in linked:
            groups["linked"].append(item)

    return groups


def _record_title(item, limit=100):
    record = item.resolution.plan_item.proposed

    title = _clean(record.title, limit)

    if record.year is not None:
        title += f" ({record.year})"

    if record.season is not None:
        title += f" S{record.season}"

    if record.episode is not None:
        title += f"E{record.episode}"

    return title


def _reason(item):
    for notice in item.notices:
        if notice.severity == "review":
            return _clean(notice.message, 140)

    return "Excluded because a related record requires review."


def _footer(token):
    return [
        [_button("↩ Back to Import Preview", "review_back", token)],
        [_button("❌ Cancel Import", "cancel", token)],
    ]


def _detail_entries(item):
    entries = []

    for notice in item.notices:
        entries.append(
            f"{_clean(notice.severity, 20)}: "
            f"{_clean(notice.message, 180)}"
        )

    for conflict in item.resolution.plan_item.conflicts:
        entries.append(
            f"Source conflict — {_clean(conflict.field, 35)}: "
            f"{_clean(conflict.message, 160)}"
        )

        for value in conflict.values:
            entries.append(
                f"Conflicting value: {_clean(value, 140)}"
            )

    for candidate in item.resolution.candidates:
        entries.append(
            f"TMDB candidate: {_clean(candidate.title, 90)} "
            f"({_clean(candidate.year, 15)})\n"
            f"Type: {_clean(candidate.media_type, 15)} · "
            f"TMDB ID: {candidate.tmdb_id}"
        )

    if not entries:
        entries.append(_reason(item))

    return entries



def update_review_decisions(
    preview,
    action,
    decisions,
    *,
    selective=None,
):
    """Return immutable draft decisions and the next display action."""

    if action == "review_reset":
        return (), "review"

    if action == "review_skip_all":
        if selective is None:
            raise ValueError("Selective preview unavailable.")

        return (
            bulk_skip_review_records(
                preview,
                decisions,
                selective=selective,
            ),
            "review",
        )

    parts = action.split("_")

    if (
        len(parts) < 2
        or parts[0] != "review"
        or parts[1] not in {"skip", "pick", "clear"}
    ):
        return None

    kind = parts[1]

    if len(parts) != (4 if kind == "pick" else 3):
        raise ValueError("Malformed review decision.")

    index = _number(parts[2])

    if index >= len(preview.items):
        raise ValueError("Unknown review record.")

    item = preview.items[index]

    # A forged callback must not target an unrelated verified
    # record that is absent from the review interface.

    groups = review_categories(preview, selective)

    location = next(
        (
            (category, position)
            for category, items in groups.items()
            for position, value in enumerate(items)
            if value is item
        ),
        None,
    )

    if location is None:
        raise ValueError("Record is not available for review.")

    current = {
        decision.item_index: decision
        for decision in decisions
    }

    if kind == "clear":
        current.pop(index, None)

    elif kind == "skip":
        current[index] = ReviewDecision(index)

    else:
        candidate_index = _number(parts[3])

        if not candidate_selectable(item, candidate_index):
            raise ValueError("Candidate cannot be selected safely.")

        current[index] = ReviewDecision(index, candidate_index)

    category, position = location

    return (
        tuple(current[key] for key in sorted(current)),
        f"review_item_{CATEGORY_CODES[category]}_{position}_0",
    )


def render_review(
    preview: ImportDatabasePreview,
    action: str,
    token: str,
    *,
    selective: SelectiveImportPreview | None = None,
    decisions: tuple[ReviewDecision, ...] = (),
    failures: tuple[SelectionVerificationFailure, ...] = (),
):
    """Return review navigation and session-local decision controls."""

    if not preview.review_count:
        raise ValueError("No review-required records.")

    groups = review_categories(preview, selective)

    labels = dict(CATEGORIES)

    choices = {
        decision.item_index: decision
        for decision in decisions
    }

    indexes = {
        id(item): index
        for index, item in enumerate(preview.items)
    }

    failure_by_index = {
        failure.item_index: failure
        for failure in failures
    }

    if action == "review":
        lines = [
            "📋 Kokabiel — Import Review",
            "",
            f"Source: {_clean(preview.source.capitalize(), 30)}",
            f"Source records: {preview.raw_record_count}",
            f"Items requiring review: {preview.review_count}",
            "",
        ]

        rows = []

        for name, label in CATEGORIES:
            count = len(groups[name])

            lines.append(f"• {label}: {count}")

            if count:
                rows.append([
                    _button(
                        f"{label} ({count})",
                        f"review_page_{CATEGORY_CODES[name]}_0",
                        token,
                    )
                ])

        if (
            isinstance(selective, SelectiveImportPreview)
            and selective.full == preview
        ):
            eligible_changes = sum(
                item.has_changes
                for item in selective.eligible.items
            )

            lines.extend([
                "",
                f"Eligible changed items: {eligible_changes}",
                f"Excluded source records: "
                f"{selective.excluded_raw_record_count}",
                f"Dependency-excluded items: "
                f"{selective.dependency_excluded_count}",
            ])

            if eligible_changes:
                lines.append(
                    "Verified changes are available "
                    "from the import preview."
                )
            else:
                lines.append(
                    "No eligible changes remain after "
                    "review and dependency exclusions."
                )

        if (
            selective is not None
            and any(
                item.needs_review and index not in choices
                for index, item in enumerate(preview.items)
            )
        ):
            rows.append([
                _button(
                    "Skip All Undecided Review Records",
                    "review_skip_all",
                    token,
                )
            ])

        if selective is not None:
            rows.append([
                _button(
                    "🔄 Recalculate Import Preview",
                    "review_recalculate",
                    token,
                )
            ])

        if choices:
            skipped = sum(
                decision.candidate_index is None
                for decision in decisions
            )

            lines.extend([
                "",
                f"Draft exclusions: {skipped}",
                f"Draft identity selections: {len(choices) - skipped}",
                "Decisions are not yet applied.",
            ])

            rows.append([
                _button(
                    "Clear All Review Decisions",
                    "review_reset",
                    token,
                )
            ])

        if failures:
            lines.extend([
                "",
                f"Failed identity selections: {len(failures)}",
                "Failed selections are marked in the record lists.",
                "Open a record to see its verification failure.",
            ])

        lines.extend([
            "",
            "Select a category to examine its records.",
            "No database changes have been applied.",
        ])

        rows.extend(_footer(token))

        return "\n".join(lines), InlineKeyboardMarkup(rows)

    parts = action.split("_")

    if (
        len(parts) == 4
        and parts[:2] == ["review", "page"]
    ):
        category = CODE_CATEGORIES.get(
            parts[2], parts[2]
        )
        page = _number(parts[3])

        if category not in groups:
            raise ValueError("Unknown review category.")

        items = groups[category]
        start = page * PAGE_SIZE

        if start >= len(items):
            raise ValueError("Review page unavailable.")

        page_count = (
            len(items) + PAGE_SIZE - 1
        ) // PAGE_SIZE

        lines = [
            f"📋 {labels[category]}",
            f"Page {page + 1} of {page_count}",
            f"{len(items)} records",
            "",
        ]

        rows = []

        for index, item in enumerate(
            items[start:start + PAGE_SIZE],
            start=start,
        ):
            title = _record_title(item)

            decision = choices.get(indexes[id(item)])

            if decision is not None:
                title = (
                    "[Skip] "
                    if decision.candidate_index is None
                    else "[Selected] "
                ) + title

            failure = failure_by_index.get(indexes[id(item)])

            if failure is not None:
                title = "[Failed] " + title

            lines.extend([
                f"{index + 1}. {title}",
                _reason(item),
                "",
            ])

            rows.append([
                _button(
                    f"{index + 1}. {_record_title(item, 36)}",
                    f"review_item_{CATEGORY_CODES[category]}_{index}_0",
                    token,
                )
            ])

        navigation = []

        if page:
            navigation.append(
                _button(
                    "‹ Previous",
                    f"review_page_{CATEGORY_CODES[category]}_{page - 1}",
                    token,
                )
            )

        if page + 1 < page_count:
            navigation.append(
                _button(
                    "Next ›",
                    f"review_page_{CATEGORY_CODES[category]}_{page + 1}",
                    token,
                )
            )

        if navigation:
            rows.append(navigation)

        rows.append([
            _button("↩ Review Categories", "review", token)
        ])

        rows.extend(_footer(token))

        return "\n".join(lines), InlineKeyboardMarkup(rows)

    if (
        len(parts) == 5
        and parts[:2] == ["review", "item"]
    ):
        category = CODE_CATEGORIES.get(
            parts[2], parts[2]
        )
        index = _number(parts[3])
        page = _number(parts[4])

        if category not in groups:
            raise ValueError("Unknown review category.")

        items = groups[category]

        if index >= len(items):
            raise ValueError("Review record unavailable.")

        item = items[index]
        record = item.resolution.plan_item.proposed

        entries = _detail_entries(item)

        start = page * DETAIL_PAGE_SIZE

        if start >= len(entries):
            raise ValueError("Review detail page unavailable.")

        page_count = (
            len(entries) + DETAIL_PAGE_SIZE - 1
        ) // DETAIL_PAGE_SIZE

        lines = [
            "🔎 Import Review — Record Details",
            "",
            _record_title(item, 120),
            f"Source type: {_clean(record.media_type, 20)}",
            f"Resolution: {_clean(item.resolution.status, 30)}",
            f"Source records: "
            f"{item.resolution.plan_item.source_record_count}",
        ]

        for field in (
            "tmdb_id",
            "imdb_id",
            "tvdb_id",
            "trakt_id",
            "simkl_id",
        ):
            value = getattr(record, field)

            if value is not None:
                lines.append(
                    f"{field.upper()}: {_clean(value, 50)}"
                )

        if record.episode_mapping_unverified:
            lines.append("Episode mapping is unverified.")

        if (
            item.resolution.method == "title_year"
            and item.resolution.candidates
            and (
                record.imdb_id
                or record.tvdb_id is not None
            )
        ):
            lines.append(
                "Title matches are informational only. "
                "The supplied external ID could not be verified. "
                "Skip this record or correct the export and re-upload."
            )

        lines.extend([
            "",
            f"Reason: {_clean(item.resolution.reason, 180)}",
            f"Available candidates: "
            f"{len(item.resolution.candidates)}",
            "",
            f"Details {page + 1} of {page_count}",
            "",
        ])

        for entry in entries[start:start + DETAIL_PAGE_SIZE]:
            lines.append(f"• {entry}")

        original_index = indexes[id(item)]
        decision = choices.get(original_index)
        failure = failure_by_index.get(original_index)

        if failure is not None:
            lines.extend([
                "",
                "Identity verification failed:",
                _clean(failure.reason, 180),
                "This record and its dependencies remain excluded.",
                "Clear or skip the selection as needed.",
                "Re-upload the export if fresh candidates are needed.",
            ])

        if decision is not None:
            if decision.candidate_index is None:
                lines.extend([
                    "",
                    "Draft decision: Exclude this record.",
                ])
            else:
                candidate = item.resolution.candidates[
                    decision.candidate_index
                ]

                lines.extend([
                    "",
                    f"Draft selection: {_clean(candidate.title, 90)}",
                    f"Selected TMDB ID: {candidate.tmdb_id}",
                ])

        lines.extend([
            "",
            "Decisions are provisional until preview recalculation.",
            "No changes have been applied.",
        ])

        rows = []

        # Candidate buttons correspond to candidates displayed
        # on this detail page, not undisplayed search results.

        candidates = item.resolution.candidates
        offset = len(entries) - len(candidates)

        for candidate_index, candidate in enumerate(candidates):
            if (
                start <= offset + candidate_index
                < start + DETAIL_PAGE_SIZE
                and candidate_selectable(item, candidate_index)
            ):
                rows.append([
                    _button(
                        f"Select {_clean(candidate.title, 30)} "
                        f"({candidate.tmdb_id})",
                        f"review_pick_{original_index}_{candidate_index}",
                        token,
                    )
                ])

        rows.append([
            _button(
                "Skip This Record",
                f"review_skip_{original_index}",
                token,
            )
        ])

        if decision is not None:
            rows.append([
                _button(
                    "Clear This Decision",
                    f"review_clear_{original_index}",
                    token,
                )
            ])

        navigation = []

        if page:
            navigation.append(
                _button(
                    "‹ Previous",
                    f"review_item_{CATEGORY_CODES[category]}_{index}_{page - 1}",
                    token,
                )
            )

        if page + 1 < page_count:
            navigation.append(
                _button(
                    "Next ›",
                    f"review_item_{CATEGORY_CODES[category]}_{index}_{page + 1}",
                    token,
                )
            )

        if navigation:
            rows.append(navigation)

        rows.append([
            _button(
                "↩ Back to Records",
                f"review_page_{CATEGORY_CODES[category]}_{index // PAGE_SIZE}",
                token,
            )
        ])

        rows.append([
            _button("↩ Review Categories", "review", token)
        ])

        rows.extend(_footer(token))

        return "\n".join(lines), InlineKeyboardMarkup(rows)

    raise ValueError("Unknown review action.")


def render_review_result(
    result: ReviewedImportPreview,
    token: str,
):
    """Display the exact recalculated scope for explicit approval."""

    eligible = result.eligible

    included_selections = (
        set(result.verified_selections)
        - set(result.excluded_indexes)
    )

    lines = [
        "📋 Kokabiel — Reviewed Import",
        "",
        f"Source: {_clean(eligible.source.capitalize(), 30)}",
        "",
        "Source accounting",
        f"• Original source records: "
        f"{result.original.raw_record_count}",
        f"• Eligible source records: "
        f"{eligible.raw_record_count}",
        f"• Excluded source records: "
        f"{result.excluded_raw_record_count}",
        "",
        "Merged record accounting",
        f"• Explicitly skipped: "
        f"{len(result.explicitly_skipped)}",
        f"• Dependency exclusions: "
        f"{len(result.dependency_excluded)}",
        f"• Remaining conflicts excluded: "
        f"{len(result.remaining_review)}",
        f"• Verified identity selections: "
        f"{len(result.verified_selections)}",
        f"• Selected identities included: "
        f"{len(included_selections)}",
        "",
        "Planned database changes",
        f"• New catalog rows: {eligible.media_add_count}",
        f"• Personal states added: {eligible.state_add_count}",
        f"• Personal states updated: {eligible.state_update_count}",
        f"• Episodes added: {eligible.episode_add_count}",
        f"• Ratings added: {eligible.rating_add_count}",
        f"• Unchanged/skipped: {eligible.skip_count}",
        "",
    ]

    if result.verification_failures:
        lines.extend([
            "",
            "Identity verification failures",
            f"• Failed selections: "
            f"{len(result.verification_failures)}",
        ])

        for failure in result.verification_failures[:5]:
            item = result.original.items[failure.item_index]

            lines.append(
                f"• Record {failure.item_index + 1}: "
                f"{_clean(_record_title(item), 64)}"
            )

            lines.append(
                f"  {_clean(failure.reason, 100)}"
            )

        hidden = len(result.verification_failures) - 5

        if hidden > 0:
            lines.append(
                f"• {hidden} additional failed selections."
            )

            lines.append(
                "Continue Reviewing to inspect all failed records."
            )

        lines.extend([
            "Failed selections and their dependencies are excluded.",
            "Continue reviewing to inspect recovery instructions.",
        ])

    if not result.has_changes:
        lines.append(
            "No eligible changes remain to import."
        )

    if result.remaining_review:
        lines.append(
            "Remaining conflicts are excluded from this preview."
        )

    lines.extend([
        "",
        "No database changes have been applied.",
        "Continue reviewing to revise your decisions.",
    ])

    rows = [
        [
            _button(
                "↩ Continue Reviewing",
                "review_resume",
                token,
            )
        ],
        [
            _button(
                "❌ Cancel Import",
                "cancel",
                token,
            )
        ],
    ]

    if (
        result.has_changes
        and not eligible.review_count
    ):
        lines.extend([
            "",
            "Importing will apply only the eligible records above.",
            "Excluded records will not be imported.",
        ])

        rows.insert(0, [
            _button(
                "✅ Import Reviewed Records",
                "apply_reviewed",
                token,
            )
        ])

    return "\n".join(lines), InlineKeyboardMarkup(rows)
