"""Anime Bot Builder: Telegram'da anime bot yasovchi bot (aiogram 3 + MongoDB). Barcha kod shu bitta faylda."""
import asyncio
import html
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError

# ============================================================ SOZLAMALAR
load_dotenv()

BUILDER_TOKEN = os.environ["BUILDER_TOKEN"]
MONGO_URI = os.environ["MONGO_URI"]
DB_NAME = os.getenv("DB_NAME", "animebuilder")
SUPER_ADMINS = [int(x) for x in os.getenv("SUPER_ADMINS", "").split(",") if x.strip()]
MAX_BOTS_PER_USER = int(os.getenv("MAX_BOTS_PER_USER", "3"))

# ============================================================ MONGODB
client = AsyncIOMotorClient(MONGO_URI)
db = client[DB_NAME]


async def init_db():
    await db.bots.create_index("bot_id", unique=True)
    await db.settings.create_index("bot_id", unique=True)
    await db.anime.create_index([("bot_id", 1), ("code", 1)], unique=True)
    await db.users.create_index([("bot_id", 1), ("user_id", 1)], unique=True)


async def get_settings(bid: int) -> dict:
    return await db.settings.find_one({"bot_id": bid}) or {"bot_id": bid}


# ============================================================ ADMIN FUNKSIYALAR REESTRI
@dataclass
class Action:
    key: str
    label: str
    prompt: Optional[str]  # None bo'lsa, kiritish so'ramasdan darhol bajariladi
    func: Callable


ACTIONS: dict[str, Action] = {}


def action(key: str, label: str, prompt: Optional[str] = None):
    def deco(func):
        ACTIONS[key] = Action(key, label, prompt, func)
        return func

    return deco


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


async def is_admin(bid: int, uid: int) -> bool:
    st = await get_settings(bid)
    return uid == st.get("owner") or uid in st.get("admins", [])


# ============================================================ ADMIN FUNKSIYALAR: tezkor 4 ta
@action(
    "q_upload",
    "1️⃣ Video yuklash (kod bilan)",
    "Video yuboring va izohiga <b>kod</b> yozing (masalan: <code>naruto</code>).\n"
    "Nom bilan: <code>naruto | Naruto</code>\n"
    "Shu kodni yozgan foydalanuvchiga anime chiqadi. Shu kod bilan yana yuborsangiz, keyingi qism bo'ladi.",
)
async def q_upload(m, bid, arg, uid):
    media = m.video or m.document
    p = [x.strip() for x in arg.split("|", 1)]
    code = p[0]
    if not media or not code or len(code) > 20 or " " in code or ":" in code:
        return "❌ Video (yoki fayl) va izohda kod kerak. Kodda bo'sh joy bo'lmasin (20 belgigacha)."
    title = p[1] if len(p) > 1 and p[1] else code
    flt = {"bot_id": bid, "code": code}
    a = await db.anime.find_one(flt)
    if not a:
        await db.anime.insert_one(
            {
                "bot_id": bid, "code": code, "title": title, "genre": "", "year": "",
                "desc": "", "poster": None, "episodes": [], "views": 0,
                "featured": False, "created": datetime.now(timezone.utc),
            }
        )
        a = {"episodes": []}
    num = max((e["num"] for e in a.get("episodes", [])), default=0) + 1
    kind = "video" if m.video else "document"
    await db.anime.update_one(flt, {"$push": {"episodes": {"num": num, "file_id": media.file_id, "kind": kind}}})
    return f"✅ Saqlandi: <code>{esc(code)}</code>, {num}-qism.\nFoydalanuvchi botga <code>{esc(code)}</code> deb yozsa, anime chiqadi."


@action(
    "q_channels",
    "2️⃣ Majburiy obuna kanallari",
    "Kanal qo'shish: <code>@kanal</code>\nOlib tashlash: <code>-@kanal</code>\n"
    "Bot kanalda admin bo'lishi shart. Foydalanuvchilar shu kanallarga obuna bo'lmaguncha botdan foydalana olmaydi.",
)
async def q_channels(m, bid, arg, uid):
    arg = arg.strip()
    remove = arg.startswith("-")
    ch = arg.lstrip("-").strip()
    if not ch.startswith("@") or len(ch) < 3:
        return "❌ Kanal @username ko'rinishida bo'lishi kerak."
    if remove:
        await db.settings.update_one({"bot_id": bid}, {"$pull": {"channels": ch}})
    else:
        try:
            member = await m.bot.get_chat_member(ch, bid)
        except Exception:
            return "❌ Kanal topilmadi yoki bot kanalga qo'shilmagan."
        if member.status not in ("administrator", "creator"):
            return "❌ Botni kanalda admin qiling."
        await db.settings.update_one({"bot_id": bid}, {"$addToSet": {"channels": ch}}, upsert=True)
    chs = (await get_settings(bid)).get("channels", [])
    listing = "\n".join(f"• {esc(c)}" for c in chs) or "—"
    return f"✅ Yangilandi.\n📡 <b>Hozirgi kanallar:</b>\n{listing}"


