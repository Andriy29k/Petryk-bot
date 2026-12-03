"""Personal assistant Telegram bot: meter readings (more modules later)."""
import logging
import os
from datetime import time
from functools import wraps
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from db import DB


def load_env(path=".env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
TOKEN = os.environ["BOT_TOKEN"]
ALLOWED = {int(x) for x in os.environ.get("ALLOWED_IDS", "").split(",") if x.strip()}
TZ = ZoneInfo(os.environ.get("TZ", "Europe/Kyiv"))
REMIND_DAY = int(os.environ.get("REMIND_DAY", "1"))
REMIND_HOUR = int(os.environ.get("REMIND_HOUR", "10"))
db = DB(os.environ.get("DB_PATH", "assistant.db"))

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("assistant")


def fmt(x: float) -> str:
    return f"{x:,.3f}".rstrip("0").rstrip(".").replace(",", " ")


def allowed_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not user or user.id not in ALLOWED:
            log.warning("Blocked user %s", user.id if user else None)
            if update.effective_message:
                await update.effective_message.reply_text(
                    f"Немає доступу. Твій ID: {user.id if user else '?'}"
                )
            return
        return await func(update, context)

    return wrapper


def meters_keyboard(action: str):
    rows = [
        [InlineKeyboardButton(m["name"], callback_data=f"{action}:{m['id']}")]
        for m in db.meters()
    ]
    return InlineKeyboardMarkup(rows)


HELP = (
    "Я твій помічник. Поки що вмію працювати з лічильниками:\n\n"
    "/read — внести показник\n"
    "/meters — останні показники\n"
    "/history — історія по лічильнику\n"
    "/report — споживання і сума за останній період\n"
    "/undo — видалити останній показник\n"
    "/tariff <назва> <ціна> — змінити тариф\n"
    "/addmeter <назва> | <одиниця> | <тариф> — додати лічильник\n"
    "/delmeter — видалити лічильник\n"
    "/cancel — скасувати введення"
)


@allowed_only
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP)


@allowed_only
async def read_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Який лічильник?", reply_markup=meters_keyboard("read"))


@allowed_only
async def meters_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lines = []
    for m in db.meters():
        r = db.last_reading(m["id"])
        last = f"{fmt(r['value'])} {m['unit']} ({r['taken_at'][:10]})" if r else "—"
        lines.append(f"• {m['name']}: {last}  | тариф {fmt(m['tariff'])} грн")
    await update.message.reply_text("\n".join(lines) or "Лічильників немає")


@allowed_only
async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Історія якого лічильника?", reply_markup=meters_keyboard("hist"))


@allowed_only
async def undo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Видалити останній показник якого лічильника?",
                                    reply_markup=meters_keyboard("undo"))


@allowed_only
async def delmeter_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Який лічильник видалити (разом з історією)?",
                                    reply_markup=meters_keyboard("del"))


@allowed_only
async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lines, total = [], 0.0
    for m in db.meters():
        hist = db.history(m["id"], limit=1)
        if not hist or hist[0][1] is None:
            lines.append(f"• {m['name']}: замало даних (потрібно 2 показники)")
            continue
        used = hist[0][1]
        cost = used * m["tariff"]
        total += cost
        lines.append(f"• {m['name']}: {fmt(used)} {m['unit']} × {fmt(m['tariff'])} = {cost:.2f} грн")
    lines.append(f"\nРазом: {total:.2f} грн")
    await update.message.reply_text("\n".join(lines))


def find_meter(name: str):
    name = name.strip().lower()
    for m in db.meters():
        if m["name"].lower() == name:
            return m
    return None


@allowed_only
async def tariff_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text("Формат: /tariff <назва лічильника> <ціна>\nНапр.: /tariff Світло 4.32")
        return
    *name_parts, price = context.args
    m = find_meter(" ".join(name_parts))
    try:
        value = float(price.replace(",", "."))
    except ValueError:
        value = None
    if not m or value is None:
        await update.message.reply_text("Не знайшов лічильник або ціна некоректна.")
        return
    db.set_tariff(m["id"], value)
    await update.message.reply_text(f"Тариф для «{m['name']}»: {fmt(value)} грн/{m['unit']}")


