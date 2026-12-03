"""🎂 Birthdays of the household, entered by hand.

Adding: a name, then the date — typed ("25.12" or "25.12.1995" to show the age) or picked with
month → day buttons. Any text in the section without a pending input starts adding with that name.
On the day every household member is reminded twice: at 10:00 and at 18:00 (MORNING/EVENING).
A reminder missed while the bot was offline is still sent within its slot (10:00–18:00,
18:00–23:00). People born on 29.02 are celebrated on 28.02 in non-leap years.

Callbacks (prefix "bd"):
  bd:l list            bd:o:<id> card        bd:e:<id> rename      bd:dt:<id> change date
  bd:m:<MM> pick month bd:d:<MM>:<DD> pick day  bd:months back to months
  bd:x:<id> ask delete bd:xok:<id> delete
"""
import calendar
import re
from datetime import date, datetime, time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

from common import (
    BTN_BACK,
    BTN_BIRTHDAYS,
    MONTHS,
    WEEKDAYS,
    clear_state,
    db,
    enter_section,
    get_state,
    keyboard,
    notify,
    now,
    now_iso,
    router,
    safe_edit,
    set_state,
)

SECTION = "birthdays"
BTN_ADD = "➕ Додати"
BTN_LIST = "📋 Список"
MENU = keyboard([[BTN_ADD, BTN_LIST], [BTN_BACK]])
MAX_NAME = 60
MORNING = time(10, 0)
EVENING = time(18, 0)
EVENING_END = time(23, 0)
MONTHS_GEN = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня",
              "вересня", "жовтня", "листопада", "грудня"]
DATE_RE = re.compile(r"^(\d{1,2})[.\-/ ](\d{1,2})(?:[.\-/ ](\d{4}|\d{2}))?$")
ASK_DATE = ("{name}: коли день народження? Напиши дату — «25.12» або з роком «25.12.1995» "
            "(тоді покажу вік), або обери місяць:")
RESTART = "Почни спочатку: ➕ Додати"


