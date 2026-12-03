"""Admin tools: daily database backup sent to Telegram, phone health and alerts.

Backups: `daily_backup` (JobQueue, BACKUP_HOUR) copies the live DB with the SQLite backup API,
gzips it to BACKUP_DIR/assistant-YYYY-MM-DD.db.gz (keeps BACKUP_KEEP newest) and sends it to
the admin. If sending fails the file stays on the phone.

Health: `health_tick` (every 10 min) tells the admin once when the battery overheats or storage
runs low, and again only after it went back to normal. Battery data comes from Termux:API
(`termux-battery-status`); on a PC it is simply missing.

Callbacks (prefix "sys", admin only): sys:backup — back up now and send; sys:status — phone status.
"""
import asyncio
import glob
import gzip
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime

from telegram import Update

from common import BACKUP_DIR, BASE_DIR, LOG_PATH, OWNER_ID, db, log, notify, now, router

BACKUP_KEEP = 7
TEMP_LIMIT = 45.0  # °C, battery
DISK_LIMIT = 500 * 1024 * 1024  # bytes free
STARTED = time.time()
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
EXC_RE = re.compile(r"^[A-Za-z_][\w.]*(: .*)?$")  # "ValueError: …", "telegram.error.NetworkError: …"


# --- formatting ---
def fmt_size(n: float) -> str:
    for unit in ("Б", "КБ", "МБ"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} ГБ"


def fmt_duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days} д {hours} год"
    if hours:
        return f"{hours} год {minutes} хв"
    return f"{minutes} хв"


# --- backup ---
def make_backup(current: datetime, directory: str | None = None) -> str:
    """Consistent copy of the live DB, gzipped; old backups beyond BACKUP_KEEP are removed."""
    directory = directory or BACKUP_DIR
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"assistant-{current:%Y-%m-%d}.db.gz")
    fd, tmp = tempfile.mkstemp(suffix=".db", dir=directory)
    os.close(fd)
    try:
        dst = sqlite3.connect(tmp)
        db.conn.backup(dst)
        dst.close()
        with open(tmp, "rb") as src, gzip.open(path, "wb") as out:
            shutil.copyfileobj(src, out)
    finally:
        os.remove(tmp)
    for old in backups(directory)[:-BACKUP_KEEP]:
        os.remove(old)
    return path


def backups(directory: str | None = None) -> list[str]:
    """Backup files, oldest first (names sort by date)."""
    return sorted(glob.glob(os.path.join(directory or BACKUP_DIR, "assistant-*.db.gz")))


async def send_backup(bot, chat_id: int, path: str, current: datetime):
    with open(path, "rb") as f:
        await bot.send_document(
            chat_id, f, filename=os.path.basename(path),
            caption=f"💾 Бекап бази {current:%d.%m %H:%M} · {fmt_size(os.path.getsize(path))}",
        )


async def daily_backup(context):
    current = now()
    path = make_backup(current)
    log.info("Backup saved: %s", path)
    if OWNER_ID:
        try:
            await send_backup(context.bot, OWNER_ID, path, current)
        except Exception as e:  # noqa: BLE001 — the file stays on the phone
            log.warning("Can't send backup: %s", e)


# --- phone state ---
async def battery() -> dict | None:
    """termux-battery-status as a dict, or None (no Termux:API, hung, bad output)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "termux-battery-status", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except (FileNotFoundError, NotImplementedError, OSError):
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
    except asyncio.TimeoutError:
        proc.kill()
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def disk() -> tuple[int, int]:
    """(free, total) bytes on the bot's storage."""
    usage = shutil.disk_usage(BASE_DIR)
    return usage.free, usage.total


