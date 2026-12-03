"""Personal assistant Telegram bot: entry point, main menu and dispatching.

Sections (electric, water, shopping, duty, todo, weather, birthdays, access, maintenance) register their buttons, input states
and callbacks in `common.router`; this module routes updates to them.
"""
from datetime import time

from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import access
import birthdays
import duty
import electric  # noqa: F401  (registers handlers)
import maintenance
import metering
import shopping  # noqa: F401
import todo
import water  # noqa: F401
import weather
from common import (
    BACKUP_HOUR,
    BTN_BACK,
    MAIN_MENU,
    REMIND_HOUR,
    TOKEN,
    TZ,
    clear_state,
    current_section,
    enter_section,
    get_state,
    log,
    router,
)

NO_ACCESS = (
    "Немає доступу. Адміна повідомлено, тебе можуть додати. "
    "Або попроси в когось із учасників запрошення. Твій ID: {}"
)
HELP = (
    "Я твій помічник. Обирай розділ кнопками внизу.\n\n"
    "/menu — головне меню\n"
    "/cancel — скасувати введення"
)


async def deny(update: Update, context):
    user = update.effective_user
    log.warning("Blocked user %s", user.id if user else None)
    await access.knock(update, context)
    if update.callback_query:
        await update.callback_query.answer("Немає доступу", show_alert=True)
    elif update.effective_message:
        await update.effective_message.reply_text(NO_ACCESS.format(user.id if user else "?"))


async def show_main_menu(update: Update, text: str = "Головне меню"):
    await update.effective_message.reply_text(text, reply_markup=MAIN_MENU)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    me = access.get_member(update.effective_user)
    if me is None and context.args:
        me = await access.join(update, context, context.args[0])
        if me is None:
            await update.message.reply_text("Запрошення недійсне або вже використане.")
            return
    if me is None:
        await deny(update, context)
        return
    enter_section(context, None)
    await show_main_menu(update, f"Привіт, {me['name']}! {HELP}")


async def menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not access.get_member(update.effective_user):
        return await deny(update, context)
    enter_section(context, None)
    await show_main_menu(update)


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not access.get_member(update.effective_user):
        return await deny(update, context)
    enter_section(context, None)
    await show_main_menu(update, "Скасовано.")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    me = access.get_member(update.effective_user)
    if not me:
        return await deny(update, context)
    text = update.message.text.strip()
    if text == BTN_BACK:
        enter_section(context, None)
        return await show_main_menu(update)
    button = router.find_button(current_section(context), text)
    if button:  # menu buttons always win over a pending input
        clear_state(context)
        return await button(update, context, me)
    state = get_state(context)
    if state and state["name"] in router.states:
        return await router.states[state["name"]](update, context, me, state)
    section_text = router.section_texts.get(current_section(context))
    if section_text:
        return await section_text(update, context, me)
    await show_main_menu(update, "Не зрозумів. Обери розділ кнопками нижче.")


async def on_location(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A shared location: only meaningful while the weather place is being chosen."""
    me = access.get_member(update.effective_user)
    if not me:
        return await deny(update, context)
    state = get_state(context)
    if state and state["name"] == "wx_city":
        return await router.states["wx_city"](update, context, me, state)
    await show_main_menu(update, "Не зрозумів. Обери розділ кнопками нижче.")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    me = access.get_member(update.effective_user)
    if not me:
        return await deny(update, context)
    await q.answer()
    prefix, *args = (q.data or "").split(":")
    handler = router.callbacks.get(prefix)
    if handler:
        await handler(update, context, me, args)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text("Сталася помилка 😕 Спробуй ще раз або /cancel")


def build_app() -> Application:
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], start_cmd))
    app.add_handler(CommandHandler("menu", menu_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.LOCATION, on_location))
    app.add_error_handler(on_error)
    app.job_queue.run_repeating(duty.tick, interval=60, first=10)
    app.job_queue.run_repeating(todo.tick, interval=60, first=15)
    app.job_queue.run_repeating(weather.tick, interval=60, first=20)
    app.job_queue.run_repeating(birthdays.tick, interval=60, first=25)
    app.job_queue.run_repeating(maintenance.health_tick, interval=600, first=60)
    app.job_queue.run_daily(maintenance.daily_backup, time(hour=BACKUP_HOUR, tzinfo=TZ))
    app.job_queue.run_daily(metering.monthly_reminder, time(hour=REMIND_HOUR, tzinfo=TZ))
    return app


def main():
    if not TOKEN:
        raise SystemExit("BOT_TOKEN не задано в .env")
    log.info("Bot started")
    build_app().run_polling()


if __name__ == "__main__":
    main()
