# bot.py — Kino bot (aiogram 3 + SQLite)
# Status tizimi (user/vip/premium/admin), majburiy obuna, referal, bonus, reyting, kategoriyalar,
# qismlar, poster, kanalga post, adminlarni boshqarish.
import asyncio
import html
import logging
import os
import re
import time
from datetime import date, datetime, timedelta

from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.types import (
    CallbackQuery, ErrorEvent, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message,
    ReplyKeyboardMarkup,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.utils.keyboard import InlineKeyboardBuilder
import aiosqlite

# ================== SOZLAMALAR ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "8107206714:AAFTm1gbtJ3RFegld3TUoykJ6-Z9DvESBnc")
ADMINS = [7461154638]   # ASOSIY admin(lar) — boshqa adminlarni faqat shular qo'sha/o'chira oladi
EXTRA_ADMINS = set()    # bot orqali qo'shilgan adminlar (bazadan yuklanadi)
DB = "kino_bot.db"

REF_BONUS = 10          # do'st taklif qilganda beriladigan ball
VIP_DAY_COST = 30       # 1 kun VIP uchun kerakli ball
DAILY = {"user": 3, "vip": 5, "premium": 10, "admin": 10}               # kunlik bonus
WAIT = {"user": 3, "vip": 1, "premium": 0, "admin": 0}                  # kino kutish vaqti (soniya)
THROTTLE = {"user": 1.0, "vip": 0.6, "premium": 0.3, "admin": 0.0}      # spam limiti (soniya)

RANK = {"user": 0, "vip": 1, "premium": 2, "admin": 3}
ACCESS_RANK = {"free": 0, "vip": 1, "premium": 2}
STATUS_LABEL = {"user": "👤 Oddiy", "vip": "⭐ VIP", "premium": "💎 PREMIUM", "admin": "👑 Admin"}
ACCESS_LABEL = {"free": "🆓 Hamma uchun", "vip": "⭐ VIP", "premium": "💎 PREMIUM"}
DEFAULT_AD = "📢 Reklama: reklamasiz va tezkor foydalanish uchun ⭐ VIP yoki 💎 PREMIUM oling!"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("bot.log", encoding="utf-8")],
)
log = logging.getLogger("kino_bot")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
BOT_USERNAME = ""
PART_LOCK = asyncio.Lock()


# ================== HOLATLAR ==================
class A(StatesGroup):
    add_code = State()
    add_title = State()
    add_desc = State()
    add_poster = State()
    add_category = State()
    add_access = State()
    add_parts = State()
    part_code = State()
    del_code = State()
    broadcast = State()
    give_id = State()
    give_days = State()
    channel = State()
    ad_text = State()
    post_channel = State()
    post_code = State()
    admin_id = State()


# ================== BAZA ==================
async def db_exec(sql, params=()):
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute(sql, params)
        await db.commit()
        return cur.lastrowid


async def db_all(sql, params=()):
    async with aiosqlite.connect(DB) as db:
        async with db.execute(sql, params) as cur:
            return await cur.fetchall()


async def db_one(sql, params=()):
    rows = await db_all(sql, params)
    return rows[0] if rows else None


async def init_db():
    async with aiosqlite.connect(DB) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                status TEXT DEFAULT 'user',
                status_until TEXT,
                points INTEGER DEFAULT 0,
                referrer_id INTEGER,
                referrals INTEGER DEFAULT 0,
                last_bonus TEXT
            );
            CREATE TABLE IF NOT EXISTS movies (
                code TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT,
                poster_id TEXT,
                category TEXT DEFAULT 'Boshqa',
                access TEXT DEFAULT 'free',
                file_id TEXT NOT NULL,
                file_type TEXT NOT NULL,
                views INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS parts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                movie_code TEXT NOT NULL,
                part_number INTEGER NOT NULL,
                file_id TEXT NOT NULL,
                file_type TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ratings (
                movie_code TEXT,
                user_id INTEGER,
                rating INTEGER,
                PRIMARY KEY (movie_code, user_id)
            );
            CREATE TABLE IF NOT EXISTS channels (chat TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                added_by INTEGER,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        # Eski bazada poster_id ustuni bo'lmasa, qo'shib qo'yamiz
        async with db.execute("PRAGMA table_info(movies)") as cur:
            cols = [r[1] for r in await cur.fetchall()]
        if "poster_id" not in cols:
            await db.execute("ALTER TABLE movies ADD COLUMN poster_id TEXT")
        # Eski (bitta fayli bor) kinolarni 1-qism sifatida ko'chirish
        await db.execute(
            "INSERT INTO parts (movie_code, part_number, file_id, file_type) "
            "SELECT code, 1, file_id, file_type FROM movies "
            "WHERE file_id != '' AND code NOT IN (SELECT movie_code FROM parts)"
        )
        await db.commit()


async def parts_total(code) -> int:
    return (await db_one("SELECT COUNT(*) FROM parts WHERE movie_code=?", (code,)))[0]


async def add_part(code, file_id, file_type) -> int:
    """Qismni qo'shadi va avtomatik raqam beradi (1, 2, 3...)."""
    async with PART_LOCK:  # bir vaqtda kelgan videolarda raqam takrorlanmasligi uchun
        row = await db_one("SELECT COALESCE(MAX(part_number), 0) + 1 FROM parts WHERE movie_code=?", (code,))
        number = row[0]
        await db_exec(
            "INSERT INTO parts (movie_code, part_number, file_id, file_type) VALUES (?, ?, ?, ?)",
            (code, number, file_id, file_type),
        )
    return number


async def get_setting(key, default=""):
    row = await db_one("SELECT value FROM settings WHERE key=?", (key,))
    return row[0] if row else default


async def set_setting(key, value):
    await db_exec("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))


# ================== FOYDALANUVCHI / STATUS ==================
def is_admin(user_id):
    return user_id in ADMINS or user_id in EXTRA_ADMINS


def is_owner(user_id):
    return user_id in ADMINS


async def load_admins():
    EXTRA_ADMINS.clear()
    EXTRA_ADMINS.update(r[0] for r in await db_all("SELECT user_id FROM admins"))


async def register_user(u, referrer_id=None) -> bool:
    """Foydalanuvchini ro'yxatdan o'tkazadi. Yangi bo'lsa True qaytaradi."""
    ref = None
    async with aiosqlite.connect(DB) as db:
        if referrer_id and referrer_id != u.id:
            async with db.execute("SELECT 1 FROM users WHERE user_id=?", (referrer_id,)) as cur:
                if await cur.fetchone():
                    ref = referrer_id
        cur = await db.execute(
            "INSERT OR IGNORE INTO users (user_id, username, full_name, referrer_id) VALUES (?, ?, ?, ?)",
            (u.id, u.username or "", u.full_name, ref),
        )
        is_new = cur.rowcount == 1
        if is_new and ref:
            await db.execute(
                "UPDATE users SET points = points + ?, referrals = referrals + 1 WHERE user_id=?",
                (REF_BONUS, ref),
            )
        await db.commit()
    if is_new:
        log.info("Yangi foydalanuvchi: %s (%s) referal=%s", u.id, u.full_name, ref)
    if is_new and ref:
        try:
            await bot.send_message(ref, f"🎉 Sizning havolangiz orqali yangi foydalanuvchi qo'shildi!\n+{REF_BONUS} ball 🎁")
        except Exception:
            pass
    return is_new


async def get_status(user_id) -> str:
    if is_admin(user_id):
        return "admin"
    row = await db_one("SELECT status, status_until FROM users WHERE user_id=?", (user_id,))
    if not row:
        return "user"
    status, until = row
    if status != "user" and until and datetime.fromisoformat(until) < datetime.now():
        await db_exec("UPDATE users SET status='user', status_until=NULL WHERE user_id=?", (user_id,))
        log.info("Status muddati tugadi: %s", user_id)
        return "user"
    return status or "user"


# ================== MIDDLEWARE (SPAM HIMOYA) ==================
class ThrottleMiddleware(BaseMiddleware):
    def __init__(self):
        self.last = {}
        self.warned = {}

    async def __call__(self, handler, event, data):
        user = event.from_user
        if user is None or is_admin(user.id):
            return await handler(event, data)
        now = time.monotonic()
        last = self.last.get(user.id, 0.0)
        if now - last < max(THROTTLE.values()):
            status = await get_status(user.id)
            if now - last < THROTTLE.get(status, 1.0):
                if now - self.warned.get(user.id, 0.0) > 3:
                    self.warned[user.id] = now
                    try:
                        if isinstance(event, Message):
                            await event.answer("⏳ Iltimos, sekinroq! (Spam himoya)")
                        else:
                            await event.answer("⏳ Sekinroq!")
                    except Exception:
                        pass
                return
        self.last[user.id] = now
        if len(self.last) > 20000:
            self.last.clear()
            self.warned.clear()
        return await handler(event, data)


dp.message.outer_middleware(ThrottleMiddleware())
dp.callback_query.outer_middleware(ThrottleMiddleware())


# ================== KLAVIATURALAR ==================
def reply_menu(user_id):
    rows = [
        ["🔎 Qidirish", "🆕 So'nggilar"],
        ["🔥 Mashhurlar", "🗂 Kategoriyalar"],
        ["👤 Profil", "🎁 Bonus"],
        ["👥 Referal", "💎 VIP/PREMIUM"],
    ]
    if is_admin(user_id):
        rows.append(["👑 Admin panel"])
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in r] for r in rows],
        resize_keyboard=True,
    )


