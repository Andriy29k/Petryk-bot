from datetime import datetime

import pytest

import duty
from common import BTN_DUTY, db
from fakes import Chat, make_context, run

CLOCK = {"now": datetime(2026, 12, 3, 8, 0)}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    CLOCK["now"] = datetime(2026, 12, 3, 8, 0)  # Thursday
    monkeypatch.setattr(duty, "now", lambda: CLOCK["now"])


def couple(uid):
    a = Chat(uid, "Андрій")
    b = Chat(uid + 1, "Аня", household_id=a.me["household_id"])
    return a, b


def callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def add_duty(chat, start, end):
    chat.send(BTN_DUTY)
    chat.send(duty.BTN_ADD)
    chat.press(f"du:day:s:{start}")
    return chat.press(f"du:day:e:{end}")


def test_add_with_calendar_and_notify():
    a, b = couple(400)
    assert "Запланованих чергувань немає" in a.send(BTN_DUTY)[0]
    a.send(duty.BTN_ADD)
    cal = a.last_markup()
    assert cal.inline_keyboard[0][1].text == "Грудень 2026"
    assert "du:day:s:20261205" in callbacks(cal)
    assert any(btn.text == "•3" for row in cal.inline_keyboard for btn in row)  # today marked

    out = a.press("du:day:s:20261205")
    assert out[0].startswith("Початок: сб 05.12 10:00")
    end_cal = a.last.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
    assert "du:day:e:20261205" not in callbacks(end_cal)       # end must be after start
    assert "du:day:e:20261206" in callbacks(end_cal)

    out = a.press("du:day:e:20261212")
    assert out[0].startswith("Додав чергування ✅\nсб 05.12 10:00 → сб 12.12 10:00")
    assert a.context.bot.send_message.call_args.args == (
        b.me["tg_id"], "🗓 Андрій → нове чергування: сб 05.12 10:00 → сб 12.12 10:00")
    assert "Наступне: сб 05.12 10:00 → сб 12.12 10:00 (Андрій)" in b.send(BTN_DUTY)[0]

    CLOCK["now"] = datetime(2026, 12, 7, 15, 0)
    assert "🟢 Зараз чергує Андрій до сб 12.12 10:00" in b.send(BTN_DUTY)[0]


def test_month_navigation():
    a, _ = couple(410)
    a.send(BTN_DUTY)
    a.send(duty.BTN_ADD)
    a.press("du:cal:s:202701")
    markup = a.last.callback_query.edit_message_reply_markup.call_args.args[0]
    assert markup.inline_keyboard[0][1].text == "Січень 2027"
    assert markup.inline_keyboard[0][0].callback_data == "du:cal:s:202612"


def test_overlap_and_past_rejected():
    a, _ = couple(420)
    add_duty(a, "20261205", "20261212")
    assert "Перетинається" in add_duty(a, "20261210", "20261214")[0]
    assert "Додав" in add_duty(a, "20261212", "20261214")[0]   # touching at 10:00 is fine
    assert "вже закінчилось" in add_duty(a, "20261120", "20261202")[0]
    assert len(db.duties(a.me["household_id"], "2026-01-01")) == 2


def test_reminders_once_each_and_missed_dropped():
    a, b = couple(430)
    add_duty(a, "20261205", "20261212")
    hid = a.me["household_id"]

    def due(y, mo, d, h, mi):
        return [t for h_id, t in duty.due_reminders(datetime(y, mo, d, h, mi)) if h_id == hid]

    assert due(2026, 12, 5, 9, 29) == []
    assert due(2026, 12, 5, 9, 30) == [
        "⏰ Через 30 хв (10:00) починається чергування (Андрій) до сб 12.12 10:00"]
    assert due(2026, 12, 5, 9, 31) == []
    assert due(2026, 12, 12, 9, 30) == ["⏰ Через 30 хв (10:00) закінчується чергування (Андрій) 🎉"]
    assert due(2026, 12, 12, 9, 45) == []

    add_duty(a, "20261220", "20261222")
    assert due(2026, 12, 20, 11, 0) == []      # bot was offline at 09:30: start reminder skipped
    assert len(due(2026, 12, 22, 9, 40)) == 1  # end reminder still comes


def test_tick_notifies_all_members():
    a, b = couple(440)
    add_duty(a, "20261215", "20261216")
    CLOCK["now"] = datetime(2026, 12, 15, 9, 31)
    ctx = make_context()
    run(duty.tick(ctx))
    sent = [c.args for c in ctx.bot.send_message.call_args_list]
    assert (a.me["tg_id"], "⏰ Через 29 хв (10:00) починається чергування (Андрій) до ср 16.12 10:00") in sent
    assert any(s[0] == b.me["tg_id"] for s in sent)


def test_delete_with_isolation():
    a, _ = couple(450)
    add_duty(a, "20261205", "20261212")
    d = db.duties(a.me["household_id"], "2026-01-01")[0]
    stranger = Chat(452, "Чужий")
    assert stranger.press(f"du:delok:{d['id']}") == ["Чергування не знайдено."]

    a.send(duty.BTN_LIST)
    assert callbacks(a.last_markup()) == [f"du:del:{d['id']}"]
    assert "Видалити чергування" in a.press(f"du:del:{d['id']}")[0]
    assert "Видалив" in a.press(f"du:delok:{d['id']}")[0]
    assert db.duty(d["id"]) is None
