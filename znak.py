"""
DaVinci-style Telegram Bot
Anonymous Chat Roulette + Dating (Знакомства) + Admin Panel
"""

import asyncio
import functools
import logging
import os
import sys
import sqlite3
# Фикс кодировки для Windows — предотвращает краш при выводе кириллицы
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
from datetime import datetime
from typing import Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, or_f
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    KeyboardButton,
)

# ─── CONFIG ──────────────────────────────────────────────────────────────────

BOT_TOKEN = os.getenv("BOT_TOKEN", "8705004145:AAFTlv_QAGZqe62C6I6G0gB3ZuRN-9Ns4Tg")
_raw_admin_ids = os.getenv("ADMIN_IDS", "8445598571")
ADMIN_IDS = []
for x in _raw_admin_ids.split(","):
    x = x.strip()
    if x:
        try:
            ADMIN_IDS.append(int(x))
        except ValueError:
            pass
if not ADMIN_IDS:
    ADMIN_IDS = [8445598571]

# ─── LOGGING ─────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

# ─── DATABASE ────────────────────────────────────────────────────────────────

DB_PATH = "davinci.db"


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def db_init():
    conn = db_connect()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id       INTEGER PRIMARY KEY,
            username      TEXT,
            first_name    TEXT,
            is_banned     INTEGER DEFAULT 0,
            joined_at     TEXT DEFAULT (datetime('now')),
            last_seen     TEXT DEFAULT (datetime('now')),
            messages_sent INTEGER DEFAULT 0,
            chats_count   INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS profiles (
            user_id     INTEGER PRIMARY KEY,
            name        TEXT,
            age         INTEGER,
            gender      TEXT,
            looking_for TEXT,
            city        TEXT,
            about       TEXT,
            photo_id    TEXT,
            is_active   INTEGER DEFAULT 1,
            created_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS profile_likes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user   INTEGER NOT NULL,
            to_user     INTEGER NOT NULL,
            is_match    INTEGER DEFAULT 0,
            created_at  TEXT DEFAULT (datetime('now')),
            UNIQUE(from_user, to_user)
        );

        CREATE TABLE IF NOT EXISTS chat_pairs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user1_id    INTEGER NOT NULL,
            user2_id    INTEGER NOT NULL,
            started_at  TEXT DEFAULT (datetime('now')),
            ended_at    TEXT,
            is_active   INTEGER DEFAULT 1,
            chat_type   TEXT DEFAULT 'roulette'
        );

        CREATE TABLE IF NOT EXISTS messages_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user   INTEGER NOT NULL,
            to_user     INTEGER NOT NULL,
            pair_id     INTEGER NOT NULL,
            sent_at     TEXT DEFAULT (datetime('now')),
            msg_type    TEXT DEFAULT 'text'
        );

        CREATE TABLE IF NOT EXISTS broadcasts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id    INTEGER NOT NULL,
            text        TEXT NOT NULL,
            sent_at     TEXT DEFAULT (datetime('now')),
            sent_count  INTEGER DEFAULT 0,
            fail_count  INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS search_queue (
            user_id     INTEGER PRIMARY KEY,
            joined_at   TEXT DEFAULT (datetime('now'))
        );
    """)
    # Миграция: добавить chat_type в chat_pairs если таблица создана давно
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(chat_pairs)").fetchall()]
        if "chat_type" not in cols:
            conn.execute("ALTER TABLE chat_pairs ADD COLUMN chat_type TEXT DEFAULT 'roulette'")
            conn.commit()
    except Exception as e:
        logger.warning(f"Migration chat_type: {e}")
    conn.close()


# ─── DB HELPERS: USERS ───────────────────────────────────────────────────────

def user_register(user_id: int, username: str, first_name: str):
    conn = db_connect()
    conn.execute("""
        INSERT INTO users (user_id, username, first_name)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username   = excluded.username,
            first_name = excluded.first_name,
            last_seen  = datetime('now')
    """, (user_id, username or "", first_name or ""))
    conn.commit()
    conn.close()


def user_get(user_id: int) -> Optional[sqlite3.Row]:
    conn = db_connect()
    row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row


def user_is_banned(user_id: int) -> bool:
    row = user_get(user_id)
    return bool(row and row["is_banned"])


def user_ban(user_id: int, ban: bool = True):
    conn = db_connect()
    conn.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (int(ban), user_id))
    conn.commit()
    conn.close()


def user_update_last_seen(user_id: int):
    conn = db_connect()
    conn.execute("UPDATE users SET last_seen = datetime('now') WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


# ─── DB HELPERS: PROFILES ────────────────────────────────────────────────────

def profile_get(user_id: int) -> Optional[sqlite3.Row]:
    conn = db_connect()
    row = conn.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row


def profile_save(user_id: int, **fields):
    conn = db_connect()
    existing = conn.execute("SELECT user_id FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    if existing:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE profiles SET {sets} WHERE user_id = ?", (*fields.values(), user_id))
    else:
        cols = ", ".join(fields.keys())
        placeholders = ", ".join("?" * len(fields))
        conn.execute(
            f"INSERT INTO profiles (user_id, {cols}) VALUES (?, {placeholders})",
            (user_id, *fields.values())
        )
    conn.commit()
    conn.close()


def profile_delete(user_id: int):
    conn = db_connect()
    conn.execute("UPDATE profiles SET is_active = 0 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def profiles_browse(viewer_id: int, gender_filter: str = "any", limit: int = 1, city_filter: Optional[str] = None, age_filter: Optional[int] = None) -> list:
    conn = db_connect()
    already_seen = conn.execute(
        "SELECT to_user FROM profile_likes WHERE from_user = ?", (viewer_id,)
    ).fetchall()
    seen_ids = [r["to_user"] for r in already_seen] + [viewer_id]
    placeholders = ",".join("?" * len(seen_ids))

    city_cond = ""
    city_arg = None
    if city_filter and str(city_filter).strip():
        city_cond = " AND LOWER(TRIM(IFNULL(city, ''))) = LOWER(TRIM(?))"
        city_arg = city_filter.strip()

    age_cond = ""
    age_args = None
    if age_filter is not None and age_filter >= 0:
        age_min = max(6, age_filter - 2)
        age_max = min(99, age_filter + 2)
        age_cond = " AND age IS NOT NULL AND age >= ? AND age <= ?"
        age_args = (age_min, age_max)

    base_where = f"user_id NOT IN ({placeholders}) AND is_active = 1"
    if gender_filter != "any":
        base_where += " AND gender = ?"
    base_where += city_cond
    base_where += age_cond

    params = list(seen_ids)
    if gender_filter != "any":
        params.append(gender_filter)
    if city_arg is not None:
        params.append(city_arg)
    if age_args:
        params.extend(age_args)
    params.append(limit)

    rows = conn.execute(
        f"SELECT * FROM profiles WHERE {base_where} ORDER BY RANDOM() LIMIT ?",
        tuple(params)
    ).fetchall()
    conn.close()
    return rows


def like_add(from_user: int, to_user: int) -> bool:
    conn = db_connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO profile_likes (from_user, to_user) VALUES (?, ?)",
            (from_user, to_user)
        )
        conn.commit()
    except Exception:
        pass
    mutual = conn.execute(
        "SELECT id FROM profile_likes WHERE from_user = ? AND to_user = ?",
        (to_user, from_user)
    ).fetchone()
    if mutual:
        conn.execute(
            "UPDATE profile_likes SET is_match = 1 WHERE "
            "(from_user = ? AND to_user = ?) OR (from_user = ? AND to_user = ?)",
            (from_user, to_user, to_user, from_user)
        )
        conn.commit()
    conn.close()
    return bool(mutual)


def skip_add(from_user: int, to_user: int):
    conn = db_connect()
    conn.execute(
        "INSERT OR IGNORE INTO profile_likes (from_user, to_user) VALUES (?, ?)",
        (from_user, to_user)
    )
    conn.commit()
    conn.close()


def likes_received(user_id: int) -> int:
    conn = db_connect()
    count = conn.execute(
        "SELECT COUNT(*) FROM profile_likes WHERE to_user = ? AND is_match = 0",
        (user_id,)
    ).fetchone()[0]
    conn.close()
    return count


def matches_list(user_id: int) -> list:
    conn = db_connect()
    rows = conn.execute("""
        SELECT p.* FROM profiles p
        JOIN profile_likes l ON p.user_id = l.from_user
        WHERE l.to_user = ? AND l.is_match = 1 AND p.is_active = 1
    """, (user_id,)).fetchall()
    conn.close()
    return rows


# ─── DB HELPERS: CHAT ────────────────────────────────────────────────────────

def queue_add(user_id: int):
    conn = db_connect()
    conn.execute("INSERT OR IGNORE INTO search_queue (user_id) VALUES (?)", (user_id,))
    conn.commit()
    conn.close()


def queue_remove(user_id: int):
    conn = db_connect()
    conn.execute("DELETE FROM search_queue WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def queue_find_partner(user_id: int) -> Optional[int]:
    conn = db_connect()
    rows = conn.execute(
        "SELECT user_id FROM search_queue WHERE user_id != ? ORDER BY joined_at",
        (user_id,)
    ).fetchall()
    conn.close()
    for row in rows:
        pid = row["user_id"]
        if not user_is_banned(pid):
            return pid
    return None


def pair_create(user1: int, user2: int, chat_type: str = "roulette") -> int:
    conn = db_connect()
    cursor = conn.execute(
        "INSERT INTO chat_pairs (user1_id, user2_id, chat_type) VALUES (?, ?, ?)",
        (user1, user2, chat_type)
    )
    pair_id = cursor.lastrowid
    conn.execute(
        "UPDATE users SET chats_count = chats_count + 1 WHERE user_id IN (?, ?)",
        (user1, user2)
    )
    conn.commit()
    conn.close()
    return pair_id


def pair_get_active(user_id: int) -> Optional[sqlite3.Row]:
    conn = db_connect()
    row = conn.execute(
        "SELECT * FROM chat_pairs WHERE is_active = 1 AND (user1_id = ? OR user2_id = ?)",
        (user_id, user_id)
    ).fetchone()
    conn.close()
    return row


def pair_end(pair_id: int):
    conn = db_connect()
    conn.execute(
        "UPDATE chat_pairs SET is_active = 0, ended_at = datetime('now') WHERE id = ?",
        (pair_id,)
    )
    conn.commit()
    conn.close()


def get_partner(user_id: int) -> Optional[int]:
    pair = pair_get_active(user_id)
    if not pair:
        return None
    return pair["user2_id"] if pair["user1_id"] == user_id else pair["user1_id"]


def log_message(from_user: int, to_user: int, pair_id: int, msg_type: str = "text"):
    conn = db_connect()
    conn.execute(
        "INSERT INTO messages_log (from_user, to_user, pair_id, msg_type) VALUES (?, ?, ?, ?)",
        (from_user, to_user, pair_id, msg_type)
    )
    conn.execute(
        "UPDATE users SET messages_sent = messages_sent + 1 WHERE user_id = ?",
        (from_user,)
    )
    conn.commit()
    conn.close()


# ─── DB HELPERS: STATS ───────────────────────────────────────────────────────

def stats_get() -> dict:
    conn = db_connect()
    today = datetime.now().strftime("%Y-%m-%d")
    data = {
        "total_users":    conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "banned_users":   conn.execute("SELECT COUNT(*) FROM users WHERE is_banned=1").fetchone()[0],
        "active_chats":   conn.execute("SELECT COUNT(*) FROM chat_pairs WHERE is_active=1").fetchone()[0],
        "total_chats":    conn.execute("SELECT COUNT(*) FROM chat_pairs").fetchone()[0],
        "total_messages": conn.execute("SELECT COUNT(*) FROM messages_log").fetchone()[0],
        "in_queue":       conn.execute("SELECT COUNT(*) FROM search_queue").fetchone()[0],
        "new_today":      conn.execute(
            "SELECT COUNT(*) FROM users WHERE joined_at LIKE ?", (f"{today}%",)
        ).fetchone()[0],
        "total_profiles": conn.execute("SELECT COUNT(*) FROM profiles WHERE is_active=1").fetchone()[0],
        "total_matches":  conn.execute(
            "SELECT COUNT(DISTINCT from_user) FROM profile_likes WHERE is_match=1"
        ).fetchone()[0],
        "total_likes":    conn.execute("SELECT COUNT(*) FROM profile_likes").fetchone()[0],
    }
    conn.close()
    return data


def get_all_user_ids() -> list:
    conn = db_connect()
    rows = conn.execute("SELECT user_id FROM users WHERE is_banned=0").fetchall()
    conn.close()
    return [r["user_id"] for r in rows]


# ─── STATES ──────────────────────────────────────────────────────────────────

class UserState(StatesGroup):
    idle = State()
    searching = State()
    chatting = State()
    dating_browse = State()


class ProfileSetup(StatesGroup):
    name = State()
    age = State()
    gender = State()
    looking_for = State()
    city = State()
    about = State()
    photo = State()


class AdminState(StatesGroup):
    broadcast_input = State()
    ban_input = State()
    unban_input = State()


# ─── KEYBOARDS ───────────────────────────────────────────────────────────────

def kb_main() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🎲 Рулетка"), KeyboardButton(text="💘 Знакомства")],
            [KeyboardButton(text="👤 Моя анкета"), KeyboardButton(text="💌 Мэтчи")],
            [KeyboardButton(text="ℹ️ О боте")],
        ],
        resize_keyboard=True,
    )


def kb_chatting() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⏭ Следующий"), KeyboardButton(text="🚪 Выйти из чата")],
        ],
        resize_keyboard=True,
    )


def kb_searching() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Отменить поиск")]],
        resize_keyboard=True,
    )


def kb_dating_browse() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="❤️ Нравится"), KeyboardButton(text="👎 Пропустить")],
            [KeyboardButton(text="🚪 Выйти из знакомств")],
        ],
        resize_keyboard=True,
    )


def kb_gender() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👨 Мужчина", callback_data="gender_male"),
         InlineKeyboardButton(text="👩 Женщина", callback_data="gender_female")],
        [InlineKeyboardButton(text="🌈 Другое", callback_data="gender_other")],
    ])


def kb_looking_for() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👨 Мужчин", callback_data="lf_male"),
         InlineKeyboardButton(text="👩 Женщин", callback_data="lf_female")],
        [InlineKeyboardButton(text="👥 Всех", callback_data="lf_any")],
    ])


def kb_profile_actions() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Редактировать", callback_data="profile_edit"),
         InlineKeyboardButton(text="🗑 Удалить", callback_data="profile_delete")],
        [InlineKeyboardButton(text="👁 Вкл/Выкл анкету", callback_data="profile_toggle")],
    ])


def kb_admin() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
        [InlineKeyboardButton(text="📢 Рассылка", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🚫 Забанить", callback_data="admin_ban"),
         InlineKeyboardButton(text="✅ Разбанить", callback_data="admin_unban")],
        [InlineKeyboardButton(text="💘 Стата знакомств", callback_data="admin_dating_stats")],
        [InlineKeyboardButton(text="👥 Активные чаты", callback_data="admin_active_chats")],
        [InlineKeyboardButton(text="📋 История рассылок", callback_data="admin_broadcasts_list")],
    ])


def kb_match_chat(partner_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Написать", callback_data=f"match_chat_{partner_id}")],
    ])


# ─── HELPERS ─────────────────────────────────────────────────────────────────

async def run_db(func, *args, **kwargs):
    """Выполняет синхронную DB-функцию в потоке — не блокирует event loop."""
    if kwargs:
        fn = functools.partial(func, *args, **kwargs)
        return await asyncio.to_thread(fn)
    return await asyncio.to_thread(func, *args)


GENDER_MAP = {"male": "👨 Мужчина", "female": "👩 Женщина", "other": "🌈 Другое"}
LF_MAP = {"male": "👨 Мужчин", "female": "👩 Женщин", "any": "👥 Всех"}


def profile_text(profile: sqlite3.Row, likes_count: Optional[int] = None) -> str:
    gender_val = profile["gender"] or ""
    lf_val = profile["looking_for"] or ""
    name = profile["name"] or "?"
    age = profile["age"] if profile["age"] is not None else "?"
    lines = [
        f"👤 <b>{name}</b>, {age} лет",
        f"🏙 {profile['city']}" if profile["city"] else "",
        f"⚧ {GENDER_MAP.get(gender_val, gender_val or '—')}",
        f"🔍 Ищет: {LF_MAP.get(lf_val, lf_val or '—')}",
        f"\n📝 {profile['about']}" if profile["about"] else "",
    ]
    if likes_count is not None:
        lines.append(f"\n❤️ Тебя лайкнули: <b>{likes_count}</b> раз")
    return "\n".join(l for l in lines if l)


async def send_profile_card(bot: Bot, to_user: int, profile: sqlite3.Row, reply_markup=None):
    text = profile_text(profile)
    try:
        if profile["photo_id"]:
            await bot.send_photo(
                to_user, profile["photo_id"],
                caption=text, parse_mode=ParseMode.HTML, reply_markup=reply_markup,
            )
        else:
            await bot.send_message(
                to_user, text, parse_mode=ParseMode.HTML, reply_markup=reply_markup,
            )
    except Exception as e:
        logger.warning(f"send_profile_card error: {e}")


async def disconnect_user(user_id: int, bot: Bot, find_next: bool = False):
    pair = await run_db(pair_get_active, user_id)
    if pair:
        partner_id = await run_db(get_partner, user_id)
        await run_db(pair_end, pair["id"])
        if partner_id:
            try:
                msg = "😔 Собеседник покинул чат.\n"
                msg += "🔍 Ищем нового..." if find_next else "Нажми <b>🎲 Рулетка</b> чтобы найти нового."
                await bot.send_message(
                    partner_id, msg, parse_mode=ParseMode.HTML,
                    reply_markup=kb_searching() if find_next else kb_main(),
                )
                if find_next:
                    await run_db(queue_add, partner_id)
            except Exception:
                pass
    await run_db(queue_remove, user_id)


# ─── ROUTER ──────────────────────────────────────────────────────────────────

router = Router()
_dp: Optional[Dispatcher] = None  # для доступа к storage из хендлеров


# ─── /START ──────────────────────────────────────────────────────────────────

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    user = message.from_user
    await run_db(user_register, user.id, user.username, user.first_name)
    if await run_db(user_is_banned, user.id):
        await message.answer("⛔️ Вы заблокированы.")
        return
    await state.set_state(UserState.idle)
    await message.answer(
        "👋 Добро пожаловать!\n\n"
        "<b>🎲 Рулетка</b> — анонимный чат со случайным собеседником\n"
        "<b>💘 Знакомства</b> — создай анкету, лайкай, находи мэтчи\n\n"
        "Всё полностью анонимно.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_main(),
    )


# ─── /ADMIN ──────────────────────────────────────────────────────────────────

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    await message.answer("🛠 <b>Панель администратора</b>",
                         parse_mode=ParseMode.HTML, reply_markup=kb_admin())


# ─── ADMIN CALLBACKS ─────────────────────────────────────────────────────────

@router.callback_query(F.data == "admin_stats")
async def cb_admin_stats(call: CallbackQuery):
    if call.from_user.id not in ADMIN_IDS:
        return
    s = await run_db(stats_get)
    await call.message.answer(
        "📊 <b>Статистика бота</b>\n\n"
        f"👤 Всего пользователей: <b>{s['total_users']}</b>\n"
        f"🆕 Новых сегодня: <b>{s['new_today']}</b>\n"
        f"🚫 Заблокировано: <b>{s['banned_users']}</b>\n\n"
        f"🎲 Активных чатов: <b>{s['active_chats']}</b>\n"
        f"🔢 Всего чатов: <b>{s['total_chats']}</b>\n"
        f"📨 Сообщений всего: <b>{s['total_messages']}</b>\n"
        f"⏳ В очереди поиска: <b>{s['in_queue']}</b>\n\n"
        f"💘 Активных анкет: <b>{s['total_profiles']}</b>\n"
        f"❤️ Всего лайков: <b>{s['total_likes']}</b>\n"
        f"💑 Мэтчей: <b>{s['total_matches']}</b>",
        parse_mode=ParseMode.HTML,
    )
    await call.answer()


def _admin_top_liked():
    conn = db_connect()
    try:
        return conn.execute("""
            SELECT to_user, COUNT(*) as cnt FROM profile_likes
            GROUP BY to_user ORDER BY cnt DESC LIMIT 5
        """).fetchall()
    finally:
        conn.close()


@router.callback_query(F.data == "admin_dating_stats")
async def cb_admin_dating(call: CallbackQuery):
    if call.from_user.id not in ADMIN_IDS:
        return
    top_liked = await run_db(_admin_top_liked)
    lines = ["💘 <b>Топ анкет по лайкам:</b>\n"]
    for i, r in enumerate(top_liked, 1):
        prof = await run_db(profile_get, r["to_user"])
        name = prof["name"] if prof else f"ID:{r['to_user']}"
        lines.append(f"{i}. {name} — ❤️ {r['cnt']}")
    await call.message.answer("\n".join(lines) if len(lines) > 1 else "Лайков пока нет.",
                               parse_mode=ParseMode.HTML)
    await call.answer()


@router.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.broadcast_input)
    await call.message.answer("✏️ Введите текст рассылки (HTML).\nОтправьте /cancel для отмены.")
    await call.answer()


@router.message(AdminState.broadcast_input)
async def admin_broadcast_send(message: Message, state: FSMContext, bot: Bot):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    if message.text == "/cancel":
        await state.clear()
        await message.answer("Отменено.")
        return
    text = message.text or ""
    user_ids = await run_db(get_all_user_ids)
    sent, fail = 0, 0
    status = await message.answer(f"📢 Отправка {len(user_ids)} пользователям...")
    for uid in user_ids:
        try:
            await bot.send_message(uid, text, parse_mode=ParseMode.HTML)
            sent += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await run_db(_save_broadcast, message.from_user.id, text, sent, fail)
    await state.clear()
    await status.edit_text(
        f"✅ Рассылка завершена!\n📤 Отправлено: <b>{sent}</b>\n❌ Ошибок: <b>{fail}</b>",
        parse_mode=ParseMode.HTML
    )


@router.callback_query(F.data == "admin_ban")
async def cb_admin_ban(call: CallbackQuery, state: FSMContext):
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.ban_input)
    await call.message.answer("Введите user_id для бана:")
    await call.answer()


@router.message(AdminState.ban_input)
async def admin_ban_do(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    try:
        uid = int((message.text or "").strip())
        await run_db(user_ban, uid, True)
        await message.answer(f"🚫 Пользователь {uid} заблокирован.")
    except ValueError:
        await message.answer("Неверный формат ID.")
    await state.clear()


@router.callback_query(F.data == "admin_unban")
async def cb_admin_unban(call: CallbackQuery, state: FSMContext):
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.unban_input)
    await call.message.answer("Введите user_id для разбана:")
    await call.answer()


@router.message(AdminState.unban_input)
async def admin_unban_do(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    try:
        uid = int((message.text or "").strip())
        await run_db(user_ban, uid, False)
        await message.answer(f"✅ Пользователь {uid} разблокирован.")
    except ValueError:
        await message.answer("Неверный формат ID.")
    await state.clear()


def _admin_active_chats():
    conn = db_connect()
    try:
        return conn.execute(
            "SELECT * FROM chat_pairs WHERE is_active=1 ORDER BY started_at DESC LIMIT 20"
        ).fetchall()
    finally:
        conn.close()


@router.callback_query(F.data == "admin_active_chats")
async def cb_admin_active_chats(call: CallbackQuery):
    if call.from_user.id not in ADMIN_IDS:
        return
    rows = await run_db(_admin_active_chats)
    if not rows:
        await call.message.answer("Активных чатов нет.")
        await call.answer()
        return
    lines = ["💬 <b>Активные чаты:</b>\n"]
    for r in rows:
        lines.append(
            f"• #{r['id']} [{r['chat_type']}] {r['user1_id']} ↔ {r['user2_id']} | {r['started_at'][:16]}"
        )
    await call.message.answer("\n".join(lines), parse_mode=ParseMode.HTML)
    await call.answer()


def _admin_broadcasts_list():
    conn = db_connect()
    try:
        return conn.execute("SELECT * FROM broadcasts ORDER BY sent_at DESC LIMIT 10").fetchall()
    finally:
        conn.close()


@router.callback_query(F.data == "admin_broadcasts_list")
async def cb_broadcasts_list(call: CallbackQuery):
    if call.from_user.id not in ADMIN_IDS:
        return
    rows = await run_db(_admin_broadcasts_list)
    if not rows:
        await call.message.answer("Рассылок не было.")
        await call.answer()
        return
    lines = ["📋 <b>Последние рассылки:</b>\n"]
    for r in rows:
        text = r["text"] or ""
        preview = text[:40].replace("\n", " ")
        if len(text) > 40:
            preview += "..."
        lines.append(
            f"• [{r['sent_at'][:16]}] ✉️{r['sent_count']} ❌{r['fail_count']}\n  <i>{preview}</i>"
        )
    await call.message.answer("\n".join(lines), parse_mode=ParseMode.HTML)
    await call.answer()


# ─── ГИБКОЕ СОПОСТАВЛЕНИЕ КНОПОК (на случай проблем с кодировкой) ─────────────

def _is_dating_btn(msg: Message) -> bool:
    t = msg.text or ""
    return bool("знакомства" in t.lower() or "💘" in t)

def _is_roulette_btn(msg: Message) -> bool:
    t = msg.text or ""
    return bool("рулетка" in t.lower() or "🎲" in t)

def _is_profile_btn(msg: Message) -> bool:
    t = msg.text or ""
    return bool("анкета" in t.lower() or "👤" in t)

def _is_matches_btn(msg: Message) -> bool:
    t = msg.text or ""
    return bool("мэтчи" in t.lower() or "мэтч" in t.lower() or "💌" in t)

def _is_about_btn(msg: Message) -> bool:
    t = msg.text or ""
    return bool("о боте" in t.lower() or "ℹ" in t)


# ─── ABOUT / PUBLIC STATS ────────────────────────────────────────────────────

@router.message(or_f(F.text == "ℹ️ О боте", F.func(_is_about_btn)))
async def about_bot(message: Message):
    await message.answer(
        "🎭 <b>Анонимный чат + Знакомства</b>\n\n"
        "🎲 <b>Рулетка</b> — случайный собеседник, полная анонимность\n"
        "💘 <b>Знакомства</b> — создай анкету, лайкай, находи мэтчи\n\n"
        "Никто не видит твой аккаунт или имя в Telegram.",
        parse_mode=ParseMode.HTML,
    )



# ─── РУЛЕТКА ─────────────────────────────────────────────────────────────────

@router.message(or_f(F.text == "🎲 Рулетка", F.func(_is_roulette_btn)))
async def find_partner(message: Message, state: FSMContext, bot: Bot):
    user = message.from_user
    user_id = user.id
    await run_db(user_register, user_id, user.username, user.first_name)
    if await run_db(user_is_banned, user_id):
        await message.answer("⛔️ Вы заблокированы.")
        return

    pair = await run_db(pair_get_active, user_id)
    if pair:
        partner_id = await run_db(get_partner, user_id)
        await run_db(pair_end, pair["id"])
        if partner_id:
            await run_db(queue_remove, partner_id)
            try:
                await bot.send_message(
                    partner_id, "😔 Собеседник вышел. Нажми <b>🎲 Рулетка</b>",
                    parse_mode=ParseMode.HTML, reply_markup=kb_main(),
                )
            except Exception:
                pass

    partner_id = await run_db(queue_find_partner, user_id)
    if partner_id:
        await run_db(queue_remove, partner_id)
        await run_db(queue_remove, user_id)
        await run_db(pair_create, user_id, partner_id, "roulette")
        await state.set_state(UserState.chatting)
        msg = "✅ Собеседник найден! Общайтесь анонимно.\n⏭ Следующий — сменить собеседника."
        await message.answer(msg, reply_markup=kb_chatting())
        try:
            await bot.send_message(partner_id, msg, reply_markup=kb_chatting())
            if _dp and _dp.storage:
                bot_info = await bot.get_me()
                key = StorageKey(bot_id=bot_info.id, chat_id=partner_id, user_id=partner_id)
                await _dp.storage.set_state(key=key, state=UserState.chatting)
        except Exception as e:
            logger.warning(f"find_partner notify: {e}")
    else:
        await run_db(queue_add, user_id)
        await state.set_state(UserState.searching)
        await message.answer("🔍 Ищем собеседника...", reply_markup=kb_searching())


@router.message(F.text == "❌ Отменить поиск")
async def cancel_search(message: Message, state: FSMContext):
    await run_db(queue_remove, message.from_user.id)
    await state.set_state(UserState.idle)
    await message.answer("Поиск отменён.", reply_markup=kb_main())


@router.message(F.text == "🚪 Выйти из чата")
async def leave_chat(message: Message, state: FSMContext, bot: Bot):
    await disconnect_user(message.from_user.id, bot, find_next=False)
    await state.set_state(UserState.idle)
    await message.answer("Вы вышли из чата.", reply_markup=kb_main())


@router.message(F.text == "⏭ Следующий")
async def next_partner(message: Message, state: FSMContext, bot: Bot):
    await disconnect_user(message.from_user.id, bot, find_next=True)
    await find_partner(message, state, bot)


# ─── РЕТРАНСЛЯЦИЯ ────────────────────────────────────────────────────────────

@router.message(UserState.chatting)
async def relay_message(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if await run_db(user_is_banned, user_id):
        await message.answer("⛔️ Вы заблокированы.")
        return
    pair = await run_db(pair_get_active, user_id)
    if not pair:
        await state.set_state(UserState.idle)
        await message.answer("Чат завершён.", reply_markup=kb_main())
        return
    partner_id = await run_db(get_partner, user_id)
    if not partner_id:
        return
    msg_type = "text"
    try:
        if message.text:
            await bot.send_message(partner_id, message.text)
        elif message.sticker:
            await bot.send_sticker(partner_id, message.sticker.file_id)
            msg_type = "sticker"
        elif message.photo:
            await bot.send_photo(partner_id, message.photo[-1].file_id, caption=message.caption)
            msg_type = "photo"
        elif message.video:
            await bot.send_video(partner_id, message.video.file_id, caption=message.caption)
            msg_type = "video"
        elif message.voice:
            await bot.send_voice(partner_id, message.voice.file_id)
            msg_type = "voice"
        elif message.video_note:
            await bot.send_video_note(partner_id, message.video_note.file_id)
            msg_type = "video_note"
        elif message.document:
            await bot.send_document(partner_id, message.document.file_id, caption=message.caption)
            msg_type = "document"
        elif message.animation:
            await bot.send_animation(partner_id, message.animation.file_id, caption=message.caption)
            msg_type = "animation"
        await run_db(log_message, user_id, partner_id, pair["id"], msg_type)
        await run_db(user_update_last_seen, user_id)
    except Exception as e:
        logger.warning(f"Relay error: {e}")


# ─── ЗНАКОМСТВА — АНКЕТА ─────────────────────────────────────────────────────

@router.message(or_f(F.text == "👤 Моя анкета", F.func(_is_profile_btn)))
async def my_profile(message: Message, bot: Bot):
    user_id = message.from_user.id
    profile = await run_db(profile_get, user_id)
    if not profile or not profile["is_active"]:
        await message.answer(
            "У тебя нет активной анкеты.\n\nСоздать?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Создать анкету", callback_data="profile_create")]
            ])
        )
        return
    likes_cnt = await run_db(likes_received, user_id)
    text = profile_text(profile, likes_count=likes_cnt)
    if profile["photo_id"]:
        await bot.send_photo(user_id, profile["photo_id"], caption=text,
                              parse_mode=ParseMode.HTML, reply_markup=kb_profile_actions())
    else:
        await message.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb_profile_actions())


@router.callback_query(F.data == "profile_create")
async def profile_create_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(ProfileSetup.name)
    await call.message.answer("Как тебя зовут? (имя для анкеты)")
    await call.answer()


@router.callback_query(F.data == "profile_edit")
async def profile_edit_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(ProfileSetup.name)
    await call.message.answer("Новое имя для анкеты:")
    await call.answer()


@router.callback_query(F.data == "profile_delete")
async def profile_delete_cb(call: CallbackQuery):
    await run_db(profile_delete, call.from_user.id)
    await call.message.answer("🗑 Анкета удалена.", reply_markup=kb_main())
    await call.answer()


def _save_broadcast(admin_id: int, text: str, sent: int, fail: int):
    conn = db_connect()
    conn.execute(
        "INSERT INTO broadcasts (admin_id, text, sent_count, fail_count) VALUES (?, ?, ?, ?)",
        (admin_id, text, sent, fail)
    )
    conn.commit()
    conn.close()


def _profile_toggle_do(user_id: int) -> Optional[int]:
    """Returns new_val (0 or 1) or None if no profile."""
    conn = db_connect()
    try:
        row = conn.execute("SELECT is_active FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return None
        new_val = 0 if row["is_active"] else 1
        conn.execute("UPDATE profiles SET is_active = ? WHERE user_id = ?", (new_val, user_id))
        conn.commit()
        return new_val
    finally:
        conn.close()


@router.callback_query(F.data == "profile_toggle")
async def profile_toggle(call: CallbackQuery):
    new_val = await run_db(_profile_toggle_do, call.from_user.id)
    if new_val is None:
        await call.message.answer("У вас ещё нет анкеты.")
    else:
        await call.message.answer("👁 Анкета активна" if new_val else "🙈 Анкета скрыта")
    await call.answer()


# ─── ProfileSetup FSM ────────────────────────────────────────────────────────

# StateFilter с перечислением всех состояний (ProfileSetup как класс вызывать нельзя)
_PROFILE_STATES = (
    ProfileSetup.name, ProfileSetup.age, ProfileSetup.gender,
    ProfileSetup.looking_for, ProfileSetup.city, ProfileSetup.about, ProfileSetup.photo,
)

@router.message(StateFilter(*_PROFILE_STATES), F.text == "/cancel")
@router.message(StateFilter(*_PROFILE_STATES), F.text == "/start")
async def profile_setup_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Создание анкеты отменено.",
        reply_markup=kb_main(),
    )


@router.message(ProfileSetup.name)
async def ps_name(message: Message, state: FSMContext):
    if not message.text or len(message.text) > 30:
        await message.answer("Имя должно быть не длиннее 30 символов.")
        return
    await state.update_data(name=message.text.strip())
    await state.set_state(ProfileSetup.age)
    await message.answer("Сколько тебе лет?")


@router.message(ProfileSetup.age)
async def ps_age(message: Message, state: FSMContext):
    try:
        age = int(message.text.strip())
        if not (6 <= age <= 99):
            raise ValueError
    except ValueError:
        await message.answer("Введи возраст числом (6–99).")
        return
    await state.update_data(age=age)
    await state.set_state(ProfileSetup.gender)
    await message.answer("Твой пол:", reply_markup=kb_gender())


@router.callback_query(F.data.startswith("gender_"), ProfileSetup.gender)
async def ps_gender(call: CallbackQuery, state: FSMContext):
    gender = call.data.split("_", 1)[1]
    await state.update_data(gender=gender)
    await state.set_state(ProfileSetup.looking_for)
    await call.message.answer("Кого ищешь?", reply_markup=kb_looking_for())
    await call.answer()


@router.callback_query(F.data.startswith("lf_"), ProfileSetup.looking_for)
async def ps_looking_for(call: CallbackQuery, state: FSMContext):
    lf = call.data.split("_", 1)[1]
    await state.update_data(looking_for=lf)
    await state.set_state(ProfileSetup.city)
    await call.message.answer("Из какого ты города? (или напиши 'пропустить')")
    await call.answer()


@router.message(ProfileSetup.city)
async def ps_city(message: Message, state: FSMContext):
    city = (message.text or "").strip()
    if city.lower() in ("пропустить", "нет", "-", "не указывать"):
        city = ""
    await state.update_data(city=city)
    await state.set_state(ProfileSetup.about)
    await message.answer("Расскажи о себе (до 200 символов):")


@router.message(ProfileSetup.about)
async def ps_about(message: Message, state: FSMContext):
    about = (message.text or "").strip()[:200]
    await state.update_data(about=about)
    await state.set_state(ProfileSetup.photo)
    await message.answer(
        "Отправь фото для анкеты:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⏭ Пропустить фото")]],
            resize_keyboard=True,
        )
    )


@router.message(ProfileSetup.photo, F.photo)
async def ps_photo(message: Message, state: FSMContext):
    await _save_profile(message, state, message.photo[-1].file_id)


@router.message(ProfileSetup.photo, F.text == "⏭ Пропустить фото")
async def ps_photo_skip(message: Message, state: FSMContext):
    await _save_profile(message, state, None)


@router.message(ProfileSetup.photo)
async def ps_photo_fallback(message: Message):
    await message.answer(
        "Отправь фото для анкеты или нажми «⏭ Пропустить фото».",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⏭ Пропустить фото")]],
            resize_keyboard=True,
        )
    )


async def _save_profile(message: Message, state: FSMContext, photo_id: Optional[str]):
    data = await state.get_data()
    await run_db(
        profile_save,
        message.from_user.id,
        name=data["name"],
        age=data["age"],
        gender=data["gender"],
        looking_for=data["looking_for"],
        city=data.get("city", ""),
        about=data.get("about", ""),
        photo_id=photo_id,
        is_active=1,
    )
    await state.set_state(UserState.idle)
    await message.answer(
        "✅ Анкета сохранена!\n\nНажми <b>💘 Знакомства</b> чтобы просматривать анкеты.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_main(),
    )


# ─── ЗНАКОМСТВА — ПРОСМОТР ───────────────────────────────────────────────────

@router.message(or_f(F.text == "💘 Знакомства", F.func(_is_dating_btn)))
async def dating_start(message: Message, state: FSMContext, bot: Bot):
    user = message.from_user
    user_id = user.id
    await run_db(user_register, user_id, user.username, user.first_name)
    if await run_db(user_is_banned, user_id):
        await message.answer("⛔️ Вы заблокированы.")
        return
    profile = await run_db(profile_get, user_id)
    if not profile or not profile["is_active"]:
        await message.answer(
            "Для знакомств нужна анкета.\n\nСоздать?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Создать анкету", callback_data="profile_create")]
            ])
        )
        return

    lf = profile["looking_for"] or "any"
    viewer_city = (profile["city"] or "").strip()
    viewer_age = profile["age"] if profile["age"] is not None else None
    profiles = await run_db(profiles_browse, user_id, lf if lf != "any" else "any", 1, viewer_city or None, viewer_age)
    if not profiles:
        await message.answer("😔 Анкеты закончились. Возвращайся позже!", reply_markup=kb_main())
        return

    await state.set_state(UserState.dating_browse)
    await state.update_data(current_profile_id=profiles[0]["user_id"])
    await send_profile_card(bot, user_id, profiles[0], reply_markup=kb_dating_browse())


@router.message(F.text == "❤️ Нравится", UserState.dating_browse)
async def dating_like(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    data = await state.get_data()
    target_id = data.get("current_profile_id")

    if target_id:
        is_match = await run_db(like_add, user_id, target_id)
        if is_match:
            target_profile = await run_db(profile_get, target_id)
            my_profile = await run_db(profile_get, user_id)
            tname = target_profile["name"] if target_profile else "Кто-то"
            mname = my_profile["name"] if my_profile else "Кто-то"
            await message.answer(
                f"💑 <b>Мэтч!</b>\n{tname} тоже поставил(а) тебе лайк!\n"
                "Напишите друг другу 👇",
                parse_mode=ParseMode.HTML,
                reply_markup=kb_match_chat(target_id),
            )
            try:
                await bot.send_message(
                    target_id,
                    f"💑 <b>Мэтч!</b>\n{mname} тоже поставил(а) тебе лайк!",
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb_match_chat(user_id),
                )
            except Exception:
                pass
        else:
            await message.answer("❤️", reply_markup=kb_dating_browse())

    await _show_next_profile(message, state, bot, user_id)


@router.message(F.text == "👎 Пропустить", UserState.dating_browse)
async def dating_skip(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    data = await state.get_data()
    target_id = data.get("current_profile_id")
    if target_id:
        await run_db(skip_add, user_id, target_id)
    await _show_next_profile(message, state, bot, user_id)


async def _show_next_profile(message: Message, state: FSMContext, bot: Bot, user_id: int):
    my_profile = await run_db(profile_get, user_id)
    lf = (my_profile["looking_for"] or "any") if my_profile else "any"
    viewer_city = ((my_profile["city"] or "").strip() or None) if (my_profile and my_profile["city"]) else None
    viewer_age = my_profile["age"] if (my_profile and my_profile["age"] is not None) else None
    profiles = await run_db(profiles_browse, user_id, lf if lf != "any" else "any", 1, viewer_city, viewer_age)
    if not profiles:
        await state.set_state(UserState.idle)
        await message.answer("😔 Анкеты закончились. Возвращайся позже!", reply_markup=kb_main())
        return
    await state.update_data(current_profile_id=profiles[0]["user_id"])
    await send_profile_card(bot, user_id, profiles[0], reply_markup=kb_dating_browse())


@router.message(F.text == "🚪 Выйти из знакомств")
async def dating_leave(message: Message, state: FSMContext):
    await state.set_state(UserState.idle)
    await message.answer("Вернулся в главное меню.", reply_markup=kb_main())


# ─── МЭТЧИ ──────────────────────────────────────────────────────────────────

@router.message(or_f(F.text == "💌 Мэтчи", F.func(_is_matches_btn)))
async def show_matches(message: Message, bot: Bot):
    user_id = message.from_user.id
    match_profiles = await run_db(matches_list, user_id)
    if not match_profiles:
        await message.answer(
            "💔 Мэтчей пока нет.\nЛайкай анкеты в <b>💘 Знакомства</b>!",
            parse_mode=ParseMode.HTML,
        )
        return
    await message.answer(f"💑 <b>Твои мэтчи ({len(match_profiles)}):</b>", parse_mode=ParseMode.HTML)
    for profile in match_profiles:
        await send_profile_card(bot, user_id, profile, reply_markup=kb_match_chat(profile["user_id"]))


# ─── ЧАТ С МЭТЧЕМ ───────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("match_chat_"))
async def match_chat_start(call: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = call.from_user.id
    try:
        partner_id = int(call.data.split("_")[-1])
    except (ValueError, IndexError):
        await call.answer("Ошибка.")
        return

    # Проверяем, что это действительно мэтч (взаимный лайк)
    matches = await run_db(matches_list, user_id)
    if not any(m["user_id"] == partner_id for m in matches):
        await call.answer("Мэтч не найден или удалён.")
        return

    pair = await run_db(pair_get_active, user_id)
    if pair:
        await run_db(pair_end, pair["id"])

    await run_db(pair_create, user_id, partner_id, "match")
    await state.set_state(UserState.chatting)
    await call.message.answer("💬 Чат с мэтчем начат!", reply_markup=kb_chatting())
    try:
        await bot.send_message(partner_id, "💬 Твой мэтч написал тебе!", reply_markup=kb_chatting())
        if _dp and _dp.storage:
            bot_info = await bot.get_me()
            key = StorageKey(bot_id=bot_info.id, chat_id=partner_id, user_id=partner_id)
            await _dp.storage.set_state(key=key, state=UserState.chatting)
    except Exception as e:
        logger.warning(f"match_chat notify partner: {e}")
    await call.answer()


# ─── FALLBACK ────────────────────────────────────────────────────────────────

@router.message(UserState.searching)
async def searching_fallback(message: Message):
    if message.text not in ("❌ Отменить поиск",):
        await message.answer("🔍 Ищем собеседника...")


@router.message(UserState.dating_browse)
async def dating_browse_fallback(message: Message):
    await message.answer("Используй кнопки ❤️ или 👎", reply_markup=kb_dating_browse())


@router.message()
async def fallback_any_message(message: Message):
    """Ловит любое необработанное сообщение — бот всегда отвечает."""
    await message.answer(
        "👋 Нажми одну из кнопок меню ниже:",
        reply_markup=kb_main(),
    )


# ─── MAIN ────────────────────────────────────────────────────────────────────

# ─── ERROR HANDLER ───────────────────────────────────────────────────────────

@router.error()
async def global_error_handler(event):
    """Ловит все необработанные исключения — бот не падает, логируем ошибку."""
    logger.exception("Unhandled error in handler: %s", event.exception)


async def main():
    global _dp
    db_init()
    logger.info("Database initialized")
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    _dp = dp
    dp.include_router(router)

    logger.info("Bot starting...")
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    except Exception as e:
        logger.exception("Bot crashed: %s", e)
        raise


if __name__ == "__main__":
    asyncio.run(main())
