"""Water: any number of cold (ХВ) / hot (ГВ) meters per household, labelled by place,
e.g. "ГВ - Кухня". One shared tariff per water type.

Callbacks (prefix "wa"):
  wa:read:<id|all>   enter readings for one meter or all in turn
  wa:hist:<id>       history of a meter
  wa:undo:<id>       undo the last reading of a meter (asks for confirmation)
  wa:add:<cold|hot>  add a meter (asks for its place)
  wa:ren:<id>        rename a meter (asks for the new place)
  wa:del:<id>        ask to delete a meter;  wa:delok:<id> — confirmed
"""
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

import metering
from common import BTN_BACK, BTN_WATER, db, enter_section, fmt, keyboard, router, set_state

SECTION = "water"
BTN_READ = "📝 Внести показники"
BTN_BILL = "📊 Рахунок"
BTN_HISTORY = "📜 Історія"
BTN_UNDO = "↩️ Скасувати останній"
BTN_TARIFFS = "💰 Тарифи"
BTN_METERS = "⚙️ Лічильники"
MENU = keyboard([[BTN_READ, BTN_BILL], [BTN_HISTORY, BTN_UNDO], [BTN_TARIFFS, BTN_METERS], [BTN_BACK]])

PREFIX = {"cold": "ХВ", "hot": "ГВ"}
MAX_PLACE = 30


def meters(me):
    return db.meters(me["household_id"], "water")


def make_label(water_type: str, place: str) -> str:
    """'Кухня' -> 'ГВ - Кухня'; a typed prefix ('гв кухня', 'ГВ - Кухня') is not doubled."""
    prefix = PREFIX[water_type]
    place = re.sub(rf"^\s*{prefix}\s*[-–—:]?\s*", "", place, flags=re.IGNORECASE).strip()
    return f"{prefix} - {place[:1].upper()}{place[1:]}" if place else ""


def choose_markup(ms, action: str, with_all: bool = False):
    rows = [[InlineKeyboardButton(m["label"], callback_data=f"wa:{action}:{m['id']}")] for m in ms]
    if with_all:
        rows.insert(0, [InlineKeyboardButton("▶️ Усі по черзі", callback_data=f"wa:{action}:all")])
    return InlineKeyboardMarkup(rows)


def status_text(ms) -> str:
    if not ms:
        return "💧 Вода"
    lines = ["💧 Вода, останні показники:"]
    for m in ms:
        last = db.last_record(m["id"])
        value = f"{fmt(last['values'][0])} м³ ({last['taken_at'][:10]})" if last else "—"
        lines.append(f"• {m['label']}: {value}")
    return "\n".join(lines)


