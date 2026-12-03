"""Minimal stand-ins for Telegram objects: enough for the bot's handlers, no network."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bot
from common import db


def make_user(uid, name):
    return SimpleNamespace(id=uid, first_name=name, username=None)


def make_update(user, text=None, data=None):
    message = SimpleNamespace(text=text, reply_text=AsyncMock())
    query = None
    if data is not None:
        query = SimpleNamespace(data=data, answer=AsyncMock(), message=message,
                                edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock())
    return SimpleNamespace(effective_user=user, effective_message=message, message=message,
                           callback_query=query)


def make_context(args=None):
    return SimpleNamespace(args=args or [], user_data={},
                           bot=SimpleNamespace(username="test_bot", send_message=AsyncMock()))


def run(coro):
    return asyncio.run(coro)


def last_reply(update):
    return update.message.reply_text.call_args


def replies(update) -> list[str]:
    return [c.args[0] for c in update.message.reply_text.call_args_list]


class Chat:
    """One user talking to the bot; keeps user_data between messages like PTB does."""

    def __init__(self, uid, name, household_id=None):
        self.user = make_user(uid, name)
        self.context = make_context()
        if household_id is None:
            household_id = db.add_household(f"Дім {name}")
        if db.user(uid) is None:
            db.add_user(uid, household_id, name)
        self.me = db.user(uid)

    def send(self, text) -> list[str]:
        upd = make_update(self.user, text)
        run(bot.on_text(upd, self.context))
        self.last = upd
        return replies(upd)

    def press(self, data) -> list[str]:
        upd = make_update(self.user, data=data)
        run(bot.on_callback(upd, self.context))
        self.last = upd
        edits = [c.args[0] for c in upd.callback_query.edit_message_text.call_args_list]
        return edits + replies(upd)

    def last_markup(self):
        return self.last.message.reply_text.call_args.kwargs.get("reply_markup")
