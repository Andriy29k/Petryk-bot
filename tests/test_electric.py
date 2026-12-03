import itertools

import pytest

import bot
import electric
import metering
from common import BTN_ELECTRIC, db
from fakes import Chat, make_update, run

_clock = itertools.count(1)


@pytest.fixture(autouse=True)
def distinct_timestamps(monkeypatch):
    """Each saved record gets its own taken_at (real input is never within the same second)."""
    monkeypatch.setattr(metering, "now_iso", lambda: f"2026-12-{next(_clock):02d}T10:00:00")


def setup_two_zone(uid, name):
    chat = Chat(uid, name)
    out = chat.send(BTN_ELECTRIC)
    assert "Скільки зон" in out[-1]
    out = chat.press("el:zones:2")
    assert "Готово" in out[0]
    assert db.meters(chat.me["household_id"], "electric")[0]["zones"] == 2
    return chat


def read(chat, day, night):
    chat.send(electric.BTN_READ)
    chat.send(str(day))
    return chat.send(str(night))


def test_two_zone_flow():
    chat = setup_two_zone(100, "Андрій")

    assert "день" in chat.send(electric.BTN_READ)[0]
    assert "ніч" in chat.send("100")[0]
    out = chat.send("50")
    assert out[0].startswith("Записав «Електроенергія»: День 100 · Ніч 50")

    chat.send(electric.BTN_TARIFFS)
    assert [b[0].callback_data for b in chat.last_markup().inline_keyboard] == [
        "mt:tariff:el_day", "mt:tariff:el_night"]
    chat.press("mt:tariff:el_day")
    assert "Збережено" in chat.send("4,32")[0]
    chat.press("mt:tariff:el_night")
    chat.send("2.16")
    assert db.tariffs(chat.me["household_id"]) == {"el_day": 4.32, "el_night": 2.16}

    out = read(chat, 250, 80)
    assert "День: 150 кВт·год × 4.32 = 648.00 грн" in out[0]
    assert "Ніч: 30 кВт·год × 2.16 = 64.80 грн" in out[0]
    assert "Разом: 712.80 грн" in out[0]

    bill = chat.send(electric.BTN_BILL)[0]
    assert "Разом: 712.80 грн" in bill
    assert "День 250 (+150) · Ніч 80 (+30)" in chat.send(electric.BTN_HISTORY)[0]


def test_lower_value_rejected_and_cancel():
    chat = setup_two_zone(101, "Тест")
    read(chat, 100, 50)
    chat.send(electric.BTN_READ)
    assert "менший" in chat.send("99")[0]
    run(bot.cancel_cmd(make_update(chat.user, "/cancel"), chat.context))
    assert "state" not in chat.context.user_data
    assert len(db.records(db.meters(chat.me["household_id"], "electric")[0]["id"])) == 1


def test_undo_with_confirmation_and_household_isolation():
    chat = setup_two_zone(102, "Тест2")
    read(chat, 100, 50)
    read(chat, 200, 60)
    m = db.meters(chat.me["household_id"], "electric")[0]

    assert "від 2026-12" in chat.send(electric.BTN_UNDO)[0]
    undo_data = chat.last_markup().inline_keyboard[0][0].callback_data

    stranger = Chat(103, "Чужий")
    assert stranger.press(undo_data) == ["Цей показник уже не останній або видалений."]
    assert len(db.records(m["id"])) == 2

    assert "Видалив" in chat.press(undo_data)[0]
    assert [r["values"] for r in db.records(m["id"])] == [{0: 100, 1: 50}]
    assert "уже не останній" in chat.press(undo_data)[0]


def test_zone_switch_does_not_mix_records():
    chat = setup_two_zone(104, "Тест3")
    read(chat, 100, 50)
    chat.send(electric.BTN_ZONES)
    assert "Змінив" in chat.press("el:zones:1")[0]
    chat.send(electric.BTN_READ)
    out = chat.send("170")
    assert "Спожито" not in out[0]
    assert "замало даних" in chat.send(electric.BTN_BILL)[0]


def test_submenu_buttons_only_inside_section():
    chat = Chat(105, "Тест4")
    assert "Не зрозумів" in chat.send(electric.BTN_READ)[0]
    chat.send(BTN_ELECTRIC)
    assert "Скільки зон" in chat.send(electric.BTN_READ)[0]  # no meter yet -> setup
    chat.send("⬅️ Назад")
    assert "Не зрозумів" in chat.send(electric.BTN_READ)[0]


def test_monthly_reminder(monkeypatch):
    from datetime import datetime

    from fakes import make_context

    chat = setup_two_zone(106, "Нагадування")
    monkeypatch.setattr(metering, "now", lambda: datetime(2026, 12, 2, 10, 0))
    ctx = make_context()
    run(metering.monthly_reminder(ctx))
    ctx.bot.send_message.assert_not_awaited()

    monkeypatch.setattr(metering, "now", lambda: datetime(2027, 1, 1, 10, 0))
    run(metering.monthly_reminder(ctx))
    mine = [c for c in ctx.bot.send_message.call_args_list if c.args[0] == chat.me["tg_id"]]
    assert len(mine) == 1
    markup = mine[0].kwargs["reply_markup"]
    assert [b.callback_data for b in markup.inline_keyboard[0]] == ["mt:read:electric"]

    out = chat.press("mt:read:electric")
    assert "день" in out[-1]