def manage_view(ms):
    if ms:
        lines = ["⚙️ Лічильники води:"] + [f"• {m['label']}" for m in ms]
    else:
        lines = ["Лічильників води ще немає. Додай перший:"]
    rows = [[InlineKeyboardButton("➕ Додати ХВ", callback_data="wa:add:cold"),
             InlineKeyboardButton("➕ Додати ГВ", callback_data="wa:add:hot")]]
    for m in ms:
        rows.append([InlineKeyboardButton(f"✏️ {m['label']}", callback_data=f"wa:ren:{m['id']}"),
                     InlineKeyboardButton("🗑", callback_data=f"wa:del:{m['id']}")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def show_manage(message, me):
    text, markup = manage_view(meters(me))
    await message.reply_text(text, reply_markup=markup)


@router.button(BTN_WATER)
async def open_menu(update: Update, context, me):
    enter_section(context, SECTION)
    ms = meters(me)
    await update.message.reply_text(status_text(ms), reply_markup=MENU)
    if not ms:
        await show_manage(update.message, me)


def with_meters(func):
    """Submenu handler that needs at least one meter; otherwise offers to add one."""

    async def wrapper(update: Update, context, me):
        ms = meters(me)
        if not ms:
            return await show_manage(update.message, me)
        return await func(update, context, me, ms)

    return wrapper


@router.button(BTN_READ, SECTION)
@with_meters
async def read(update: Update, context, me, ms):
    if len(ms) == 1:
        return await metering.start_reading(update.message, context, [ms[0]["id"]])
    await update.message.reply_text("Який лічильник?", reply_markup=choose_markup(ms, "read", True))


@router.button(BTN_BILL, SECTION)
@with_meters
async def bill(update: Update, context, me, ms):
    await update.message.reply_text("📊 Вода:\n" + metering.bill_text(ms, db.tariffs(me["household_id"])))


@router.button(BTN_HISTORY, SECTION)
@with_meters
async def history(update: Update, context, me, ms):
    if len(ms) == 1:
        return await update.message.reply_text(metering.history_text(ms[0]))
    await update.message.reply_text("Історія якого лічильника?", reply_markup=choose_markup(ms, "hist"))


@router.button(BTN_UNDO, SECTION)
@with_meters
async def undo(update: Update, context, me, ms):
    if len(ms) == 1:
        return await metering.ask_undo(update.message, ms[0])
    await update.message.reply_text("Скасувати останній показник якого лічильника?",
                                    reply_markup=choose_markup(ms, "undo"))


@router.button(BTN_TARIFFS, SECTION)
async def tariffs(update: Update, context, me):
    await metering.show_tariffs(update.message, context, me, ["water_cold", "water_hot"])


@router.button(BTN_METERS, SECTION)
async def manage(update: Update, context, me):
    await show_manage(update.message, me)


@router.state("wa.place")
async def on_place(update: Update, context, me, state):
    """Place for a new meter (state: water_type) or a renamed one (state: meter_id)."""
    m = metering.own_meter(me, state["meter_id"]) if state.get("meter_id") else None
    water_type = m["water_type"] if m else state.get("water_type")
    if water_type not in PREFIX:
        context.user_data.pop("state", None)
        return
    label = make_label(water_type, update.message.text)
    if not label or len(label) > MAX_PLACE + 5:
        return await update.message.reply_text(
            f"Напиши коротко, де стоїть лічильник (до {MAX_PLACE} символів), напр. Кухня. Або /cancel")
    if any(x["label"].lower() == label.lower() and (not m or x["id"] != m["id"]) for x in meters(me)):
        return await update.message.reply_text(f"«{label}» вже є. Напиши інше місце або /cancel")
    if m:
        db.rename_meter(m["id"], label)
        msg = f"Перейменував: «{m['label']}» → «{label}» ✅"
    else:
        db.add_meter(me["household_id"], "water", label, water_type=water_type)
        msg = f"Додав лічильник «{label}» ✅"
    context.user_data.pop("state", None)
    await update.message.reply_text(msg)
    await show_manage(update.message, me)


@router.callback("wa")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    if len(args) != 2:
        return
    action, arg = args

    if action == "add" and arg in PREFIX:
        set_state(context, "wa.place", water_type=arg)
        return await q.message.reply_text(
            f"Де стоїть лічильник {PREFIX[arg]}? Напиши місце, напр. Кухня або Ванна:")
    if action == "read" and arg == "all":
        ms = meters(me)
        if ms:
            await q.edit_message_text("Вносимо по черзі: " + ", ".join(m["label"] for m in ms))
            await metering.start_reading(q.message, context, [m["id"] for m in ms])
        return

    m = metering.own_meter(me, arg) if arg.isdigit() else None
    if m is None or m["kind"] != "water":
        return await q.edit_message_text("Лічильник не знайдено.")
    if action == "read":
        await q.edit_message_text(f"Лічильник «{m['label']}»")
        await metering.start_reading(q.message, context, [m["id"]])
    elif action == "hist":
        await q.edit_message_text(metering.history_text(m))
    elif action == "undo":
        await q.edit_message_text(f"Лічильник «{m['label']}»")
        await metering.ask_undo(q.message, m)
    elif action == "ren":
        set_state(context, "wa.place", meter_id=m["id"])
        await q.message.reply_text(
            f"Нове місце для «{m['label']}» (префікс {PREFIX[m['water_type']]} лишиться):")
    elif action == "del":
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton("🗑 Так, видалити", callback_data=f"wa:delok:{m['id']}"),
            InlineKeyboardButton("Ні", callback_data="mt:keep"),
        ]])
        await q.message.reply_text(f"Видалити «{m['label']}» разом з усією історією показників?",
                                   reply_markup=markup)
    elif action == "delok":
        db.delete_meter(m["id"])
        await q.edit_message_text(f"Лічильник «{m['label']}» видалено.")
        await show_manage(q.message, me)
