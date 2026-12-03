from datetime import datetime

import pytest

import todo
from common import BTN_BACK, BTN_TODO, db
from fakes import Chat, make_context, run

CLOCK = {"now": datetime(2026, 12, 3, 8, 0)}  # Thursday


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    CLOCK["now"] = datetime(2026, 12, 3, 8, 0)
    monkeypatch.setattr(todo, "now", lambda: CLOCK["now"])


def couple(uid):
    a = Chat(uid, "Андрій")
    b = Chat(uid + 1, "Аня", household_id=a.me["household_id"])
    return a, b


def tasks(chat):
    return [(t["text"], t["due_at"], t["done"]) for t in db.todos(chat.me["household_id"], chat.me["tg_id"])]


def callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def edited_markup(chat):
    return chat.last.callback_query.edit_message_text.call_args.kwargs["reply_markup"]


def labels(markup):
    return [row[0].text for row in markup.inline_keyboard]


@pytest.mark.parametrize("text, expected", [
    ("завтра 18:00 подзвонити мамі", ("подзвонити мамі", "2026-12-04T18:00:00")),
    ("подзвонити мамі на завтра", ("подзвонити мамі", "2026-12-04")),
    ("Післязавтра: забрати посилку", ("забрати посилку", "2026-12-05")),
    ("25.12 купити ялинку", ("купити ялинку", "2026-12-25")),
    ("01.02 о 9:30 стоматолог", ("стоматолог", "2027-02-01T09:30:00")),     # passed date → next year
    ("05.12.27 щось", ("щось", "2027-12-05")),
    ("о 7:30 будильник", ("будильник", "2026-12-04T07:30:00")),             # passed time → tomorrow
    ("сьогодні 20:00 тренування", ("тренування", "2026-12-03T20:00:00")),
    ("купити 2.50 л молока", ("купити 2.50 л молока", None)),               # not a date
    ("31.02 щось", ("31.02 щось", None)),                                    # invalid date
    ("завтра", ("завтра", None)),                                            # nothing left as text
    ("помити вікна", ("помити вікна", None)),
])
def test_parse_due(text, expected):
    assert todo.parse_due(text, CLOCK["now"]) == expected


def test_remind_and_overdue():
    now = CLOCK["now"]
    assert todo.remind_moment("2026-12-03", now) == "2026-12-03T09:00:00"
    assert todo.remind_moment("2026-12-03T07:00:00", now) is None
    assert todo.is_overdue("2026-12-02", now) and not todo.is_overdue("2026-12-03", now)
    assert todo.is_overdue("2026-12-03T07:59:00", now)
    assert todo.fmt_due("2026-12-04T18:00:00", now) == "завтра 18:00"
    assert todo.fmt_due("2026-12-11", now) == "пт 11.12"
    assert todo.fmt_due("2027-01-04", now) == "пн 04.01.2027"


def test_add_personal_tasks_visible_only_to_author():
    a, b = couple(500)
    assert "Справ немає" in a.send(BTN_TODO)[1]
    out = a.send("завтра 18:00 подзвонити мамі")
    assert out[0].startswith("Додав ✅\n\n📝 подзвонити мамі\n👤 Особиста справа\n📅 Термін: завтра 18:00")
    out = a.send("помити вікна\n\n  купити   ялинку ")
    assert out[0] == "Додав справ: 2."
    assert tasks(a) == [("подзвонити мамі", "2026-12-04T18:00:00", 0),
                        ("помити вікна", None, 0), ("купити ялинку", None, 0)]
    assert labels(a.last_markup())[0] == "⬜ подзвонити мамі · завтра 18:00"
    assert tasks(b) == []
    a.context.bot.send_message.assert_not_awaited()

    tid = db.todos(a.me["household_id"], a.me["tg_id"])[0]["id"]
    assert NOT_FOUND_IN(b.press(f"td:o:{tid}"))
    b.press(f"td:x:{tid}")
    assert len(tasks(a)) == 3


def NOT_FOUND_IN(out):
    return out and out[0] == todo.NOT_FOUND


def test_share_toggle_done_and_clear():
    a, b = couple(510)
    a.send(BTN_TODO)
    a.send("винести сміття")
    tid = db.todos(a.me["household_id"], a.me["tg_id"])[0]["id"]

    out = a.press(f"td:s:{tid}")
    assert "🏠 Спільна справа дому, автор: Андрій" in out[0]
    sent = a.context.bot.send_message.call_args
    assert sent.args == (b.me["tg_id"], "🏠 Андрій → спільна справа: винести сміття")
    assert tasks(b) == [("винести сміття", None, 0)]

    out = b.press(f"td:d:{tid}")                       # Аня marks it done → list
    assert out[0].startswith("✅ Справи: 0, виконано: 1")
    assert labels(edited_markup(b)) == ["✅ 🏠 винести сміття", "🧹 Прибрати виконані"]
    b.press(f"td:d:{tid}")
    assert tasks(a) == [("винести сміття", None, 0)]

    b.press(f"td:d:{tid}")
    a.send(BTN_BACK)
    a.send(BTN_TODO)
    assert a.send(todo.BTN_CLEAR)[0] == "Прибрав виконані: 1."
    assert tasks(b) == []


