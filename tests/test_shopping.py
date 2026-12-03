import shopping
from common import BTN_BACK, BTN_SHOPPING, db
from fakes import Chat


def items(chat):
    return [(i["text"], i["done"]) for i in db.shopping_items(chat.me["household_id"])]


def couple(uid):
    a = Chat(uid, "Андрій")
    b = Chat(uid + 1, "Аня", household_id=a.me["household_id"])
    return a, b


def test_parse_items():
    assert shopping.parse_items("молоко, хліб\n  сир   твердий ;яйця") == [
        "молоко", "хліб", "сир твердий", "яйця"]
    assert shopping.parse_items("молоко 2,5%, кефір") == ["молоко 2,5%", "кефір"]
    assert shopping.parse_items(" , \n") == []


def test_add_notify_toggle_clear():
    a, b = couple(300)
    out = a.send(BTN_SHOPPING)
    assert "Список порожній" in out[1]

    out = a.send("молоко, хліб\nсир")
    assert out[0] == "Додав: молоко, хліб, сир"
    assert items(a) == [("молоко", 0), ("хліб", 0), ("сир", 0)]
    sent = a.context.bot.send_message.call_args
    assert sent.args == (b.me["tg_id"], "🛒 Андрій → у список: молоко, хліб, сир")
    assert sent.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "sh:show"

    assert a.send("Молоко")[0] == "Це вже є в списку 👌"

    milk = db.shopping_items(a.me["household_id"])[0]
    out = b.press(f"sh:t:{milk['id']}")          # Аня taps from the notification's list
    assert out[0].startswith("🛒 Купити: 2, куплено: 1")
    markup = b.last.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
    assert [r[0].text for r in markup.inline_keyboard] == ["⬜ хліб", "⬜ сир", "✅ молоко", "🧹 Прибрати куплене"]

    a.send("молоко")                              # bought one can be added again
    assert ("молоко", 0) in items(a) and ("молоко", 1) in items(a)

    b.press("sh:clear")
    assert items(a) == [("хліб", 0), ("сир", 0), ("молоко", 0)]


def test_other_household_cannot_touch_items():
    a, _ = couple(310)
    a.send(BTN_SHOPPING)
    a.send("хліб")
    item = db.shopping_items(a.me["household_id"])[0]
    stranger = Chat(312, "Чужий")
    stranger.press(f"sh:t:{item['id']}")
    stranger.press("sh:clear")
    assert items(a) == [("хліб", 0)]
    assert "Список порожній" in stranger.press("sh:show")[0]


def test_text_adds_only_inside_section():
    a = Chat(320, "Тест")
    assert "Не зрозумів" in a.send("хліб")[0]
    a.send(BTN_SHOPPING)
    a.send("хліб")
    a.send(BTN_BACK)
    assert "Не зрозумів" in a.send("масло")[0]
    assert items(a) == [("хліб", 0)]


def test_clear_button_in_menu():
    a = Chat(330, "Тест")
    a.send(BTN_SHOPPING)
    a.send("хліб")
    item = db.shopping_items(a.me["household_id"])[0]
    a.press(f"sh:t:{item['id']}")
    assert a.send(shopping.BTN_CLEAR)[0] == "Прибрав куплене: 1."
    assert items(a) == []