@action(
    "q_delete",
    "3️⃣ Videoni o'chirish",
    "Butun animeni o'chirish: <code>kod</code>\nFaqat bitta qismni o'chirish: <code>kod | qism raqami</code>",
)
async def q_delete(m, bid, arg, uid):
    p = [x.strip() for x in arg.split("|")]
    if not p[0]:
        return "❌ Kod yozing."
    if len(p) == 2:
        if not p[1].isdigit():
            return "❌ Qism raqami son bo'lishi kerak."
        r = await db.anime.update_one({"bot_id": bid, "code": p[0]}, {"$pull": {"episodes": {"num": int(p[1])}}})
        return f"✅ {esc(p[0])}: {p[1]}-qism o'chirildi." if r.modified_count else "❌ Topilmadi."
    r = await db.anime.delete_one({"bot_id": bid, "code": p[0]})
    return f"✅ <code>{esc(p[0])}</code> to'liq o'chirildi." if r.deleted_count else "❌ Bunday kod yo'q."


@action("q_list", "4️⃣ Yuklangan videolar ro'yxati")
async def q_list(m, bid, arg, uid):
    items = await db.anime.find({"bot_id": bid}).sort("created", -1).to_list(length=60)
    if not items:
        return "Hali video yuklanmagan."
    lines = []
    for a in items:
        nums = ", ".join(str(e["num"]) for e in sorted(a.get("episodes", []), key=lambda x: x["num"])) or "—"
        lines.append(f"<code>{esc(a['code'])}</code> — {esc(a['title'])}\n   🎞 Qismlar: {nums} | 👁 {a.get('views', 0)}")
    return f"📋 <b>Yuklangan videolar ({len(items)}):</b>\n" + "\n".join(lines)


# ============================================================ ADMIN FUNKSIYALAR: kontent (11)
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")


async def _set_field(bid: int, arg: str, field: str, label: str) -> str:
    p = [x.strip() for x in arg.split("|", 1)]
    if len(p) < 2 or not p[1]:
        return "❌ Format: <code>kod | qiymat</code>"
    r = await db.anime.update_one({"bot_id": bid, "code": p[0]}, {"$set": {field: p[1]}})
    return f"✅ {label} yangilandi." if r.matched_count else "❌ Anime topilmadi."


@action(
    "add_anime",
    "➕ Anime qo'shish",
    "Format:\n<code>kod | Nomi | Janr | Yil | Tavsif</code>\n(janr, yil, tavsif ixtiyoriy)",
)
async def add_anime(m, bid, arg, uid):
    p = [x.strip() for x in arg.split("|", 4)] + [""] * 5
    code, title, genre, year, desc = p[:5]
    if not CODE_RE.match(code) or not title:
        return "❌ Format noto'g'ri. Kod: lotin harf/raqam/-/_, 20 belgigacha."
    try:
        await db.anime.insert_one(
            {
                "bot_id": bid, "code": code, "title": title, "genre": genre,
                "year": year, "desc": desc, "poster": None, "episodes": [],
                "views": 0, "featured": False, "created": datetime.now(timezone.utc),
            }
        )
    except DuplicateKeyError:
        return "❌ Bu kod band."
    return f"✅ <b>{esc(title)}</b> qo'shildi. Endi poster va qismlarni yuklang."


@action("del_anime", "🗑 Anime o'chirish", "O'chirish uchun anime kodini yuboring:")
async def del_anime(m, bid, arg, uid):
    r = await db.anime.delete_one({"bot_id": bid, "code": arg})
    return "✅ O'chirildi." if r.deleted_count else "❌ Anime topilmadi."


@action("rename", "✏️ Nomini o'zgartirish", "Format: <code>kod | Yangi nom</code>")
async def rename(m, bid, arg, uid):
    return await _set_field(bid, arg, "title", "Nom")


@action("poster", "🖼 Poster qo'yish", "Rasm yuboring, izohiga anime <b>kodini</b> yozing:")
async def poster(m, bid, arg, uid):
    if not m.photo:
        return "❌ Rasm yuborishingiz kerak (izohda kod bilan)."
    r = await db.anime.update_one({"bot_id": bid, "code": arg}, {"$set": {"poster": m.photo[-1].file_id}})
    return "✅ Poster saqlandi." if r.matched_count else "❌ Anime topilmadi."


@action("desc", "📝 Tavsifni o'zgartirish", "Format: <code>kod | Yangi tavsif</code>")
async def desc(m, bid, arg, uid):
    return await _set_field(bid, arg, "desc", "Tavsif")


@action("genre", "🎭 Janrni o'zgartirish", "Format: <code>kod | Janr1, Janr2</code>")
async def genre(m, bid, arg, uid):
    return await _set_field(bid, arg, "genre", "Janr")


@action("year", "📅 Yilni o'zgartirish", "Format: <code>kod | 2024</code>")
async def year(m, bid, arg, uid):
    return await _set_field(bid, arg, "year", "Yil")


@action(
    "add_ep",
    "🎞 Qism qo'shish",
    "Video (yoki fayl) yuboring, izohiga yozing:\n<code>kod | qism raqami</code>",
)
async def add_ep(m, bid, arg, uid):
    p = [x.strip() for x in arg.split("|")]
    media = m.video or m.document
    if len(p) != 2 or not p[1].isdigit() or not media:
        return "❌ Video/fayl va izoh (<code>kod | raqam</code>) kerak."
    code, num = p[0], int(p[1])
    kind = "video" if m.video else "document"
    flt = {"bot_id": bid, "code": code}
    if not await db.anime.find_one(flt):
        return "❌ Anime topilmadi."
    await db.anime.update_one(flt, {"$pull": {"episodes": {"num": num}}})
    await db.anime.update_one(flt, {"$push": {"episodes": {"num": num, "file_id": media.file_id, "kind": kind}}})
    return f"✅ {code}: {num}-qism saqlandi."


