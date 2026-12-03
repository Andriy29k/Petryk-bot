"""Membership, invite links, admin user management and the "Home" section."""
import re
import secrets
from datetime import timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, User

from common import (
    BTN_HOME,
    MEMBER_IDS,
    OWNER_ID,
    clear_state,
    db,
    log,
    notify,
    now,
    now_iso,
    router,
    set_state,
)

INVITE_DAYS = 7
# Strangers who wrote to the bot since it started (tg_id -> Telegram name): the admin is told
# once per person, and the name is used if the admin adds them.
knocked: dict[int, str] = {}


def display_name(user: User) -> str:
    return user.first_name or user.username or str(user.id)


def get_member(user: User | None):
    """Users row for a Telegram user, or None if they have no access.

    The owner (OWNER_ID) and MEMBER_IDS are registered automatically on first contact,
    all in the owner's household. The stored name follows the Telegram name.
    """
    if user is None:
        return None
    me = db.user(user.id)
    if me is None and OWNER_ID and (user.id == OWNER_ID or user.id in MEMBER_IDS):
        db.add_user(user.id, owner_household_id(), display_name(user), is_admin=user.id == OWNER_ID)
        log.info("User %s registered from .env", user.id)
        me = db.user(user.id)
    elif me is not None and me["name"] != display_name(user):
        db.rename_user(user.id, display_name(user))
        me = db.user(user.id)
    return me


def owner_household_id() -> int:
    owner = db.user(OWNER_ID)
    if owner:
        return owner["household_id"]
    for m in MEMBER_IDS:  # a member came before the owner
        u = db.user(m)
        if u:
            return u["household_id"]
    return db.add_household("Мій дім")


async def join(update: Update, context, code: str):
    """Use an invite code for a user without access. Returns the new users row or None."""
    user = update.effective_user
    name = display_name(user)
    household_id = db.use_invite(code, user.id, name, now_iso())
    if household_id is None:
        return None
    log.info("User %s joined household %s", user.id, household_id)
    others = [m["tg_id"] for m in db.members(household_id) if m["tg_id"] != user.id]
    await notify(context.bot, others, f"👋 {name} тепер у домі.")
    return db.user(user.id)


@router.button(BTN_HOME)
async def home_menu(update: Update, context, me):
    household = db.household(me["household_id"])
    lines = [f"🏠 {household['name']}", "", "Учасники:"]
    lines += [f"• {m['name']}" + (" (адмін)" if m["is_admin"] else "") for m in db.members(me["household_id"])]
    buttons = [[InlineKeyboardButton("➕ Запросити в мій дім", callback_data="inv:own")]]
    if me["is_admin"]:
        buttons += [
            [InlineKeyboardButton("🏠 Запросити в новий дім", callback_data="inv:new")],
            [InlineKeyboardButton("➕ Додати за ID", callback_data="adm:add"),
             InlineKeyboardButton("📋 Усі користувачі", callback_data="adm:list")],
            [InlineKeyboardButton("📱 Стан телефона", callback_data="sys:status"),
             InlineKeyboardButton("💾 Бекап зараз", callback_data="sys:backup")],
        ]
    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


# --- admin: allowlist management ---
async def knock(update: Update, context):
    """A stranger wrote to the bot: tell the admin once, with a button to let them in."""
    user = update.effective_user
    if user is None or not OWNER_ID or user.id == OWNER_ID or user.id in knocked:
        return
    knocked[user.id] = display_name(user)
    username = f" @{user.username}" if user.username else ""
    await notify(
        context.bot, [OWNER_ID],
        f"🚪 {display_name(user)}{username} (ID {user.id}) хоче користуватися ботом.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("➕ Додати", callback_data=f"adm:pick:{user.id}")]]),
    )


def pick_household_markup(tg_id: int) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"🏠 {h['name']}", callback_data=f"adm:to:{tg_id}:{h['id']}")]
            for h in db.households()]
    rows.append([InlineKeyboardButton("🆕 Новий дім", callback_data=f"adm:to:{tg_id}:new")])
    rows.append([InlineKeyboardButton("Скасувати", callback_data="adm:no")])
    return InlineKeyboardMarkup(rows)


async def ask_household(message, tg_id: int):
    user = db.user(tg_id)
    if user:
        household = db.household(user["household_id"])
        return await message.reply_text(f"{user['name']} (ID {tg_id}) уже має доступ — дім «{household['name']}».")
    name = knocked.get(tg_id, f"ID {tg_id}")
    await message.reply_text(f"Куди додати {name} (ID {tg_id})?", reply_markup=pick_household_markup(tg_id))


ID_RE = re.compile(r"^(\d{1,15})(?:\s+(.+))?$", re.S)


@router.state("adm_add")
async def add_by_id_input(update: Update, context, me, state):
    if not me["is_admin"]:
        return clear_state(context)
    msg = update.message
    origin = getattr(msg, "forward_origin", None)
    if origin is not None:
        sender = getattr(origin, "sender_user", None)
        if sender is None:
            return await msg.reply_text(
                "Ця людина приховує акаунт у пересланих повідомленнях. Надішли її ID числом."
            )
        tg_id, name = sender.id, display_name(sender)
    else:
        m = ID_RE.match(msg.text.strip())
        if not m or int(m.group(1)) == 0:
            return await msg.reply_text(
                "Не схоже на ID. Надішли число, наприклад «123456789» або «123456789 Олег», "
                "чи перешли повідомлення від цієї людини. /cancel — скасувати."
            )
        tg_id, name = int(m.group(1)), (m.group(2) or "").strip()
    clear_state(context)
    if name:
        knocked[tg_id] = name[:64]
    await ask_household(msg, tg_id)