@allowed_only
async def addmeter_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = [p.strip() for p in " ".join(context.args).split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        await update.message.reply_text("Формат: /addmeter Газ | м³ | 7.96")
        return
    try:
        tariff = float(parts[2].replace(",", ".")) if len(parts) > 2 and parts[2] else 0
        db.add_meter(parts[0], parts[1], tariff)
    except Exception as e:  # noqa: BLE001
        await update.message.reply_text(f"Не вдалося: {e}")
        return
    await update.message.reply_text(f"Додав лічильник «{parts[0]}»")


@allowed_only
async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("await_meter", None)
    await update.message.reply_text("Скасовано.")


@allowed_only
async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action, meter_id = q.data.split(":")
    m = db.meter(int(meter_id))
    if not m:
        await q.edit_message_text("Лічильник не знайдено.")
        return
    if action == "read":
        context.user_data["await_meter"] = m["id"]
        last = db.last_reading(m["id"])
        hint = f" (останній: {fmt(last['value'])})" if last else ""
        await q.edit_message_text(f"Введи показник «{m['name']}», {m['unit']}{hint}:")
    elif action == "hist":
        hist = db.history(m["id"])
        if not hist:
            await q.edit_message_text(f"«{m['name']}»: показників ще немає.")
            return
        lines = [f"Історія «{m['name']}»:"]
        for r, used in hist:
            diff = f"  (+{fmt(used)})" if used is not None else ""
            lines.append(f"{r['taken_at'][:10]}: {fmt(r['value'])} {m['unit']}{diff}")
        await q.edit_message_text("\n".join(lines))
    elif action == "undo":
        ok = db.undo_last(m["id"])
        await q.edit_message_text("Видалив останній показник." if ok else "Нема що видаляти.")
    elif action == "del":
        db.delete_meter(m["id"])
        await q.edit_message_text(f"Лічильник «{m['name']}» видалено.")


@allowed_only
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    meter_id = context.user_data.get("await_meter")
    if not meter_id:
        await update.message.reply_text("Не зрозумів. /help — список команд.")
        return
    try:
        value = float(update.message.text.strip().replace(",", ".").replace(" ", ""))
    except ValueError:
        await update.message.reply_text("Потрібне число, напр. 12345.6. Або /cancel")
        return
    m = db.meter(meter_id)
    last = db.last_reading(meter_id)
    if last and value < last["value"]:
        await update.message.reply_text(
            f"Показник менший за попередній ({fmt(last['value'])}). Перевір і введи ще раз або /cancel"
        )
        return
    db.add_reading(meter_id, value)
    context.user_data.pop("await_meter", None)
    msg = f"Записав «{m['name']}»: {fmt(value)} {m['unit']}"
    if last:
        used = value - last["value"]
        msg += f"\nСпожито з {last['taken_at'][:10]}: {fmt(used)} {m['unit']}"
        if m["tariff"]:
            msg += f" ≈ {used * m['tariff']:.2f} грн"
    await update.message.reply_text(msg, reply_markup=meters_keyboard("read"))


async def monthly_reminder(context: ContextTypes.DEFAULT_TYPE):
    from datetime import datetime

    if datetime.now(TZ).day != REMIND_DAY:
        return
    for uid in ALLOWED:
        await context.bot.send_message(
            uid, "Час передати показники лічильників 📟", reply_markup=meters_keyboard("read")
        )


def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("read", read_cmd))
    app.add_handler(CommandHandler("meters", meters_cmd))
    app.add_handler(CommandHandler("history", history_cmd))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("undo", undo_cmd))
    app.add_handler(CommandHandler("tariff", tariff_cmd))
    app.add_handler(CommandHandler("addmeter", addmeter_cmd))
    app.add_handler(CommandHandler("delmeter", delmeter_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.job_queue.run_daily(monthly_reminder, time(hour=REMIND_HOUR, tzinfo=TZ))
    log.info("Bot started, allowed users: %s", ALLOWED)
    app.run_polling()


if __name__ == "__main__":
    main()