@action("del_ep", "❌ Qism o'chirish", "Format: <code>kod | qism raqami</code>")
async def del_ep(m, bid, arg, uid):
    p = [x.strip() for x in arg.split("|")]
    if len(p) != 2 or not p[1].isdigit():
        return "❌ Format: <code>kod | raqam</code>"
    r = await db.anime.update_one({"bot_id": bid, "code": p[0]}, {"$pull": {"episodes": {"num": int(p[1])}}})
    return "✅ Qism o'chirildi." if r.modified_count else "❌ Topilmadi."


@action("list_anime", "📋 Anime ro'yxati")
async def list_anime(m, bid, arg, uid):
    items = await db.anime.find({"bot_id": bid}).sort("created", -1).to_list(length=60)
    if not items:
        return "Ro'yxat bo'sh."
    lines = [f"<code>{esc(a['code'])}</code> — {esc(a['title'])} ({len(a.get('episodes', []))} qism)" for a in items]
    return "📋 <b>Animelar:</b>\n" + "\n".join(lines)


@action("feature", "🌟 Tavsiya (toggle)", "Tavsiyaga qo'shish/olish uchun anime kodini yuboring:")
async def feature(m, bid, arg, uid):
    a = await db.anime.find_one({"bot_id": bid, "code": arg})
    if not a:
        return "❌ Anime topilmadi."
    new = not a.get("featured", False)
    await db.anime.update_one({"_id": a["_id"]}, {"$set": {"featured": new}})
    return "🌟 Tavsiyaga qo'shildi." if new else "Tavsiyadan olindi."


# ============================================================ ADMIN FUNKSIYALAR: tizim (9)
def _int(arg: str):
    arg = arg.strip()
    return int(arg) if arg.lstrip("-").isdigit() else None


@action("add_ch", "➕ Majburiy kanal qo'shish", "Kanal username ini yuboring (masalan <code>@kanalim</code>). Bot kanalda admin bo'lishi shart.")
async def add_ch(m, bid, arg, uid):
    if not arg.startswith("@"):
        return "❌ Kanal @username ko'rinishida bo'lishi kerak."
    try:
        member = await m.bot.get_chat_member(arg, bid)
    except Exception:
        return "❌ Kanal topilmadi yoki bot kanalga qo'shilmagan."
    if member.status not in ("administrator", "creator"):
        return "❌ Botni kanalda admin qiling."
    await db.settings.update_one({"bot_id": bid}, {"$addToSet": {"channels": arg}}, upsert=True)
    return f"✅ {esc(arg)} majburiy obunaga qo'shildi."


@action("del_ch", "➖ Kanalni olib tashlash", "Olib tashlanadigan kanal @username ini yuboring:")
async def del_ch(m, bid, arg, uid):
    r = await db.settings.update_one({"bot_id": bid}, {"$pull": {"channels": arg}})
    return "✅ Olib tashlandi." if r.modified_count else "❌ Bunday kanal yo'q."


@action("list_ch", "📡 Kanallar ro'yxati")
async def list_ch(m, bid, arg, uid):
    chs = (await get_settings(bid)).get("channels", [])
    return "📡 <b>Majburiy kanallar:</b>\n" + "\n".join(esc(c) for c in chs) if chs else "Kanallar yo'q."


@action("add_admin", "👑 Admin qo'shish", "Yangi admin Telegram ID sini yuboring:")
async def add_admin(m, bid, arg, uid):
    target = _int(arg)
    if target is None:
        return "❌ ID raqam bo'lishi kerak."
    await db.settings.update_one({"bot_id": bid}, {"$addToSet": {"admins": target}}, upsert=True)
    return f"✅ <code>{target}</code> admin qilindi."


@action("del_admin", "🚷 Adminni olib tashlash", "Admin Telegram ID sini yuboring:")
async def del_admin(m, bid, arg, uid):
    target = _int(arg)
    if target is None:
        return "❌ ID raqam bo'lishi kerak."
    if target == (await get_settings(bid)).get("owner"):
        return "❌ Bot egasini olib tashlab bo'lmaydi."
    r = await db.settings.update_one({"bot_id": bid}, {"$pull": {"admins": target}})
    return "✅ Olib tashlandi." if r.modified_count else "❌ Bunday admin yo'q."


@action("list_admins", "👥 Adminlar ro'yxati")
async def list_admins(m, bid, arg, uid):
    st = await get_settings(bid)
    lines = [f"👑 Ega: <code>{st.get('owner')}</code>"]
    lines += [f"• <code>{a}</code>" for a in st.get("admins", [])]
    return "\n".join(lines)


@action("welcome", "👋 Start matnini o'zgartirish", "Yangi /start xabari matnini yuboring (HTML qo'llab-quvvatlanadi):")
async def welcome(m, bid, arg, uid):
    if not arg:
        return "❌ Matn bo'sh bo'lmasligi kerak."
    await db.settings.update_one({"bot_id": bid}, {"$set": {"welcome": arg}}, upsert=True)
    return "✅ Start matni yangilandi."


