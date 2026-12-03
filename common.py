"""Shared config, helpers, keyboards, input state and routing."""
import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import ReplyKeyboardMarkup

from db import DB

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env(path=os.path.join(BASE_DIR, ".env")):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
# Joined to the owner's household automatically on first contact (no invite needed)
MEMBER_IDS = {int(x) for x in os.environ.get("MEMBER_IDS", "").split(",") if x.strip()}
TZ = ZoneInfo(os.environ.get("TZ", "Europe/Kyiv"))
REMIND_DAY = int(os.environ.get("REMIND_DAY", "1"))
REMIND_HOUR = int(os.environ.get("REMIND_HOUR", "10"))
db = DB(os.environ.get("DB_PATH", "assistant.db"))

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)  # "Running job tick" every minute
log = logging.getLogger("assistant")


# --- helpers ---
def now() -> datetime:
    """Current local time (bot timezone) as a naive datetime; the DB stores local ISO strings."""
    return datetime.now(TZ).replace(tzinfo=None)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def fmt(x: float) -> str:
    return f"{x:,.3f}".rstrip("0").rstrip(".").replace(",", " ")


def parse_number(text: str) -> float | None:
    try:
        return float(text.strip().replace(" ", "").replace(",", "."))
    except ValueError:
        return None


async def notify(bot, tg_ids, text: str, reply_markup=None):
    """Send a message to several users; one failing (e.g. blocked the bot) doesn't stop the rest."""
    for tg_id in tg_ids:
        try:
            await bot.send_message(tg_id, text, reply_markup=reply_markup)
        except Exception as e:  # noqa: BLE001
            log.warning("Can't notify %s: %s", tg_id, e)


# --- keyboards ---
BTN_ELECTRIC = "⚡ Електроенергія"
BTN_WATER = "💧 Вода"
BTN_SHOPPING = "🛒 Покупки"
BTN_DUTY = "🗓 Чергування"
BTN_HOME = "👥 Дім"
BTN_BACK = "⬅️ Назад"


def keyboard(rows) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)


MAIN_MENU = keyboard([[BTN_ELECTRIC, BTN_WATER], [BTN_SHOPPING, BTN_DUTY], [BTN_HOME]])


# --- input state: what the next text message from the user means ---
def set_state(context, name: str, **data):
    context.user_data["state"] = {"name": name, **data}


def get_state(context) -> dict | None:
    return context.user_data.get("state")


def clear_state(context):
    context.user_data.pop("state", None)


# --- current section: decides which section's submenu buttons are active ---
def enter_section(context, name: str | None):
    clear_state(context)
    if name:
        context.user_data["section"] = name
    else:
        context.user_data.pop("section", None)


def current_section(context) -> str | None:
    return context.user_data.get("section")


# --- routing ---
class Router:
    """Section modules register their handlers here; bot.py dispatches to them.

    Every handler receives (update, context, me) where `me` is the users row, plus:
      text button  -> nothing else
      state        -> state dict
      callback     -> list of args after the prefix (callback_data "prefix:a:b")

    Buttons are keyed by (section, label): section=None means a global (main menu) button,
    otherwise the button only works while the user is inside that section.
    """

    def __init__(self):
        self.buttons = {}
        self.states = {}
        self.callbacks = {}
        self.section_texts = {}

    def section_text(self, section: str):
        """Handler for free text inside a section when no input state is pending."""

        def deco(func):
            self.section_texts[section] = func
            return func

        return deco

    def button(self, label: str, section: str | None = None):
        def deco(func):
            self.buttons[(section, label)] = func
            return func

        return deco

    def find_button(self, section: str | None, label: str):
        return self.buttons.get((section, label)) or self.buttons.get((None, label))

    def state(self, name: str):
        def deco(func):
            self.states[name] = func
            return func

        return deco

    def callback(self, prefix: str):
        def deco(func):
            self.callbacks[prefix] = func
            return func

        return deco


router = Router()
