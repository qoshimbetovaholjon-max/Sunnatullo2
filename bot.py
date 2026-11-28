# bot.py — kod orqali anime / kino tarqatuvchi bot (aiogram 3)
import asyncio
import logging
import os

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.utils.keyboard import InlineKeyboardBuilder
import aiosqlite

# ================== SOZLAMALAR ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "8107206714:AAHthnqxytrySImVNh_OqOqGrhy2n9-dJcQ")
ADMINS = [7461154638]
DB = "bot.db"

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


# ================== HOLATLAR ==================
class S(StatesGroup):
    title = State()
    description = State()
    poster = State()
    parts = State()
    part_code = State()
    del_code = State()
    channel = State()
    broadcast = State()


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
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS movies (
                code INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT,
                poster_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS parts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                movie_code INTEGER NOT NULL,
                part_number INTEGER NOT NULL,
                file_id TEXT NOT NULL,
                file_type TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS channels (
                chat TEXT PRIMARY KEY
            );
        """)
        await db.commit()


async def add_user(user_id, username, full_name):
    await db_exec(
        "INSERT OR IGNORE INTO users (user_id, username, full_name) VALUES (?, ?, ?)",
        (user_id, username, full_name),
    )


async def get_movie(code):
    return await db_one("SELECT code, title, description, poster_id FROM movies WHERE code=?", (code,))


async def get_parts(code):
    return await db_all(
        "SELECT id, part_number, file_id, file_type FROM parts WHERE movie_code=? ORDER BY part_number",
        (code,),
    )


async def add_part(code, file_id, file_type):
    row = await db_one("SELECT COALESCE(MAX(part_number), 0) + 1 FROM parts WHERE movie_code=?", (code,))
    number = row[0]
    await db_exec(
        "INSERT INTO parts (movie_code, part_number, file_id, file_type) VALUES (?, ?, ?, ?)",
        (code, number, file_id, file_type),
    )
    return number


async def get_channels():
    return [r[0] for r in await db_all("SELECT chat FROM channels")]


# ================== KLAVIATURALAR ==================
def main_menu():
    b = InlineKeyboardBuilder()
    b.button(text="🆕 Yangi qo'shilganlar", callback_data="new")
    b.button(text="ℹ️ Yordam", callback_data="help")
    b.adjust(1)
    return b.as_markup()


def admin_menu():
    b = InlineKeyboardBuilder()
    b.button(text="➕ Yangi kontent", callback_data="admin_add")
    b.button(text="➕ Mavjud kodga qism", callback_data="admin_addpart")
    b.button(text="📋 Ro'yxat", callback_data="admin_list")
    b.button(text="🗑 O'chirish", callback_data="admin_del")
    b.button(text="📢 Majburiy kanallar", callback_data="admin_channels")
    b.button(text="📊 Statistika", callback_data="admin_stats")
    b.button(text="📨 Xabar yuborish", callback_data="admin_broadcast")
    b.adjust(2)
    return b.as_markup()


# ================== OBUNA TEKSHIRUVI ==================
async def get_missing(user_id):
    missing = []
    for ch in await get_channels():
        try:
            member = await bot.get_chat_member(ch, user_id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            continue  # bot kanalda admin emas yoki kanal topilmadi
    return missing


async def check_subscription(user_id, target: Message) -> bool:
    if user_id in ADMINS:
        return True
    missing = await get_missing(user_id)
    if not missing:
        return True
    b = InlineKeyboardBuilder()
    for ch in missing:
        b.row(InlineKeyboardButton(text=f"📢 {ch}", url=f"https://t.me/{ch.lstrip('@')}"))
    b.row(InlineKeyboardButton(text="✅ Tekshirish", callback_data="check_sub"))
    await target.answer(
        "Botdan foydalanish uchun quyidagi kanallarga a'zo bo'ling, so'ng «Tekshirish» tugmasini bosing:",
        reply_markup=b.as_markup(),
    )
    return False


# ================== KONTENT YUBORISH ==================
async def send_file(target: Message, file_id, file_type, caption):
    if file_type == "video":
        await target.answer_video(file_id, caption=caption[:1024])
    else:
        await target.answer_document(file_id, caption=caption[:1024])


async def send_movie(target: Message, code: int):
    movie = await get_movie(code)
    if not movie:
        return await target.answer("❌ Bunday kodli kontent topilmadi.")
    _, title, desc, poster_id = movie
    parts = await get_parts(code)

    caption = f"🎬 {title}\n\n{desc or ''}\n\n🔢 Kod: {code}"[:1024]
    kb = None
    if len(parts) > 1:
        b = InlineKeyboardBuilder()
        for pid, num, _, _ in parts:
            b.button(text=f"▶️ {num}-qism", callback_data=f"part:{pid}")
        b.adjust(3)
        kb = b.as_markup()

    if poster_id:
        await target.answer_photo(poster_id, caption=caption, reply_markup=kb)
    else:
        await target.answer(caption, reply_markup=kb)

    if len(parts) == 1:
        _, _, file_id, file_type = parts[0]
        await send_file(target, file_id, file_type, f"🎬 {title}")
    elif not parts:
        await target.answer("Hali qismlar qo'shilmagan.")


async def send_welcome(target: Message):
    await target.answer(
        "👋 Xush kelibsiz!\n\n"
        "🔢 Kontent <b>kodini</b> yuboring yoki 🔎 <b>nomini</b> yozing.",
        parse_mode="HTML",
        reply_markup=main_menu(),
    )


# ================== FOYDALANUVCHI HANDLERLARI ==================
@dp.message(CommandStart())
async def start_handler(message: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    u = message.from_user
    await add_user(u.id, u.username or "", u.full_name)
    if not await check_subscription(u.id, message):
        return
    if command.args and command.args.isdigit():
        return await send_movie(message, int(command.args))
    await send_welcome(message)


@dp.message(Command("cancel"))
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.")


@dp.callback_query(F.data == "check_sub")
async def check_sub_cb(callback: CallbackQuery):
    uid = callback.from_user.id
    if uid not in ADMINS and await get_missing(uid):
        return await callback.answer("Hali barcha kanallarga a'zo bo'lmadingiz ❌", show_alert=True)
    try:
        await callback.message.delete()
    except Exception:
        pass
    await send_welcome(callback.message)
    await callback.answer()


@dp.callback_query(F.data == "help")
async def help_cb(callback: CallbackQuery):
    await callback.message.answer(
        "ℹ️ Yordam:\n\n"
        "• Kod yuboring (masalan: 15) — kontent chiqadi\n"
        "• Nomini yozing — qidiruv natijalari chiqadi\n"
        "• /start — bosh menyu"
    )
    await callback.answer()


@dp.callback_query(F.data == "new")
async def new_cb(callback: CallbackQuery):
    if not await check_subscription(callback.from_user.id, callback.message):
        return await callback.answer()
    rows = await db_all("SELECT code, title FROM movies ORDER BY code DESC LIMIT 10")
    if not rows:
        await callback.message.answer("Hozircha kontent yo'q.")
    else:
        b = InlineKeyboardBuilder()
        for code, title in rows:
            b.button(text=f"{title} ({code})", callback_data=f"movie:{code}")
        b.adjust(1)
        await callback.message.answer("🆕 Oxirgi qo'shilganlar:", reply_markup=b.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("movie:"))
async def movie_cb(callback: CallbackQuery):
    if not await check_subscription(callback.from_user.id, callback.message):
        return await callback.answer()
    await send_movie(callback.message, int(callback.data.split(":")[1]))
    await callback.answer()


@dp.callback_query(F.data.startswith("part:"))
async def part_cb(callback: CallbackQuery):
    if not await check_subscription(callback.from_user.id, callback.message):
        return await callback.answer()
    pid = int(callback.data.split(":")[1])
    row = await db_one(
        "SELECT p.file_id, p.file_type, p.part_number, m.title "
        "FROM parts p JOIN movies m ON m.code = p.movie_code WHERE p.id=?",
        (pid,),
    )
    if not row:
        return await callback.answer("Topilmadi", show_alert=True)
    file_id, file_type, num, title = row
    await send_file(callback.message, file_id, file_type, f"🎬 {title} — {num}-qism")
    await callback.answer()


# ================== ADMIN PANEL ==================
def is_admin(user_id):
    return user_id in ADMINS


@dp.message(Command("admin"))
async def admin_cmd(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return await message.answer("⛔ Siz admin emassiz.")
    await state.clear()
    await message.answer("🔐 Admin panel", reply_markup=admin_menu())


@dp.callback_query(F.data == "admin_home")
async def admin_home(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.clear()
    await callback.message.edit_text("🔐 Admin panel", reply_markup=admin_menu())
    await callback.answer()


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    users = (await db_one("SELECT COUNT(*) FROM users"))[0]
    movies = (await db_one("SELECT COUNT(*) FROM movies"))[0]
    parts = (await db_one("SELECT COUNT(*) FROM parts"))[0]
    chans = (await db_one("SELECT COUNT(*) FROM channels"))[0]
    await callback.message.edit_text(
        f"📊 Statistika\n\n👥 Foydalanuvchilar: {users}\n🎬 Kontent: {movies}\n"
        f"🎞 Qismlar: {parts}\n📢 Majburiy kanallar: {chans}",
        reply_markup=admin_menu(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_list")
async def admin_list(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    rows = await db_all("SELECT code, title FROM movies ORDER BY code DESC LIMIT 50")
    text = "📋 Oxirgi 50 ta kontent:\n\n" + "\n".join(f"{c} — {t}" for c, t in rows) if rows else "Hozircha bo'sh."
    await callback.message.edit_text(text[:4000], reply_markup=admin_menu())
    await callback.answer()


# ---- Yangi kontent qo'shish ----
@dp.callback_query(F.data == "admin_add")
async def admin_add(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.set_state(S.title)
    await callback.message.edit_text("🎬 Kontent nomini yozing:\n(Bekor qilish: /cancel)")
    await callback.answer()


@dp.message(S.title, F.text)
async def add_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(S.description)
    await message.answer("📝 Tavsifini yozing (o'tkazib yuborish uchun - yuboring):")


@dp.message(S.description, F.text)
async def add_description(message: Message, state: FSMContext):
    text = message.text.strip()
    await state.update_data(description="" if text == "-" else text)
    await state.set_state(S.poster)
    await message.answer("🖼 Poster (rasm) yuboring (o'tkazib yuborish uchun - yuboring):")


@dp.message(S.poster)
async def add_poster(message: Message, state: FSMContext):
    poster = message.photo[-1].file_id if message.photo else None
    if not poster and (message.text or "").strip() != "-":
        return await message.answer("Rasm yuboring yoki - yozing.")
    data = await state.get_data()
    code = await db_exec(
        "INSERT INTO movies (title, description, poster_id) VALUES (?, ?, ?)",
        (data["title"], data.get("description", ""), poster),
    )
    await state.update_data(code=code)
    await state.set_state(S.parts)
    await message.answer(
        f"✅ Saqlandi. Kod: {code}\n\n"
        "Endi videolarni (yoki fayllarni) ketma-ket yuboring — 1-qism, 2-qism...\n"
        "Tugagach /done yozing."
    )


@dp.message(S.parts, F.video | F.document)
async def receive_part(message: Message, state: FSMContext):
    code = (await state.get_data())["code"]
    if message.video:
        file_id, file_type = message.video.file_id, "video"
    else:
        file_id, file_type = message.document.file_id, "document"
    num = await add_part(code, file_id, file_type)
    await message.answer(f"✅ {num}-qism saqlandi. Yana yuboring yoki /done")


@dp.message(S.parts, Command("done"))
async def parts_done(message: Message, state: FSMContext):
    code = (await state.get_data())["code"]
    await state.clear()
    username = (await bot.get_me()).username
    await message.answer(
        f"🎉 Tayyor! Kod: {code}\n🔗 Havola: https://t.me/{username}?start={code}",
        reply_markup=admin_menu(),
    )


@dp.message(S.parts)
async def parts_other(message: Message):
    await message.answer("Video yoki fayl yuboring. Tugatish uchun /done")


# ---- Mavjud kodga qism qo'shish ----
@dp.callback_query(F.data == "admin_addpart")
async def admin_addpart(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.set_state(S.part_code)
    await callback.message.edit_text("Qaysi kodga qism qo'shamiz? Kodni yozing:")
    await callback.answer()


@dp.message(S.part_code, F.text)
async def addpart_code(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit() or not await get_movie(int(text)):
        return await message.answer("❌ Bunday kod yo'q. Qayta yozing yoki /cancel")
    await state.update_data(code=int(text))
    await state.set_state(S.parts)
    await message.answer("Videolarni yuboring. Tugagach /done")


# ---- O'chirish ----
@dp.callback_query(F.data == "admin_del")
async def admin_del(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.set_state(S.del_code)
    await callback.message.edit_text("O'chiriladigan kontent kodini yozing:")
    await callback.answer()


@dp.message(S.del_code, F.text)
async def del_code(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdigit() or not await get_movie(int(text)):
        return await message.answer("❌ Bunday kod yo'q. Qayta yozing yoki /cancel")
    code = int(text)
    await db_exec("DELETE FROM parts WHERE movie_code=?", (code,))
    await db_exec("DELETE FROM movies WHERE code=?", (code,))
    await state.clear()
    await message.answer(f"🗑 {code} kodli kontent o'chirildi.", reply_markup=admin_menu())


# ---- Majburiy kanallar ----
async def channels_markup():
    b = InlineKeyboardBuilder()
    for ch in await get_channels():
        b.button(text=f"❌ {ch}", callback_data=f"delch:{ch}")
    b.button(text="➕ Kanal qo'shish", callback_data="addch")
    b.button(text="🔙 Orqaga", callback_data="admin_home")
    b.adjust(1)
    return b.as_markup()


@dp.callback_query(F.data == "admin_channels")
async def admin_channels(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await callback.message.edit_text(
        "📢 Majburiy kanallar.\nO'chirish uchun kanal ustiga bosing.\n"
        "Bot kanalda ADMIN bo'lishi shart!",
        reply_markup=await channels_markup(),
    )
    await callback.answer()


@dp.callback_query(F.data == "addch")
async def addch(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.set_state(S.channel)
    await callback.message.edit_text("Kanal usernamesini yuboring (masalan: @mening_kanalim):")
    await callback.answer()


@dp.message(S.channel, F.text)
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
    await message.answer(f"✅ {ch} qo'shildi.", reply_markup=await channels_markup())


@dp.callback_query(F.data.startswith("delch:"))
async def delch(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await db_exec("DELETE FROM channels WHERE chat=?", (callback.data.split(":", 1)[1],))
    await callback.message.edit_reply_markup(reply_markup=await channels_markup())
    await callback.answer("O'chirildi")


# ---- Xabar yuborish ----
@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return await callback.answer("Ruxsat yo'q", show_alert=True)
    await state.set_state(S.broadcast)
    await callback.message.edit_text(
        "📨 Hammaga yuboriladigan xabarni yuboring (matn, rasm, video...).\nBekor qilish: /cancel"
    )
    await callback.answer()


@dp.message(S.broadcast)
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
    await status.edit_text(f"✅ Yuborildi: {sent}\n❌ Yetib bormadi: {failed}\n👥 Jami: {len(ids)}")


# ================== KOD / NOM BO'YICHA QIDIRUV (eng oxirida bo'lishi shart!) ==================
@dp.message(F.text, ~F.text.startswith("/"), StateFilter(None))
async def text_handler(message: Message):
    u = message.from_user
    await add_user(u.id, u.username or "", u.full_name)
    if not await check_subscription(u.id, message):
        return
    text = message.text.strip()
    if text.isdigit():
        return await send_movie(message, int(text))

    rows = await db_all(
        "SELECT code, title FROM movies WHERE title LIKE ? ORDER BY code DESC LIMIT 10",
        (f"%{text}%",),
    )
    if not rows:
        return await message.answer("😔 Hech narsa topilmadi. Kodni yoki boshqa nomni yozib ko'ring.")
    b = InlineKeyboardBuilder()
    for code, title in rows:
        b.button(text=f"{title} ({code})", callback_data=f"movie:{code}")
    b.adjust(1)
    await message.answer("🔎 Qidiruv natijalari:", reply_markup=b.as_markup())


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
