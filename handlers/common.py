from __future__ import annotations

import logging
from functools import partial

from telegram import ReplyParameters, Update
from telegram.constants import ChatType
from telegram.ext import ContextTypes
from telegram.error import TelegramError

from config import Settings
from database import Database
from tmdb import TmdbClient

LOGGER = logging.getLogger(__name__)

PRIVATE_LABEL = "🔒 Private to you\n\n"


def settings(context: ContextTypes.DEFAULT_TYPE) -> Settings:
    return context.application.bot_data["settings"]


def database(context: ContextTypes.DEFAULT_TYPE) -> Database:
    return context.application.bot_data["database"]


def tmdb(context: ContextTypes.DEFAULT_TYPE) -> TmdbClient:
    return context.application.bot_data["tmdb"]


def _ephemeral_message_id(message) -> int | None:
    if message is None:
        return None
    value = (message.api_kwargs or {}).get("ephemeral_message_id")
    return value if isinstance(value, int) else None



PERSONAL_ORIGINS_KEY = "kokabiel_personal_origins"
MAX_PERSONAL_ORIGINS = 128

PRIVATE_MENU_INSTRUCTION = (
    "Open a private chat with Kokabiel, press Start, "
    "then request your personal menu again in this group."
)


def personal_menu_origin(update, context):
    """Look up an origin bound to this private message and user."""
    chat = update.effective_chat
    user = update.effective_user
    query = update.callback_query

    if (
        chat is None
        or user is None
        or chat.type != ChatType.PRIVATE
        or chat.id != user.id
        or user.id <= 0
        or getattr(user, "is_bot", False)
        or query is None
        or query.message is None
    ):
        return None

    message = query.message

    if (
        message.chat.type != ChatType.PRIVATE
        or message.chat.id != user.id
    ):
        return None

    return context.user_data.get(
        PERSONAL_ORIGINS_KEY, {}
    ).get(message.message_id)


def forget_personal_menu(update, context):
    """Invalidate the origin associated with a closed private menu."""
    chat = update.effective_chat
    user = update.effective_user
    query = update.callback_query

    if (
        chat is None
        or user is None
        or chat.type != ChatType.PRIVATE
        or chat.id != user.id
        or query is None
        or query.message is None
        or query.message.chat.id != user.id
    ):
        return

    origins = context.user_data.get(
        PERSONAL_ORIGINS_KEY, {}
    )
    origins.pop(query.message.message_id, None)


def personal_chat_id(update, context):
    """Return the originating group for a bound personal menu."""
    origin = personal_menu_origin(update, context)

    if origin is not None:
        return origin.group_id

    return update.effective_chat.id


PERSONAL_MENU_UNAVAILABLE = (
    "Personal menus require an authorized group "
    "and verified membership."
)


async def _reply_access_denied(
    update, message: str, *, acknowledged: bool = False
) -> None:
    query = update.callback_query

    if acknowledged:
        # A callback can only be acknowledged once.
        # Never replace a shared group media card.
        chat = update.effective_chat
        user = update.effective_user
        target = query.message if query is not None else None

        if (
            chat is not None
            and user is not None
            and chat.type == ChatType.PRIVATE
            and chat.id == user.id
            and target is not None
            and target.chat.type == ChatType.PRIVATE
            and target.chat.id == user.id
        ):
            try:
                await target.edit_text(
                    text=message,
                    reply_markup=None,
                )
            except TelegramError:
                LOGGER.debug(
                    "Unable to update unavailable personal menu"
                )

        return

    if query is not None:
        await query.answer(message, show_alert=True)
    elif update.effective_message is not None:
        await update.effective_message.reply_text(message)


async def _reply_personal_unavailable(
    update, *, acknowledged: bool = False
):
    await _reply_access_denied(
        update,
        PERSONAL_MENU_UNAVAILABLE,
        acknowledged=acknowledged,
    )


async def personal_action_allowed(
    update, context, *, acknowledged: bool = False
):
    """Revalidate personal access before asynchronous actions commit."""
    from handlers.import_access import group_import_origin
    from handlers.import_tasks import IMPORT_TASK_MANAGER_KEY

    chat = update.effective_chat
    user = update.effective_user

    if chat is None or user is None:
        return False

    if chat.type == ChatType.PRIVATE:
        if chat.id != user.id or getattr(user, "is_bot", False):
            await _reply_personal_unavailable(
                update, acknowledged=acknowledged
            )
            return False

        return await allowed(
            update, context, personal_menu=True,
            acknowledged=acknowledged,
        )

    if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return False

    if await group_import_origin(update, context) is None:
        await _reply_personal_unavailable(
            update, acknowledged=acknowledged
        )
        return False

    manager = context.application.bot_data.get(
        IMPORT_TASK_MANAGER_KEY
    )

    if (
        manager is not None
        and manager.writer_count
        and not manager.is_current_writer()
    ):
        await _reply_import_busy(
            update, acknowledged=acknowledged
        )
        return False

    return True


