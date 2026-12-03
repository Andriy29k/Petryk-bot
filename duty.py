"""Duty periods of the household: from a start date 10:00 to an end date 10:00.

Reminders go to all household members 30 minutes before the start and the end.
`tick` runs every minute (JobQueue); flags in the DB make reminders survive restarts and
never repeat. A reminder whose moment has already passed (bot was offline) is skipped.

Callbacks (prefix "du"):
  du:cal:<s|e>:<YYYYMM>    show the start/end calendar for a month
  du:day:<s|e>:<YYYYMMDD>  pick the start/end date
  du:del:<id>              ask to delete;  du:delok:<id> — confirmed
  du:noop                  inert calendar cells
"""
import calendar
from datetime import date, datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

from common import BTN_BACK, BTN_DUTY, db, enter_section, keyboard, notify, now, router

SECTION = "duty"
BTN_ADD = "➕ Додати чергування"
BTN_LIST = "📋 Мої чергування"
MENU = keyboard([[BTN_ADD, BTN_LIST], [BTN_BACK]])

SHIFT_HOUR = 10
REMIND_BEFORE = timedelta(minutes=30)
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]
MONTHS = ["Січень", "Лютий", "Березень", "Квітень", "Травень", "Червень", "Липень",
          "Серпень", "Вересень", "Жовтень", "Листопад", "Грудень"]


def shift_time(d: date) -> str:
    return datetime(d.year, d.month, d.day, SHIFT_HOUR).isoformat(timespec="seconds")


def fmt_dt(iso: str) -> str:
    dt = datetime.fromisoformat(iso)
    return f"{WEEKDAYS[dt.weekday()]} {dt:%d.%m} {dt:%H:%M}"


def period_text(d) -> str:
    return f"{fmt_dt(d['start_at'])} → {fmt_dt(d['end_at'])}"


def who(d) -> str:
    u = db.user(d["created_by"])
    return u["name"] if u else "?"


# --- calendar ---
NOOP = InlineKeyboardButton(" ", callback_data="du:noop")


def calendar_markup(stage: str, year: int, month: int, start: date | None = None):
    """Month grid. For the end date (stage "e") only days after `start` are clickable."""
    prev_m = date(year, month, 1) - timedelta(days=1)
    next_m = date(year, month, 28) + timedelta(days=5)
    rows = [[
        InlineKeyboardButton("«", callback_data=f"du:cal:{stage}:{prev_m:%Y%m}"),
        InlineKeyboardButton(f"{MONTHS[month - 1]} {year}", callback_data="du:noop"),
        InlineKeyboardButton("»", callback_data=f"du:cal:{stage}:{next_m:%Y%m}"),
    ], [InlineKeyboardButton(w, callback_data="du:noop") for w in WEEKDAYS]]
    today = now().date()
    for week in calendar.monthcalendar(year, month):
        row = []
        for day in week:
            if not day:
                row.append(NOOP)
                continue
            d = date(year, month, day)
            if stage == "e" and start and d <= start:
                text = f"[{day}]" if d == start else "·"
                row.append(InlineKeyboardButton(text, callback_data="du:noop"))
                continue
            text = f"•{day}" if d == today else str(day)
            row.append(InlineKeyboardButton(text, callback_data=f"du:day:{stage}:{d:%Y%m%d}"))
        rows.append(row)
    return InlineKeyboardMarkup(rows)


# --- views ---
def status_text(hid: int) -> str:
    current_iso = now().isoformat(timespec="seconds")
    ds = db.duties(hid, current_iso)
    lines = ["🗓 Чергування"]
    if not ds:
        lines.append("Запланованих чергувань немає.")
        return "\n".join(lines)
    first = ds[0]
    if first["start_at"] <= current_iso:
        lines.append(f"🟢 Зараз чергує {who(first)} до {fmt_dt(first['end_at'])}")
        ds = ds[1:]
    if ds:
        lines.append(f"Наступне: {period_text(ds[0])} ({who(ds[0])})")
    return "\n".join(lines)


@router.button(BTN_DUTY)
async def open_menu(update: Update, context, me):
    enter_section(context, SECTION)
    await update.message.reply_text(status_text(me["household_id"]), reply_markup=MENU)


@router.button(BTN_ADD, SECTION)
async def add(update: Update, context, me):
    context.user_data.pop("duty_start", None)
    today = now().date()
    await update.message.reply_text(
        f"Перший день чергування (зміна з {SHIFT_HOUR}:00):",
        reply_markup=calendar_markup("s", today.year, today.month),
    )


