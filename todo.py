"""To-do list: personal tasks (👤, only the author sees them) and shared household ones (🏠).

Inside the section every line of a message is a new personal task. Date/time words set its due:
"завтра 18:00 подзвонити", "25.12 купити ялинку", "о 9:30 ...". Without a time the task is due
that day and the reminder comes at REMIND_TIME. Due can also be set from the task card with a
calendar. At the reminder moment the owner (or every member, for a shared task) gets a message
with ✅ and snooze buttons. `tick` runs every minute; a reminder missed while the bot was
offline is still sent.

Callbacks (prefix "td"):
  td:l                 list                     td:clear          remove done tasks
  td:o:<id>            task card                td:d:<id>         toggle done (card → list)
  td:s:<id>            personal <-> shared      td:x:<id>         delete
  td:e:<id>            edit text                td:nd:<id>        remove due
  td:cal:<id>:<YYYYMM> calendar                 td:day:<id>:<YYYYMMDD>  date picked → time
  td:tm:<id>:<YYYYMMDD>:<HHMM|-> set due (- = whole day)
  td:tx:<id>:<YYYYMMDD> type the time
  td:rd:<id>           done from a reminder     td:z:<id>:<minutes>  snooze a reminder
"""
import re
from datetime import date, datetime, time, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

from common import (
    BTN_BACK,
    BTN_TODO,
    WEEKDAYS,
    calendar_markup,
    clear_state,
    db,
    enter_section,
    keyboard,
    notify,
    now,
    router,
    safe_edit as edit,
    set_state,
)

SECTION = "todo"
BTN_LIST = "🔄 Показати справи"
BTN_CLEAR = "🧹 Прибрати виконані"
MENU = keyboard([[BTN_LIST, BTN_CLEAR], [BTN_BACK]])
MAX_TEXT = 200
MAX_ITEMS = 90  # one inline button per task; Telegram allows ~100 per message
REMIND_TIME = time(9, 0)  # reminder for tasks due on a day without a time
TIME_SLOTS = ["08:00", "09:00", "10:00", "12:00", "15:00", "18:00", "19:00", "20:00", "21:00"]
HINT = ("Щоб додати, просто напиши справу (кілька — з нового рядка). "
        "Можна з терміном: «завтра 18:00 подзвонити мамі», «25.12 купити ялинку».")
NOT_FOUND = "Справу не знайдено — можливо, її видалили."


# --- due: parsing and formatting ---
DAY_WORDS = {"сьогодні": 0, "завтра": 1, "післязавтра": 2}
DAY_RE = re.compile(r"(?:\bна\s+)?\b(післязавтра|сьогодні|завтра)\b", re.I)
DATE_RE = re.compile(r"(?:\bна\s+)?(?<![\d.])(\d{1,2})\.(\d{2})(?:\.(\d{4}|\d{2}))?(?![\d.])")
TIME_RE = re.compile(r"(?:\b(?:о|об|в|на)\s+)?(?<![\d:])(\d{1,2}):(\d{2})(?![\d:])")
HHMM_RE = re.compile(r"^(\d{1,2})[:. ]?(\d{2})$")


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def parse_time(text: str) -> time | None:
    m = HHMM_RE.match(text.strip())
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return time(int(m.group(1)), int(m.group(2)))
    return None


def parse_due(text: str, current: datetime) -> tuple[str, str | None]:
    """Split "завтра 18:00 подзвонити" into ("подзвонити", "<tomorrow>T18:00:00").

    Recognizes one day (сьогодні/завтра/післязавтра or DD.MM[.YYYY]) and one time (HH:MM).
    A date without a year that has passed means next year; a lone time that has passed today
    means tomorrow. Returns (text, None) when nothing is found or the text would become empty.
    """
    day, rest = None, text
    m = DAY_RE.search(rest)
    if m:
        day = current.date() + timedelta(days=DAY_WORDS[m.group(1).lower()])
    else:
        m = DATE_RE.search(rest)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
            year = (2000 + int(y) if len(y) == 2 else int(y)) if y else current.year
            try:
                day = date(year, mo, d)
            except ValueError:
                m = None
            else:
                if not y and day < current.date():
                    day = day.replace(year=year + 1)
    if m:
        rest = rest[:m.start()] + " " + rest[m.end():]

    at = None
    t = TIME_RE.search(rest)
    if t and int(t.group(1)) < 24 and int(t.group(2)) < 60:
        at = time(int(t.group(1)), int(t.group(2)))
        rest = rest[:t.start()] + " " + rest[t.end():]

    clean = " ".join(rest.split()).strip(" ,.-–—:")
    if (day is None and at is None) or not clean:
        return text, None
    if day is None:
        day = current.date()
        if datetime.combine(day, at) <= current:
            day += timedelta(days=1)
    if at is None:
        return clean, day.isoformat()
    return clean, iso(datetime.combine(day, at))