# --- dates ---
def plural(n: int, forms: tuple[str, str, str]) -> str:
    """forms = ("рік", "роки", "років")."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def years(n: int) -> str:
    return f"{n} {plural(n, ('рік', 'роки', 'років'))}"


def occurrence(b, year: int) -> date:
    """The birthday in a given year (29.02 → 28.02 in non-leap years)."""
    if b["month"] == 2 and b["day"] == 29 and not calendar.isleap(year):
        return date(year, 2, 28)
    return date(year, b["month"], b["day"])


def next_occurrence(b, today: date) -> date:
    d = occurrence(b, today.year)
    return d if d >= today else occurrence(b, today.year + 1)


def parse_date(text: str, today: date) -> tuple[int, int, int | None] | None:
    """"25.12" → (12, 25, None); "25.12.1995" / "25.12.95" → (12, 25, 1995). None if invalid."""
    m = DATE_RE.match(text.strip())
    if not m:
        return None
    day, month, y = int(m.group(1)), int(m.group(2)), m.group(3)
    year = None
    if y:
        year = int(y)
        if len(y) == 2:
            year += 2000 if year <= today.year % 100 else 1900
        if not 1900 <= year <= today.year:
            return None
    try:
        date(year or 2000, month, day)  # 2000 is a leap year: 29.02 is fine without a year
    except ValueError:
        return None
    return month, day, year


def when_text(d: date, today: date) -> str:
    delta = (d - today).days
    if delta == 0:
        return "сьогодні 🎉"
    if delta == 1:
        return "завтра"
    return f"через {delta} {plural(delta, ('день', 'дні', 'днів'))}"


def date_label(b) -> str:
    return f"{b['day']} {MONTHS_GEN[b['month'] - 1]}" + (f" {b['year']}" if b["year"] else "")


# --- views ---
def list_view(hid: int, today: date):
    people = sorted(db.birthdays(hid), key=lambda b: (next_occurrence(b, today), b["name"]))
    if not people:
        return f"🎂 Поки нікого немає. Натисни «{BTN_ADD}» або просто напиши ім'я.", None
    lines = [f"🎂 Дні народження ({len(people)}):"]
    rows = []
    for b in people:
        d = next_occurrence(b, today)
        age = f", {years(d.year - b['year'])}" if b["year"] else ""
        lines.append(f"• {b['day']:02d}.{b['month']:02d} {b['name']} — {when_text(d, today)}{age}")
        rows.append([InlineKeyboardButton(f"{b['day']:02d}.{b['month']:02d} · {b['name']}",
                                          callback_data=f"bd:o:{b['id']}")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def card_view(b, today: date):
    d = next_occurrence(b, today)
    lines = [f"🎂 {b['name']}", f"📅 {date_label(b)}",
             f"🎈 Наступний: {WEEKDAYS[d.weekday()]} {d:%d.%m.%Y} — {when_text(d, today)}"]
    if b["year"]:
        lines[-1] += f", виповниться {years(d.year - b['year'])}"
    i = b["id"]
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Ім'я", callback_data=f"bd:e:{i}"),
         InlineKeyboardButton("📅 Дата", callback_data=f"bd:dt:{i}")],
        [InlineKeyboardButton("🗑 Видалити", callback_data=f"bd:x:{i}"),
         InlineKeyboardButton("⬅️ До списку", callback_data="bd:l")],
    ])
    return "\n".join(lines), markup


def months_markup() -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(name, callback_data=f"bd:m:{k + 1:02d}") for k, name in enumerate(MONTHS)]
    return InlineKeyboardMarkup([buttons[k:k + 3] for k in range(0, 12, 3)])


def days_markup(month: int) -> InlineKeyboardMarkup:
    days = calendar.monthrange(2000, month)[1]  # leap year: February has 29
    buttons = [InlineKeyboardButton(str(d), callback_data=f"bd:d:{month:02d}:{d:02d}") for d in range(1, days + 1)]
    rows = [buttons[k:k + 7] for k in range(0, len(buttons), 7)]
    rows.append([InlineKeyboardButton("« Місяці", callback_data="bd:months")])
    return InlineKeyboardMarkup(rows)


# --- section ---
@router.button(BTN_BIRTHDAYS)
async def open_menu(update: Update, context, me):
    enter_section(context, SECTION)
    await update.message.reply_text("🎂 Дні народження. Нагадаю в сам день о 10:00 і о 18:00.", reply_markup=MENU)
    await update.message.reply_text(*list_view(me["household_id"], now().date()))


@router.button(BTN_LIST, SECTION)
async def show(update: Update, context, me):
    await update.message.reply_text(*list_view(me["household_id"], now().date()))


@router.button(BTN_ADD, SECTION)
async def add(update: Update, context, me):
    set_state(context, "bd_name")
    await update.message.reply_text("Як звати людину? (наприклад, «Мама» або «Петро Іваненко»)")


@router.section_text(SECTION)
@router.state("bd_name")
async def name_input(update: Update, context, me, state=None):
    name = " ".join(update.message.text.split())[:MAX_NAME]
    if not name:
        return
    set_state(context, "bd_date", person=name, bd_id=None)
    await update.message.reply_text(ASK_DATE.format(name=name), reply_markup=months_markup())


@router.state("bd_date")
async def date_input(update: Update, context, me, state):
    parsed = parse_date(update.message.text, now().date())
    if parsed is None:
        return await update.message.reply_text(
            "Не зрозумів дату. Напиши як «25.12» або «25.12.1995», або обери місяць кнопками. /cancel — скасувати.")
    b = save(context, me, state, *parsed)
    await update.message.reply_text(*card_view(b, now().date()))


@router.state("bd_rename")
async def rename_input(update: Update, context, me, state):
    clear_state(context)
    b = db.birthday(state["bd_id"], me["household_id"])
    if b is None:
        return await update.message.reply_text("Запис не знайдено — можливо, його видалили.")
    db.update_birthday(b["id"], name=" ".join(update.message.text.split())[:MAX_NAME])
    await update.message.reply_text(*card_view(db.birthday(b["id"], me["household_id"]), now().date()))


def save(context, me, state, month: int, day: int, year: int | None):
    """Create the person or change the date of an existing one (year=None keeps the known year)."""
    clear_state(context)
    hid = me["household_id"]
    if state.get("bd_id"):
        old = db.birthday(state["bd_id"], hid)
        if old is not None:
            db.update_birthday(old["id"], month=month, day=day, year=year or old["year"],
                               morning_sent=None, evening_sent=None)
            return db.birthday(old["id"], hid)
    new_id = db.add_birthday(hid, state["person"], month, day, year, me["tg_id"], now_iso())
    return db.birthday(new_id, hid)


@router.callback("bd")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    hid = me["household_id"]
    today = now().date()
    action = args[0] if args else ""

    if action == "l":
        return await safe_edit(q, *list_view(hid, today))
    if action in ("months", "m", "d"):
        state = get_state(context)
        if not state or state["name"] != "bd_date":
            return await safe_edit(q, RESTART)
        if action == "months":
            return await safe_edit(q, ASK_DATE.format(name=state["person"]), months_markup())
        if action == "m" and len(args) == 2 and args[1].isdigit() and 1 <= int(args[1]) <= 12:
            month = int(args[1])
            return await safe_edit(q, f"{state['person']}: {MONTHS[month - 1].lower()}, яке число?",
                                   days_markup(month))
        if action == "d" and len(args) == 3 and args[1].isdigit() and args[2].isdigit():
            month, day = int(args[1]), int(args[2])
            try:
                date(2000, month, day)
            except ValueError:
                return
            b = save(context, me, state, month, day, None)
            return await safe_edit(q, *card_view(b, today))
        return

    if len(args) < 2 or not args[1].isdigit():
        return
    b = db.birthday(int(args[1]), hid)
    if b is None:
        return await safe_edit(q, "Запис не знайдено — можливо, його видалили.")
    if action == "o":
        await safe_edit(q, *card_view(b, today))
    elif action == "e":
        set_state(context, "bd_rename", bd_id=b["id"])
        await q.message.reply_text(f"Нове ім'я замість «{b['name']}»:")
    elif action == "dt":
        set_state(context, "bd_date", person=b["name"], bd_id=b["id"])
        await q.message.reply_text(ASK_DATE.format(name=b["name"]), reply_markup=months_markup())
    elif action == "x":
        await safe_edit(q, f"Видалити день народження: {b['name']} ({date_label(b)})?", InlineKeyboardMarkup([[
            InlineKeyboardButton("🗑 Так, видалити", callback_data=f"bd:xok:{b['id']}"),
            InlineKeyboardButton("Ні", callback_data=f"bd:o:{b['id']}"),
        ]]))
    elif action == "xok":
        db.delete_birthday(b["id"])
        await safe_edit(q, *list_view(hid, today))


# --- reminders ---
def due_reminders(current: datetime) -> list[tuple[int, str]]:
    """(household_id, text) for reminders due now; marks them sent so each goes once a day."""
    today = current.date()
    t = current.time()
    if MORNING <= t < EVENING:
        field, head, tail = "morning_sent", "🎂 Сьогодні день народження!", "Не забудь привітати 🎉"
    elif EVENING <= t < EVENING_END:
        field, head, tail = ("evening_sent", "🎂 Нагадування: сьогодні день народження",
                             "Якщо ще не привітали — саме час 🙂")
    else:
        return []
    days = [today.day]
    if today.month == 2 and today.day == 28 and not calendar.isleap(today.year):
        days.append(29)
    by_household: dict[int, list[str]] = {}
    for b in db.birthdays_on(today.month, days):
        if b[field] == today.isoformat():
            continue
        db.update_birthday(b["id"], **{field: today.isoformat()})
        age = f" — {years(today.year - b['year'])}" if b["year"] else ""
        by_household.setdefault(b["household_id"], []).append(f"• {b['name']}{age}")
    return [(hid, "\n".join([head, *lines, tail])) for hid, lines in by_household.items()]


async def tick(context):
    for hid, text in due_reminders(now()):
        await notify(context.bot, [m["tg_id"] for m in db.members(hid)], text)