@router.button(BTN_LIST, SECTION)
async def list_duties(update: Update, context, me):
    ds = db.duties(me["household_id"], now().isoformat(timespec="seconds"))
    if not ds:
        return await update.message.reply_text("Запланованих чергувань немає.")
    lines = ["📋 Чергування:"] + [f"• {period_text(d)} ({who(d)})" for d in ds]
    rows = [[InlineKeyboardButton(f"🗑 {fmt_dt(d['start_at'])[:8]} → {fmt_dt(d['end_at'])[:8]}",
                                  callback_data=f"du:del:{d['id']}")] for d in ds]
    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


async def save_duty(q, context, me, start: date, end: date):
    hid = me["household_id"]
    start_at, end_at = shift_time(start), shift_time(end)
    if end_at <= now().isoformat(timespec="seconds"):
        return await q.edit_message_text("Це чергування вже закінчилось. Обери інші дати: ➕ Додати чергування")
    clash = db.overlapping_duty(hid, start_at, end_at)
    if clash:
        return await q.edit_message_text(
            f"Перетинається з чергуванням {period_text(clash)}. Обери інші дати: ➕ Додати чергування")
    db.add_duty(hid, start_at, end_at, me["tg_id"])
    context.user_data.pop("duty_start", None)
    period = f"{fmt_dt(start_at)} → {fmt_dt(end_at)}"
    await q.edit_message_text(f"Додав чергування ✅\n{period}\nНагадаю за 30 хв до початку й кінця.")
    others = [m["tg_id"] for m in db.members(hid) if m["tg_id"] != me["tg_id"]]
    await notify(context.bot, others, f"🗓 {me['name']} → нове чергування: {period}")


@router.callback("du")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    action = args[0] if args else "noop"

    if action == "cal" and len(args) == 3:
        stage, ym = args[1], args[2]
        start = context.user_data.get("duty_start")
        await q.edit_message_reply_markup(calendar_markup(
            stage, int(ym[:4]), int(ym[4:]), date.fromisoformat(start) if start else None))

    elif action == "day" and len(args) == 3:
        stage, picked = args[1], datetime.strptime(args[2], "%Y%m%d").date()
        if stage == "s":
            context.user_data["duty_start"] = picked.isoformat()
            await q.edit_message_text(
                f"Початок: {fmt_dt(shift_time(picked))}\nОстанній день (зміна до {SHIFT_HOUR}:00):",
                reply_markup=calendar_markup("e", picked.year, picked.month, picked),
            )
        else:
            start = context.user_data.get("duty_start")
            if not start or picked <= date.fromisoformat(start):
                return await q.edit_message_text("Почни спочатку: ➕ Додати чергування")
            await save_duty(q, context, me, date.fromisoformat(start), picked)

    elif action in ("del", "delok") and len(args) == 2 and args[1].isdigit():
        d = db.duty(int(args[1]))
        if not d or d["household_id"] != me["household_id"]:
            return await q.edit_message_text("Чергування не знайдено.")
        if action == "del":
            markup = InlineKeyboardMarkup([[
                InlineKeyboardButton("🗑 Так, видалити", callback_data=f"du:delok:{d['id']}"),
                InlineKeyboardButton("Ні", callback_data="mt:keep"),
            ]])
            return await q.message.reply_text(f"Видалити чергування {period_text(d)}?", reply_markup=markup)
        db.delete_duty(d["id"])
        await q.edit_message_text(f"Видалив чергування {period_text(d)}.")


# --- reminders ---
def due_reminders(current: datetime) -> list[tuple[int, str]]:
    """(household_id, text) for reminders due now; marks them sent. Missed ones are dropped."""
    current_iso = current.isoformat(timespec="seconds")
    until = (current + REMIND_BEFORE).isoformat(timespec="seconds")
    out = []
    for d in db.duties_with_pending_reminders(until):
        for which in ("start", "end"):
            at = d[f"{which}_at"]
            if d[f"{which}_notified"] or at > until:
                continue
            db.mark_duty_notified(d["id"], which)
            if at <= current_iso:
                continue  # already happened (bot was offline): too late to remind
            mins = round((datetime.fromisoformat(at) - current).total_seconds() / 60)
            if which == "start":
                text = (f"⏰ Через {mins} хв ({fmt_dt(at)[-5:]}) починається чергування "
                        f"({who(d)}) до {fmt_dt(d['end_at'])}")
            else:
                text = f"⏰ Через {mins} хв ({fmt_dt(at)[-5:]}) закінчується чергування ({who(d)}) 🎉"
            out.append((d["household_id"], text))
    return out


async def tick(context):
    for hid, text in due_reminders(now()):
        await notify(context.bot, [m["tg_id"] for m in db.members(hid)], text)
