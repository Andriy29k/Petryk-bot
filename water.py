"""Water meters (cold/hot, labelled by room)."""
from telegram import Update

from common import BTN_WATER, router


@router.button(BTN_WATER)
async def open_menu(update: Update, context, me):
    await update.message.reply_text("💧 Вода — розділ у розробці (Етап 2).")
