"""Shared logic for meters (electric and water): entering readings zone by zone,
history, bills, undo and tariffs.

Callbacks use the "mt" prefix:
  mt:skip               skip the current meter while entering several
  mt:undo:<reading_id>  delete the record containing this reading (if it is still the last one)
  mt:keep               cancel the undo
  mt:tariff:<key>       ask for a new tariff price
  mt:read:<kind>        enter readings of all meters of a kind (from the monthly reminder)
"""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

from common import REMIND_DAY, db, fmt, notify, now, now_iso, parse_number, router, set_state

UNIT = {"electric": "кВт·год", "water": "м³"}
TARIFF_LABELS = {
    "el_single": "Електроенергія",
    "el_day": "День",
    "el_night": "Ніч",
    "water_cold": "Холодна вода",
    "water_hot": "Гаряча вода",
}


def unit(meter) -> str:
    return UNIT[meter["kind"]]


def own_meter(me, meter_id):
    """The meter if it belongs to the user's household, else None."""
    m = db.meter(int(meter_id))
    return m if m and m["household_id"] == me["household_id"] else None


def zone_label(meter, zone: int) -> str:
    return ("День", "Ніч")[zone] if meter["zones"] == 2 else ""


def tariff_key(meter, zone: int) -> str:
    if meter["kind"] == "water":
        return f"water_{meter['water_type']}"
    return ("el_day", "el_night")[zone] if meter["zones"] == 2 else "el_single"


def values_text(meter, values: dict) -> str:
    parts = []
    for zone in range(meter["zones"]):
        v = fmt(values[zone]) if zone in values else "—"
        label = zone_label(meter, zone)
        parts.append(f"{label} {v}" if label else v)
    return " · ".join(parts)


def comparable(prev: dict | None, cur: dict) -> bool:
    return bool(prev) and set(prev["values"]) == set(cur["values"])


def usage_lines(meter, prev: dict | None, cur: dict, tariffs: dict) -> tuple[list[str], float]:
    """Consumption per zone between two records with cost.

    Records taken with a different number of zones (meter switched 1 <-> 2) are not comparable.
    """
    lines, total = [], 0.0
    if not comparable(prev, cur):
        return lines, total
    # Zone names and tariffs follow the record itself, not the meter's current setting.
    as_taken = {**dict(meter), "zones": len(cur["values"])}
    for zone in sorted(cur["values"]):
        used = cur["values"][zone] - prev["values"][zone]
        label = zone_label(as_taken, zone)
        line = f"{label + ': ' if label else ''}{fmt(used)} {unit(meter)}"
        price = tariffs.get(tariff_key(as_taken, zone))
        if price:
            cost = used * price
            total += cost
            line += f" × {fmt(price)} = {cost:.2f} грн"
        else:
            line += " (тариф не задано)"
        lines.append(line)
    return lines, total


def history_text(meter, limit: int = 12) -> str:
    recs = db.records(meter["id"], limit=limit + 1)
    if not recs:
        return f"«{meter['label']}»: показників ще немає."
    lines = [f"📜 {meter['label']}:"]
    for i, rec in enumerate(recs[:limit]):
        prev = recs[i + 1] if i + 1 < len(recs) else None
        parts = []
        for zone in sorted(rec["values"]):
            label = zone_label(meter, zone) if len(rec["values"]) == 2 else ""
            part = f"{label + ' ' if label else ''}{fmt(rec['values'][zone])}"
            if comparable(prev, rec):
                part += f" (+{fmt(rec['values'][zone] - prev['values'][zone])})"
            parts.append(part)
        lines.append(f"{rec['taken_at'][:10]}: " + " · ".join(parts))
    return "\n".join(lines)


def bill_text(meters, tariffs: dict) -> str:
    """Consumption and cost between the last two records of each meter, plus the total."""
    lines, total = [], 0.0
    for m in meters:
        recs = db.records(m["id"], limit=2)
        used, cost = usage_lines(m, recs[1], recs[0], tariffs) if len(recs) == 2 else ([], 0)
        if not used:
            lines.append(f"• {m['label']}: замало даних (потрібно 2 показники)")
            continue
        total += cost
        period = f"{recs[1]['taken_at'][:10]} → {recs[0]['taken_at'][:10]}"
        if len(used) == 1:
            lines.append(f"• {m['label']} ({period}): {used[0]}")
        else:
            lines.append(f"• {m['label']} ({period}):")
            lines += [f"   {u}" for u in used]
    lines.append(f"\nРазом: {total:.2f} грн")
    return "\n".join(lines)


# --- entering readings ---
SKIP_MARKUP = InlineKeyboardMarkup([[InlineKeyboardButton("⏭ Пропустити", callback_data="mt:skip")]])


async def start_reading(message, context, meter_ids: list[int]):
    """Ask for readings of the given meters one by one (all zones of each)."""
    set_state(context, "mt.read", queue=list(meter_ids), zone=0, values={}, many=len(meter_ids) > 1)
    await ask_current(message, context)


async def ask_current(message, context):
    state = context.user_data["state"]
    m = db.meter(state["queue"][0])
    zone = state["zone"]
    last = db.last_record(m["id"])
    hint = ""
    if last and zone in last["values"]:
        hint = f" (останній: {fmt(last['values'][zone])})"
    label = zone_label(m, zone)
    what = f"«{m['label']}»" + (f", {label.lower()}" if label else "")
    markup = SKIP_MARKUP if len(state["queue"]) > 1 else None
    await message.reply_text(f"Введи показник {what}, {unit(m)}{hint}:", reply_markup=markup)


