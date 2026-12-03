import sqlite3

import bot
from common import BTN_HOME, BTN_WATER, MAIN_MENU, db, set_state
from db import DB, SCHEMA_VERSION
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
    assert d.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    d.conn.close()
    assert DB(str(path)).conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_member_ids_join_owner_household_and_names_follow_telegram():
    run(bot.start_cmd(make_update(OWNER), make_context()))
    upd = make_update(make_user(7, "Оля"), "/start")
    run(bot.start_cmd(upd, make_context()))
    assert db.user(7)["household_id"] == db.user(1)["household_id"]
    assert db.user(7)["is_admin"] == 0
    assert "Привіт, Оля" in last_reply(upd).args[0]

    run(bot.menu_cmd(make_update(make_user(7, "Olia")), make_context()))
    assert db.user(7)["name"] == "Olia"


# --- admin: allowlist management ---
def markup_data(update):
    markup = last_reply(update).kwargs.get("reply_markup")
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def press(user, data, ctx=None):
    upd = make_update(user, data=data)
    run(bot.on_callback(upd, ctx or make_context()))
    return upd


def test_admin_adds_user_by_id():
    owner_hid = db.user(1)["household_id"]
    ctx = make_context()
    press(OWNER, "adm:add", ctx)
    assert ctx.user_data["state"]["name"] == "adm_add"

    bad = make_update(OWNER, "не число")
    run(bot.on_text(bad, ctx))
    assert "Не схоже на ID" in last_reply(bad).args[0]
    assert ctx.user_data["state"]["name"] == "adm_add"

    upd = make_update(OWNER, "555 Марта")
    run(bot.on_text(upd, ctx))
    assert "state" not in ctx.user_data
    assert f"adm:to:555:{owner_hid}" in markup_data(upd) and "adm:to:555:new" in markup_data(upd)

    done = press(OWNER, f"adm:to:555:{owner_hid}", ctx)
    assert "додано" in done.callback_query.edit_message_text.call_args.args[0]
    assert db.user(555)["household_id"] == owner_hid and db.user(555)["name"] == "Марта"
    assert ctx.bot.send_message.call_args_list[0].args[0] == 555

    # name follows Telegram on first contact
    run(bot.start_cmd(make_update(make_user(555, "Marta")), make_context()))
    assert db.user(555)["name"] == "Marta"


def test_non_admin_cannot_manage_users():
    anya = make_user(2, "Аня")
    ctx = make_context()
    press(anya, "adm:add", ctx)
    assert "state" not in ctx.user_data
    press(anya, "adm:to:556:new", ctx)
    assert db.user(556) is None
    upd = press(anya, "adm:list", ctx)
    upd.message.reply_text.assert_not_awaited()


def test_stranger_knock_notifies_admin_once_and_can_be_added():
    stranger = make_user(600, "Гість")
    ctx = make_context()
    run(bot.on_text(make_update(stranger, "привіт"), ctx))
    run(bot.start_cmd(make_update(stranger, "/start"), ctx))
    assert ctx.bot.send_message.await_count == 1
    call = ctx.bot.send_message.call_args
    assert call.args[0] == 1 and "ID 600" in call.args[1]
    assert call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "adm:pick:600"

    upd = press(OWNER, "adm:pick:600")
    assert "Гість" in last_reply(upd).args[0]
    press(OWNER, "adm:to:600:new")
    hid = db.user(600)["household_id"]
    assert db.household(hid)["name"] == "Дім Гість"
    assert [m["tg_id"] for m in db.members(hid)] == [600]


def test_admin_lists_and_removes_users():
    owner_hid = db.user(1)["household_id"]
    upd = press(OWNER, "adm:list")
    text, data = last_reply(upd).args[0], markup_data(upd)
    assert "Марта" in text or "Marta" in text
    assert "adm:del:555" in data and "adm:del:600" in data and "adm:del:1" not in data

    # admin and MEMBER_IDS can't be removed
    assert "Адміна" in last_reply(press(OWNER, "adm:del:1")).args[0]
    assert "MEMBER_IDS" in last_reply(press(OWNER, "adm:del:7")).args[0]
    press(OWNER, "adm:delok:7")
    assert db.user(7) is not None

    # member of a shared household: household stays
    upd = press(OWNER, "adm:del:555")
    assert "adm:delok:555" in markup_data(upd) and "⚠️" not in last_reply(upd).args[0]
    press(OWNER, "adm:delok:555")
    assert db.user(555) is None and db.household(owner_hid) is not None

    # sole member: the household goes too
    hid = db.user(600)["household_id"]
    db.add_invite("left-by-600", hid, 600, "2099-01-01T00:00:00")
    upd = press(OWNER, "adm:del:600")
    assert "⚠️" in last_reply(upd).args[0]
    done = press(OWNER, "adm:delok:600")
    assert "видалено" in done.callback_query.edit_message_text.call_args.args[0]
    assert db.user(600) is None and db.household(hid) is None
    assert db.invite("left-by-600") is None

    denied = make_update(make_user(555, "Marta"), "привіт")
    run(bot.on_text(denied, make_context()))
    assert "Немає доступу" in last_reply(denied).args[0]


def test_admin_adds_user_by_forwarded_message():
    from types import SimpleNamespace
    ctx = make_context()
    press(OWNER, "adm:add", ctx)
    hidden = make_update(OWNER, "привіт")
    hidden.message.forward_origin = SimpleNamespace(sender_user_name="Хтось")
    run(bot.on_text(hidden, ctx))
    assert "приховує" in last_reply(hidden).args[0]

    fwd = make_update(OWNER, "привіт")
    fwd.message.forward_origin = SimpleNamespace(sender_user=make_user(557, "Ігор"))
    run(bot.on_text(fwd, ctx))
    assert "Куди додати Ігор (ID 557)" in last_reply(fwd).args[0]
    press(OWNER, "adm:to:557:new", ctx)
    assert db.user(557)["name"] == "Ігор"
    db.delete_user(557)
