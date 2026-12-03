"""🌤 Weather for the household's place (Open-Meteo, no API key).

The place is a household setting: a city found by the Open-Meteo geocoder or a shared location;
any member can change it. Members get a morning forecast at the chosen time and a separate
warning about an hour before rain or snow starts. `tick` runs every minute.

Settings (`household_settings`):
  wx_place, wx_lat, wx_lon   the place
  wx_morning                 "HH:MM" | "off" — morning forecast (default DEFAULT_MORNING)
  wx_rain                    "on" | "off" — precipitation warnings (default on)
  wx_morning_sent            YYYY-MM-DD of the last morning forecast (survives restarts)
  wx_rain_until              end of the precipitation episode already warned about

Callbacks (prefix "wx"): wx:show refresh, wx:set settings, wx:city change the place,
  wx:pick:<n> geocoder result, wx:mt morning time menu, wx:m:<HHMM|off> set it, wx:rain toggle warnings.
"""
import time as _time
from datetime import datetime, time, timedelta

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Update

from common import (
    BTN_BACK,
    BTN_WEATHER,
    MAIN_MENU,
    TZ,
    clear_state,
    db,
    enter_section,
    keyboard,
    log,
    notify,
    now,
    router,
    safe_edit,
    set_state,
)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
CACHE_TTL = 15 * 60  # seconds
DEFAULT_MORNING = "07:30"
MORNING_TIMES = ["06:30", "07:00", "07:30", "08:00", "08:30", "09:00"]
MORNING_LATE = timedelta(hours=1)  # a morning forecast missed (bot offline) by more is skipped
RAIN_CHECK_EVERY = timedelta(minutes=30)
RAIN_HOURS = (7, 22)  # warn only from 07:00 to 22:00
RAIN_LOOKAHEAD = timedelta(minutes=90)
WET_MM = 0.2
WET_PROB = 70
NETWORK_ERROR = "Не вдалося отримати погоду 😕 Спробуй пізніше."
ASK_PLACE = "Для якого міста показувати погоду? Напиши назву (наприклад, «Київ») або надішли геолокацію."
BTN_LOCATION = "📍 Надіслати геолокацію"

WMO = {
    0: ("☀️", "ясно"), 1: ("🌤", "переважно ясно"), 2: ("⛅", "мінлива хмарність"), 3: ("☁️", "хмарно"),
    45: ("🌫", "туман"), 48: ("🌫", "туман з інеєм"),
    51: ("🌦", "легка мряка"), 53: ("🌦", "мряка"), 55: ("🌦", "сильна мряка"),
    56: ("🌧", "крижана мряка"), 57: ("🌧", "крижана мряка"),
    61: ("🌧", "невеликий дощ"), 63: ("🌧", "дощ"), 65: ("🌧", "сильний дощ"),
    66: ("🌧", "крижаний дощ"), 67: ("🌧", "сильний крижаний дощ"),
    71: ("🌨", "невеликий сніг"), 73: ("🌨", "сніг"), 75: ("❄️", "сильний сніг"), 77: ("🌨", "снігова крупа"),
    80: ("🌦", "короткочасний дощ"), 81: ("🌧", "злива"), 82: ("⛈", "сильна злива"),
    85: ("🌨", "снігопад"), 86: ("❄️", "сильний снігопад"),
    95: ("⛈", "гроза"), 96: ("⛈", "гроза з градом"), 99: ("⛈", "гроза з сильним градом"),
}
SNOW_CODES = {71, 73, 75, 77, 85, 86}


def icon(code) -> str:
    return WMO.get(code, ("🌡", ""))[0]


def describe(code) -> str:
    return WMO.get(code, ("", "—"))[1]


def deg(x) -> str:
    v = round(x)
    return "0°" if v == 0 else f"{'+' if v > 0 else '−'}{abs(v)}°"


# --- data ---
async def fetch_json(url: str, params: dict) -> dict:
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, params=params)
        r.raise_for_status()
        return r.json()


_cache: dict[tuple[float, float], tuple[float, dict]] = {}