def inline_menu():
    b = InlineKeyboardBuilder()
    b.button(text="🆕 So'nggilar", callback_data="latest")
    b.button(text="🔥 Mashhurlar", callback_data="popular")
    b.button(text="🗂 Kategoriyalar", callback_data="cats")
    b.button(text="💎 VIP/PREMIUM", callback_data="vipinfo")
    b.adjust(2)
    return b.as_markup()


def admin_menu():
    b = InlineKeyboardBuilder()
    b.button(text="➕ Kino qo'shish", callback_data="admin_add")
    b.button(text="🎞 Qism qo'shish", callback_data="admin_addpart")
    b.button(text="🗑 Kino o'chirish", callback_data="admin_del")
    b.button(text="📋 Kinolar ro'yxati", callback_data="admin_list")
    b.button(text="👥 Foydalanuvchilar", callback_data="admin_users")
    b.button(text="💎 Status berish/olish", callback_data="admin_status")
    b.button(text="👮 Adminlar", callback_data="admin_admins")
    b.button(text="📢 Kanallar", callback_data="admin_channels")
    b.button(text="📡 Post kanali", callback_data="admin_postch")
    b.button(text="📤 Kanalga post", callback_data="admin_post")
    b.button(text="📣 Reklama matni", callback_data="admin_ad")
    b.button(text="📨 Broadcast", callback_data="admin_broadcast")
    b.button(text="📊 Statistika", callback_data="admin_stats")
    b.adjust(2)
    return b.as_markup()


def movie_buttons(rows):
    b = InlineKeyboardBuilder()
    for code, title, access in rows:
        icon = {"vip": "⭐ ", "premium": "💎 "}.get(access, "")
        b.button(text=f"{icon}{title}"[:45] + f" · {code}", callback_data=f"movie:{code}")
    b.adjust(1)
    return b.as_markup()


def rating_buttons(code):
    b = InlineKeyboardBuilder()
    for n in range(1, 6):
        b.button(text=f"{n}⭐", callback_data=f"rate:{code}:{n}")
    b.adjust(5)
    return b.as_markup()


PARTS_PER_PAGE = 24


