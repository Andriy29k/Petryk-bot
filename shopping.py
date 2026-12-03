"""Shared shopping list of the household.

Inside the section any text adds items: one per line or comma ("молоко, хліб";
"2,5%" stays whole). Tapping an item toggles ⬜/✅. Other members are notified about new items.

Callbacks (prefix "sh"): sh:t:<id> toggle, sh:clear remove bought, sh:show send the list.
"""
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest

from common import BTN_BACK, BTN_SHOPPING, db, enter_section, keyboard, notify, now_iso, router

SECTION = "shopping"
BTN_LIST = "🔄 Показати список"
BTN_CLEAR = "🧹 Прибрати куплене"
MENU = keyboard([[BTN_LIST, BTN_CLEAR], [BTN_BACK]])
MAX_ITEM = 60
MAX_ITEMS = 90  # one inline button per item; Telegram allows ~100 per message
HINT = "Щоб додати, просто напиши (кілька — через кому або з нового рядка)."


def parse_items(text: str) -> list[str]:
    parts = re.split(r"\n|[,;](?!\d)", text)
    return [" ".join(p.split())[:MAX_ITEM] for p in parts if p.strip()]


def list_view(household_id: int):
    items = db.shopping_items(household_id)
    if not items:
        return f"🛒 Список порожній.\n{HINT}", None
    todo = sum(1 for i in items if not i["done"])
    bought = len(items) - todo
    text = f"🛒 Купити: {todo}" + (f", куплено: {bought}" if bought else "") + "\nТапни пункт, щоб відмітити."
    rows = [[InlineKeyboardButton(("✅ " if i["done"] else "⬜ ") + i["text"], callback_data=f"sh:t:{i['id']}")]
            for i in items]
    if bought:
        rows.append([InlineKeyboardButton("🧹 Прибрати куплене", callback_data="sh:clear")])
    return text, InlineKeyboardMarkup(rows)


async def send_list(message, household_id: int):
    text, markup = list_view(household_id)
    await message.reply_text(text, reply_markup=markup)


async def refresh_list(query, household_id: int):
    """Re-render the list in the message the button belongs to."""
    text, markup = list_view(household_id)
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as e:  # "message is not modified" when nothing changed
        if "not modified" not in str(e):
            raise


@router.button(BTN_SHOPPING)
async def open_menu(update: Update, context, me):
    enter_section(context, SECTION)
    await update.message.reply_text(f"🛒 Покупки. {HINT}", reply_markup=MENU)
    await send_list(update.message, me["household_id"])


@router.button(BTN_LIST, SECTION)
async def show(update: Update, context, me):
    await send_list(update.message, me["household_id"])


@router.button(BTN_CLEAR, SECTION)
async def clear(update: Update, context, me):
    n = db.clear_done_shopping(me["household_id"])
    await update.message.reply_text(f"Прибрав куплене: {n}." if n else "Купленого в списку немає.")
    await send_list(update.message, me["household_id"])


@router.section_text(SECTION)
async def add_items(update: Update, context, me):
    hid = me["household_id"]
    current = db.shopping_items(hid)
    pending = {i["text"].lower() for i in current if not i["done"]}
    new, seen = [], set()
    for item in parse_items(update.message.text):
        key = item.lower()
        if key not in pending and key not in seen:
            new.append(item)
            seen.add(key)
    if len(current) + len(new) > MAX_ITEMS:
        return await update.message.reply_text(
            f"У списку вже забагато пунктів (максимум {MAX_ITEMS}). Прибери куплене.")
    if not new:
        return await update.message.reply_text("Це вже є в списку 👌")
    db.add_shopping_items(hid, new, me["tg_id"], now_iso())
    await update.message.reply_text("Додав: " + ", ".join(new))
    await send_list(update.message, hid)

    others = [m["tg_id"] for m in db.members(hid) if m["tg_id"] != me["tg_id"]]
    open_btn = InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Відкрити список", callback_data="sh:show")]])
    await notify(context.bot, others, f"🛒 {me['name']} → у список: " + ", ".join(new), open_btn)


@router.callback("sh")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    hid = me["household_id"]
    action = args[0] if args else ""
    if action == "t" and len(args) == 2 and args[1].isdigit():
        db.toggle_shopping_item(hid, int(args[1]), now_iso())
        await refresh_list(q, hid)
    elif action == "clear":
        db.clear_done_shopping(hid)
        await refresh_list(q, hid)
    elif action == "show":
        await send_list(q.message, hid)
