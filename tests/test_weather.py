from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

import bot
import weather
from common import BTN_WEATHER, db
from fakes import Chat, make_context, make_update, run

CLOCK = {"now": datetime(2026, 12, 3, 12, 10)}
CALLS = []
GEO = {"results": [
    {"name": "Київ", "admin1": "Київ", "country": "Україна", "latitude": 50.45466, "longitude": 30.5238},
    {"name": "Київ", "admin1": "Миколаївська область", "country": "Україна", "latitude": 47.864, "longitude": 31.022},
]}


def forecast_data(rain_hours=(14, 15, 16), snow=False):
    times = [datetime(2026, 12, 3) + timedelta(hours=k) for k in range(48)]

    def wet(t):
        return t.day == 3 and t.hour in rain_hours

    return {
        "current": {"temperature_2m": 2.6, "apparent_temperature": -1.2, "weather_code": 3, "wind_speed_10m": 4.6},
        "hourly": {
            "time": [f"{t:%Y-%m-%dT%H:%M}" for t in times],
            "temperature_2m": [3.0 if t.day == 3 else -2.0 for t in times],
            "weather_code": [(73 if snow else 63) if wet(t) else 3 for t in times],
            "precipitation": [0.8 if wet(t) else 0.0 for t in times],
            "precipitation_probability": [80 if wet(t) else 10 for t in times],
        },
        "daily": {
            "weather_code": [63, 0], "temperature_2m_max": [4.2, 1.6], "temperature_2m_min": [-0.6, -3.4],
            "precipitation_sum": [2.4, 0.0], "precipitation_probability_max": [80, 5],
            "sunrise": ["2026-12-03T07:42", "2026-12-04T07:43"], "sunset": ["2026-12-03T15:56", "2026-12-04T15:56"],
        },
    }


async def fake_fetch(url, params):
    CALLS.append(url)
    if url == weather.GEOCODE_URL:
        return {} if params["name"] == "Нідекуди" else GEO
    return forecast_data()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    CLOCK["now"] = datetime(2026, 12, 3, 12, 10)
    CALLS.clear()
    weather._cache.clear()
    weather._last_rain_check.clear()
    monkeypatch.setattr(weather, "fetch_json", fake_fetch)
    monkeypatch.setattr(weather, "now", lambda: CLOCK["now"])


def couple(uid):
    a = Chat(uid, "Андрій")
    b = Chat(uid + 1, "Аня", household_id=a.me["household_id"])
    return a, b


def callbacks(markup):
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


def test_forecast_text():
    text = weather.forecast_text("Київ", forecast_data(), CLOCK["now"])
    assert text.split("\n") == [
        "🌤 Погода — Київ",
        "Зараз: ☁️ +3° (відчувається −1°), хмарно, вітер 5 м/с",
        "Сьогодні: 🌧 −1…+4°, опади 2.4 мм (80%)",
        "15:00 🌧 +3° · 18:00 ☁️ +3° · 21:00 ☁️ +3° · 00:00 ☁️ −2°",
        "Завтра: ☀️ −3…+2°, без опадів",
        "🌅 07:42 · 🌇 15:56",
    ]


@pytest.mark.parametrize("at, expected", [
    (datetime(2026, 12, 3, 12, 31), (datetime(2026, 12, 3, 14), datetime(2026, 12, 3, 17))),
    (datetime(2026, 12, 3, 12, 0), None),    # rain is more than 1.5 h away
    (datetime(2026, 12, 3, 14, 30), None),   # already raining
    (datetime(2026, 12, 3, 20, 0), None),    # no more rain today
])
def test_rain_alert(at, expected):
    alert = weather.rain_alert(weather.hours_of(forecast_data()), at)
    assert (alert and (alert["start"], alert["end"])) == expected or alert == expected


def test_rain_and_snow_texts():
    alert = weather.rain_alert(weather.hours_of(forecast_data()), datetime(2026, 12, 3, 12, 31))
    assert weather.alert_text(alert) == "☔ Близько 14:00 почнеться дощ (до ~17:00, 2.4 мм). Візьми парасольку 🙂"
    snow = weather.rain_alert(weather.hours_of(forecast_data(snow=True)), datetime(2026, 12, 3, 12, 31))
    assert weather.alert_text(snow).startswith("🌨 Близько 14:00 почнеться сніг")