def parts_keyboard(code, total, page=0):
    """Qismlar tugmalari (4 tadan qatorda, sahifalab) + reyting."""
    start = page * PARTS_PER_PAGE + 1
    end = min(total, start + PARTS_PER_PAGE - 1)
    rows, row = [], []
    for n in range(start, end + 1):
        row.append(InlineKeyboardButton(text=f"▶️ {n}-qism", callback_data=f"part:{code}:{n}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"plist:{code}:{page - 1}"))
    if end < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"plist:{code}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=f"{n}⭐", callback_data=f"rate:{code}:{n}") for n in range(1, 6)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def part_nav(code, n, total):
    row = []
    if n > 1:
        row.append(InlineKeyboardButton(text="⬅️ Oldingi", callback_data=f"part:{code}:{n - 1}"))
    row.append(InlineKeyboardButton(text="📋 Qismlar", callback_data=f"parts:{code}"))
    if n < total:
        row.append(InlineKeyboardButton(text="Keyingi ➡️", callback_data=f"part:{code}:{n + 1}"))
    return InlineKeyboardMarkup(inline_keyboard=[row])


# ================== MAJBURIY OBUNA ==================
async def get_channels():
    return [r[0] for r in await db_all("SELECT chat FROM channels")]


async def get_missing(user_id):
    missing = []
    for ch in await get_channels():
        try:
            member = await bot.get_chat_member(ch, user_id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception as e:
            log.warning("Obuna tekshirib bo'lmadi (%s): %s", ch, e)
    return missing


async def check_subscription(user_id, target: Message) -> bool:
    if is_admin(user_id):
        return True
    missing = await get_missing(user_id)
    if not missing:
        return True
    b = InlineKeyboardBuilder()
    for ch in missing:
        b.row(InlineKeyboardButton(text=f"📢 Obuna bo'ling: {ch}", url=f"https://t.me/{ch.lstrip('@')}"))
    b.row(InlineKeyboardButton(text="✅ Tekshirish", callback_data="check_sub"))
    await target.answer(
        "🔒 Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling, so'ng «✅ Tekshirish» tugmasini bosing:",
        reply_markup=b.as_markup(),
    )
    return False


# ================== KINO YUBORISH ==================
async def send_media(target: Message, file_id, file_type, caption, kb=None):
    caption = caption[:1024]
    if file_type == "video":
        await target.answer_video(file_id, caption=caption, reply_markup=kb)
    else:
        await target.answer_document(file_id, caption=caption, reply_markup=kb)


async def wait_turn(target: Message, status: str):
    """Oddiy/VIP foydalanuvchilar uchun kichik kutish (PREMIUM — darhol)."""
    wait = WAIT.get(status, 3)
    if not wait:
        return
    tmp = await target.answer(
        "⏳ Kino tayyorlanmoqda..." + ("\n💎 PREMIUM bo'lsangiz kino darhol keladi!" if status == "user" else "")
    )
    await asyncio.sleep(wait)
    try:
        await tmp.delete()
    except Exception:
        pass


async def maybe_ad(target: Message, status: str):
    if status == "user":  # reklama faqat oddiy foydalanuvchilarga
        ad = await get_setting("ad_text", DEFAULT_AD)
        if ad:
            await target.answer(ad)


async def locked_message(target: Message, access: str):
    need = "⭐ VIP yoki 💎 PREMIUM" if access == "vip" else "💎 PREMIUM"
    b = InlineKeyboardBuilder()
    b.button(text="💎 Statusni olish", callback_data="vipinfo")
    await target.answer(f"🔒 Bu kino faqat {need} foydalanuvchilar uchun.", reply_markup=b.as_markup())


async def build_caption(code, title, desc, category, access, views, total):
    avg_row = await db_one("SELECT AVG(rating), COUNT(*) FROM ratings WHERE movie_code=?", (code,))
    avg, cnt = avg_row if avg_row else (None, 0)
    rating_line = f"⭐ Reyting: {avg:.1f} ({cnt})" if cnt else "⭐ Reyting: hali yo'q"
    head = f"🎬 {title}\n\n📝 {desc}\n\n" if desc else f"🎬 {title}\n\n"
    parts_line = f"\n🎞 Qismlar: {total} ta" if total > 1 else ""
    return (
        f"{head}🗂 {category} · {ACCESS_LABEL[access]}{parts_line}\n"
        f"{rating_line} · 👁 {views}\n🔢 Kod: {code}"
    )


async def deliver_movie(target: Message, user_id: int, code: str):
    code = code.strip().lower()
    movie = await db_one(
        "SELECT code, title, description, category, access, views, poster_id FROM movies WHERE code=?", (code,)
    )
    if not movie:
        return await target.answer(
            f"❌ «{code}» kodli kino topilmadi.\nKodni tekshirib qayta yuboring yoki nomini yozib qidiring."
        )
    code, title, desc, category, access, views, poster = movie
    status = await get_status(user_id)
    if RANK[status] < ACCESS_RANK[access]:
        return await locked_message(target, access)

    parts = await db_all(
        "SELECT part_number, file_id, file_type FROM parts WHERE movie_code=? ORDER BY part_number", (code,)
    )
    caption = await build_caption(code, title, desc, category, access, views + 1, len(parts))
    if not parts:
        return await target.answer(caption + "\n\n⏳ Hali qismlar qo'shilmagan.")

    await db_exec("UPDATE movies SET views = views + 1 WHERE code=?", (code,))
    log.info("Kino ochildi: %s -> %s (%s)", code, user_id, status)

    if len(parts) == 1:  # bitta fayl — to'g'ridan-to'g'ri yuboriladi
        await wait_turn(target, status)
        _, file_id, file_type = parts[0]
        if poster:  # avval rasm + ma'lumot, keyin fayl
            await target.answer_photo(poster, caption=caption[:1024])
            await send_media(target, file_id, file_type, f"🎬 {title}", rating_buttons(code))
        else:
            await send_media(target, file_id, file_type, caption, rating_buttons(code))
        await maybe_ad(target, status)
    elif poster:  # ko'p qismli — rasm + qismlar ro'yxati
        await target.answer_photo(poster, caption=caption[:1024], reply_markup=parts_keyboard(code, len(parts)))
    else:
        await target.answer(caption, reply_markup=parts_keyboard(code, len(parts)))


async def send_part(target: Message, user_id: int, code: str, n: int):
    movie = await db_one("SELECT title, access FROM movies WHERE code=?", (code,))
    if not movie:
        return await target.answer("❌ Kino topilmadi.")
    title, access = movie
    status = await get_status(user_id)
    if RANK[status] < ACCESS_RANK[access]:
        return await locked_message(target, access)
    part = await db_one(
        "SELECT file_id, file_type FROM parts WHERE movie_code=? AND part_number=?", (code, n)
    )
    if not part:
        return await target.answer("❌ Bu qism topilmadi.")
    total = await parts_total(code)
    await wait_turn(target, status)
    await send_media(
        target, part[0], part[1], f"🎬 {title}\n🎞 {n}-qism / {total}", part_nav(code, n, total)
    )
    log.info("Qism yuborildi: %s #%s -> %s", code, n, user_id)
    await maybe_ad(target, status)


async def send_list(target: Message, title: str, rows):
    if not rows:
        return await target.answer("Hozircha kino yo'q.")
    await target.answer(title, reply_markup=movie_buttons(rows))


async def send_latest(target: Message):
    rows = await db_all("SELECT code, title, access FROM movies ORDER BY rowid DESC LIMIT 10")
    await send_list(target, "🆕 So'nggi qo'shilgan kinolar:", rows)


async def send_popular(target: Message):
    rows = await db_all("SELECT code, title, access FROM movies ORDER BY views DESC, rowid DESC LIMIT 10")
    await send_list(target, "🔥 Eng mashhur kinolar:", rows)


async def send_categories(target: Message):
    rows = await db_all("SELECT category, COUNT(*) FROM movies GROUP BY category ORDER BY category")
    if not rows:
        return await target.answer("Hozircha kategoriyalar yo'q.")
    b = InlineKeyboardBuilder()
    for cat, n in rows:
        b.button(text=f"🗂 {cat} ({n})", callback_data=f"cat:{cat}")
    b.adjust(2)
    await target.answer("🗂 Kategoriyani tanlang:", reply_markup=b.as_markup())


async def send_vipinfo(target: Message):
    b = InlineKeyboardBuilder()
    b.button(text=f"🎁 {VIP_DAY_COST} ball → 1 kun VIP", callback_data="buy_vip")
    b.button(text="📩 Admin bilan bog'lanish", url=f"tg://user?id={ADMINS[0]}")
    b.adjust(1)
    await target.answer(
        "💎 <b>Statuslar</b>\n\n"
        "👤 <b>Oddiy</b> — reklama bor, kino 3 soniyada keladi\n"
        "⭐ <b>VIP</b> — reklamasiz, VIP kinolar, tezroq\n"
        "💎 <b>PREMIUM</b> — reklamasiz, kino darhol, barcha maxsus kinolar, katta kunlik bonus\n\n"
        f"Status olish: ball to'plab ({VIP_DAY_COST} ball = 1 kun VIP) yoki admin orqali.",
        parse_mode="HTML",
        reply_markup=b.as_markup(),
    )


async def send_profile(target: Message, user_id: int):
    row = await db_one(
        "SELECT full_name, joined_at, points, referrals, status_until FROM users WHERE user_id=?", (user_id,)
    )
    if not row:
        return await target.answer("Avval /start bosing.")
    full_name, joined, points, refs, until = row
    status = await get_status(user_id)
    if status == "admin":
        left = "doimiy"
    elif status == "user":
        left = "—"
    elif until:
        days = max(0, (datetime.fromisoformat(until) - datetime.now()).days + 1)
        left = f"{days} kun qoldi"
    else:
        left = "muddatsiz"
    await target.answer(
        f"👤 Profil\n\n🆔 ID: {user_id}\n📛 Ism: {full_name}\n"
        f"💎 Status: {STATUS_LABEL[status]} ({left})\n"
        f"🎁 Ball: {points}\n👥 Takliflar: {refs}\n📅 Ro'yxatdan o'tgan: {str(joined)[:10]}"
    )


async def send_bonus_menu(target: Message, user_id: int):
    row = await db_one("SELECT points, last_bonus FROM users WHERE user_id=?", (user_id,))
    points = row[0] if row else 0
    b = InlineKeyboardBuilder()
    b.button(text="🎁 Kunlik bonus", callback_data="daily")
    b.button(text=f"💎 {VIP_DAY_COST} ball → 1 kun VIP", callback_data="buy_vip")
    b.adjust(1)
    await target.answer(
        f"🎁 Bonus\n\nBallaringiz: {points}\n"
        "Ball kunlik bonus va do'st taklif qilish orqali to'planadi.",
        reply_markup=b.as_markup(),
    )


async def send_welcome(target: Message, user):
    await target.answer(
        f"👋 Salom, <b>{html.escape(user.first_name or 'do‘st')}</b>!\n\n"
        "🎬 Bu botda kinolarni <b>kod</b> orqali topishingiz mumkin.\n"
        "🔢 Kino kodini yuboring yoki 🔎 nomini yozing.\n\n"
        "Quyidagi menyudan foydalaning 👇",
        parse_mode="HTML",
        reply_markup=reply_menu(user.id),
    )
    await target.answer("⚡ Tezkor menyu:", reply_markup=inline_menu())


# ================== FOYDALANUVCHI HANDLERLARI ==================
async def clear_state(state: FSMContext):
    """Holatni tozalaydi. Qismsiz qolgan yangi kinoni o'chirib yuboradi."""
    current = await state.get_state()
    data = await state.get_data()
    if current == A.add_parts.state and data.get("new") and data.get("code"):
        if await parts_total(data["code"]) == 0:
            await db_exec("DELETE FROM movies WHERE code=?", (data["code"],))
    await state.clear()


@dp.message(CommandStart())
async def start_handler(message: Message, command: CommandObject, state: FSMContext):
    await clear_state(state)
    u = message.from_user
    args = command.args or ""
    referrer = int(args[4:]) if args.startswith("ref_") and args[4:].isdigit() else None
    await register_user(u, referrer)
    if not await check_subscription(u.id, message):
        return
    await send_welcome(message, u)
    if args and not args.startswith("ref_"):
        await deliver_movie(message, u.id, args)


@dp.message(Command("cancel"))
async def cancel_handler(message: Message, state: FSMContext):
    await clear_state(state)
    await message.answer("Bekor qilindi.", reply_markup=reply_menu(message.from_user.id))


@dp.message(Command("help"))
async def help_handler(message: Message):
    await message.answer(
        "ℹ️ Yordam:\n\n• Kino kodini yuboring — kino chiqadi (qismlar bo'lsa, tanlaysiz)\n• Nomini yozing — qidiruv\n"
        "• /profile — profil va status\n• /start — bosh menyu"
    )


@dp.message(Command("profile"))
async def profile_cmd(message: Message):
    await send_profile(message, message.from_user.id)


@dp.callback_query(F.data == "check_sub")
async def check_sub_cb(callback: CallbackQuery):
    uid = callback.from_user.id
    if not is_admin(uid) and await get_missing(uid):
        return await callback.answer("Hali barcha kanallarga obuna bo'lmadingiz ❌", show_alert=True)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await send_welcome(callback.message, callback.from_user)
    await callback.answer()


# ---- Reply keyboard tugmalari ----
async def gate(message: Message) -> bool:
    u = message.from_user
    await register_user(u)
    return await check_subscription(u.id, message)


@dp.message(F.text == "🔎 Qidirish", StateFilter(None))
async def btn_search(message: Message):
    if await gate(message):
        await message.answer("🔎 Kino nomini yoki kodini yozing:")


@dp.message(F.text == "🆕 So'nggilar", StateFilter(None))
async def btn_latest(message: Message):
    if await gate(message):
        await send_latest(message)


@dp.message(F.text == "🔥 Mashhurlar", StateFilter(None))
async def btn_popular(message: Message):
    if await gate(message):
        await send_popular(message)


@dp.message(F.text == "🗂 Kategoriyalar", StateFilter(None))
async def btn_cats(message: Message):
    if await gate(message):
        await send_categories(message)


@dp.message(F.text == "👤 Profil", StateFilter(None))
async def btn_profile(message: Message):
    if await gate(message):
        await send_profile(message, message.from_user.id)


@dp.message(F.text == "🎁 Bonus", StateFilter(None))
async def btn_bonus(message: Message):
    if await gate(message):
        await send_bonus_menu(message, message.from_user.id)


@dp.message(F.text == "👥 Referal", StateFilter(None))
async def btn_ref(message: Message):
    if not await gate(message):
        return
    uid = message.from_user.id
    row = await db_one("SELECT referrals FROM users WHERE user_id=?", (uid,))
    await message.answer(
        "👥 Referal tizimi\n\nDo'stlaringizni taklif qiling — har bir yangi do'st uchun "
        f"+{REF_BONUS} ball olasiz!\n\n🔗 Sizning havolangiz:\nhttps://t.me/{BOT_USERNAME}?start=ref_{uid}\n\n"
        f"Taklif qilganlar: {row[0] if row else 0}"
    )


@dp.message(F.text == "💎 VIP/PREMIUM", StateFilter(None))
async def btn_vip(message: Message):
    if await gate(message):
        await send_vipinfo(message)


# ---- Inline tugmalar ----
def with_gate(fn):
    async def wrapper(callback: CallbackQuery):
        if not await check_subscription(callback.from_user.id, callback.message):
            return await callback.answer()
        await fn(callback)
        await callback.answer()
    return wrapper


@dp.callback_query(F.data == "latest")
@with_gate
async def cb_latest(callback: CallbackQuery):
    await send_latest(callback.message)


@dp.callback_query(F.data == "popular")
@with_gate
async def cb_popular(callback: CallbackQuery):
    await send_popular(callback.message)


@dp.callback_query(F.data == "cats")
@with_gate
async def cb_cats(callback: CallbackQuery):
    await send_categories(callback.message)


@dp.callback_query(F.data == "vipinfo")
@with_gate
async def cb_vipinfo(callback: CallbackQuery):
    await send_vipinfo(callback.message)


@dp.callback_query(F.data.startswith("cat:"))
@with_gate
async def cb_category(callback: CallbackQuery):
    cat = callback.data.split(":", 1)[1]
    rows = await db_all(
        "SELECT code, title, access FROM movies WHERE category=? ORDER BY rowid DESC LIMIT 30", (cat,)
    )
    await send_list(callback.message, f"🗂 {cat}:", rows)


@dp.callback_query(F.data.startswith("movie:"))
@with_gate
async def cb_movie(callback: CallbackQuery):
    await deliver_movie(callback.message, callback.from_user.id, callback.data.split(":", 1)[1])


@dp.callback_query(F.data.startswith("part:"))
@with_gate
async def cb_part(callback: CallbackQuery):
    _, code, n = callback.data.split(":")
    await send_part(callback.message, callback.from_user.id, code, int(n))


@dp.callback_query(F.data.startswith("parts:"))
@with_gate
async def cb_parts_list(callback: CallbackQuery):
    code = callback.data.split(":", 1)[1]
    movie = await db_one("SELECT title FROM movies WHERE code=?", (code,))
    if not movie:
        return await callback.message.answer("❌ Kino topilmadi.")
    total = await parts_total(code)
    await callback.message.answer(f"🎞 {movie[0]} — qismlar:", reply_markup=parts_keyboard(code, total))


@dp.callback_query(F.data.startswith("plist:"))
async def cb_plist(callback: CallbackQuery):
    _, code, page = callback.data.split(":")
    total = await parts_total(code)
    try:
        await callback.message.edit_reply_markup(reply_markup=parts_keyboard(code, total, int(page)))
    except Exception:
        pass
    await callback.answer()


@dp.callback_query(F.data.startswith("rate:"))
async def cb_rate(callback: CallbackQuery):
    _, code, n = callback.data.split(":")
    await db_exec(
        "INSERT OR REPLACE INTO ratings (movie_code, user_id, rating) VALUES (?, ?, ?)",
        (code, callback.from_user.id, int(n)),
    )
    await callback.answer(f"Rahmat! Siz {n}⭐ baho berdingiz.", show_alert=True)


@dp.callback_query(F.data == "daily")
async def cb_daily(callback: CallbackQuery):
    uid = callback.from_user.id
    row = await db_one("SELECT last_bonus FROM users WHERE user_id=?", (uid,))
    if not row:
        return await callback.answer("Avval /start bosing.", show_alert=True)
    today = date.today().isoformat()
    if row[0] == today:
        return await callback.answer("Bugungi bonusni olgansiz. Ertaga qaytib keling! 🌙", show_alert=True)
    amount = DAILY.get(await get_status(uid), 3)
    await db_exec("UPDATE users SET points = points + ?, last_bonus=? WHERE user_id=?", (amount, today, uid))
    await callback.answer(f"🎁 Kunlik bonus: +{amount} ball!", show_alert=True)


@dp.callback_query(F.data == "buy_vip")
async def cb_buy_vip(callback: CallbackQuery):
    uid = callback.from_user.id
    status = await get_status(uid)
    if status in ("premium", "admin"):
        return await callback.answer("Sizda allaqachon yuqori status bor 💎", show_alert=True)
    row = await db_one("SELECT points, status_until FROM users WHERE user_id=?", (uid,))
    if not row:
        return await callback.answer("Avval /start bosing.", show_alert=True)
    points, until = row
    if status == "vip" and not until:
        return await callback.answer("Sizda muddatsiz VIP bor ⭐", show_alert=True)
    if points < VIP_DAY_COST:
        return await callback.answer(f"Ball yetarli emas. Kerak: {VIP_DAY_COST}, sizda: {points}", show_alert=True)
    base = datetime.now()
    if status == "vip" and until and datetime.fromisoformat(until) > base:
        base = datetime.fromisoformat(until)
    new_until = (base + timedelta(days=1)).isoformat()
    await db_exec(
        "UPDATE users SET points = points - ?, status='vip', status_until=? WHERE user_id=?",
        (VIP_DAY_COST, new_until, uid),
    )
    log.info("Ballga VIP olindi: %s", uid)
    await callback.answer("✅ 1 kunlik ⭐ VIP faollashtirildi!", show_alert=True)


# ================== ADMIN PANEL ==================
@dp.message(Command("admin"))
async def admin_cmd(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return await message.answer("⛔ Siz admin emassiz.")
    await clear_state(state)
    await message.answer("👑 Admin panel", reply_markup=admin_menu())


@dp.message(F.text == "👑 Admin panel", StateFilter(None))
async def btn_admin(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer("👑 Admin panel", reply_markup=admin_menu())


def admin_cb(fn):
    async def wrapper(callback: CallbackQuery, state: FSMContext):
        if not is_admin(callback.from_user.id):
            return await callback.answer("Ruxsat yo'q", show_alert=True)
        await fn(callback, state)
        await callback.answer()
    return wrapper


@dp.callback_query(F.data == "admin_home")
@admin_cb
async def admin_home(callback: CallbackQuery, state: FSMContext):
    await clear_state(state)
    await callback.message.edit_text("👑 Admin panel", reply_markup=admin_menu())


@dp.callback_query(F.data == "admin_stats")
@admin_cb
async def admin_stats(callback: CallbackQuery, state: FSMContext):
    users = (await db_one("SELECT COUNT(*) FROM users"))[0]
    today = (await db_one("SELECT COUNT(*) FROM users WHERE date(joined_at)=date('now')"))[0]
    movies = (await db_one("SELECT COUNT(*) FROM movies"))[0]
    parts = (await db_one("SELECT COUNT(*) FROM parts"))[0]
    views = (await db_one("SELECT COALESCE(SUM(views),0) FROM movies"))[0]
    ratings = (await db_one("SELECT COUNT(*) FROM ratings"))[0]
    chans = (await db_one("SELECT COUNT(*) FROM channels"))[0]
    await callback.message.edit_text(
        f"📊 Statistika\n\n👥 Foydalanuvchilar: {users}\n🆕 Bugun qo'shilgan: {today}\n"
        f"🎬 Kinolar: {movies}\n🎞 Qismlar: {parts}\n👁 Jami ko'rishlar: {views}\n⭐ Baholar: {ratings}\n📢 Kanallar: {chans}",
        reply_markup=admin_menu(),
    )


@dp.callback_query(F.data == "admin_users")
@admin_cb
async def admin_users(callback: CallbackQuery, state: FSMContext):
    now = datetime.now().isoformat()
    total = (await db_one("SELECT COUNT(*) FROM users"))[0]
    vip = (await db_one(
        "SELECT COUNT(*) FROM users WHERE status='vip' AND (status_until IS NULL OR status_until > ?)", (now,)
    ))[0]
    prem = (await db_one(
        "SELECT COUNT(*) FROM users WHERE status='premium' AND (status_until IS NULL OR status_until > ?)", (now,)
    ))[0]
    last = await db_all("SELECT user_id, full_name FROM users ORDER BY rowid DESC LIMIT 10")
    text = (
        f"👥 Foydalanuvchilar: {total}\n⭐ VIP: {vip}\n💎 PREMIUM: {prem}\n\nOxirgi 10 ta:\n"
        + "\n".join(f"{i} — {n}" for i, n in last)
    )
    await callback.message.edit_text(text[:4000], reply_markup=admin_menu())


@dp.callback_query(F.data == "admin_list")
@admin_cb
async def admin_list(callback: CallbackQuery, state: FSMContext):
    rows = await db_all(
        "SELECT m.code, m.title, m.access, m.views, "
        "(SELECT COUNT(*) FROM parts p WHERE p.movie_code = m.code) "
        "FROM movies m ORDER BY m.rowid DESC LIMIT 50"
    )
    text = (
        "📋 Oxirgi 50 ta kino:\n\n" + "\n".join(f"{c} — {t} [{a}] 🎞{p} 👁{v}" for c, t, a, v, p in rows)
        if rows else "Hozircha kino yo'q."
    )
    await callback.message.edit_text(text[:4000], reply_markup=admin_menu())


# ---- Kino qo'shish ----
@dp.callback_query(F.data == "admin_add")
@admin_cb
async def admin_add(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.add_code)
    await callback.message.edit_text(
        "🔢 Kino kodini yozing (harf/raqam, masalan: 101).\nBekor qilish: /cancel"
    )


@dp.message(A.add_code, F.text)
async def add_code(message: Message, state: FSMContext):
    code = message.text.strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,20}", code):
        return await message.answer("❌ Kod faqat lotin harf, raqam, _ yoki - bo'lishi va 20 belgidan oshmasligi kerak:")
    if await db_one("SELECT 1 FROM movies WHERE code=?", (code,)):
        return await message.answer("❌ Bu kod band. Boshqa kod yozing:")
    await state.update_data(code=code)
    await state.set_state(A.add_title)
    await message.answer("🎬 Kino nomini yozing:")


@dp.message(A.add_title, F.text)
async def add_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip()[:100])
    await state.set_state(A.add_desc)
    await message.answer("📝 Tavsifini yozing (o'tkazish uchun - yuboring):")


@dp.message(A.add_desc, F.text)
async def add_desc(message: Message, state: FSMContext):
    text = message.text.strip()
    await state.update_data(desc="" if text == "-" else text[:600])
    await state.set_state(A.add_poster)
    await message.answer(
        "🖼 Endi anime/kino rasmini (poster) yuboring.\n"
        "Rasmni oddiy surat qilib yuboring (fayl emas).\n"
        "O'tkazib yuborish uchun - yozing."
    )


@dp.message(A.add_poster)
async def add_poster(message: Message, state: FSMContext):
    if message.photo:
        poster = message.photo[-1].file_id
    elif message.text and message.text.strip() == "-":
        poster = ""
    else:
        return await message.answer("❌ Rasm (surat) yuboring yoki o'tkazish uchun - yozing.")
    await state.update_data(poster=poster)
    cats = [r[0] for r in await db_all("SELECT DISTINCT category FROM movies")]
    hint = ("\nMavjud: " + ", ".join(cats)) if cats else ""
    await state.set_state(A.add_category)
    await message.answer(f"🗂 Kategoriyani yozing (maks. 20 belgi, o'tkazish uchun - yuboring).{hint}")


@dp.message(A.add_category, F.text)
async def add_category(message: Message, state: FSMContext):
    text = message.text.strip()
    cat = "Boshqa" if text == "-" else text[:20]
    await state.update_data(category=cat)
    await state.set_state(A.add_access)
    b = InlineKeyboardBuilder()
    b.button(text="🆓 Hamma uchun", callback_data="acc:free")
    b.button(text="⭐ VIP", callback_data="acc:vip")
    b.button(text="💎 PREMIUM", callback_data="acc:premium")
    b.adjust(1)
    await message.answer("🔐 Kimlar ko'ra oladi?", reply_markup=b.as_markup())


@dp.callback_query(A.add_access, F.data.startswith("acc:"))
async def add_access(callback: CallbackQuery, state: FSMContext):
    d = await state.get_data()
    access = callback.data.split(":")[1]
    await db_exec(
        "INSERT INTO movies (code, title, description, poster_id, category, access, file_id, file_type) "
        "VALUES (?, ?, ?, ?, ?, ?, '', '')",
        (d["code"], d["title"], d["desc"], d.get("poster", ""), d["category"], access),
    )
    await state.update_data(new=True)
    await state.set_state(A.add_parts)
    log.info("Kino yaratildi: %s (%s)", d["code"], d["title"])
    await callback.message.edit_text(
        f"✅ «{d['title']}» yaratildi. Kod: {d['code']}\n\n"
        "🎞 Endi qismlarni ketma-ket yuboring (video yoki fayl).\n"
        "Qismlar avtomatik raqamlanadi: 1-qism, 2-qism, 3-qism...\n\n"
        "Tugagach /done yozing."
    )
    await callback.answer()


@dp.message(A.add_parts, F.video | F.document)
async def receive_part(message: Message, state: FSMContext):
    code = (await state.get_data())["code"]
    if message.video:
        file_id, file_type = message.video.file_id, "video"
    else:
        file_id, file_type = message.document.file_id, "document"
    n = await add_part(code, file_id, file_type)
    log.info("Qism qo'shildi: %s #%s", code, n)
    await message.answer(f"✅ {n}-qism saqlandi.\nKeyingisini yuboring yoki /done")


@dp.message(A.add_parts, Command("done"))
async def parts_done(message: Message, state: FSMContext):
    code = (await state.get_data())["code"]
    total = await parts_total(code)
    if total == 0:
        return await message.answer("❌ Kamida bitta qism yuboring (bekor qilish: /cancel).")
    await state.clear()
    b = InlineKeyboardBuilder()
    b.button(text="➕ Yana qism qo'shish", callback_data=f"addpart:{code}")
    b.button(text="🗑 Oxirgi qismni o'chirish", callback_data=f"delpart:{code}")
    b.button(text="📤 Kanalga post qilish", callback_data=f"postch:{code}")
    b.button(text="🔙 Admin panel", callback_data="admin_home")
    b.adjust(1)
    await message.answer(
        f"🎉 Tayyor!\n\n🔢 Kod: {code}\n🎞 Qismlar: {total} ta\n"
        f"🔗 https://t.me/{BOT_USERNAME}?start={code}",
        reply_markup=b.as_markup(),
    )


@dp.message(A.add_parts)
async def add_parts_other(message: Message):
    await message.answer("Video yoki fayl yuboring. Tugatish: /done, bekor qilish: /cancel")


# ---- Mavjud kinoga qism qo'shish ----
async def begin_adding_parts(target: Message, state: FSMContext, code: str, edit=False):
    total = await parts_total(code)
    await state.update_data(code=code)
    await state.set_state(A.add_parts)
    text = (
        f"➕ «{code}» kodiga qism qo'shish.\n"
        f"Hozir {total} ta qism bor — keyingisi {total + 1}-qism bo'ladi.\n\n"
        "Videolarni ketma-ket yuboring. Tugagach /done"
    )
    if edit:
        await target.edit_text(text)
    else:
        await target.answer(text)


@dp.callback_query(F.data == "admin_addpart")
@admin_cb
async def admin_addpart(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.part_code)
    await callback.message.edit_text("🎞 Qaysi kodga qism qo'shamiz? Kino kodini yozing:\n(Bekor qilish: /cancel)")


@dp.message(A.part_code, F.text)
async def addpart_code(message: Message, state: FSMContext):
    code = message.text.strip().lower()
    if not await db_one("SELECT 1 FROM movies WHERE code=?", (code,)):
        return await message.answer("❌ Bunday kod yo'q. Qayta yozing yoki /cancel")
    await begin_adding_parts(message, state, code)


@dp.callback_query(F.data.startswith("addpart:"))
async def cb_addpart(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    code = callback.data.split(":", 1)[1]
    if not await db_one("SELECT 1 FROM movies WHERE code=?", (code,)):
        return await callback.answer("Kino topilmadi", show_alert=True)
    await begin_adding_parts(callback.message, state, code, edit=True)
    await callback.answer()


@dp.callback_query(F.data.startswith("delpart:"))
async def cb_delpart(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    code = callback.data.split(":", 1)[1]
    await db_exec(
        "DELETE FROM parts WHERE id = (SELECT id FROM parts WHERE movie_code=? ORDER BY part_number DESC LIMIT 1)",
        (code,),
    )
    left = await parts_total(code)
    log.info("Oxirgi qism o'chirildi: %s (qoldi %s)", code, left)
    await callback.answer(f"🗑 Oxirgi qism o'chirildi. Qolgan: {left} ta", show_alert=True)


# ---- Kino o'chirish ----
@dp.callback_query(F.data == "admin_del")
@admin_cb
async def admin_del(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.del_code)
    await callback.message.edit_text("🗑 O'chiriladigan kino kodini yozing:")


@dp.message(A.del_code, F.text)
async def del_code(message: Message, state: FSMContext):
    code = message.text.strip().lower()
    if not await db_one("SELECT 1 FROM movies WHERE code=?", (code,)):
        return await message.answer("❌ Bunday kod yo'q. Qayta yozing yoki /cancel")
    await db_exec("DELETE FROM movies WHERE code=?", (code,))
    await db_exec("DELETE FROM ratings WHERE movie_code=?", (code,))
    await db_exec("DELETE FROM parts WHERE movie_code=?", (code,))
    await state.clear()
    log.info("Kino o'chirildi: %s", code)
    await message.answer(f"🗑 «{code}» o'chirildi.", reply_markup=admin_menu())


# ---- Status berish / olib tashlash ----
@dp.callback_query(F.data == "admin_status")
@admin_cb
async def admin_status(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.give_id)
    await callback.message.edit_text("👤 Foydalanuvchi ID raqamini yozing:")


@dp.message(A.give_id, F.text)
async def give_id(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit() or not await db_one("SELECT 1 FROM users WHERE user_id=?", (int(text),)):
        return await message.answer("❌ Bunday foydalanuvchi topilmadi. ID ni tekshirib qayta yozing:")
    await state.update_data(target=int(text))
    b = InlineKeyboardBuilder()
    b.button(text="⭐ VIP berish", callback_data="setst:vip")
    b.button(text="💎 PREMIUM berish", callback_data="setst:premium")
    b.button(text="❌ Statusni olib tashlash", callback_data="setst:user")
    b.adjust(1)
    await message.answer(f"ID {text} uchun amalni tanlang:", reply_markup=b.as_markup())


@dp.callback_query(A.give_id, F.data.startswith("setst:"))
async def set_status_cb(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    status = callback.data.split(":")[1]
    data = await state.get_data()
    target = data.get("target")
    if status == "user":
        await db_exec("UPDATE users SET status='user', status_until=NULL WHERE user_id=?", (target,))
        await state.clear()
        log.info("Status olib tashlandi: %s", target)
        await callback.message.edit_text(f"✅ {target} statusi olib tashlandi.", reply_markup=admin_menu())
        try:
            await bot.send_message(target, "ℹ️ Sizning statusingiz o'zgartirildi: 👤 Oddiy")
        except Exception:
            pass
    else:
        await state.update_data(new_status=status)
        await state.set_state(A.give_days)
        await callback.message.edit_text("📅 Necha kunga? (0 = muddatsiz)")
    await callback.answer()


@dp.message(A.give_days, F.text)
async def give_days(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit():
        return await message.answer("❌ Faqat raqam yozing (0 = muddatsiz):")
    d = await state.get_data()
    days = int(text)
    until = (datetime.now() + timedelta(days=days)).isoformat() if days else None
    await db_exec(
        "UPDATE users SET status=?, status_until=? WHERE user_id=?", (d["new_status"], until, d["target"])
    )
    await state.clear()
    log.info("Status berildi: %s -> %s (%s kun)", d["target"], d["new_status"], days)
    await message.answer(
        f"✅ {d['target']} ga {STATUS_LABEL[d['new_status']]} berildi ({days or 'muddatsiz'}).",
        reply_markup=admin_menu(),
    )
    try:
        await bot.send_message(
            d["target"],
            f"🎉 Sizga {STATUS_LABEL[d['new_status']]} status berildi! ({str(days) + ' kun' if days else 'muddatsiz'})",
        )
    except Exception:
        pass


# ---- Majburiy obuna kanallari ----
async def channels_markup():
    b = InlineKeyboardBuilder()
    for ch in await get_channels():
        b.button(text=f"❌ {ch}", callback_data=f"delch:{ch}")
    b.button(text="➕ Kanal qo'shish", callback_data="addch")
    b.button(text="🔙 Orqaga", callback_data="admin_home")
    b.adjust(1)
    return b.as_markup()


@dp.callback_query(F.data == "admin_channels")
@admin_cb
async def admin_channels(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text(
        "📢 Majburiy obuna kanallari.\nO'chirish uchun kanal ustiga bosing.\n"
        "⚠️ Bot kanalda ADMIN bo'lishi shart!",
        reply_markup=await channels_markup(),
    )


@dp.callback_query(F.data == "addch")
@admin_cb
async def addch(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.channel)
    await callback.message.edit_text("Kanal usernamesini yuboring (masalan: @mening_kanalim):")


@dp.message(A.channel, F.text)
async def addch_name(message: Message, state: FSMContext):
    ch = message.text.strip()
    if not ch.startswith("@"):
        return await message.answer("Username @ bilan boshlanishi kerak. Qayta yozing yoki /cancel")
    try:
        await bot.get_chat(ch)
    except Exception:
        return await message.answer("❌ Kanal topilmadi yoki bot unda admin emas. Tekshirib qayta yozing.")
    await db_exec("INSERT OR IGNORE INTO channels (chat) VALUES (?)", (ch,))
    await state.clear()
    log.info("Kanal qo'shildi: %s", ch)
    await message.answer(f"✅ {ch} qo'shildi.", reply_markup=await channels_markup())


@dp.callback_query(F.data.startswith("delch:"))
@admin_cb
async def delch(callback: CallbackQuery, state: FSMContext):
    await db_exec("DELETE FROM channels WHERE chat=?", (callback.data.split(":", 1)[1],))
    await callback.message.edit_reply_markup(reply_markup=await channels_markup())


# ---- Post kanali (animeni kanalga joylash) ----
def chat_ref(value):
    value = str(value)
    return int(value) if value.lstrip("-").isdigit() else value


async def get_post_channel():
    return await get_setting("post_channel", "")


def post_channel_markup(current):
    b = InlineKeyboardBuilder()
    b.button(text="✏️ Kanalni almashtirish" if current else "➕ Kanal qo'shish", callback_data="postch_set")
    if current:
        b.button(text="❌ Kanalni o'chirish", callback_data="postch_del")
    b.button(text="🔙 Orqaga", callback_data="admin_home")
    b.adjust(1)
    return b.as_markup()


def post_channel_text(current):
    return (
        "📡 Post kanali\n\n"
        + (f"Hozirgi kanal: {current}" if current else "Hozircha kanal qo'shilmagan.")
        + "\n\nAnimelar shu kanalga post qilib yuboriladi.\n"
        "⚠️ Bot kanalda ADMIN bo'lib, xabar yuborish huquqiga ega bo'lishi shart!"
    )


@dp.callback_query(F.data == "admin_postch")
@admin_cb
async def admin_postch(callback: CallbackQuery, state: FSMContext):
    current = await get_post_channel()
    await callback.message.edit_text(post_channel_text(current), reply_markup=post_channel_markup(current))


@dp.callback_query(F.data == "postch_set")
@admin_cb
async def postch_set(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.post_channel)
    await callback.message.edit_text(
        "Kanal usernamesini (@kanal) yoki ID sini (-100...) yuboring.\nBekor qilish: /cancel"
    )


@dp.message(A.post_channel, F.text)
async def postch_name(message: Message, state: FSMContext):
    ch = message.text.strip()
    if not (ch.startswith("@") or ch.lstrip("-").isdigit()):
        return await message.answer("❌ @username yoki -100... ko'rinishidagi ID yozing. Qayta yozing yoki /cancel")
    try:
        chat = await bot.get_chat(chat_ref(ch))
        me = await bot.get_chat_member(chat_ref(ch), bot.id)
    except Exception:
        return await message.answer("❌ Kanal topilmadi yoki bot unda admin emas. Tekshirib qayta yozing.")
    if me.status not in ("administrator", "creator"):
        return await message.answer("❌ Bot kanalda admin emas. Avval botni kanalga ADMIN qiling.")
    await set_setting("post_channel", ch)
    await state.clear()
    log.info("Post kanali saqlandi: %s", ch)
    await message.answer(f"✅ Post kanali saqlandi: {chat.title or ch}", reply_markup=admin_menu())


@dp.callback_query(F.data == "postch_del")
@admin_cb
async def postch_del(callback: CallbackQuery, state: FSMContext):
    await set_setting("post_channel", "")
    await callback.message.edit_text(post_channel_text(""), reply_markup=post_channel_markup(""))


async def post_to_channel(code):
    """Kinoni post kanaliga rasm + «Ko'rish» tugmasi bilan yuboradi. (ok, xabar) qaytaradi."""
    channel = await get_post_channel()
    if not channel:
        return False, "❌ Avval «📡 Post kanali» orqali kanal qo'shing."
    movie = await db_one(
        "SELECT title, description, category, access, poster_id FROM movies WHERE code=?", (code,)
    )
    if not movie:
        return False, "❌ Bunday kod topilmadi."
    title, desc, category, access, poster = movie
    total = await parts_total(code)
    if total == 0:
        return False, "❌ Bu kinoda hali qism yo'q. Avval qism qo'shing."

    head = f"🎬 {title}\n\n"
    tail = (
        f"\n🗂 {category} · {ACCESS_LABEL[access]}\n"
        + (f"🎞 Qismlar: {total} ta\n" if total > 1 else "")
        + f"🔢 Kod: {code}\n\n👇 Ko'rish uchun tugmani bosing"
    )
    room = 1000 - len(head) - len(tail) - 6
    body = f"📝 {desc[:room]}{'…' if len(desc) > room else ''}\n" if desc and room > 20 else ""
    caption = head + body + tail

    b = InlineKeyboardBuilder()
    b.button(text="▶️ Ko'rish", url=f"https://t.me/{BOT_USERNAME}?start={code}")
    try:
        if poster:
            await bot.send_photo(chat_ref(channel), poster, caption=caption, reply_markup=b.as_markup())
        else:
            await bot.send_message(chat_ref(channel), caption, reply_markup=b.as_markup())
    except Exception as e:
        log.warning("Kanalga post yuborilmadi (%s): %s", channel, e)
        return False, "❌ Kanalga yuborib bo'lmadi. Bot kanalda admin ekanini va xabar yuborish huquqi borligini tekshiring."
    log.info("Kanalga post qilindi: %s -> %s", code, channel)
    return True, "✅ Kanalga post qilindi!"


@dp.callback_query(F.data == "admin_post")
@admin_cb
async def admin_post(callback: CallbackQuery, state: FSMContext):
    if not await get_post_channel():
        return await callback.message.edit_text(
            "❌ Avval «📡 Post kanali» orqali kanal qo'shing.", reply_markup=admin_menu()
        )
    await state.set_state(A.post_code)
    await callback.message.edit_text(
        "📤 Qaysi kinoni kanalga post qilamiz? Kino kodini yozing:\n(Bekor qilish: /cancel)"
    )


@dp.message(A.post_code, F.text)
async def post_code_handler(message: Message, state: FSMContext):
    code = message.text.strip().lower()
    if not await db_one("SELECT 1 FROM movies WHERE code=?", (code,)):
        return await message.answer("❌ Bunday kod yo'q. Qayta yozing yoki /cancel")
    ok, text = await post_to_channel(code)
    await state.clear()
    await message.answer(text, reply_markup=admin_menu())


@dp.callback_query(F.data.startswith("postch:"))
async def cb_postch(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    ok, text = await post_to_channel(callback.data.split(":", 1)[1])
    await callback.answer(text, show_alert=True)


# ---- Adminlarni boshqarish (faqat asosiy admin) ----
def owner_cb(fn):
    async def wrapper(callback: CallbackQuery, state: FSMContext):
        if not is_owner(callback.from_user.id):
            return await callback.answer("Faqat asosiy admin uchun", show_alert=True)
        await fn(callback, state)
        await callback.answer()
    return wrapper


async def user_name(uid):
    row = await db_one("SELECT full_name FROM users WHERE user_id=?", (uid,))
    return row[0] if row and row[0] else "—"


async def admins_view():
    lines = ["👮 Adminlar\n", "👑 Asosiy admin:"]
    for uid in ADMINS:
        lines.append(f"• {uid} — {await user_name(uid)}")
    extra = await db_all("SELECT user_id FROM admins ORDER BY rowid")
    lines.append("\n👤 Qo'shilgan adminlar:")
    b = InlineKeyboardBuilder()
    if not extra:
        lines.append("(hozircha yo'q)")
    for (uid,) in extra:
        name = await user_name(uid)
        lines.append(f"• {uid} — {name}")
        b.button(text=f"❌ {uid} — {name}"[:40], callback_data=f"deladm:{uid}")
    b.button(text="➕ Admin qo'shish", callback_data="addadm")
    b.button(text="🔙 Orqaga", callback_data="admin_home")
    b.adjust(1)
    lines.append("\nO'chirish uchun admin ustiga bosing.")
    return "\n".join(lines), b.as_markup()


@dp.callback_query(F.data == "admin_admins")
@owner_cb
async def admin_admins(callback: CallbackQuery, state: FSMContext):
    text, kb = await admins_view()
    await callback.message.edit_text(text, reply_markup=kb)


@dp.callback_query(F.data == "addadm")
@owner_cb
async def addadm(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.admin_id)
    await callback.message.edit_text(
        "➕ Yangi adminning Telegram ID raqamini yozing.\n"
        "(ID ni @userinfobot orqali bilib olish mumkin.)\n\nBekor qilish: /cancel"
    )


@dp.message(A.admin_id, F.text)
async def add_admin_id(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    text = message.text.strip()
    if not text.isdigit():
        return await message.answer("❌ Faqat ID raqam yozing. Qayta yozing yoki /cancel")
    uid = int(text)
    if is_admin(uid):
        return await message.answer("ℹ️ Bu foydalanuvchi allaqachon admin. Boshqa ID yozing yoki /cancel")
    await db_exec("INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)", (uid, message.from_user.id))
    EXTRA_ADMINS.add(uid)
    await state.clear()
    log.info("Admin qo'shildi: %s (kim qo'shdi: %s)", uid, message.from_user.id)
    notified = True
    try:
        await bot.send_message(uid, "👮 Sizni botga admin qilib tayinlashdi!\nAdmin panel: /admin")
    except Exception:
        notified = False
    note = "" if notified else "\n⚠️ Unga xabar yuborib bo'lmadi (u botni hali /start qilmagan bo'lishi mumkin)."
    await message.answer(f"✅ {uid} admin qilindi.{note}")
    view_text, kb = await admins_view()
    await message.answer(view_text, reply_markup=kb)


@dp.callback_query(F.data.startswith("deladm:"))
@owner_cb
async def del_admin(callback: CallbackQuery, state: FSMContext):
    uid = int(callback.data.split(":", 1)[1])
    if uid in ADMINS:  # asosiy adminni o'chirib bo'lmaydi
        return
    await db_exec("DELETE FROM admins WHERE user_id=?", (uid,))
    EXTRA_ADMINS.discard(uid)
    log.info("Admin o'chirildi: %s", uid)
    try:
        await bot.send_message(uid, "ℹ️ Sizning admin huquqingiz olib tashlandi.")
    except Exception:
        pass
    text, kb = await admins_view()
    await callback.message.edit_text(text, reply_markup=kb)


# ---- Reklama matni ----
@dp.callback_query(F.data == "admin_ad")
@admin_cb
async def admin_ad(callback: CallbackQuery, state: FSMContext):
    current = await get_setting("ad_text", DEFAULT_AD)
    await state.set_state(A.ad_text)
    await callback.message.edit_text(
        f"📣 Hozirgi reklama:\n\n{current or '(o‘chirilgan)'}\n\n"
        "Yangi reklama matnini yuboring (o'chirish uchun - yuboring).\n"
        "Reklama faqat oddiy foydalanuvchilarga ko'rinadi."
    )


@dp.message(A.ad_text, F.text)
async def set_ad(message: Message, state: FSMContext):
    text = message.text.strip()
    await set_setting("ad_text", "" if text == "-" else text)
    await state.clear()
    await message.answer("✅ Reklama yangilandi.", reply_markup=admin_menu())


# ---- Broadcast ----
@dp.callback_query(F.data == "admin_broadcast")
@admin_cb
async def admin_broadcast(callback: CallbackQuery, state: FSMContext):
    await state.set_state(A.broadcast)
    await callback.message.edit_text(
        "📨 Hammaga yuboriladigan xabarni yuboring (matn, rasm, video...).\nBekor qilish: /cancel"
    )


@dp.message(A.broadcast)
async def do_broadcast(message: Message, state: FSMContext):
    await state.clear()
    ids = [r[0] for r in await db_all("SELECT user_id FROM users")]
    sent = failed = 0
    status = await message.answer(f"⏳ Yuborilmoqda... (0/{len(ids)})")
    for uid in ids:
        try:
            await message.copy_to(uid)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    log.info("Broadcast: yuborildi=%s xato=%s", sent, failed)
    await status.edit_text(f"✅ Yuborildi: {sent}\n❌ Yetib bormadi: {failed}\n👥 Jami: {len(ids)}")


# ================== KOD / NOM BO'YICHA QIDIRUV (eng oxirida bo'lishi shart!) ==================
@dp.message(F.text, ~F.text.startswith("/"), StateFilter(None))
async def text_handler(message: Message):
    if not await gate(message):
        return
    text = message.text.strip()
    uid = message.from_user.id

    if await db_one("SELECT 1 FROM movies WHERE code=?", (text.lower(),)):
        return await deliver_movie(message, uid, text)

    rows = await db_all(
        "SELECT code, title, access FROM movies WHERE title LIKE ? OR category LIKE ? ORDER BY views DESC LIMIT 10",
        (f"%{text}%", f"%{text}%"),
    )
    if not rows:
        return await message.answer(
            f"❌ «{text[:50]}» bo'yicha kino topilmadi.\nKodni yoki nomini tekshirib qayta yozing."
        )
    await message.answer("🔎 Qidiruv natijalari:", reply_markup=movie_buttons(rows))


# ================== XATOLIKLARNI USHLASH ==================
@dp.error()
async def on_error(event: ErrorEvent):
    log.exception("Xatolik: %s", event.exception)
    upd = event.update
    try:
        if upd.message:
            await upd.message.answer("⚠️ Xatolik yuz berdi. Iltimos, keyinroq urinib ko'ring.")
        elif upd.callback_query:
            await upd.callback_query.answer("⚠️ Xatolik yuz berdi.", show_alert=True)
    except Exception:
        pass
    return True


# ================== ISHGA TUSHIRISH ==================
async def start_web_server():
    """Render Web Service uchun kichik server (port ochiq turishi kerak)."""
    async def health(request):
        return web.Response(text="Bot ishlayapti")

    app = web.Application()
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    await web.TCPSite(runner, "0.0.0.0", port).start()


async def main():
    global BOT_USERNAME
    await init_db()
    await load_admins()
    BOT_USERNAME = (await bot.get_me()).username
    await start_web_server()
    log.info("Bot ishga tushdi: @%s", BOT_USERNAME)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