async def forecast(lat: float, lon: float) -> dict:
    """Open-Meteo forecast, cached for CACHE_TTL. Raises on network errors."""
    key = (round(lat, 3), round(lon, 3))
    hit = _cache.get(key)
    if hit and _time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    data = await fetch_json(FORECAST_URL, {
        "latitude": lat, "longitude": lon,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "hourly": "temperature_2m,weather_code,precipitation,precipitation_probability",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                 "precipitation_probability_max,sunrise,sunset",
        "wind_speed_unit": "ms", "timezone": TZ.key, "forecast_days": 2,
    })
    _cache[key] = (_time.monotonic(), data)
    return data


async def geocode(name: str) -> list[dict]:
    data = await fetch_json(GEOCODE_URL, {"name": name, "count": 5, "language": "uk", "format": "json"})
    out = []
    for r in data.get("results") or []:
        label = ", ".join(dict.fromkeys(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x))
        out.append({"name": r["name"], "label": label, "lat": r["latitude"], "lon": r["longitude"]})
    return out


def hours_of(data: dict) -> list[dict]:
    h = data["hourly"]
    return [
        {"t": datetime.fromisoformat(t), "temp": temp, "code": code, "prec": prec or 0, "prob": prob or 0}
        for t, temp, code, prec, prob in zip(h["time"], h["temperature_2m"], h["weather_code"],
                                             h["precipitation"], h["precipitation_probability"])
    ]


def place_of(hid: int) -> tuple[str, float, float] | None:
    name, lat, lon = (db.setting(hid, k) for k in ("wx_place", "wx_lat", "wx_lon"))
    if name is None or lat is None or lon is None:
        return None
    return name, float(lat), float(lon)


def save_place(hid: int, name: str, lat: float, lon: float):
    db.set_setting(hid, "wx_place", name)
    db.set_setting(hid, "wx_lat", f"{lat:.4f}")
    db.set_setting(hid, "wx_lon", f"{lon:.4f}")
    db.set_setting(hid, "wx_rain_until", None)


# --- texts ---
def day_line(title: str, data: dict, i: int) -> str:
    d = data["daily"]
    text = f"{title}: {icon(d['weather_code'][i])} {deg(d['temperature_2m_min'][i]).rstrip('°')}…{deg(d['temperature_2m_max'][i])}"
    mm = d["precipitation_sum"][i] or 0
    if mm >= 0.1:
        prob = d["precipitation_probability_max"][i]
        text += f", опади {mm:.1f} мм" + (f" ({prob}%)" if prob is not None else "")
    else:
        text += ", без опадів"
    return text


def forecast_text(place: str, data: dict, current: datetime, title: str = "🌤 Погода") -> str:
    c = data["current"]
    lines = [
        f"{title} — {place}",
        f"Зараз: {icon(c['weather_code'])} {deg(c['temperature_2m'])} (відчувається {deg(c['apparent_temperature'])}), "
        f"{describe(c['weather_code'])}, вітер {round(c['wind_speed_10m'])} м/с",
        day_line("Сьогодні", data, 0),
    ]
    slots = [h for h in hours_of(data) if h["t"] > current and h["t"].hour % 3 == 0][:4]
    if slots:
        lines.append(" · ".join(f"{h['t']:%H:%M} {icon(h['code'])} {deg(h['temp'])}" for h in slots))
    lines.append(day_line("Завтра", data, 1))
    d = data["daily"]
    lines.append(f"🌅 {d['sunrise'][0][11:16]} · 🌇 {d['sunset'][0][11:16]}")
    return "\n".join(lines)


def is_wet(h: dict) -> bool:
    return h["prec"] >= WET_MM or h["prob"] >= WET_PROB


def rain_alert(hours: list[dict], current: datetime) -> dict | None:
    """Rain/snow starting within RAIN_LOOKAHEAD while the current hour is dry.

    Returns {"start", "end", "mm", "snow"} for the episode (consecutive wet hours) or None.
    """
    now_hour = next((h for h in hours if h["t"] <= current < h["t"] + timedelta(hours=1)), None)
    if now_hour is None or is_wet(now_hour):
        return None
    k = next((k for k, h in enumerate(hours)
              if current < h["t"] <= current + RAIN_LOOKAHEAD and is_wet(h)), None)
    if k is None:
        return None
    episode = []
    for h in hours[k:]:
        if not is_wet(h):
            break
        episode.append(h)
    return {
        "start": episode[0]["t"],
        "end": episode[-1]["t"] + timedelta(hours=1),
        "mm": sum(h["prec"] for h in episode),
        "snow": any(h["code"] in SNOW_CODES for h in episode),
    }


