"""Shared shopping list of the household."""
from telegram import Update

from common import BTN_SHOPPING, router


@router.button(BTN_SHOPPING)
async def open_menu(update: Update, context, me):
    await update.message.reply_text("🛒 Покупки — розділ у розробці (Етап 3).")