@action("maintenance", "🛠 Texnik ish rejimi (toggle)")
async def maintenance(m, bid, arg, uid):
    new = not (await get_settings(bid)).get("maintenance", False)
    await db.settings.update_one({"bot_id": bid}, {"$set": {"maintenance": new}}, upsert=True)
    return "🛠 Texnik ish rejimi YOQILDI (faqat adminlar kira oladi)." if new else "✅ Bot hammaga ochiq."


@action("export", "💾 Ma'lumotlarni eksport (JSON)")
async def export(m, bid, arg, uid):
    anime = await db.anime.find({"bot_id": bid}, {"_id": 0}).to_list(length=None)
    users = await db.users.find({"bot_id": bid}, {"_id": 0}).to_list(length=None)
    data = json.dumps({"anime": anime, "users": users}, ensure_ascii=False, default=str, indent=1)
    await m.answer_document(BufferedInputFile(data.encode(), "export.json"), caption="💾 Eksport tayyor.")
    return None


# ============================================================ ADMIN FUNKSIYALAR: foydalanuvchilar (10)
def _uid(arg: str):
    arg = arg.strip()
    return int(arg) if arg.lstrip("-").isdigit() else None


@action("stats", "📊 Statistika")
async def stats(m, bid, arg, uid):
    users = await db.users.count_documents({"bot_id": bid})
    banned = await db.users.count_documents({"bot_id": bid, "banned": True})
    anime = await db.anime.count_documents({"bot_id": bid})
    agg = await db.anime.aggregate(
        [
            {"$match": {"bot_id": bid}},
            {"$group": {"_id": None, "eps": {"$sum": {"$size": "$episodes"}}, "views": {"$sum": "$views"}}},
        ]
    ).to_list(1)
    eps, views = (agg[0]["eps"], agg[0]["views"]) if agg else (0, 0)
    return (
        "📊 <b>Statistika</b>\n"
        f"👥 Foydalanuvchilar: {users}\n🚫 Bloklangan: {banned}\n"
        f"🎬 Animelar: {anime}\n🎞 Qismlar: {eps}\n👁 Ko'rishlar: {views}"
    )


@action("top", "🏆 Top animelar")
async def top(m, bid, arg, uid):
    items = await db.anime.find({"bot_id": bid}).sort("views", -1).to_list(length=10)
    if not items:
        return "Hozircha anime yo'q."
    lines = [f"{i}. {esc(a['title'])} — 👁 {a.get('views', 0)}" for i, a in enumerate(items, 1)]
    return "🏆 <b>Top 10:</b>\n" + "\n".join(lines)


@action("today", "🆕 Bugungi a'zolar")
async def today(m, bid, arg, uid):
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    flt = {"bot_id": bid, "joined": {"$gte": start}}
    n = await db.users.count_documents(flt)
    items = await db.users.find(flt).sort("joined", -1).to_list(length=20)
    lines = [f"• {esc(u.get('name'))} (<code>{u['user_id']}</code>)" for u in items]
    return f"🆕 Bugun qo'shilganlar: <b>{n}</b>\n" + "\n".join(lines)


@action("broadcast", "📢 Ommaviy xabar", "Barcha foydalanuvchilarga yuboriladigan xabarni yuboring (matn, rasm, video...):")
async def broadcast(m, bid, arg, uid):
    ok = fail = 0
    async for u in db.users.find({"bot_id": bid, "banned": {"$ne": True}}):
        try:
            await m.copy_to(u["user_id"])
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    return f"📢 Yuborildi: ✅ {ok} | ❌ {fail}"


@action("ban", "🚫 Ban qilish", "Foydalanuvchi ID sini yuboring:")
async def ban(m, bid, arg, uid):
    target = _uid(arg)
    if target is None:
        return "❌ ID raqam bo'lishi kerak."
    if await is_admin(bid, target):
        return "❌ Adminni bloklab bo'lmaydi."
    r = await db.users.update_one({"bot_id": bid, "user_id": target}, {"$set": {"banned": True}})
    return "🚫 Bloklandi." if r.matched_count else "❌ Foydalanuvchi topilmadi."


@action("unban", "✅ Unban qilish", "Foydalanuvchi ID sini yuboring:")
async def unban(m, bid, arg, uid):
    target = _uid(arg)
    if target is None:
        return "❌ ID raqam bo'lishi kerak."
    r = await db.users.update_one({"bot_id": bid, "user_id": target}, {"$set": {"banned": False}})
    return "✅ Blokdan chiqarildi." if r.matched_count else "❌ Foydalanuvchi topilmadi."


@action("user_info", "👤 Foydalanuvchi ma'lumoti", "Foydalanuvchi ID sini yuboring:")
async def user_info(m, bid, arg, uid):
    target = _uid(arg)
    u = await db.users.find_one({"bot_id": bid, "user_id": target}) if target else None
    if not u:
        return "❌ Foydalanuvchi topilmadi."
    uname = f"@{u['username']}" if u.get("username") else "-"
    return (
        f"👤 <b>{esc(u.get('name'))}</b> ({esc(uname)})\n"
        f"🆔 <code>{u['user_id']}</code>\n📅 Qo'shilgan: {u.get('joined'):%Y-%m-%d %H:%M}\n"
        f"🚫 Ban: {'ha' if u.get('banned') else 'yo`q'}\n⭐ Sevimlilar: {len(u.get('favs', []))}"
    )


