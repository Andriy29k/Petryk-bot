import sqlite3

import bot
from common import BTN_HOME, BTN_WATER, MAIN_MENU, db, set_state
from db import DB
from fakes import last_reply, make_context, make_update, make_user, run


def invite_code(update):
    text = last_reply(update).args[0]
    return text.rsplit("start=", 1)[1]


OWNER = make_user(1, "Андрій")


# --- tests ---
def test_owner_registered_on_start():
    upd, ctx = make_update(OWNER, "/start"), make_context()
    run(bot.start_cmd(upd, ctx))
    me = db.user(1)
    assert me["is_admin"] == 1
    assert last_reply(upd).kwargs["reply_markup"] is MAIN_MENU


def test_stranger_denied():
    upd = make_update(make_user(999, "X"), "привіт")
    run(bot.on_text(upd, make_context()))
    assert "Немає доступу" in last_reply(upd).args[0]
    assert db.user(999) is None


def test_invite_to_own_household_and_single_use():
    run(bot.start_cmd(make_update(OWNER), make_context()))
    upd = make_update(OWNER, data="inv:own")
    run(bot.on_callback(upd, make_context()))
    code = invite_code(upd)

    gf, ctx = make_user(2, "Аня"), make_context(args=[code])
    run(bot.start_cmd(make_update(gf, "/start"), ctx))
    assert db.user(2)["household_id"] == db.user(1)["household_id"]
    assert db.user(2)["is_admin"] == 0
    assert ctx.bot.send_message.call_args.args == (1, "👋 Аня тепер у домі.")

    other = make_update(make_user(3, "Петро"), "/start")
    run(bot.start_cmd(other, make_context(args=[code])))
    assert db.user(3) is None
    assert "недійсне" in last_reply(other).args[0]


def test_new_household_invite_admin_only():
    upd = make_update(make_user(2, "Аня"), data="inv:new")
    run(bot.on_callback(upd, make_context()))
    upd.message.reply_text.assert_not_awaited()

    upd = make_update(OWNER, data="inv:new")
    run(bot.on_callback(upd, make_context()))
    friend = make_user(4, "Олег")
    run(bot.start_cmd(make_update(friend), make_context(args=[invite_code(upd)])))
    hid = db.user(4)["household_id"]
    assert hid != db.user(1)["household_id"]
    assert [m["tg_id"] for m in db.members(hid)] == [4]
    assert db.household(hid)["name"] == "Дім Олег"


def test_expired_invite_rejected():
    d = DB(":memory:")
    hid = d.add_household("H")
    d.add_invite("abc", hid, 1, "2026-01-01T00:00:00")
    assert d.use_invite("abc", 5, "X", "2026-02-01T00:00:00") is None
    assert d.user(5) is None


def test_home_menu_lists_members():
    upd = make_update(OWNER, BTN_HOME)
    run(bot.on_text(upd, make_context()))
    text = last_reply(upd).args[0]
    assert "Андрій (адмін)" in text and "Аня" in text and "Олег" not in text


def test_menu_button_clears_pending_state():
    ctx = make_context()
    set_state(ctx, "something")
    run(bot.on_text(make_update(OWNER, BTN_WATER), ctx))
    assert "state" not in ctx.user_data


def test_migration_drops_v1_tables(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE meters (id INTEGER PRIMARY KEY, name TEXT, unit TEXT, tariff REAL);"
        "INSERT INTO meters(name, unit, tariff) VALUES ('Світло', 'кВт·год', 4.32);"
    )
    conn.commit()
    conn.close()
    d = DB(str(path))
    cols = [r["name"] for r in d.conn.execute("PRAGMA table_info(meters)")]
    assert "household_id" in cols
    assert d.conn.execute("SELECT COUNT(*) FROM meters").fetchone()[0] == 0
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == 2
    d.conn.close()
    assert DB(str(path)).conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_member_ids_join_owner_household_and_names_follow_telegram():
    run(bot.start_cmd(make_update(OWNER), make_context()))
    upd = make_update(make_user(7, "Оля"), "/start")
    run(bot.start_cmd(upd, make_context()))
    assert db.user(7)["household_id"] == db.user(1)["household_id"]
    assert db.user(7)["is_admin"] == 0
    assert "Привіт, Оля" in last_reply(upd).args[0]

    run(bot.menu_cmd(make_update(make_user(7, "Olia")), make_context()))
    assert db.user(7)["name"] == "Olia"
