import gzip
import os
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

import access
import bot
import maintenance
from common import db
from db import DB
from fakes import Chat, last_reply, make_context, make_update, make_user, run

OWNER = make_user(1, "Андрій")
LOG = """\
2026-12-02 09:00:00,000 INFO assistant: Bot started
2026-12-03 08:00:00,000 INFO assistant: Bot started
2026-12-03 08:15:10,075 ERROR assistant: Unhandled error
Traceback (most recent call last):
  File "bot.py", line 1, in <module>
ValueError: bad value
Thu Dec  3 10:00:46 EET 2026 bot exited, restarting in 10s
2026-12-03 10:00:56,000 INFO assistant: Bot started
2026-12-03 11:00:00,000 ERROR assistant: Can't do the thing
"""
REAL_BATTERY = maintenance.battery
BATTERY = {"percentage": 82, "plugged": "UNPLUGGED", "status": "DISCHARGING", "temperature": 22.7, "health": "GOOD"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(maintenance, "now", lambda: datetime(2026, 12, 3, 12, 0))
    monkeypatch.setattr(maintenance, "battery", AsyncMock(return_value=dict(BATTERY)))
    log = tmp_path / "bot.log"
    log.write_text(LOG, encoding="utf-8")
    monkeypatch.setattr(maintenance, "LOG_PATH", str(log))
    maintenance.active_alerts.clear()
    access.get_member(OWNER)


def test_backup_roundtrip_and_rotation(tmp_path):
    hid = db.add_household("Бекап-дім")
    for day in range(1, 10):
        path = maintenance.make_backup(datetime(2026, 12, day, 3))
    names = [os.path.basename(p) for p in maintenance.backups()]
    assert names == [f"assistant-2026-12-{d:02d}.db.gz" for d in range(3, 10)]
    assert all(f.endswith(".db.gz") for f in os.listdir(tmp_path / "backups"))  # temp file removed

    restored = tmp_path / "restored.db"
    with gzip.open(path, "rb") as f:
        restored.write_bytes(f.read())
    assert DB(str(restored)).household(hid)["name"] == "Бекап-дім"


def test_log_summary():
    starts, errors = maintenance.log_summary(maintenance.LOG_PATH, "2026-12-03")
    assert starts == 2
    assert errors == [("2026-12-03 08:15", "ValueError: bad value"),
                      ("2026-12-03 11:00", "Can't do the thing")]
    assert maintenance.log_summary("/no/such/file", "2026-12-03") == (0, [])


def test_admin_backup_and_status_buttons():
    ctx = make_context()
    ctx.bot.send_document = AsyncMock()
    run(bot.on_callback(make_update(OWNER, data="sys:backup"), ctx))
    call = ctx.bot.send_document.call_args
    assert call.args[0] == 1
    assert call.kwargs["filename"] == "assistant-2026-12-03.db.gz"
    assert call.kwargs["caption"].startswith("💾 Бекап бази 03.12 12:00 · ")

    upd = make_update(OWNER, data="sys:status")
    run(bot.on_callback(upd, ctx))
    text = last_reply(upd).args[0]
    assert "🔋 82%, ⚠️ не на зарядці, 22.7 °C, стан GOOD" in text
    assert "бекапів: 1" in text and "запусків сьогодні: 2" in text
    assert "• 03.12 08:15 ValueError: bad value" in text


def test_non_admin_cannot_use_sys():
    chat = Chat(700, "Хтось")
    chat.context.bot.send_document = AsyncMock()
    assert chat.press("sys:backup") == [] and chat.press("sys:status") == []
    chat.context.bot.send_document.assert_not_awaited()


def test_home_menu_shows_sys_buttons_to_admin_only():
    from common import BTN_HOME
    upd = make_update(OWNER, BTN_HOME)
    run(bot.on_text(upd, make_context()))
    data = [b.callback_data for row in last_reply(upd).kwargs["reply_markup"].inline_keyboard for b in row]
    assert "sys:status" in data and "sys:backup" in data
    chat = Chat(701, "Хтось")
    chat.send(BTN_HOME)
    data = [b.callback_data for row in chat.last_markup().inline_keyboard for b in row]
    assert "sys:status" not in data


def test_health_alerts_once_until_recovered(monkeypatch):
    state = {"temp": 30.0, "free": 10 * 1024 ** 3}

    async def fake_battery():
        return {"temperature": state["temp"]}

    monkeypatch.setattr(maintenance, "battery", fake_battery)
    monkeypatch.setattr(maintenance, "disk", lambda: (state["free"], 20 * 1024 ** 3))
    ctx = make_context()

    def tick():
        run(maintenance.health_tick(ctx))
        return [c.args[1] for c in ctx.bot.send_message.call_args_list]

    assert tick() == []
    state["temp"] = 46.5
    assert tick() == ["⚠️ Телефон з ботом:\n🌡 Батарея нагрілась до 46.5 °C"]
    assert len(tick()) == 1                                   # still hot: no repeat
    state["free"] = 100 * 1024 ** 2
    assert tick()[-1] == "⚠️ Телефон з ботом:\n💾 Мало місця: вільно 100 МБ"
    state.update(temp=30.0, free=10 * 1024 ** 3)
    assert len(tick()) == 2                                   # back to normal
    state["temp"] = 47
    assert len(tick()) == 3                                   # hot again → new alert


def test_battery_reads_termux_api(monkeypatch):
    async def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(maintenance.asyncio, "create_subprocess_exec", missing)
    assert run(REAL_BATTERY()) is None

    proc = AsyncMock()
    proc.communicate.return_value = (b'{"percentage": 55, "temperature": 30.1}', b"")

    async def works(*args, **kwargs):
        assert args[0] == "termux-battery-status"
        return proc

    monkeypatch.setattr(maintenance.asyncio, "create_subprocess_exec", works)
    assert run(REAL_BATTERY()) == {"percentage": 55, "temperature": 30.1}