async def next_meter(message, context):
    state = context.user_data["state"]
    state["queue"].pop(0)
    state["zone"], state["values"] = 0, {}
    if state["queue"]:
        await ask_current(message, context)
    else:
        context.user_data.pop("state", None)
        if state["many"]:
            await message.reply_text("Готово ✅ Усі показники внесено.")


@router.state("mt.read")
async def on_reading(update: Update, context, me, state):
    m = own_meter(me, state["queue"][0])
    if m is None:
        context.user_data.pop("state", None)
        return await update.message.reply_text("Лічильник не знайдено.")
    value = parse_number(update.message.text)
    if value is None or value < 0:
        return await update.message.reply_text("Потрібне число, напр. 12345.6. Або /cancel")
    zone = state["zone"]
    last = db.last_record(m["id"])
    if last and zone in last["values"] and value < last["values"][zone]:
        return await update.message.reply_text(
            f"Показник менший за попередній ({fmt(last['values'][zone])}). "
            "Перевір і введи ще раз або /cancel"
        )
    state["values"][zone] = value
    if zone + 1 < m["zones"]:
        state["zone"] = zone + 1
        return await ask_current(update.message, context)

    db.add_record(m["id"], state["values"], now_iso())
    msg = f"Записав «{m['label']}»: {values_text(m, state['values'])} {unit(m)}"
    used, cost = usage_lines(m, last, {"values": state["values"]}, db.tariffs(me["household_id"]))
    if used:
        msg += f"\nСпожито з {last['taken_at'][:10]}:\n" + "\n".join(f"• {u}" for u in used)
        if cost and len(used) > 1:
            msg += f"\nРазом: {cost:.2f} грн"
    await update.message.reply_text(msg)
    await next_meter(update.message, context)


# --- undo ---
async def ask_undo(message, meter):
    last = db.last_record(meter["id"])
    if not last:
        return await message.reply_text(f"«{meter['label']}»: нема що видаляти.")
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("🗑 Так, видалити", callback_data=f"mt:undo:{last['id']}"),
        InlineKeyboardButton("Ні", callback_data="mt:keep"),
    ]])
    await message.reply_text(
        f"Видалити останній показник «{meter['label']}» від {last['taken_at'][:10]}: "
        f"{values_text(meter, last['values'])} {unit(meter)}?",
        reply_markup=markup,
    )


# --- tariffs ---
def tariffs_view(me, keys: list[str]):
    tariffs = db.tariffs(me["household_id"])
    lines = ["💰 Тарифи:"]
    for key in keys:
        price = tariffs.get(key)
        u = "м³" if key.startswith("water") else "кВт·год"
        lines.append(f"• {TARIFF_LABELS[key]}: " + (f"{fmt(price)} грн/{u}" if price else "не задано"))
    buttons = [[InlineKeyboardButton(f"✏️ {TARIFF_LABELS[k]}", callback_data=f"mt:tariff:{k}")]
               for k in keys]
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


async def show_tariffs(message, context, me, keys: list[str]):
    context.user_data["tariff_keys"] = keys  # to show the same list again after an edit
    text, markup = tariffs_view(me, keys)
    await message.reply_text(text, reply_markup=markup)


@router.state("mt.tariff")
async def on_tariff(update: Update, context, me, state):
    price = parse_number(update.message.text)
    if price is None or price < 0:
        return await update.message.reply_text("Потрібне число, напр. 4.32. Або /cancel")
    db.set_tariff(me["household_id"], state["key"], price)
    context.user_data.pop("state", None)
    text, markup = tariffs_view(me, state["keys"])
    await update.message.reply_text("Збережено ✅\n\n" + text, reply_markup=markup)


@router.callback("mt")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    action = args[0] if args else ""
    state = context.user_data.get("state")
    if action == "skip":
        if state and state["name"] == "mt.read" and len(state["queue"]) > 1:
            await next_meter(q.message, context)
    elif action == "keep":
        await q.edit_message_text("Нічого не видаляв.")
    elif action == "undo":
        r = db.reading(int(args[1]))
        m = own_meter(me, r["meter_id"]) if r else None
        last = db.last_record(m["id"]) if m else None
        if not last or last["taken_at"] != r["taken_at"]:
            return await q.edit_message_text("Цей показник уже не останній або видалений.")
        db.delete_record(m["id"], last["taken_at"])
        await q.edit_message_text(
            f"Видалив показник «{m['label']}» від {last['taken_at'][:10]}."
        )
    elif action == "read" and len(args) > 1 and args[1] in UNIT:
        ms = db.meters(me["household_id"], args[1])
        if not ms:
            return await q.message.reply_text("Лічильників цього типу немає.")
        await start_reading(q.message, context, [m["id"] for m in ms])
    elif action == "tariff" and len(args) > 1 and args[1] in TARIFF_LABELS:
        keys = context.user_data.get("tariff_keys") or [args[1]]
        set_state(context, "mt.tariff", key=args[1], keys=keys)
        await q.message.reply_text(f"Новий тариф «{TARIFF_LABELS[args[1]]}», грн (напр. 4.32):")


# --- monthly reminder ---
async def monthly_reminder(context):
    """Runs daily at REMIND_HOUR; on REMIND_DAY asks every household with meters for readings."""
    if now().day != REMIND_DAY:
        return
    for hid, kinds in db.households_with_meters().items():
        buttons = []
        if "electric" in kinds:
            buttons.append(InlineKeyboardButton("⚡ Електроенергія", callback_data="mt:read:electric"))
        if "water" in kinds:
            buttons.append(InlineKeyboardButton("💧 Вода", callback_data="mt:read:water"))
        await notify(context.bot, [m["tg_id"] for m in db.members(hid)],
                     "📟 Час передати показники лічильників", InlineKeyboardMarkup([buttons]))