def read_proc(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def memory() -> tuple[int, int] | None:
    """(available, total) bytes from /proc/meminfo."""
    text = read_proc("/proc/meminfo")
    if not text:
        return None
    values = dict(re.findall(r"^(\w+):\s+(\d+) kB", text, re.M))
    if "MemAvailable" not in values or "MemTotal" not in values:
        return None
    return int(values["MemAvailable"]) * 1024, int(values["MemTotal"]) * 1024


def system_uptime() -> float | None:
    text = read_proc("/proc/uptime")
    return float(text.split()[0]) if text else None


def db_size() -> int:
    page_count = db.conn.execute("PRAGMA page_count").fetchone()[0]
    page_size = db.conn.execute("PRAGMA page_size").fetchone()[0]
    return page_count * page_size


def log_summary(path: str, day: str, limit: int = 3) -> tuple[int, list[tuple[str, str]]]:
    """(bot starts on `day` YYYY-MM-DD, last `limit` errors as (timestamp, summary)).

    The summary of an error with a traceback is its last line ("ValueError: …").
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return 0, []
    starts = sum(1 for line in lines if line.startswith(day) and "Bot started" in line)
    errors = []
    for i, line in enumerate(lines):
        if not TS_RE.match(line) or " ERROR " not in line:
            continue
        summary = line.split(": ", 1)[-1]
        last = None
        for nxt in lines[i + 1:]:
            if TS_RE.match(nxt):
                break
            if EXC_RE.match(nxt):
                last = nxt.strip()
        if last:
            summary = last
        errors.append((line[:16], summary[:200]))
    return starts, errors[-limit:]


def battery_line(b: dict | None) -> str:
    if not b:
        return "🔋 Батарея: немає даних (Termux:API не відповів)"
    plugged = b.get("plugged", "UNPLUGGED") != "UNPLUGGED"
    if b.get("status") == "FULL":
        state = "заряджена"
    elif plugged:
        state = "заряджається"
    else:
        state = "⚠️ не на зарядці"
    return f"🔋 {b.get('percentage', '?')}%, {state}, {b.get('temperature', '?')} °C, стан {b.get('health', '?')}"


async def status_text(current: datetime) -> str:
    lines = ["📱 Стан телефона", battery_line(await battery())]
    free, total = disk()
    files = backups()
    backup_info = f"бекапів: {len(files)}"
    if files:
        mtime = datetime.fromtimestamp(os.path.getmtime(files[-1]))
        backup_info += f" (останній {mtime:%d.%m %H:%M})"
    lines.append(f"💾 Вільно {fmt_size(free)} з {fmt_size(total)} · база {fmt_size(db_size())} · {backup_info}")
    mem = memory()
    if mem:
        lines.append(f"🧠 RAM вільно {fmt_size(mem[0])} з {fmt_size(mem[1])}")
    starts, errors = log_summary(LOG_PATH, current.date().isoformat())
    uptime = f"⏱ Бот працює {fmt_duration(time.time() - STARTED)} (запусків сьогодні: {starts})"
    sys_up = system_uptime()
    if sys_up is not None:
        uptime += f" · телефон {fmt_duration(sys_up)}"
    lines.append(uptime)
    if errors:
        lines.append("⚠️ Останні помилки:")
        for ts, summary in errors:
            lines.append(f"• {datetime.fromisoformat(ts):%d.%m %H:%M} {summary}")
    else:
        lines.append("✅ Помилок у лозі немає")
    return "\n".join(lines)


# --- alerts ---
active_alerts: set[str] = set()


async def check_health() -> list[str]:
    """Problems that just appeared; a problem is reported again only after it went away."""
    problems = {}
    b = await battery()
    if b and float(b.get("temperature", 0)) >= TEMP_LIMIT:
        problems["temp"] = f"🌡 Батарея нагрілась до {b['temperature']} °C"
    free, _ = disk()
    if free < DISK_LIMIT:
        problems["disk"] = f"💾 Мало місця: вільно {fmt_size(free)}"
    new = [text for key, text in problems.items() if key not in active_alerts]
    active_alerts.clear()
    active_alerts.update(problems)
    return new


async def health_tick(context):
    new = await check_health()
    if new and OWNER_ID:
        await notify(context.bot, [OWNER_ID], "⚠️ Телефон з ботом:\n" + "\n".join(new))


# --- admin buttons ---
@router.callback("sys")
async def on_callback(update: Update, context, me, args):
    if not me["is_admin"] or not args:
        return
    q = update.callback_query
    current = now()
    if args[0] == "status":
        await q.message.reply_text(await status_text(current))
    elif args[0] == "backup":
        path = make_backup(current)
        await send_backup(context.bot, me["tg_id"], path, current)
