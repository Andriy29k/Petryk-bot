import itertools

import pytest

import metering
import water
from common import BTN_WATER, db
from fakes import Chat

_clock = itertools.count(1)


@pytest.fixture(autouse=True)
def distinct_timestamps(monkeypatch):
    monkeypatch.setattr(metering, "now_iso", lambda: f"2027-01-{next(_clock):02d}T10:00:00")


def add(chat, water_type, place):
    chat.press(f"wa:add:{water_type}")
    return chat.send(place)


def labels(chat):
    return [m["label"] for m in water.meters(chat.me)]


def setup_four(uid, name):
    chat = Chat(uid, name)
    out = chat.send(BTN_WATER)
    assert out == ["💧 Вода", "Лічильників води ще немає. Додай перший:"]
    add(chat, "hot", "кухня")
    add(chat, "cold", "Кухня")
    add(chat, "hot", "ГВ - Туалет")
    out = add(chat, "cold", "хв туалет")
    assert out[0] == "Додав лічильник «ХВ - Туалет» ✅"
    assert labels(chat) == ["ХВ - Кухня", "ХВ - Туалет", "ГВ - Кухня", "ГВ - Туалет"]
    return chat


def test_make_label():
    assert water.make_label("hot", "кухня") == "ГВ - Кухня"
    assert water.make_label("hot", "гв-Ванна") == "ГВ - Ванна"
    assert water.make_label("cold", "  ХВ:  туалет ") == "ХВ - Туалет"
    assert water.make_label("cold", "ХВ") == ""


def test_duplicate_label_rejected():
    chat = setup_four(200, "Андрій")
    assert "вже є" in add(chat, "hot", "Кухня")[0]
    assert len(labels(chat)) == 4


def test_read_all_in_turn_with_skip_and_bill():
    chat = setup_four(201, "Тест")
    chat.press("mt:tariff:water_cold")
    chat.send("30")
    chat.press("mt:tariff:water_hot")
    chat.send("100")

    chat.send(water.BTN_READ)
    assert chat.last_markup().inline_keyboard[0][0].callback_data == "wa:read:all"
    out = chat.press("wa:read:all")
    assert "«ХВ - Кухня»" in out[-1]
    for v in ["10", "20", "5"]:
        chat.send(v)
    out = chat.send("7")
    assert out[-1] == "Готово ✅ Усі показники внесено."

    chat.send(water.BTN_READ)
    chat.press("wa:read:all")
    chat.send("12")                       # ХВ - Кухня: +2 × 30
    out = chat.press("mt:skip")           # ХВ - Туалет skipped
    assert "«ГВ - Кухня»" in out[-1]
    chat.send("5.5")                      # ГВ - Кухня: +0.5 × 100
    chat.send("7")                        # ГВ - Туалет: +0

    bill = chat.send(water.BTN_BILL)[0]
    assert "ХВ - Кухня" in bill and "2 м³ × 30 = 60.00 грн" in bill
    assert "ХВ - Туалет: замало даних" in bill
    assert "0.5 м³ × 100 = 50.00 грн" in bill
    assert "Разом: 110.00 грн" in bill


def test_rename_delete_and_isolation():
    chat = setup_four(202, "Тест2")
    gv_kitchen = next(m for m in water.meters(chat.me) if m["label"] == "ГВ - Кухня")

    stranger = Chat(203, "Чужий")
    assert stranger.press(f"wa:ren:{gv_kitchen['id']}") == ["Лічильник не знайдено."]
    assert stranger.press(f"wa:delok:{gv_kitchen['id']}") == ["Лічильник не знайдено."]

    chat.press(f"wa:ren:{gv_kitchen['id']}")
    assert "«ГВ - Кухня» → «ГВ - Ванна»" in chat.send("Ванна")[0]

    chat.press(f"wa:read:{gv_kitchen['id']}")
    chat.send("3")
    assert "ГВ - Ванна" in chat.press(f"wa:del:{gv_kitchen['id']}")[0]
    chat.press(f"wa:delok:{gv_kitchen['id']}")
    assert "ГВ - Ванна" not in labels(chat)
    assert db.records(gv_kitchen["id"]) == []


def test_single_meter_skips_choice():
    chat = Chat(204, "Один")
    chat.send(BTN_WATER)
    add(chat, "cold", "Кухня")
    out = chat.send(water.BTN_READ)
    assert "«ХВ - Кухня»" in out[0]
    assert chat.last_markup() is None  # no skip button for a single meter