def test_due_via_calendar_and_time():
    a = Chat(520, "Тест")
    a.send(BTN_TODO)
    a.send("стоматолог")
    tid = db.todos(a.me["household_id"], a.me["tg_id"])[0]["id"]
    assert f"td:cal:{tid}:202612" in callbacks(a.last_markup())

    a.press(f"td:cal:{tid}:202612")
    cal = edited_markup(a)
    assert f"td:day:{tid}:20261203" in callbacks(cal)
    assert f"td:day:{tid}:20261202" not in callbacks(cal)        # past days disabled

    out = a.press(f"td:day:{tid}:20261203")
    assert out[0] == "📅 сьогодні — о котрій?"
    slots = callbacks(edited_markup(a))
    assert f"td:tm:{tid}:20261203:0800" not in slots and f"td:tm:{tid}:20261203:0900" in slots

    out = a.press(f"td:tm:{tid}:20261203:1800")
    assert "📅 Термін: сьогодні 18:00" in out[0] and "⏰ Нагадаю: сьогодні 18:00" in out[0]

    a.press(f"td:tx:{tid}:20261205")
    assert "Напиши час" in a.send("25:00")[0]
    out = a.send("7.45")
    assert "📅 Термін: сб 05.12 07:45" in out[0]
    assert "state" not in a.context.user_data

    a.press(f"td:tm:{tid}:20261204:-")
    t = db.todo(tid, a.me["household_id"], a.me["tg_id"])
    assert (t["due_at"], t["remind_at"]) == ("2026-12-04", "2026-12-04T09:00:00")

    a.press(f"td:nd:{tid}")
    t = db.todo(tid, a.me["household_id"], a.me["tg_id"])
    assert (t["due_at"], t["remind_at"]) == (None, None)


def test_edit_text():
    a = Chat(530, "Тест")
    a.send(BTN_TODO)
    a.send("помити")
    tid = db.todos(a.me["household_id"], a.me["tg_id"])[0]["id"]
    a.press(f"td:e:{tid}")
    out = a.send("помити авто")
    assert out[0].startswith("📝 помити авто")


def test_reminders_personal_and_shared():
    a, b = couple(540)
    a.send(BTN_TODO)
    a.send("сьогодні 10:00 подзвонити")
    a.send("завтра винести сміття")
    mine, shared = (t["id"] for t in db.todos(a.me["household_id"], a.me["tg_id"]))
    a.press(f"td:s:{shared}")

    assert todo.due_reminders(datetime(2026, 12, 3, 9, 59)) == []
    CLOCK["now"] = datetime(2026, 12, 3, 10, 0)
    ctx = make_context()
    run(todo.tick(ctx))
    sent = ctx.bot.send_message.call_args_list
    assert [c.args for c in sent] == [(a.me["tg_id"], "⏰ подзвонити\nТермін: сьогодні 10:00")]
    assert callbacks(sent[0].kwargs["reply_markup"]) == [f"td:rd:{mine}", f"td:z:{mine}:60", f"td:z:{mine}:1440"]
    run(todo.tick(ctx))
    assert ctx.bot.send_message.await_count == 1                 # sent once

    out = a.press(f"td:z:{mine}:60")                              # snooze
    assert out[0] == "⏰ подзвонити\nНагадаю сьогодні 11:00."
    CLOCK["now"] = datetime(2026, 12, 3, 10, 1)
    assert "❗ прострочено: 1" in a.send(todo.BTN_LIST)[0]
    out = a.press(f"td:rd:{mine}")
    assert out[0] == "✅ Виконано: подзвонити"
    assert todo.due_reminders(datetime(2026, 12, 3, 12, 0)) == []  # done → no snoozed reminder

    CLOCK["now"] = datetime(2026, 12, 4, 9, 0)
    reminders = todo.due_reminders(CLOCK["now"])
    assert reminders == [([a.me["tg_id"], b.me["tg_id"]], "⏰ 🏠 винести сміття\nТермін: сьогодні", shared)]


def test_removed_user_personal_tasks_deleted():
    a, b = couple(550)
    a.send(BTN_TODO)
    a.send("особисте")
    b.send(BTN_TODO)
    b.send("спільне")
    shared = db.todos(b.me["household_id"], b.me["tg_id"])[0]["id"]
    b.press(f"td:s:{shared}")
    db.delete_user(b.me["tg_id"])
    assert [t[0] for t in tasks(a)] == ["особисте", "спільне"]