async def send_private_menu_text(
    update,
    context,
    text,
    *,
    parse_mode=None,
    reply_markup=None,
    acknowledged: bool = False,
):
    """Never send personal menu content to a group."""
    from handlers.import_access import (
        group_import_origin,
        verify_member_origin,
    )

    chat = update.effective_chat
    user = update.effective_user

    if (
        chat is None
        or user is None
        or user.id <= 0
        or getattr(user, "is_bot", False)
    ):
        return None

    origin = None
    group_request = chat.type in {
        ChatType.GROUP, ChatType.SUPERGROUP
    }

    if group_request:
        origin = await group_import_origin(update, context)

        if origin is None:
            await _reply_personal_unavailable(
                update, acknowledged=acknowledged
            )
            return None

    elif chat.type == ChatType.PRIVATE:
        if chat.id != user.id:
            return None

        origin = personal_menu_origin(update, context)

        if origin is not None:
            if not await verify_member_origin(
                context, origin, user.id
            ):
                return None

        elif user.id not in settings(context).owner_user_ids:
            return None

    else:
        return None

    try:
        message = await context.bot.send_message(
            chat_id=user.id,
            text=text,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
        )
    except TelegramError:
        if group_request:
            await context.bot.send_message(
                chat_id=chat.id,
                text=PRIVATE_MENU_INSTRUCTION,
            )
        return None

    if (
        message is None
        or message.chat.type != ChatType.PRIVATE
        or message.chat.id != user.id
        or not isinstance(message.message_id, int)
        or message.message_id <= 0
    ):
        raise RuntimeError("Unexpected private menu delivery identity")

    if origin is not None:
        origins = context.user_data.setdefault(
            PERSONAL_ORIGINS_KEY, {}
        )

        origins[message.message_id] = origin

        while len(origins) > MAX_PERSONAL_ORIGINS:
            origins.pop(next(iter(origins)))

    return message


async def reply_personal_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    *,
    parse_mode=None,
    reply_markup=None,
):
    """Send personal output without exposing it to the group."""

    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message

    if chat is None or user is None or message is None:
        return None

    # Owner-private access remains a normal private-chat response.
    if chat.type == ChatType.PRIVATE:
        return await message.reply_text(
            text,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
        )

    if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return None

    incoming_ephemeral_id = _ephemeral_message_id(message)

    kwargs = {
        "chat_id": chat.id,
        "text": PRIVATE_LABEL + text,
        "parse_mode": parse_mode,
        "reply_markup": reply_markup,
        "api_kwargs": {
            "ephemeral_message_parameters": {
                "receiver_user_id": user.id,
            },
        },
    }

    # Non-admin ephemeral interactions can be tied to the incoming
    # ephemeral command. Administrators may send directly to the user.
    if incoming_ephemeral_id is not None:
        kwargs["reply_parameters"] = ReplyParameters(
            message_id=None,
            api_kwargs={
                "ephemeral_message_id": incoming_ephemeral_id,
            },
        )

    return await context.bot.send_message(**kwargs)


async def send_personal_callback_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    *,
    parse_mode=None,
    reply_markup=None,
    acknowledged: bool = False,
):
    return await send_private_menu_text(
        update,
        context,
        text,
        parse_mode=parse_mode,
        reply_markup=reply_markup,
        acknowledged=acknowledged,
    )


async def edit_personal_text(
    context: ContextTypes.DEFAULT_TYPE,
    message,
    receiver_user_id: int,
    text: str,
    *,
    parse_mode=None,
    reply_markup=None,
) -> None:
    """Edit either a normal private reply or an ephemeral group reply."""

    if (
        message is None
        or message.chat.type != ChatType.PRIVATE
        or message.chat.id != receiver_user_id
    ):
        raise ValueError("Personal message identity mismatch")

    display_text = (
        PRIVATE_LABEL + text
        if message.chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        else text
    )

    ephemeral_id = _ephemeral_message_id(message)
    if ephemeral_id is None:
        await message.edit_text(
            text=display_text,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
        )
        return

    data = {
        "chat_id": message.chat.id,
        "receiver_user_id": receiver_user_id,
        "ephemeral_message_id": ephemeral_id,
        "text": display_text,
        "reply_markup": (
            reply_markup.to_dict()
            if reply_markup is not None
            else {"inline_keyboard": []}
        ),
    }
    if parse_mode is not None:
        data["parse_mode"] = parse_mode

    await context.bot._post(
        "editEphemeralMessageText",
        data=data,
    )


