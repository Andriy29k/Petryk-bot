"""Duty periods (10:00 → 10:00) with reminders."""
from telegram import Update

from common import BTN_DUTY, router


@router.button(BTN_DUTY)
async def open_menu(update: Update, context, me):
    await update.message.reply_text("🗓 Чергування — розділ у розробці (Етап 4).")
