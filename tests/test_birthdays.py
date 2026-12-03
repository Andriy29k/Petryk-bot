from datetime import date, datetime

import pytest

import birthdays
from common import BTN_BIRTHDAYS, db
from fakes import Chat, make_context, run

CLOCK = {"now": datetime(2026, 12, 3, 8, 0)}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    CLOCK["now"] = datetime(2026, 12, 3, 8, 0)
    monkeypatch.setattr(birthdays, "now", lambda: CLOCK["now"])
    monkeypatch.setattr(birthdays, "now_iso", lambda: CLOCK["now"].isoformat(timespec="seconds"))


def couple(uid):
    a = Chat(uid, "Андрій")
    b = Chat(uid + 1, "Аня", household_id=a.me["household_id"])
    return a, b


def people(chat):
    return [(b["name"], b["month"], b["day"], b["year"]) for b in db.birthdays(chat.me["household_id"])]


def callbacks(markup):
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


TODAY = date(2026, 12, 3)


@pytest.mark.parametrize("text, expected", [
    ("25.12", (12, 25, None)),
    ("5.1.1995", (1, 5, 1995)),
    ("25/12/95", (12, 25, 1995)),
    ("01-02-03", (2, 1, 2003)),
    ("29.02", (2, 29, None)),
    ("29.02.2001", None),       # not a leap year
    ("31.04", None),
    ("25.12.2030", None),       # future
    ("завтра", None),
])
def test_parse_date(text, expected):
    assert birthdays.parse_date(text, TODAY) == expected


def test_plural_and_occurrence():
    assert [birthdays.years(n) for n in (1, 2, 5, 11, 21, 22, 25, 112)] == [
        "1 рік", "2 роки", "5 років", "11 років", "21 рік", "22 роки", "25 років", "112 років"]
    leap = {"month": 2, "day": 29}
    assert birthdays.occurrence(leap, 2027) == date(2027, 2, 28)
    assert birthdays.occurrence(leap, 2028) == date(2028, 2, 29)
    assert birthdays.next_occurrence({"month": 12, "day": 1}, TODAY) == date(2027, 12, 1)
    assert birthdays.next_occurrence({"month": 12, "day": 3}, TODAY) == TODAY


def test_add_by_text_and_by_buttons_shared_with_household():
    a, b = couple(900)
    assert "Поки нікого немає" in a.send(BTN_BIRTHDAYS)[1]

    a.send(birthdays.BTN_ADD)
    out = a.send("Мама")
    assert out[0].startswith("Мама: коли день народження?")
    assert "bd:m:12" in callbacks(a.last_markup())
    assert "Не зрозумів дату" in a.send("32.13")[0]
    out = a.send("25.12.1965")
    assert out[0].split("\n") == ["🎂 Мама", "📅 25 грудня 1965",
                                  "🎈 Наступний: пт 25.12.2026 — через 22 дні, виповниться 61 рік"]

    b.send(BTN_BIRTHDAYS)
    b.send("Петро")                                       # text in the section starts adding
    out = b.press("bd:m:02")
    assert out[0] == "Петро: лютий, яке число?"
    days = callbacks(b.last.callback_query.edit_message_text.call_args.kwargs["reply_markup"])
    assert "bd:d:02:29" in days and "bd:d:02:30" not in days
    out = b.press("bd:d:02:29")
    assert out[0].startswith("🎂 Петро\n📅 29 лютого\n🎈 Наступний: нд 28.02.2027")
    assert "state" not in b.context.user_data

    out = a.send(birthdays.BTN_LIST)
    assert out[0].split("\n") == ["🎂 Дні народження (2):",
                                  "• 25.12 Мама — через 22 дні, 61 рік",
                                  "• 29.02 Петро — через 87 днів"]
    assert b.press("bd:d:03:01") == [birthdays.RESTART]     # stale buttons
    assert people(a) == [("Петро", 2, 29, None), ("Мама", 12, 25, 1965)]


def test_edit_rename_delete_and_other_household():
    a = Chat(910, "Тест")
    a.send(BTN_BIRTHDAYS)
    a.send("Оля")
    a.send("10.03.1990")
    bid = db.birthdays(a.me["household_id"])[0]["id"]

    a.press(f"bd:e:{bid}")
    assert a.send("Ольга")[0].startswith("🎂 Ольга")
    a.press(f"bd:dt:{bid}")
    a.press("bd:m:04")
    a.press("bd:d:04:11")
    assert people(a) == [("Ольга", 4, 11, 1990)]           # year kept when picked by buttons

    stranger = Chat(912, "Чужий")
    assert "не знайдено" in stranger.press(f"bd:o:{bid}")[0]
    stranger.press(f"bd:xok:{bid}")
    assert len(people(a)) == 1

    assert "Видалити день народження: Ольга (11 квітня 1990)?" in a.press(f"bd:x:{bid}")[0]
    a.press(f"bd:xok:{bid}")
    assert people(a) == []


def test_reminders_at_10_and_18_to_all_members():
    a, b = couple(920)
    hid = a.me["household_id"]
    db.add_birthday(hid, "Мама", 12, 3, 1965, a.me["tg_id"], "2026-01-01T00:00:00")
    db.add_birthday(hid, "Петро", 12, 3, None, a.me["tg_id"], "2026-01-01T00:00:00")
    db.add_birthday(hid, "Завтрашній", 12, 4, None, a.me["tg_id"], "2026-01-01T00:00:00")
    ctx = make_context()

    def tick(at):
        CLOCK["now"] = at
        run(birthdays.tick(ctx))
        return [c.args for c in ctx.bot.send_message.call_args_list if c.args[0] in (a.me["tg_id"], b.me["tg_id"])]

    assert tick(datetime(2026, 12, 3, 9, 59)) == []
    sent = tick(datetime(2026, 12, 3, 10, 0))
    text = "🎂 Сьогодні день народження!\n• Мама — 61 рік\n• Петро\nНе забудь привітати 🎉"
    assert sent == [(a.me["tg_id"], text), (b.me["tg_id"], text)]
    assert len(tick(datetime(2026, 12, 3, 10, 1))) == 2       # once
    sent = tick(datetime(2026, 12, 3, 18, 0))
    assert sent[2][1].startswith("🎂 Нагадування: сьогодні день народження\n• Мама — 61 рік")
    assert len(tick(datetime(2026, 12, 3, 22, 59))) == 4
    assert len(tick(datetime(2026, 12, 4, 9, 0))) == 4        # nothing at night/morning


def test_missed_morning_still_sent_and_leap_day():
    a = Chat(930, "Тест")
    hid = a.me["household_id"]
    db.add_birthday(hid, "Високосний", 2, 29, None, a.me["tg_id"], "2026-01-01T00:00:00")
    CLOCK["now"] = datetime(2027, 2, 28, 13, 0)              # bot was offline at 10:00
    reminders = birthdays.due_reminders(CLOCK["now"])
    assert (hid, "🎂 Сьогодні день народження!\n• Високосний\nНе забудь привітати 🎉") in reminders
    assert birthdays.due_reminders(datetime(2027, 2, 28, 23, 30)) == []