def test_choose_city_then_forecast_for_household():
    a, b = couple(800)
    assert a.send(BTN_WEATHER) == [weather.ASK_PLACE]
    assert a.context.user_data["state"]["name"] == "wx_city"
    assert a.send("Нідекуди")[0].startswith("Не знайшов «Нідекуди»")

    assert a.send("Київ") == ["Обери місто:"]
    markup = a.last_markup()
    assert [r[0].text for r in markup.inline_keyboard] == ["Київ, Україна", "Київ, Миколаївська область, Україна"]

    out = a.press("wx:pick:0")
    assert out[0] == "📍 Київ, Україна"
    assert out[1].startswith("📍 Місто: Київ ✅ Ранковий прогноз щодня о 07:30")
    assert out[2].startswith("🌤 Погода — Київ")
    assert "state" not in a.context.user_data
    hid = a.me["household_id"]
    assert weather.place_of(hid) == ("Київ", 50.4547, 30.5238)

    out = b.send(BTN_WEATHER)                      # the place is shared by the household
    assert out[0].startswith("🌤 Погода — Київ")
    assert callbacks(b.last_markup()) == ["wx:show", "wx:set"]
    assert CALLS.count(weather.FORECAST_URL) == 1  # cached


def test_location_sets_place():
    chat = Chat(810, "Тест")
    chat.send(BTN_WEATHER)
    upd = make_update(chat.user)
    upd.message.location = SimpleNamespace(latitude=49.84, longitude=24.03)
    run(bot.on_location(upd, chat.context))
    assert weather.place_of(chat.me["household_id"]) == ("моя геолокація", 49.84, 24.03)

    stray = make_update(chat.user)
    stray.message.location = SimpleNamespace(latitude=1.0, longitude=2.0)
    run(bot.on_location(stray, chat.context))
    assert "Не зрозумів" in stray.message.reply_text.call_args.args[0]
    assert weather.place_of(chat.me["household_id"])[1] == 49.84


def test_settings():
    chat = Chat(820, "Тест")
    hid = chat.me["household_id"]
    weather.save_place(hid, "Львів", 49.84, 24.03)
    out = chat.press("wx:set")
    assert out[0] == ("⚙️ Погода для дому\n📍 Місто: Львів\n⏰ Ранковий прогноз: 07:30\n"
                      "☔ Попередження про опади: увімкнено")
    chat.press("wx:mt")
    assert "wx:m:0800" in callbacks(chat.last.callback_query.edit_message_text.call_args.kwargs["reply_markup"])
    chat.press("wx:m:0800")
    assert db.setting(hid, "wx_morning") == "08:00"
    chat.press("wx:m:2599")
    assert db.setting(hid, "wx_morning") == "08:00"
    assert "Ранковий прогноз: вимкнено" in chat.press("wx:m:off")[0]
    assert "опади: вимкнено" in chat.press("wx:rain")[0]
    assert db.setting(hid, "wx_rain") == "off"
    chat.press("wx:city")
    assert chat.context.user_data["state"]["name"] == "wx_city"


def test_morning_forecast_and_rain_warning():
    a, b = couple(830)
    weather.save_place(a.me["household_id"], "Київ", 50.45, 30.52)
    ids = (a.me["tg_id"], b.me["tg_id"])
    ctx = make_context()

    def tick(at):
        CLOCK["now"] = at
        run(weather.tick(ctx))
        return [c.args for c in ctx.bot.send_message.call_args_list if c.args[0] in ids]

    assert tick(datetime(2026, 12, 3, 7, 29)) == []
    sent = tick(datetime(2026, 12, 3, 7, 30))
    assert [s[0] for s in sent] == list(ids)
    assert sent[0][1].startswith("🌅 Прогноз на сьогодні — Київ")
    assert len(tick(datetime(2026, 12, 3, 7, 31))) == 2         # once a day

    sent = tick(datetime(2026, 12, 3, 12, 31))
    assert sent[2:] == [(i, "☔ Близько 14:00 почнеться дощ (до ~17:00, 2.4 мм). Візьми парасольку 🙂") for i in ids]
    assert len(tick(datetime(2026, 12, 3, 13, 5))) == 4         # same episode: no repeat


def test_missed_morning_is_skipped_and_no_place_ignored():
    a = Chat(840, "Тест")
    hid = a.me["household_id"]
    weather.save_place(hid, "Київ", 50.45, 30.52)
    ctx = make_context()
    CLOCK["now"] = datetime(2026, 12, 3, 8, 31)                # bot was offline at 07:30
    run(weather.tick(ctx))
    assert not [c for c in ctx.bot.send_message.call_args_list if c.args[0] == a.me["tg_id"]]
    assert db.setting(hid, "wx_morning_sent") is None


def test_network_errors(monkeypatch):
    async def down(url, params):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(weather, "fetch_json", down)
    a = Chat(850, "Тест")
    hid = a.me["household_id"]
    weather.save_place(hid, "Київ", 50.45, 30.52)
    assert a.send(BTN_WEATHER) == [weather.NETWORK_ERROR]

    CLOCK["now"] = datetime(2026, 12, 3, 7, 30)
    run(weather.tick(make_context()))                          # doesn't raise
    assert db.setting(hid, "wx_morning_sent") is None          # retried next minute

    a.send(BTN_WEATHER)  # no place → asks (other household)
    b = Chat(851, "Без міста")
    assert b.send(BTN_WEATHER) == [weather.ASK_PLACE]
    assert a.context.user_data.get("state") is None
