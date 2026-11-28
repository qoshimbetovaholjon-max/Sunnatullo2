# bot.py
import asyncio
import logging
import os

from aiohttp import web
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
import aiosqlite

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ================== SOZLAMALAR ==================
# Render'da Environment'ga BOT_TOKEN qo'shsangiz, o'sha ishlatiladi; bo'lmasa shu token.
BOT_TOKEN = os.getenv("BOT_TOKEN", "8107206714:AAHthnqxytrySImVNh_OqOqGrhy2n9-dJcQ")

ADMINS = [7461154638]

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


# ================== HOLATLAR ==================
class AdminStates(StatesGroup):
    waiting_broadcast = State()


# ================== BAZA ==================
async def init_db():
    async with aiosqlite.connect("bot.db") as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.commit()


async def add_user(user_id: int, username: str, full_name: str):
    async with aiosqlite.connect("bot.db") as db:
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id, username, full_name) VALUES (?, ?, ?)",
            (user_id, username, full_name),
        )
        await db.commit()


async def get_users_count() -> int:
    async with aiosqlite.connect("bot.db") as db:
        async with db.execute("SELECT COUNT(*) FROM users") as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0


async def get_all_user_ids() -> list[int]:
    async with aiosqlite.connect("bot.db") as db:
        async with db.execute("SELECT user_id FROM users") as cursor:
            rows = await cursor.fetchall()
            return [r[0] for r in rows]


# ================== KLAVIATURALAR ==================
def main_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔍 Anime qidirish", callback_data="search_anime")],
        [InlineKeyboardButton(text="📢 Rasmiy manbalar", callback_data="legal_sources")],
        [InlineKeyboardButton(text="ℹ️ Yordam", callback_data="help")],
    ])


def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Statistika", callback_data="admin_stats")],
        [InlineKeyboardButton(text="📨 Xabar yuborish", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🔙 Orqaga", callback_data="back_main")],
    ])


# ================== HANDLERLAR ==================
@dp.message(CommandStart())
async def start_handler(message: Message):
    await add_user(
        message.from_user.id,
        message.from_user.username or "",
        message.from_user.full_name,
    )
    await message.answer(
        f"Salom, {message.from_user.first_name}!\n\n"
        "Bu bot sizga anime haqida ma'lumot beradi va rasmiy manbalarga yo'naltiradi.\n"
        "Mualliflik huquqini hurmat qiling 🙏",
        reply_markup=main_menu(),
    )


@dp.callback_query(F.data == "search_anime")
async def search_anime(callback: CallbackQuery):
    await callback.message.edit_text(
        "Anime nomini yozing (masalan: <b>Naruto</b> yoki <b>One Piece</b>).\n\n"
        "Men sizga faqat <b>rasmiy</b> platformalardagi havolalarni beraman.",
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data == "legal_sources")
async def legal_sources(callback: CallbackQuery):
    text = (
        "📢 <b>Rasmiy anime platformalari:</b>\n\n"
        "• <a href='https://www.crunchyroll.com'>Crunchyroll</a>\n"
        "• <a href='https://www.netflix.com'>Netflix</a>\n"
        "• <a href='https://www.disneyplus.com'>Disney+</a>\n"
        "• <a href='https://www.hidive.com'>HIDIVE</a>\n"
        "• <a href='https://www.primevideo.com'>Amazon Prime Video</a>\n\n"
        "Bu platformalarda ko'p anime rasmiy tarqatiladi."
    )
    await callback.message.edit_text(text, parse_mode="HTML", disable_web_page_preview=True)
    await callback.answer()


@dp.callback_query(F.data == "help")
async def help_handler(callback: CallbackQuery):
    await callback.message.edit_text(
        "Yordam:\n\n"
        "/start - Botni qayta ishga tushirish\n"
        "Anime nomini yozib qidirishingiz mumkin.\n\n"
        "Adminlar uchun: /admin"
    )
    await callback.answer()


# ================== ADMIN PANEL ==================
@dp.message(Command("admin"))
async def admin_panel(message: Message):
    if message.from_user.id not in ADMINS:
        return await message.answer("⛔ Siz admin emassiz.")
    await message.answer("🔐 Admin panel", reply_markup=admin_menu())


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    if callback.from_user.id not in ADMINS:
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    count = await get_users_count()
    await callback.message.edit_text(
        f"📊 Jami foydalanuvchilar: <b>{count}</b>",
        parse_mode="HTML",
        reply_markup=admin_menu(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMINS:
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.set_state(AdminStates.waiting_broadcast)
    await callback.message.edit_text(
        "📨 Barcha foydalanuvchilarga yubormoqchi bo'lgan xabaringizni yozing.\n"
        "Bekor qilish: /cancel"
    )
    await callback.answer()


@dp.message(Command("cancel"))
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.", reply_markup=main_menu())


@dp.message(AdminStates.waiting_broadcast)
async def process_broadcast(message: Message, state: FSMContext):
    if message.from_user.id not in ADMINS:
        return
    await state.clear()

    user_ids = await get_all_user_ids()
    sent, failed = 0, 0
    status = await message.answer(f"⏳ Yuborilmoqda... (0/{len(user_ids)})")

    for uid in user_ids:
        try:
            await message.copy_to(uid)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)  # Telegram limitiga tushmaslik uchun

    await status.edit_text(
        f"✅ Yuborildi: {sent}\n❌ Yetib bormadi: {failed}\n👥 Jami: {len(user_ids)}"
    )


@dp.callback_query(F.data == "back_main")
async def back_main(callback: CallbackQuery):
    await callback.message.edit_text("Asosiy menyu", reply_markup=main_menu())
    await callback.answer()


# ================== ANIME QIDIRUV (eng oxirida bo'lishi shart!) ==================
@dp.message(F.text, ~F.text.startswith("/"))
async def anime_search_handler(message: Message):
    # Faqat misol. Haqiqiy qidiruv uchun legal API kerak.
    query = message.text.strip()
    await message.answer(
        f"🔍 «{query}» bo'yicha natija:\n\n"
        "• Crunchyroll\n"
        "• Netflix\n"
        "• Disney+\n"
        "• Anime-Planet (ma'lumot)\n\n"
        "Iltimos, faqat litsenziyalangan platformalardan tomosha qiling."
    )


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
    await init_db()
    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