def alert_text(alert: dict) -> str:
    kind, emoji, advice = ("сніг", "🌨", "Одягнись тепліше") if alert["snow"] else ("дощ", "☔", "Візьми парасольку")
    amount = f", {alert['mm']:.1f} мм" if alert["mm"] >= 0.1 else ""
    return (f"{emoji} Близько {alert['start']:%H:%M} почнеться {kind} "
            f"(до ~{alert['end']:%H:%M}{amount}). {advice} 🙂")


def settings_view(hid: int):
    place = place_of(hid)
    morning = db.setting(hid, "wx_morning", DEFAULT_MORNING)
    rain_on = db.setting(hid, "wx_rain", "on") != "off"
    text = "\n".join([
        "⚙️ Погода для дому",
        f"📍 Місто: {place[0] if place else 'не задано'}",
        f"⏰ Ранковий прогноз: {'вимкнено' if morning == 'off' else morning}",
        f"☔ Попередження про опади: {'увімкнено' if rain_on else 'вимкнено'}",
    ])
    rows = [
        [InlineKeyboardButton("📍 Змінити місто", callback_data="wx:city")],
        [InlineKeyboardButton("⏰ Ранковий прогноз", callback_data="wx:mt")],
        [InlineKeyboardButton("☔ Вимкнути попередження" if rain_on else "☔ Увімкнути попередження",
                              callback_data="wx:rain")],
    ]
    if place:
        rows.append([InlineKeyboardButton("⬅️ До прогнозу", callback_data="wx:show")])
    return text, InlineKeyboardMarkup(rows)


FORECAST_MARKUP = InlineKeyboardMarkup([[
    InlineKeyboardButton("🔄 Оновити", callback_data="wx:show"),
    InlineKeyboardButton("⚙️ Налаштування", callback_data="wx:set"),
]])


async def forecast_view(hid: int) -> str:
    """Forecast text for the household; raises on network errors."""
    name, lat, lon = place_of(hid)
    return forecast_text(name, await forecast(lat, lon), now())


# --- handlers ---
async def ask_place(message, context):
    set_state(context, "wx_city")
    await message.reply_text(
        ASK_PLACE, reply_markup=keyboard([[KeyboardButton(BTN_LOCATION, request_location=True)], [BTN_BACK]]))


async def send_forecast(message, hid: int):
    try:
        text = await forecast_view(hid)
    except Exception as e:  # noqa: BLE001 — network/API problems
        log.warning("Weather fetch failed: %s", e)
        return await message.reply_text(NETWORK_ERROR)
    await message.reply_text(text, reply_markup=FORECAST_MARKUP)


@router.button(BTN_WEATHER)
async def open_weather(update: Update, context, me):
    enter_section(context, None)
    if place_of(me["household_id"]) is None:
        return await ask_place(update.message, context)
    await send_forecast(update.message, me["household_id"])


@router.state("wx_city")
async def city_input(update: Update, context, me, state):
    location = getattr(update.message, "location", None)
    if location is not None:
        return await place_chosen(update.message, context, me, "моя геолокація",
                                  location.latitude, location.longitude)
    name = " ".join((update.message.text or "").split())[:80]
    if not name:
        return
    try:
        found = await geocode(name)
    except Exception as e:  # noqa: BLE001
        log.warning("Geocoding failed: %s", e)
        return await update.message.reply_text(NETWORK_ERROR)
    if not found:
        return await update.message.reply_text(f"Не знайшов «{name}». Спробуй інакше або надішли геолокацію.")
    context.user_data["wx_found"] = found
    rows = [[InlineKeyboardButton(f["label"], callback_data=f"wx:pick:{k}")] for k, f in enumerate(found)]
    await update.message.reply_text("Обери місто:", reply_markup=InlineKeyboardMarkup(rows))


async def place_chosen(message, context, me, name: str, lat: float, lon: float):
    hid = me["household_id"]
    save_place(hid, name, lat, lon)
    clear_state(context)
    context.user_data.pop("wx_found", None)
    morning = db.setting(hid, "wx_morning", DEFAULT_MORNING)
    note = "" if morning == "off" else f" Ранковий прогноз щодня о {morning} (змінити — ⚙️ Налаштування)."
    await message.reply_text(f"📍 Місто: {name} ✅{note}", reply_markup=MAIN_MENU)
    await send_forecast(message, hid)