@router.callback("adm")
async def admin_callback(update: Update, context, me, args):
    if not me["is_admin"] or not args:
        return
    q = update.callback_query
    action, rest = args[0], args[1:]

    if action == "add":
        set_state(context, "adm_add")
        await q.message.reply_text(
            "Надішли Telegram ID людини (можна з іменем: «123456789 Олег») або перешли її повідомлення.\n"
            "Свій ID людина побачить, якщо напише боту. /cancel — скасувати."
        )
    elif action == "pick" and rest:
        await ask_household(q.message, int(rest[0]))
    elif action == "to" and len(rest) == 2:
        await add_member(q, context, int(rest[0]), rest[1])
    elif action == "list":
        await show_all_users(q.message)
    elif action == "del" and rest:
        await confirm_delete(q, int(rest[0]))
    elif action == "delok" and rest:
        await delete_member(q, int(rest[0]))
    elif action == "no":
        await q.edit_message_text("Скасовано.")


async def add_member(q, context, tg_id: int, target: str):
    if db.user(tg_id):
        return await q.edit_message_text("Ця людина вже має доступ.")
    name = knocked.pop(tg_id, f"ID {tg_id}")
    if target == "new":
        household_id = db.add_household(f"Дім {name}")
    else:
        household_id = int(target)
        if db.household(household_id) is None:
            return await q.edit_message_text("Такого дому вже немає.")
    db.add_user(tg_id, household_id, name)
    household = db.household(household_id)
    log.info("Admin added user %s to household %s", tg_id, household_id)
    await q.edit_message_text(f"✅ {name} (ID {tg_id}) додано в дім «{household['name']}».")
    await notify(context.bot, [tg_id], "✅ Тобі відкрили доступ до бота. Натисни /start")
    others = [m["tg_id"] for m in db.members(household_id) if m["tg_id"] not in (tg_id, OWNER_ID)]
    await notify(context.bot, others, f"👋 {name} тепер у домі.")


async def show_all_users(message):
    lines, buttons, current = ["📋 Усі користувачі"], [], None
    for u in db.all_users():
        if u["household_id"] != current:
            current = u["household_id"]
            lines += ["", f"🏠 {u['household_name']}"]
        lines.append(f"• {u['name']} — {u['tg_id']}" + (" (адмін)" if u["is_admin"] else ""))
        if not u["is_admin"]:
            buttons.append([InlineKeyboardButton(f"❌ {u['name']} · {u['household_name']}",
                                                 callback_data=f"adm:del:{u['tg_id']}")])
    await message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons) if buttons else None)


async def confirm_delete(q, tg_id: int):
    user = db.user(tg_id)
    if user is None:
        return await q.message.reply_text("Цього користувача вже немає.")
    if user["is_admin"]:
        return await q.message.reply_text("Адміна видалити не можна.")
    if tg_id in MEMBER_IDS:
        return await q.message.reply_text(
            "Цей ID прописаний у MEMBER_IDS у .env — бот додасть його знову. Спершу прибери його звідти."
        )
    household = db.household(user["household_id"])
    text = f"Закрити доступ для {user['name']} (ID {tg_id}) і прибрати з дому «{household['name']}»?"
    if len(db.members(user["household_id"])) == 1:
        text += "\n\n⚠️ Це єдиний учасник дому — дім і всі його дані (лічильники, покупки, чергування) теж буде видалено."
    await q.message.reply_text(text, reply_markup=InlineKeyboardMarkup([[
        InlineKeyboardButton("🗑 Так, видалити", callback_data=f"adm:delok:{tg_id}"),
        InlineKeyboardButton("Скасувати", callback_data="adm:no"),
    ]]))


async def delete_member(q, tg_id: int):
    user = db.user(tg_id)
    if user is None or user["is_admin"] or tg_id in MEMBER_IDS:
        return await q.edit_message_text("Нічого не видаляв.")
    household = db.household(user["household_id"])
    household_removed = db.delete_user(tg_id)
    log.info("Admin removed user %s (household %s removed: %s)", tg_id, household["id"], household_removed)
    text = f"🗑 {user['name']} більше не має доступу."
    if household_removed:
        text += f" Дім «{household['name']}» видалено."
    await q.edit_message_text(text)


@router.callback("inv")
async def create_invite(update: Update, context, me, args):
    q = update.callback_query
    new_home = args and args[0] == "new"
    if new_home and not me["is_admin"]:
        return
    code = secrets.token_urlsafe(9)
    expires = (now() + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")
    db.add_invite(code, None if new_home else me["household_id"], me["tg_id"], expires)
    link = f"https://t.me/{context.bot.username}?start={code}"
    where = "в окремий новий дім" if new_home else "у твій дім"
    await q.message.reply_text(
        f"Запрошення {where}. Одноразове, діє {INVITE_DAYS} днів — перешли його людині:\n\n{link}"
    )