@action("dm", "✉️ Foydalanuvchiga yozish", "Format: <code>user_id | xabar matni</code>")
async def dm(m, bid, arg, uid):
    p = [x.strip() for x in arg.split("|", 1)]
    target = _uid(p[0]) if p else None
    if target is None or len(p) < 2 or not p[1]:
        return "❌ Format: <code>user_id | matn</code>"
    try:
        await m.bot.send_message(target, p[1])
    except Exception as e:
        return f"❌ Yuborib bo'lmadi: {esc(e)}"
    return "✅ Yuborildi."


@action("banned_list", "📛 Bloklanganlar ro'yxati")
async def banned_list(m, bid, arg, uid):
    items = await db.users.find({"bot_id": bid, "banned": True}).to_list(length=50)
    if not items:
        return "Bloklanganlar yo'q."
    return "📛 <b>Bloklanganlar:</b>\n" + "\n".join(
        f"• {esc(u.get('name'))} (<code>{u['user_id']}</code>)" for u in items
    )


@action("search_admin", "🔍 Anime qidirish", "Anime nomi yoki kodini yozing:")
async def search_admin(m, bid, arg, uid):
    cur = db.anime.find(
        {"bot_id": bid, "$or": [{"code": arg}, {"title": {"$regex": re.escape(arg), "$options": "i"}}]}
    )
    items = await cur.to_list(length=20)
    if not items:
        return "Topilmadi."
    return "🔍 <b>Natija:</b>\n" + "\n".join(
        f"<code>{esc(a['code'])}</code> — {esc(a['title'])} (👁 {a.get('views', 0)}, 🎞 {len(a.get('episodes', []))})"
        for a in items
    )


# ============================================================ ADMIN PANEL (router)
class A(StatesGroup):
    wait = State()


def panel():
    kb = InlineKeyboardBuilder()
    for a in ACTIONS.values():
        kb.button(text=a.label, callback_data=f"adm:{a.key}")
    kb.adjust(2)
    return kb.as_markup()


def make_admin_router() -> Router:
    r = Router()

    @r.message(Command("admin"))
    async def open_panel(m: Message, state: FSMContext):
        await state.clear()
        if not await is_admin(m.bot.id, m.from_user.id):
            return await m.answer("⛔ Siz admin emassiz.")
        await m.answer(f"👑 <b>Admin panel</b> ({len(ACTIONS)} ta funksiya):", reply_markup=panel())

    @r.message(Command("cancel"), StateFilter("*"))
    async def cancel(m: Message, state: FSMContext):
        await state.clear()
        await m.answer("Bekor qilindi. Panel: /admin")

    @r.callback_query(F.data.startswith("adm:"))
    async def on_action(cb: CallbackQuery, state: FSMContext):
        bid = cb.bot.id
        if not await is_admin(bid, cb.from_user.id):
            return await cb.answer("⛔ Ruxsat yo'q", show_alert=True)
        item = ACTIONS.get(cb.data[4:])
        if not item:
            return await cb.answer("Noma'lum amal", show_alert=True)
        await cb.answer()
        if item.prompt is None:
            try:
                res = await item.func(cb.message, bid, "", cb.from_user.id)
            except Exception as e:
                res = f"❌ Xatolik: {esc(e)}"
            if res:
                await cb.message.answer(res)
        else:
            await state.set_state(A.wait)
            await state.update_data(key=item.key)
            await cb.message.answer(f"{item.prompt}\n\nBekor qilish: /cancel")

    @r.message(A.wait)
    async def on_input(m: Message, state: FSMContext):
        data = await state.get_data()
        await state.clear()
        bid = m.bot.id
        item = ACTIONS.get(data.get("key", ""))
        if not item or not await is_admin(bid, m.from_user.id):
            return
        arg = (m.text or m.caption or "").strip()
        try:
            res = await item.func(m, bid, arg, m.from_user.id)
        except Exception as e:
            res = f"❌ Xatolik: {esc(e)}"
        if res:
            await m.answer(res)

    return r


# ============================================================ FOYDALANUVCHI QISMI (anime bot)
MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🔎 Qidirish"), KeyboardButton(text="🔥 Top")],
        [KeyboardButton(text="🆕 Yangilar"), KeyboardButton(text="🎲 Tasodifiy")],
        [KeyboardButton(text="📚 Janrlar"), KeyboardButton(text="⭐ Sevimlilar")],
    ],
    resize_keyboard=True,
)


class S(StatesGroup):
    search = State()


async def register(user, bid: int):
    await db.users.update_one(
        {"bot_id": bid, "user_id": user.id},
        {
            "$set": {"name": user.full_name, "username": user.username},
            "$setOnInsert": {"joined": datetime.now(timezone.utc), "banned": False, "favs": []},
        },
        upsert=True,
    )


