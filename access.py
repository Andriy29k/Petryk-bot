"""Membership, invite links and the "Home" section."""
import secrets
from datetime import timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, User

from common import BTN_HOME, OWNER_ID, db, log, now, now_iso, router

INVITE_DAYS = 7


def display_name(user: User) -> str:
    return user.first_name or user.username or str(user.id)


def get_member(user: User | None):
    """Users row for a Telegram user, or None if they have no access.

    The owner (OWNER_ID) is registered automatically with their own household on first contact.
    """
    if user is None:
        return None
    me = db.user(user.id)
    if me is None and user.id == OWNER_ID:
        household_id = db.add_household("Мій дім")
        db.add_user(user.id, household_id, display_name(user), is_admin=True)
        log.info("Owner %s registered", user.id)
        me = db.user(user.id)
    return me


async def join(update: Update, context, code: str):
    """Use an invite code for a user without access. Returns the new users row or None."""
    user = update.effective_user
    name = display_name(user)
    household_id = db.use_invite(code, user.id, name, now_iso())
    if household_id is None:
        return None
    log.info("User %s joined household %s", user.id, household_id)
    for m in db.members(household_id):
        if m["tg_id"] != user.id:
            await context.bot.send_message(m["tg_id"], f"👋 {name} тепер у домі.")
    return db.user(user.id)


@router.button(BTN_HOME)
async def home_menu(update: Update, context, me):
    household = db.household(me["household_id"])
    lines = [f"🏠 {household['name']}", "", "Учасники:"]
    lines += [f"• {m['name']}" + (" (адмін)" if m["is_admin"] else "") for m in db.members(me["household_id"])]
    buttons = [[InlineKeyboardButton("➕ Запросити в мій дім", callback_data="inv:own")]]
    if me["is_admin"]:
        buttons.append([InlineKeyboardButton("🏠 Запросити в новий дім", callback_data="inv:new")])
    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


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