def remind_moment(due: str | None, current: datetime) -> str | None:
    """When to remind about a task with this due, or None if that moment has already passed."""
    if not due:
        return None
    at = datetime.combine(date.fromisoformat(due), REMIND_TIME) if len(due) == 10 else datetime.fromisoformat(due)
    return iso(at) if at > current else None


def is_overdue(due: str | None, current: datetime) -> bool:
    if not due:
        return False
    return due < (current.date().isoformat() if len(due) == 10 else iso(current))


def fmt_due(due: str, current: datetime) -> str:
    """"сьогодні 18:00", "завтра", "пт 05.12 09:30", "пн 05.01.2027"."""
    d = date.fromisoformat(due[:10])
    delta = (d - current.date()).days
    if delta == 0:
        text = "сьогодні"
    elif delta == 1:
        text = "завтра"
    else:
        text = f"{WEEKDAYS[d.weekday()]} {d:%d.%m}" + (f".{d.year}" if d.year != current.year else "")
    return text + (f" {due[11:16]}" if len(due) > 10 else "")


# --- views ---
def task_label(t, current: datetime) -> str:
    if t["done"]:
        mark = "✅"
    elif is_overdue(t["due_at"], current):
        mark = "❗"
    else:
        mark = "⬜"
    label = f"{mark} {'🏠 ' if t['owner_id'] is None else ''}{t['text']}"
    if t["due_at"] and not t["done"]:
        label += f" · {fmt_due(t['due_at'], current)}"
    return label


def list_view(me):
    current = now()
    tasks = db.todos(me["household_id"], me["tg_id"])
    if not tasks:
        return f"✅ Справ немає.\n{HINT}", None
    open_tasks = [t for t in tasks if not t["done"]]
    done = len(tasks) - len(open_tasks)
    overdue = sum(1 for t in open_tasks if is_overdue(t["due_at"], current))
    text = f"✅ Справи: {len(open_tasks)}"
    if overdue:
        text += f", ❗ прострочено: {overdue}"
    if done:
        text += f", виконано: {done}"
    text += "\n🏠 — спільні для дому. Тапни справу, щоб відкрити."
    rows = [[InlineKeyboardButton(task_label(t, current), callback_data=f"td:o:{t['id']}")] for t in tasks]
    if done:
        rows.append([InlineKeyboardButton("🧹 Прибрати виконані", callback_data="td:clear")])
    return text, InlineKeyboardMarkup(rows)