async def guard(event, bot) -> bool:
    """Ban, texnik ishlar va majburiy obunani tekshiradi."""
    bid = bot.id
    user = event.from_user
    msg = event.message if isinstance(event, CallbackQuery) else event
    await register(user, bid)
    if await is_admin(bid, user.id):
        return True
    u = await db.users.find_one({"bot_id": bid, "user_id": user.id}) or {}
    if u.get("banned"):
        await msg.answer("🚫 Siz bloklangansiz.")
        return False
    st = await get_settings(bid)
    if st.get("maintenance"):
        await msg.answer("🛠 Bot vaqtincha texnik ishlarda. Keyinroq urinib ko'ring.")
        return False
    missing = []
    for ch in st.get("channels", []):
        try:
            member = await bot.get_chat_member(ch, user.id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            pass
    if missing:
        kb = InlineKeyboardBuilder()
        for ch in missing:
            kb.button(text=f"➕ {ch}", url=f"https://t.me/{ch.lstrip('@')}")
        kb.button(text="✅ Tekshirish", callback_data="chk")
        kb.adjust(1)
        await msg.answer(
            "Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling:",
            reply_markup=kb.as_markup(),
        )
        return False
    return True


async def send_card(msg: Message, bid: int, code: str, uid: int):
    a = await db.anime.find_one({"bot_id": bid, "code": code})
    if not a:
        return await msg.answer("Anime topilmadi.")
    u = await db.users.find_one({"bot_id": bid, "user_id": uid}) or {}
    is_fav = code in u.get("favs", [])
    kb = InlineKeyboardBuilder()
    for e in sorted(a.get("episodes", []), key=lambda x: x["num"]):
        kb.button(text=str(e["num"]), callback_data=f"e:{code}:{e['num']}")
    kb.adjust(5)
    kb.row(
        InlineKeyboardButton(
            text="💔 Sevimlidan olish" if is_fav else "⭐ Sevimlilarga",
            callback_data=f"fav:{code}",
        )
    )
    text = (
        f"<b>{esc(a['title'])}</b>\n"
        f"🎭 {esc(a.get('genre') or '-')} | 📅 {esc(a.get('year') or '-')}\n"
        f"👁 {a.get('views', 0)} | 🎞 {len(a.get('episodes', []))} qism\n\n"
        f"{esc(a.get('desc', ''))}"
    )
    if a.get("poster"):
        await msg.answer_photo(a["poster"], caption=text[:1024], reply_markup=kb.as_markup())
    else:
        await msg.answer(text[:4096], reply_markup=kb.as_markup())


async def show_list(msg: Message, items: list, title: str):
    if not items:
        return await msg.answer("Hech narsa topilmadi.")
    kb = InlineKeyboardBuilder()
    for a in items:
        mark = "⭐ " if a.get("featured") else ""
        kb.button(text=f"{mark}{a['title']}", callback_data=f"a:{a['code']}")
    kb.adjust(1)
    await msg.answer(title, reply_markup=kb.as_markup())


async def do_search(msg: Message, bid: int, q: str):
    q = q.strip()
    exact = await db.anime.find_one({"bot_id": bid, "code": q})
    if exact:
        return await send_card(msg, bid, q, msg.from_user.id)
    cur = db.anime.find({"bot_id": bid, "title": {"$regex": re.escape(q), "$options": "i"}}).limit(20)
    await show_list(msg, await cur.to_list(length=20), f"🔎 «{esc(q)}» bo'yicha natijalar:")


def make_user_router() -> Router:
    r = Router()

    @r.message(CommandStart())
    async def start(m: Message, state: FSMContext):
        await state.clear()
        if not await guard(m, m.bot):
            return
        st = await get_settings(m.bot.id)
        text = st.get("welcome") or "👋 Anime botiga xush kelibsiz! Nomini yozing yoki menyudan tanlang."
        if await is_admin(m.bot.id, m.from_user.id):
            text += "\n\n👑 Admin panel: /admin"
        await m.answer(text, reply_markup=MENU)

    @r.callback_query(F.data == "chk")
    async def check(cb: CallbackQuery):
        if await guard(cb, cb.bot):
            await cb.message.answer("✅ Tasdiqlandi! Anime nomini yozing.", reply_markup=MENU)
        await cb.answer()

    @r.message(F.text == "🔎 Qidirish")
    async def ask(m: Message, state: FSMContext):
        if await guard(m, m.bot):
            await state.set_state(S.search)
            await m.answer("Anime nomi yoki kodini yozing:")

    @r.message(S.search, F.text)
    async def search_state(m: Message, state: FSMContext):
        await state.clear()
        if await guard(m, m.bot):
            await do_search(m, m.bot.id, m.text)

    @r.message(F.text == "🔥 Top")
    async def top(m: Message):
        if not await guard(m, m.bot):
            return
        cur = db.anime.find({"bot_id": m.bot.id}).sort([("featured", -1), ("views", -1)]).limit(10)
        await show_list(m, await cur.to_list(length=10), "🔥 Eng ko'p ko'rilganlar:")

    @r.message(F.text == "🆕 Yangilar")
    async def new(m: Message):
        if not await guard(m, m.bot):
            return
        cur = db.anime.find({"bot_id": m.bot.id}).sort("created", -1).limit(10)
        await show_list(m, await cur.to_list(length=10), "🆕 Yangi qo'shilganlar:")

    @r.message(F.text == "🎲 Tasodifiy")
    async def rnd(m: Message):
        if not await guard(m, m.bot):
            return
        items = await db.anime.aggregate(
            [{"$match": {"bot_id": m.bot.id}}, {"$sample": {"size": 1}}]
        ).to_list(1)
        if not items:
            return await m.answer("Hozircha anime yo'q.")
        await send_card(m, m.bot.id, items[0]["code"], m.from_user.id)

    @r.message(F.text == "📚 Janrlar")
    async def genres(m: Message):
        if not await guard(m, m.bot):
            return
        raw = await db.anime.distinct("genre", {"bot_id": m.bot.id})
        found = sorted({g.strip() for x in raw if x for g in x.split(",") if g.strip()})
        if not found:
            return await m.answer("Janrlar hali yo'q.")
        kb = InlineKeyboardBuilder()
        for g in found[:60]:
            kb.button(text=g, callback_data=f"g:{g[:20]}")
        kb.adjust(3)
        await m.answer("📚 Janrni tanlang:", reply_markup=kb.as_markup())

    @r.message(F.text == "⭐ Sevimlilar")
    async def favs(m: Message):
        if not await guard(m, m.bot):
            return
        u = await db.users.find_one({"bot_id": m.bot.id, "user_id": m.from_user.id}) or {}
        codes = u.get("favs", [])
        cur = db.anime.find({"bot_id": m.bot.id, "code": {"$in": codes}})
        await show_list(m, await cur.to_list(length=100), "⭐ Sevimlilaringiz:")

    @r.callback_query(F.data.startswith("g:"))
    async def by_genre(cb: CallbackQuery):
        if not await guard(cb, cb.bot):
            return await cb.answer()
        g = cb.data[2:]
        cur = db.anime.find(
            {"bot_id": cb.bot.id, "genre": {"$regex": re.escape(g), "$options": "i"}}
        ).limit(30)
        await show_list(cb.message, await cur.to_list(length=30), f"📚 {esc(g)}:")
        await cb.answer()

    @r.callback_query(F.data.startswith("a:"))
    async def open_anime(cb: CallbackQuery):
        if not await guard(cb, cb.bot):
            return await cb.answer()
        await send_card(cb.message, cb.bot.id, cb.data[2:], cb.from_user.id)
        await cb.answer()

    @r.callback_query(F.data.startswith("fav:"))
    async def fav(cb: CallbackQuery):
        if not await guard(cb, cb.bot):
            return await cb.answer()
        code = cb.data[4:]
        flt = {"bot_id": cb.bot.id, "user_id": cb.from_user.id}
        u = await db.users.find_one(flt) or {}
        if code in u.get("favs", []):
            await db.users.update_one(flt, {"$pull": {"favs": code}})
            await cb.answer("Sevimlilardan olib tashlandi")
        else:
            await db.users.update_one(flt, {"$addToSet": {"favs": code}})
            await cb.answer("⭐ Sevimlilarga qo'shildi")

    @r.callback_query(F.data.startswith("e:"))
    async def episode(cb: CallbackQuery):
        if not await guard(cb, cb.bot):
            return await cb.answer()
        _, code, num = cb.data.split(":")
        bid = cb.bot.id
        a = await db.anime.find_one({"bot_id": bid, "code": code})
        ep = next((x for x in (a or {}).get("episodes", []) if x["num"] == int(num)), None)
        if not ep:
            return await cb.answer("Qism topilmadi", show_alert=True)
        cap = f"🎬 {esc(a['title'])} — {num}-qism"
        if ep.get("kind") == "document":
            await cb.message.answer_document(ep["file_id"], caption=cap)
        else:
            await cb.message.answer_video(ep["file_id"], caption=cap)
        await db.anime.update_one({"bot_id": bid, "code": code}, {"$inc": {"views": 1}})
        await cb.answer()

    # Oxirida: oddiy matn = qidiruv
    @r.message(StateFilter(None), F.text, ~F.text.startswith("/"))
    async def fallback(m: Message):
        if await guard(m, m.bot):
            await do_search(m, m.bot.id, m.text)

    return r


# ============================================================ ANIME BOT DISPATCHER
def build_dispatcher() -> Dispatcher:
    """Har bir anime bot uchun alohida Dispatcher (routerlar har safar yangidan yaratiladi)."""
    dp = Dispatcher()
    dp.include_router(make_admin_router())  # admin avval: FSM kiritishlari ustun
    dp.include_router(make_user_router())
    return dp


# ============================================================ BUILDER BOT (bot yasovchi)
TOKEN_RE = re.compile(r"^\d{6,12}:[\w-]{30,}$")


BUILDER_MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="➕ Bot yaratish"), KeyboardButton(text="🤖 Botlarim")],
              [KeyboardButton(text="ℹ️ Yordam")]],
    resize_keyboard=True,
)


