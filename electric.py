"""Electricity: one meter per household with 1 zone or 2 zones (day/night).

Callbacks: el:zones:<1|2> — create the meter or change its number of zones.
"""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

import metering
from common import BTN_BACK, BTN_ELECTRIC, db, enter_section, keyboard, router

SECTION = "electric"
BTN_READ = "📝 Внести показник"
BTN_BILL = "📊 Рахунок"
BTN_HISTORY = "📜 Історія"
BTN_UNDO = "↩️ Скасувати останній"
BTN_TARIFFS = "💰 Тарифи"
BTN_ZONES = "⚙️ Зони"
MENU = keyboard([[BTN_READ, BTN_BILL], [BTN_HISTORY, BTN_UNDO], [BTN_TARIFFS, BTN_ZONES], [BTN_BACK]])
LABEL = "Електроенергія"


def get_meter(me):
    meters = db.meters(me["household_id"], "electric")
    return meters[0] if meters else None


def zones_markup(current: int | None):
    def btn(n, text):
        return InlineKeyboardButton(("✅ " if n == current else "") + text, callback_data=f"el:zones:{n}")

    return InlineKeyboardMarkup([[btn(1, "1 зона"), btn(2, "2 зони (день/ніч)")]])


async def ask_zones(message, meter):
    current = meter["zones"] if meter else None
    text = "Скільки зон у лічильника?" if meter is None else f"Зараз зон: {current}. Змінити?"
    await message.reply_text(text, reply_markup=zones_markup(current))


def status_text(meter) -> str:
    zones = "2 зони (день/ніч)" if meter["zones"] == 2 else "1 зона"
    last = db.last_record(meter["id"])
    lines = [f"⚡ {LABEL}, {zones}"]
    if last:
        lines.append(
            f"Останній показник {last['taken_at'][:10]}: "
            f"{metering.values_text(meter, last['values'])} {metering.unit(meter)}"
        )
    else:
        lines.append("Показників ще немає.")
    return "\n".join(lines)


@router.button(BTN_ELECTRIC)
async def open_menu(update: Update, context, me):
    enter_section(context, SECTION)
    m = get_meter(me)
    if m is None:
        await update.message.reply_text(f"⚡ {LABEL}", reply_markup=MENU)
        return await ask_zones(update.message, None)
    await update.message.reply_text(status_text(m), reply_markup=MENU)


def with_meter(func):
    """Submenu handler that needs the meter; asks to set it up first if there is none."""

    async def wrapper(update: Update, context, me):
        m = get_meter(me)
        if m is None:
            return await ask_zones(update.message, None)
        return await func(update, context, me, m)

    return wrapper


@router.button(BTN_READ, SECTION)
@with_meter
async def read(update: Update, context, me, m):
    await metering.start_reading(update.message, context, [m["id"]])


@router.button(BTN_BILL, SECTION)
@with_meter
async def bill(update: Update, context, me, m):
    await update.message.reply_text(
        "📊 " + metering.bill_text([m], db.tariffs(me["household_id"])).lstrip("• ")
    )


@router.button(BTN_HISTORY, SECTION)
@with_meter
async def history(update: Update, context, me, m):
    await update.message.reply_text(metering.history_text(m))


@router.button(BTN_UNDO, SECTION)
@with_meter
async def undo(update: Update, context, me, m):
    await metering.ask_undo(update.message, m)


@router.button(BTN_TARIFFS, SECTION)
@with_meter
async def tariffs(update: Update, context, me, m):
    keys = ["el_day", "el_night"] if m["zones"] == 2 else ["el_single"]
    await metering.show_tariffs(update.message, context, me, keys)


@router.button(BTN_ZONES, SECTION)
async def zones(update: Update, context, me):
    await ask_zones(update.message, get_meter(me))


@router.callback("el")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    if len(args) != 2 or args[0] != "zones" or args[1] not in ("1", "2"):
        return
    zones_n = int(args[1])
    m = get_meter(me)
    if m is None:
        db.add_meter(me["household_id"], "electric", LABEL, zones=zones_n)
        return await q.edit_message_text(
            f"Готово ✅ Лічильник на {zones_n} {'зону' if zones_n == 1 else 'зони'}. "
            "Тепер можна вносити показники й задати тарифи."
        )
    if m["zones"] == zones_n:
        return await q.edit_message_text(f"Залишив як є: зон {zones_n}.")
    db.set_zones(m["id"], zones_n)
    note = ""
    if db.last_record(m["id"]):
        note = ("\nСтарі показники лишаються в історії, а споживання в новому режимі "
                "порахую, коли буде два нові записи.")
    await q.edit_message_text(f"Змінив: тепер зон {zones_n} ✅{note}")