def card_view(t):
    current = now()
    author = db.user(t["created_by"])
    lines = [f"📝 {t['text']}"]
    if t["owner_id"] is None:
        lines.append("🏠 Спільна справа дому" + (f", автор: {author['name']}" if author else ""))
    else:
        lines.append("👤 Особиста справа")
    if t["done"]:
        lines.append(f"✅ Виконано {fmt_due(t['done_at'], current)}" if t["done_at"] else "✅ Виконано")
    elif t["due_at"]:
        lines.append(f"📅 Термін: {fmt_due(t['due_at'], current)}"
                     + (" ❗ прострочено" if is_overdue(t["due_at"], current) else ""))
        if t["remind_at"]:
            lines.append(f"⏰ Нагадаю: {fmt_due(t['remind_at'], current)}")
    else:
        lines.append("📅 Без терміну")

    i = t["id"]
    rows = [[InlineKeyboardButton("↩️ Не виконано" if t["done"] else "✅ Виконано", callback_data=f"td:d:{i}")]]
    if not t["done"]:
        ym = f"{current:%Y%m}"
        due_row = [InlineKeyboardButton("📅 Змінити термін" if t["due_at"] else "📅 Термін",
                                        callback_data=f"td:cal:{i}:{ym}")]
        if t["due_at"]:
            due_row.append(InlineKeyboardButton("❌ Без терміну", callback_data=f"td:nd:{i}"))
        rows.append(due_row)
    rows.append([
        InlineKeyboardButton("👤 Зробити особистою" if t["owner_id"] is None else "🏠 Зробити спільною",
                             callback_data=f"td:s:{i}"),
        InlineKeyboardButton("✏️ Текст", callback_data=f"td:e:{i}"),
    ])
    rows.append([
        InlineKeyboardButton("🗑 Видалити", callback_data=f"td:x:{i}"),
        InlineKeyboardButton("⬅️ До списку", callback_data="td:l"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def time_markup(todo_id: int, day: date, current: datetime) -> InlineKeyboardMarkup:
    slots = [s for s in TIME_SLOTS
             if datetime.combine(day, parse_time(s)) > current]
    buttons = [InlineKeyboardButton(s, callback_data=f"td:tm:{todo_id}:{day:%Y%m%d}:{s.replace(':', '')}")
               for s in slots]
    rows = [buttons[k:k + 3] for k in range(0, len(buttons), 3)]
    rows.append([
        InlineKeyboardButton("Без часу", callback_data=f"td:tm:{todo_id}:{day:%Y%m%d}:-"),
        InlineKeyboardButton("⌨️ Інший час", callback_data=f"td:tx:{todo_id}:{day:%Y%m%d}"),
    ])
    rows.append([InlineKeyboardButton("« Календар", callback_data=f"td:cal:{todo_id}:{day:%Y%m}")])
    return InlineKeyboardMarkup(rows)


async def send_list(message, me):
    text, markup = list_view(me)
    await message.reply_text(text, reply_markup=markup)


def others_in_household(me) -> list[int]:
    return [m["tg_id"] for m in db.members(me["household_id"]) if m["tg_id"] != me["tg_id"]]


# --- section ---
@router.button(BTN_TODO)
async def open_menu(update: Update, context, me):
    enter_section(context, SECTION)
    await update.message.reply_text(f"✅ Справи. {HINT}", reply_markup=MENU)
    await send_list(update.message, me)


@router.button(BTN_LIST, SECTION)
async def show(update: Update, context, me):
    await send_list(update.message, me)


@router.button(BTN_CLEAR, SECTION)
async def clear(update: Update, context, me):
    n = db.clear_done_todos(me["household_id"], me["tg_id"])
    await update.message.reply_text(f"Прибрав виконані: {n}." if n else "Виконаних справ немає.")
    await send_list(update.message, me)


@router.section_text(SECTION)
async def add_tasks(update: Update, context, me):
    current = now()
    lines = [" ".join(line.split())[:MAX_TEXT] for line in update.message.text.split("\n")]
    lines = [line for line in lines if line]
    if len(db.todos(me["household_id"], me["tg_id"])) + len(lines) > MAX_ITEMS:
        return await update.message.reply_text(
            f"Справ уже забагато (максимум {MAX_ITEMS}). Прибери виконані.")
    ids = []
    for line in lines:
        text, due = parse_due(line, current)
        ids.append(db.add_todo(me["household_id"], me["tg_id"], text, me["tg_id"], iso(current),
                               due, remind_moment(due, current)))
    if len(ids) == 1:
        text, markup = card_view(db.todo(ids[0], me["household_id"], me["tg_id"]))
        return await update.message.reply_text(f"Додав ✅\n\n{text}", reply_markup=markup)
    await update.message.reply_text(f"Додав справ: {len(ids)}.")
    await send_list(update.message, me)


@router.state("td_time")
async def time_input(update: Update, context, me, state):
    t = db.todo(state["todo_id"], me["household_id"], me["tg_id"])
    if t is None:
        clear_state(context)
        return await update.message.reply_text(NOT_FOUND)
    at = parse_time(update.message.text)
    if at is None:
        return await update.message.reply_text("Напиши час у форматі ГГ:ХХ, наприклад 7:45. /cancel — скасувати.")
    due = datetime.combine(date.fromisoformat(state["day"]), at)
    if due <= now():
        return await update.message.reply_text("Цей час уже минув. Напиши інший.")
    clear_state(context)
    set_due(t, iso(due))
    text, markup = card_view(db.todo(t["id"], me["household_id"], me["tg_id"]))
    await update.message.reply_text(text, reply_markup=markup)


@router.state("td_edit")
async def text_input(update: Update, context, me, state):
    t = db.todo(state["todo_id"], me["household_id"], me["tg_id"])
    clear_state(context)
    if t is None:
        return await update.message.reply_text(NOT_FOUND)
    text = " ".join(update.message.text.split())[:MAX_TEXT]
    db.update_todo(t["id"], text=text)
    text, markup = card_view(db.todo(t["id"], me["household_id"], me["tg_id"]))
    await update.message.reply_text(text, reply_markup=markup)


def set_due(t, due: str | None):
    db.update_todo(t["id"], due_at=due, remind_at=remind_moment(due, now()))


@router.callback("td")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    action = args[0] if args else ""
    if action == "l":
        return await edit(q, *list_view(me))
    if action == "clear":
        db.clear_done_todos(me["household_id"], me["tg_id"])
        return await edit(q, *list_view(me))
    if len(args) < 2 or not args[1].isdigit():
        return
    t = db.todo(int(args[1]), me["household_id"], me["tg_id"])
    if t is None:
        return await edit(q, NOT_FOUND)
    i, current = t["id"], now()

    if action == "o":
        return await edit(q, *card_view(t))
    if action == "d":
        done = not t["done"]
        db.update_todo(i, done=int(done), done_at=iso(current) if done else None,
                       remind_at=None if done else remind_moment(t["due_at"], current))
        return await edit(q, *list_view(me))
    if action == "x":
        db.delete_todo(i)
        return await edit(q, *list_view(me))
    if action == "s":
        shared = t["owner_id"] is not None
        db.update_todo(i, owner_id=None if shared else me["tg_id"])
        await edit(q, *card_view(db.todo(i, me["household_id"], me["tg_id"])))
        if shared:
            await notify(context.bot, others_in_household(me), f"🏠 {me['name']} → спільна справа: {t['text']}",
                         InlineKeyboardMarkup([[InlineKeyboardButton("✅ Відкрити справи", callback_data="td:l")]]))
        return
    if action == "e":
        set_state(context, "td_edit", todo_id=i)
        return await q.message.reply_text(f"Напиши новий текст для «{t['text']}». /cancel — скасувати.")
    if action == "nd":
        set_due(t, None)
        return await edit(q, *card_view(db.todo(i, me["household_id"], me["tg_id"])))
    if action == "cal" and len(args) == 3:
        ym = args[2]
        today = current.date()
        markup = calendar_markup(
            int(ym[:4]), int(ym[4:]), nav=f"td:cal:{i}", pick=f"td:day:{i}", noop="td:noop", today=today,
            disabled=lambda d: "·" if d < today else None,
            extra_rows=[[InlineKeyboardButton("⬅️ Назад", callback_data=f"td:o:{i}")]],
        )
        return await edit(q, f"📅 Термін для «{t['text']}»: обери день", markup)
    if action == "day" and len(args) == 3:
        day = datetime.strptime(args[2], "%Y%m%d").date()
        return await edit(q, f"📅 {fmt_due(day.isoformat(), current)} — о котрій?", time_markup(i, day, current))
    if action == "tm" and len(args) == 4:
        day = datetime.strptime(args[2], "%Y%m%d").date()
        if args[3] == "-":
            due = day.isoformat()
        else:
            at = parse_time(args[3])
            if at is None:
                return
            due = iso(datetime.combine(day, at))
            if due <= iso(current):
                return await edit(q, "Цей час уже минув. Обери інший.", time_markup(i, day, current))
        set_due(t, due)
        return await edit(q, *card_view(db.todo(i, me["household_id"], me["tg_id"])))
    if action == "tx" and len(args) == 3:
        day = datetime.strptime(args[2], "%Y%m%d").date()
        set_state(context, "td_time", todo_id=i, day=day.isoformat())
        return await q.message.reply_text(
            f"Напиши час на {fmt_due(day.isoformat(), current)}, наприклад 7:45. /cancel — скасувати.")
    if action == "rd":
        if not t["done"]:
            db.update_todo(i, done=1, done_at=iso(current), remind_at=None)
        return await edit(q, f"✅ Виконано: {t['text']}")
    if action == "z" and len(args) == 3 and args[2].isdigit():
        if t["done"]:
            return await edit(q, f"✅ Уже виконано: {t['text']}")
        at = iso(current + timedelta(minutes=int(args[2])))
        db.update_todo(i, remind_at=at)
        return await edit(q, f"⏰ {t['text']}\nНагадаю {fmt_due(at, current)}.")


# --- reminders ---
def reminder_markup(todo_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Виконано", callback_data=f"td:rd:{todo_id}"),
        InlineKeyboardButton("+1 год", callback_data=f"td:z:{todo_id}:60"),
        InlineKeyboardButton("Завтра", callback_data=f"td:z:{todo_id}:1440"),
    ]])


def due_reminders(current: datetime) -> list[tuple[list[int], str, int]]:
    """(recipients, text, todo id) for reminders due now; clears them so each is sent once."""
    out = []
    for t in db.todos_to_remind(iso(current)):
        db.update_todo(t["id"], remind_at=None)
        if t["owner_id"] is None:
            to = [m["tg_id"] for m in db.members(t["household_id"])]
            text = f"⏰ 🏠 {t['text']}"
        else:
            to = [t["owner_id"]]
            text = f"⏰ {t['text']}"
        if t["due_at"]:
            text += f"\nТермін: {fmt_due(t['due_at'], current)}"
        out.append((to, text, t["id"]))
    return out


async def tick(context):
    for to, text, todo_id in due_reminders(now()):
        await notify(context.bot, to, text, reminder_markup(todo_id))