HELP = (
    "ℹ️ <b>Qanday ishlaydi?</b>\n"
    "1. @BotFather ga kiring, <code>/newbot</code> yuboring va yangi bot yarating.\n"
    "2. BotFather bergan <b>tokenni</b> shu yerga yuboring.\n"
    "3. Botingiz darhol ishga tushadi. Unda <code>/admin</code> buyrug'i bilan "
    "admin panelni oching."
)


class B(StatesGroup):
    token = State()


def make_builder_router(runner) -> Router:
    r = Router()

    @r.message(CommandStart())
    async def start(m: Message, state: FSMContext):
        await state.clear()
        await m.answer("🎌 <b>Anime bot yasovchi</b>\nO'z anime botingizni bir daqiqada yarating!", reply_markup=BUILDER_MENU)

    @r.message(F.text == "ℹ️ Yordam")
    async def help_(m: Message):
        await m.answer(HELP)

    @r.message(F.text == "➕ Bot yaratish")
    async def new_bot(m: Message, state: FSMContext):
        n = await db.bots.count_documents({"owner": m.from_user.id})
        if n >= MAX_BOTS_PER_USER and m.from_user.id not in SUPER_ADMINS:
            return await m.answer(f"❌ Limit: {MAX_BOTS_PER_USER} ta bot.")
        await state.set_state(B.token)
        await m.answer(HELP + "\n\nTokenni yuboring (bekor qilish: /cancel):")

    @r.message(Command("cancel"))
    async def cancel(m: Message, state: FSMContext):
        await state.clear()
        await m.answer("Bekor qilindi.", reply_markup=BUILDER_MENU)

    @r.message(B.token, F.text)
    async def got_token(m: Message, state: FSMContext):
        token = m.text.strip()
        try:
            await m.delete()  # token chatda qolmasligi uchun
        except Exception:
            pass
        if not TOKEN_RE.match(token):
            return await m.answer("❌ Token formati noto'g'ri. Qayta yuboring yoki /cancel.")
        tb = Bot(token)
        try:
            me = await tb.get_me()
        except Exception:
            return await m.answer("❌ Token yaroqsiz. Qayta yuboring yoki /cancel.")
        finally:
            await tb.session.close()
        if await db.bots.find_one({"bot_id": me.id}):
            return await m.answer("❌ Bu bot allaqachon ulangan.")
        await db.bots.insert_one(
            {"bot_id": me.id, "token": token, "username": me.username,
             "owner": m.from_user.id, "created": datetime.now(timezone.utc)}
        )
        await db.settings.update_one(
            {"bot_id": me.id},
            {"$set": {"owner": m.from_user.id}, "$setOnInsert": {"admins": [], "channels": [], "maintenance": False}},
            upsert=True,
        )
        await runner.start(token)
        await state.clear()
        await m.answer(
            f"✅ Tayyor! @{me.username} ishga tushdi.\nUni ochib <code>/start</code> va <code>/admin</code> yuboring.",
            reply_markup=BUILDER_MENU,
        )

    @r.message(F.text == "🤖 Botlarim")
    async def my_bots(m: Message):
        bots = await db.bots.find({"owner": m.from_user.id}).to_list(length=50)
        if not bots:
            return await m.answer("Sizda hali bot yo'q.")
        kb = InlineKeyboardBuilder()
        for b in bots:
            kb.button(text=f"🗑 @{b['username']}", callback_data=f"del:{b['bot_id']}")
        kb.adjust(1)
        await m.answer("🤖 Botlaringiz (o'chirish uchun bosing):", reply_markup=kb.as_markup())

    @r.callback_query(F.data.startswith("del:"))
    async def ask_delete(cb: CallbackQuery):
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Ha, o'chirish", callback_data="ydel:" + cb.data[4:])
        kb.button(text="Bekor", callback_data="ndel")
        await cb.message.answer("⚠️ Bot va uning barcha ma'lumotlari o'chadi. Davom etasizmi?", reply_markup=kb.as_markup())
        await cb.answer()

    @r.callback_query(F.data == "ndel")
    async def no_delete(cb: CallbackQuery):
        await cb.message.edit_text("Bekor qilindi.")
        await cb.answer()

    @r.callback_query(F.data.startswith("ydel:"))
    async def do_delete(cb: CallbackQuery):
        bid = int(cb.data[5:])
        b = await db.bots.find_one({"bot_id": bid})
        if not b or (b["owner"] != cb.from_user.id and cb.from_user.id not in SUPER_ADMINS):
            return await cb.answer("⛔ Ruxsat yo'q", show_alert=True)
        await runner.stop(bid)
        for col in (db.bots, db.settings, db.anime, db.users):
            await col.delete_many({"bot_id": bid})
        await cb.message.edit_text(f"🗑 @{b['username']} o'chirildi.")
        await cb.answer()

    @r.message(Command("stats"))
    async def stats(m: Message):
        if m.from_user.id not in SUPER_ADMINS:
            return
        await m.answer(
            f"📊 Botlar: {await db.bots.count_documents({})}\n"
            f"👥 Foydalanuvchilar (jami): {await db.users.count_documents({})}\n"
            f"🎬 Animelar (jami): {await db.anime.count_documents({})}"
        )

    return r