async def delete_personal_message(
    context: ContextTypes.DEFAULT_TYPE,
    message,
    receiver_user_id: int,
) -> None:
    """Delete either a normal private message or an ephemeral group message."""

    if (
        message is None
        or message.chat.type != ChatType.PRIVATE
        or message.chat.id != receiver_user_id
    ):
        raise ValueError("Personal message identity mismatch")

    ephemeral_id = _ephemeral_message_id(message)
    if ephemeral_id is None:
        await message.delete()
        return

    await context.bot._post(
        "deleteEphemeralMessage",
        data={
            "chat_id": message.chat.id,
            "receiver_user_id": receiver_user_id,
            "ephemeral_message_id": ephemeral_id,
        },
    )


async def _record_activity(
    db,
    *,
    chat_id: int,
    chat_type: str,
    title: str,
    username: str | None,
    user_id: int | None,
    user_name: str | None,
) -> None:
    try:
        await db.record_chat(
            chat_id=chat_id,
            chat_type=chat_type,
            title=title,
            username=username,
        )

        if user_id is not None:
            await db.record_user_chat(
                chat_id=chat_id,
                user_id=user_id,
                user_name=user_name or str(user_id),
            )

    except Exception:
        LOGGER.exception(
            "Could not record chat/user activity for chat %s",
            chat_id,
        )


async def _reply_import_busy(
    update: Update, *, acknowledged: bool = False
) -> None:
    await _reply_access_denied(
        update,
        "An import is being applied. "
        "Please try this action again shortly.",
        acknowledged=acknowledged,
    )


async def allowed(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    defer_activity: bool = False,
    personal_menu: bool = False,
    acknowledged: bool = False,
) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    current = settings(context)
    configured = current.allowed_chat_ids

    owner_private_chat = (
        chat is not None
        and chat.type == ChatType.PRIVATE
        and user is not None
        and user.id in current.owner_user_ids
    )

    allowed_group_chat = (
        chat is not None
        and chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}
        and (not configured or chat.id in configured)
    )

    if personal_menu and not owner_private_chat:
        from handlers.import_access import verify_member_origin
        from handlers.import_tasks import IMPORT_TASK_MANAGER_KEY

        origin = personal_menu_origin(update, context)

        if origin is None or not await verify_member_origin(
            context, origin, user.id
        ):
            await _reply_access_denied(
                update,
                "This personal menu has expired or is unavailable.",
                acknowledged=acknowledged,
            )
            return False

        manager = context.application.bot_data.get(
            IMPORT_TASK_MANAGER_KEY
        )

        if (
            manager is not None
            and manager.writer_count
            and not manager.is_current_writer()
        ):
            await _reply_import_busy(update, acknowledged=acknowledged)
            return False

        return True

    if owner_private_chat or allowed_group_chat:
        # Import lazily to avoid the common/import-task
        # module dependency cycle during startup.
        from handlers.import_tasks import (
            IMPORT_TASK_MANAGER_KEY,
        )

        manager = context.application.bot_data.get(
            IMPORT_TASK_MANAGER_KEY
        )

        blocked_by_writer = (
            manager is not None
            and manager.writer_count
            and not manager.is_current_writer()
        )

        if blocked_by_writer and not defer_activity:
            await _reply_import_busy(update, acknowledged=acknowledged)
            return False

        group_user = (
            user if allowed_group_chat else None
        )

        operation = partial(
            _record_activity,
            database(context),
            chat_id=chat.id,
            chat_type=chat.type,
            title=_chat_title(update),
            username=chat.username,
            user_id=(
                group_user.id
                if group_user is not None
                else None
            ),
            user_name=(
                group_user.full_name
                or group_user.username
                or str(group_user.id)
                if group_user is not None
                else None
            ),
        )

        if blocked_by_writer:
            if not manager.defer_activity(operation):
                await _reply_import_busy(update, acknowledged=acknowledged)
                return False

            return True

        await operation()
        return True

    await _reply_access_denied(
        update,
        "This bot is not enabled in this chat.",
        acknowledged=acknowledged,
    )
    return False


def user_identity(update: Update) -> tuple[int, str]:
    user = update.effective_user
    if user is None:
        return 0, "Unknown member"
    return user.id, user.full_name or user.username or str(user.id)


def media_type_from_short(value: str) -> str:
    if value == "m":
        return "movie"
    if value == "t":
        return "tv"
    raise ValueError("invalid media type")


def _chat_title(update: Update) -> str:
    chat = update.effective_chat
    if chat is None:
        return "Unknown chat"
    if chat.title:
        return chat.title
    user = update.effective_user
    if user:
        return user.full_name or user.username or str(user.id)
    return str(chat.id)