@router.callback("wx")
async def on_callback(update: Update, context, me, args):
    q = update.callback_query
    hid = me["household_id"]
    action = args[0] if args else ""

    if action == "show":
        if place_of(hid) is None:
            return await ask_place(q.message, context)
        try:
            text = await forecast_view(hid)
        except Exception as e:  # noqa: BLE001
            log.warning("Weather fetch failed: %s", e)
            return await q.message.reply_text(NETWORK_ERROR)
        await safe_edit(q, text, FORECAST_MARKUP)
    elif action == "set":
        await safe_edit(q, *settings_view(hid))
    elif action == "city":
        await ask_place(q.message, context)
    elif action == "pick" and len(args) == 2 and args[1].isdigit():
        found = context.user_data.get("wx_found") or []
        k = int(args[1])
        if k >= len(found):
            return await safe_edit(q, "Список застарів. Напиши назву міста ще раз.")
        f = found[k]
        await safe_edit(q, f"📍 {f['label']}")
        await place_chosen(q.message, context, me, f["name"], f["lat"], f["lon"])
    elif action == "mt":
        current = db.setting(hid, "wx_morning", DEFAULT_MORNING)
        buttons = [InlineKeyboardButton(("• " if t == current else "") + t, callback_data=f"wx:m:{t.replace(':', '')}")
                   for t in MORNING_TIMES]
        rows = [buttons[k:k + 3] for k in range(0, len(buttons), 3)]
        rows.append([InlineKeyboardButton("🔕 Вимкнути", callback_data="wx:m:off"),
                     InlineKeyboardButton("⬅️ Назад", callback_data="wx:set")])
        await safe_edit(q, "⏰ О котрій надсилати ранковий прогноз?", InlineKeyboardMarkup(rows))
    elif action == "m" and len(args) == 2:
        value = args[1]
        if value != "off":
            if not (value.isdigit() and len(value) == 4 and int(value[:2]) < 24 and int(value[2:]) < 60):
                return
            value = f"{value[:2]}:{value[2:]}"
        db.set_setting(hid, "wx_morning", value)
        await safe_edit(q, *settings_view(hid))
    elif action == "rain":
        db.set_setting(hid, "wx_rain", "on" if db.setting(hid, "wx_rain", "on") == "off" else "off")
        await safe_edit(q, *settings_view(hid))


# --- scheduled: morning forecast and precipitation warnings ---
_last_rain_check: dict[int, datetime] = {}


def morning_due(hid: int, current: datetime) -> bool:
    morning = db.setting(hid, "wx_morning", DEFAULT_MORNING)
    if morning == "off" or db.setting(hid, "wx_morning_sent") == current.date().isoformat():
        return False
    at = datetime.combine(current.date(), time.fromisoformat(morning))
    return at <= current < at + MORNING_LATE


def rain_check_due(hid: int, current: datetime) -> bool:
    if db.setting(hid, "wx_rain", "on") == "off" or not RAIN_HOURS[0] <= current.hour < RAIN_HOURS[1]:
        return False
    until = db.setting(hid, "wx_rain_until")
    if until and current < datetime.fromisoformat(until):
        return False  # already warned about this episode
    last = _last_rain_check.get(hid)
    return last is None or current - last >= RAIN_CHECK_EVERY


async def check_household(bot, hid: int, current: datetime):
    place = place_of(hid)
    if place is None:
        return
    name, lat, lon = place
    members = [m["tg_id"] for m in db.members(hid)]
    if morning_due(hid, current):
        data = await forecast(lat, lon)  # on failure: not marked sent → retried next minute
        db.set_setting(hid, "wx_morning_sent", current.date().isoformat())
        await notify(bot, members, forecast_text(name, data, current, title="🌅 Прогноз на сьогодні"),
                     FORECAST_MARKUP)
    if rain_check_due(hid, current):
        _last_rain_check[hid] = current
        alert = rain_alert(hours_of(await forecast(lat, lon)), current)
        if alert:
            db.set_setting(hid, "wx_rain_until", alert["end"].isoformat(timespec="seconds"))
            await notify(bot, members, alert_text(alert))


async def tick(context):
    current = now()
    for hid in db.households_with_setting("wx_place"):
        try:
            await check_household(context.bot, hid, current)
        except Exception as e:  # noqa: BLE001 — network problems must not stop other households
            log.warning("Weather for household %s failed: %s", hid, e)