# ============================================================ RUNNER (ko'p botlarni parallel ishga tushirish)
log = logging.getLogger("runner")


class Runner:
    """Yaratilgan anime botlarni bitta jarayonda parallel polling bilan ishga tushiradi."""

    def __init__(self):
        self.tasks: dict[int, asyncio.Task] = {}

    async def start(self, token: str) -> int:
        bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        bid = bot.id
        if bid in self.tasks and not self.tasks[bid].done():
            await bot.session.close()
            return bid
        dp = build_dispatcher()

        async def _run():
            try:
                await bot.delete_webhook(drop_pending_updates=False)
                await dp.start_polling(bot, handle_signals=False)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Bot %s to'xtadi", bid)
            finally:
                await bot.session.close()

        self.tasks[bid] = asyncio.create_task(_run())
        return bid

    async def stop(self, bid: int):
        task = self.tasks.pop(bid, None)
        if task:
            task.cancel()


# ============================================================ ISHGA TUSHIRISH
async def main():
    logging.basicConfig(level=logging.INFO)
    await init_db()

    runner = Runner()
    async for b in db.bots.find({}):  # avval yaratilgan botlarni qayta ishga tushirish
        try:
            await runner.start(b["token"])
        except Exception:
            logging.exception("Bot @%s ishga tushmadi", b.get("username"))

    builder = Bot(BUILDER_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(make_builder_router(runner))
    await dp.start_polling(builder)


if __name__ == "__main__":
    asyncio.run(main())
