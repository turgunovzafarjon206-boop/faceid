"""Xodimlar uchun handlerlar: ro'yxatdan o'tish, FaceID hisobotlari, Mening ma'lumotlarim."""
import datetime as dt
import calendar
from aiogram import Router, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import db
import reports
import keyboards as kb
from config import ADMIN_IDS, TZ

router = Router()


class UserState(StatesGroup):
    wait_phone = State()
    wait_date = State()
    hr_wait = State()
    exreq_date = State()
    exreq_kind = State()
    exreq_reason = State()


def today_str():
    return dt.datetime.now(TZ).strftime("%Y-%m-%d")


async def _need_emp(obj):
    uid = obj.from_user.id
    emp = await db.get_employee_by_telegram(uid)
    if not emp:
        target = obj.message if isinstance(obj, CallbackQuery) else obj
        await target.answer("Avval /start bosib ro'yxatdan o'ting.")
    return emp


# ==================== Ro'yxatdan o'tish ====================
@router.message(CommandStart())
async def start(msg: Message, state: FSMContext):
    await state.clear()
    emp = await db.get_employee_by_telegram(msg.from_user.id)
    if emp:
        extra = "\n\n🔐 Admin: /admin" if msg.from_user.id in ADMIN_IDS else ""
        await msg.answer(
            f"Assalomu alaykum, {emp['first_name']}! 👋\nQuyidagi menyudan foydalaning." + extra,
            reply_markup=kb.user_menu())
        return
    await msg.answer(
        "Assalomu alaykum! 👋\n\nBotdan foydalanish uchun pastdagi tugma orqali "
        "telefon raqamingizni yuboring.",
        reply_markup=kb.contact_kb())
    await state.set_state(UserState.wait_phone)


@router.message(F.chat.type == "private", F.contact)
async def got_contact(msg: Message, state: FSMContext):
    # Faqat o'z raqami: Telegram kontaktdagi user_id yuboruvchiniki bo'lishi shart
    if msg.contact.user_id != msg.from_user.id:
        await msg.answer("❌ Faqat o'zingizning raqamingizni pastdagi tugma orqali yuboring.",
                         reply_markup=kb.contact_kb())
        return
    await _register(msg, state, msg.contact.phone_number)


@router.message(UserState.wait_phone, F.text)
async def got_phone_text(msg: Message, state: FSMContext):
    await msg.answer("Raqamni qo'lda yozib bo'lmaydi. «📱 Telefon raqamni yuborish» tugmasini bosing.",
                     reply_markup=kb.contact_kb())


# ==================== 🚪 Akkauntdan chiqish ====================
@router.message(Command("logout"))
@router.message(F.text == "🚪 Akkauntdan chiqish")
async def logout_ask(msg: Message, state: FSMContext):
    await state.clear()
    if not await _need_emp(msg):
        return
    await msg.answer(
        "Akkauntdan chiqasizmi? Chiqqaningizdan keyin kirish-chiqish xabarlari va rasmlar kelmaydi.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Ha, chiqish", callback_data="u:logout")]]))


@router.callback_query(F.data == "u:logout")
async def logout_do(cb: CallbackQuery, state: FSMContext):
    await db.unbind_telegram(cb.from_user.id)
    await state.clear()
    await cb.message.answer("🚪 Akkauntdan chiqdingiz. Qayta kirish uchun /start bosing.",
                            reply_markup=ReplyKeyboardRemove())
    await cb.answer()


async def _register(msg, state, phone):
    emp = await db.get_employee_by_phone(phone)
    if not emp:
        await msg.answer("❌ Bu raqam bazada topilmadi.\n"
                         "Administrator sizni tizimga qo'shganiga ishonch hosil qiling.")
        return
    await db.bind_telegram(emp["id"], msg.from_user.id)
    await state.clear()
    extra = "\n\n🔐 Admin: /admin" if msg.from_user.id in ADMIN_IDS else ""
    await msg.answer(
        f"✅ Muvaffaqiyatli! Xush kelibsiz, {emp['first_name']} {emp['last_name']}." + extra,
        reply_markup=kb.user_menu())


# ==================== 📷 FaceID bo'limi ====================
@router.message(F.text == "📷 FaceID")
async def m_faceid(msg: Message):
    if await _need_emp(msg):
        await msg.answer("📷 FaceID — hisobot turini tanlang:", reply_markup=kb.user_faceid_kb())


@router.callback_query(F.data == "u:today")
async def cb_today(cb: CallbackQuery):
    emp = await _need_emp(cb)
    if emp:
        await cb.message.answer(await reports.daily_text(emp, today_str()))
    await cb.answer()


@router.callback_query(F.data == "u:month")
async def cb_month(cb: CallbackQuery):
    emp = await _need_emp(cb)
    if emp:
        now = dt.datetime.now(TZ)
        first = now.replace(day=1).strftime("%Y-%m-%d")
        last = now.replace(day=calendar.monthrange(now.year, now.month)[1]).strftime("%Y-%m-%d")
        await cb.message.answer(await reports.period_text(emp, first, last, "Oylik hisobot"))
    await cb.answer()


@router.callback_query(F.data == "u:months")
async def cb_months(cb: CallbackQuery):
    if await _need_emp(cb):
        await cb.message.answer("Qaysi oy?", reply_markup=kb.months_kb("umon", reports.months_list(12)))
    await cb.answer()


@router.callback_query(F.data.startswith("umon:"))
async def cb_month_pick(cb: CallbackQuery):
    emp = await _need_emp(cb)
    if emp:
        ym = cb.data.split(":")[1]
        first, last = reports.month_bounds(ym)
        await cb.message.answer(await reports.period_text(emp, first, last, "Oylik hisobot"))
    await cb.answer()


@router.callback_query(F.data == "u:date")
async def cb_date(cb: CallbackQuery, state: FSMContext):
    if await _need_emp(cb):
        await state.set_state(UserState.wait_date)
        await cb.message.answer("Sanani yuboring (format: YYYY-MM-DD, masalan 2026-08-15):")
    await cb.answer()


@router.message(UserState.wait_date, F.text)
async def got_date(msg: Message, state: FSMContext):
    emp = await _need_emp(msg)
    if not emp:
        return await state.clear()
    try:
        d = dt.datetime.strptime(msg.text.strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        await msg.answer("❌ Noto'g'ri format. Masalan: 2026-08-15")
        return
    await state.clear()
    await msg.answer(await reports.daily_text(emp, d))


# ==================== 👤 Mening ma'lumotlarim ====================
@router.message(F.text == "👤 Mening ma'lumotlarim")
async def m_myinfo(msg: Message):
    if await _need_emp(msg):
        await msg.answer("👤 Mening ma'lumotlarim:", reply_markup=kb.user_myinfo_kb())


@router.callback_query(F.data == "u:info:view")
async def cb_info_view(cb: CallbackQuery):
    emp = await _need_emp(cb)
    if emp:
        late = "hisoblanadi" if emp["count_late"] else "hisoblanmaydi"
        txt = (f"👤 Username: {db.full_name(emp)}\n"
               + (f"💼 Lavozim: {db.position_label(emp)}\n" if db.position_label(emp) else "") +
               f"📞 Telefon: {emp['phone']}\n"
               f"🕐 Ish grafigi: {db.schedule_label(emp)}\n"
               f"⏰ Kechikish: {late}")
        subs = await db.employee_submissions(emp["id"])
        if subs:
            txt += "\n\n📋 To'ldirilgan ma'lumotlar:"
            for s in subs:
                if s["kind"] == "text":
                    txt += f"\n• {s['title']}: {s['content']}"
                elif s["kind"] == "photo":
                    txt += f"\n• {s['title']}: 🖼 rasm"
                else:
                    txt += f"\n• {s['title']}: 📎 fayl"
        await cb.message.answer(txt)
    await cb.answer()


@router.callback_query(F.data == "u:info:edit")
async def cb_info_edit(cb: CallbackQuery):
    emp = await _need_emp(cb)
    if emp:
        reqs = await db.requests_for_employee(emp)
        await cb.message.answer(
            ("Nimani o'zgartirmoqchisiz?\n(Ma'lumotni bosib, yangi qiymatni yuboring.)"
             if reqs else "Hozircha to'ldiradigan ma'lumot yo'q.")
            + "\nTelefon raqamni faqat admin o'zgartiradi.",
            reply_markup=kb.user_data_edit_kb(reqs))
    await cb.answer()


# ==================== ✉️ HR bo'limiga xabar ====================
@router.callback_query(F.data == "hruser")
async def hr_user_reply(cb: CallbackQuery, state: FSMContext):
    emp = await db.get_employee_by_telegram(cb.from_user.id)
    if not emp:
        return await cb.answer("Avval /start", show_alert=True)
    await state.set_state(UserState.hr_wait)
    await cb.message.answer("HR bo'limiga javobingizni yozing (matn, rasm yoki fayl):")
    await cb.answer()


@router.message(F.text == "✉️ HR bo'limiga xabar")
async def hr_start(msg: Message, state: FSMContext):
    if not await _need_emp(msg):
        return
    await state.set_state(UserState.hr_wait)
    await msg.answer("HR bo'limiga yubormoqchi bo'lgan xabaringizni yozing "
                     "(matn, rasm yoki fayl bo'lishi mumkin):")


@router.message(UserState.hr_wait)
async def hr_send(msg: Message, state: FSMContext):
    emp = await db.get_employee_by_telegram(msg.from_user.id)
    await state.clear()
    if not emp:
        await msg.answer("Avval /start bosib ro'yxatdan o'ting.")
        return
    import admin_handlers
    ids = admin_handlers.all_admin_ids()
    who = f"{db.full_name(emp)} ({emp['phone']})"
    header = f"📩 HR bo'limiga xabar\n{who}:"
    btn = kb.hr_reply_kb(msg.from_user.id)
    sent = 0
    for aid in ids:
        try:
            if msg.photo:
                await msg.bot.send_photo(aid, msg.photo[-1].file_id,
                                         caption=f"{header}\n{msg.caption or ''}", reply_markup=btn)
            elif msg.document:
                await msg.bot.send_document(aid, msg.document.file_id,
                                            caption=f"{header}\n{msg.caption or ''}", reply_markup=btn)
            elif msg.text:
                await msg.bot.send_message(aid, f"{header}\n{msg.text}", reply_markup=btn)
            else:
                continue
            sent += 1
        except Exception:
            pass
    if sent:
        await msg.answer("✅ Xabaringiz HR bo'limiga yuborildi. Tez orada javob beriladi.",
                         reply_markup=kb.user_menu())
    else:
        await msg.answer("❌ Hozircha admin mavjud emas.", reply_markup=kb.user_menu())


# ==================== 📝 Jarima hisoblamaslik so'rash ====================
import re as _re


def _parse_uz_day(text):
    """'2-sentyabr' / '2 sentyabr' / '2-sent' -> 'YYYY-MM-DD' (joriy yil). Boshqa format -> None."""
    m = _re.fullmatch(r"\s*(\d{1,2})\s*[-\s]\s*([^\d\s.,/-]+)\s*", text or "")
    if not m:
        return None
    import group_handlers
    month = group_handlers._month_from_word(m.group(2))
    if not month:
        return None
    year = dt.datetime.now(TZ).year
    try:
        return dt.date(year, month, int(m.group(1))).isoformat()
    except ValueError:
        return None


def _exreq_months_kb(year):
    today = dt.datetime.now(TZ).date()
    return kb.cal_months_kb("xr", year, max_ym=today.strftime("%Y-%m"), min_year=today.year - 1)


@router.message(F.text == "📝 Jarima hisoblamaslik so'rash")
async def exreq_start(msg: Message, state: FSMContext):
    if not await _need_emp(msg):
        return
    await state.set_state(UserState.exreq_date)
    year = dt.datetime.now(TZ).year
    await msg.answer(f"📝 Qaysi kun uchun jarima hisoblanmasligini so'raysiz?\n"
                     f"🗓 Oyni tanlang ({year}):",
                     reply_markup=_exreq_months_kb(year))


@router.callback_query(F.data.startswith("xry:"))
async def exreq_year(cb: CallbackQuery, state: FSMContext):
    year = int(cb.data.split(":")[1])
    await state.set_state(UserState.exreq_date)
    try:
        await cb.message.edit_text(f"📝 Qaysi kun uchun jarima hisoblanmasligini so'raysiz?\n"
                                   f"🗓 Oyni tanlang ({year}):",
                                   reply_markup=_exreq_months_kb(year))
    except Exception:
        pass
    await cb.answer()


@router.callback_query(F.data.startswith("xrm:"))
async def exreq_month(cb: CallbackQuery, state: FSMContext):
    ym = cb.data.split(":")[1]
    y, m = int(ym[:4]), int(ym[5:7])
    await state.set_state(UserState.exreq_date)
    today = dt.datetime.now(TZ).date().isoformat()
    try:
        await cb.message.edit_text(f"🗓 {reports.UZ_MONTHS[m].capitalize()} {y} — kunni tanlang:",
                                   reply_markup=kb.cal_days_kb("xr", ym, max_day=today))
    except Exception:
        pass
    await cb.answer()


@router.callback_query(F.data.startswith("xrd:"))
async def exreq_day_pick(cb: CallbackQuery, state: FSMContext):
    day = cb.data.split(":")[1]
    await state.update_data(exreq_day=day)
    await state.set_state(UserState.exreq_kind)
    try:
        await cb.message.edit_text(f"📅 Tanlangan kun: {reports.uz_date(day)}")
    except Exception:
        pass
    await cb.message.answer(_KIND_ASK.format(day=reports.uz_date(day)), reply_markup=kb.exreq_kind_kb())
    await cb.answer()


_KIND_ASK = "📅 {day}\nJarima qaysi qism uchun hisoblanmasin?"
KIND_NAMES = {"in": "Kirish (kech qolish)", "out": "Chiqish (vaqtli ketish)"}


@router.callback_query(F.data.startswith("xrk:"))
async def exreq_kind_pick(cb: CallbackQuery, state: FSMContext):
    kind = cb.data.split(":")[1]
    data = await state.get_data()
    day = data.get("exreq_day")
    if kind not in KIND_NAMES or not day:
        await cb.answer("Qaytadan boshlang", show_alert=True)
        return
    await state.update_data(exreq_kind=kind)
    await state.set_state(UserState.exreq_reason)
    try:
        await cb.message.edit_text(f"📅 {reports.uz_date(day)}\n🔖 {KIND_NAMES[kind]}")
    except Exception:
        pass
    await cb.message.answer("Endi sababini yozing:")
    await cb.answer()


@router.message(UserState.exreq_kind, F.text)
async def exreq_kind_text(msg: Message, state: FSMContext):
    t = msg.text.strip()
    kind = "in" if t.startswith("1") else "out" if t.startswith("2") else None
    if not kind:
        await msg.answer("👆 «Kirish uchun» yoki «Chiqish uchun» tugmasini bosing.",
                         reply_markup=kb.exreq_kind_kb())
        return
    await state.update_data(exreq_kind=kind)
    await state.set_state(UserState.exreq_reason)
    await msg.answer(f"🔖 {KIND_NAMES[kind]}\nEndi sababini yozing:")


@router.message(UserState.exreq_date, F.text)
async def exreq_date(msg: Message, state: FSMContext):
    # Qo'lda yozilsa ham qabul qilinadi (masalan: 2-sentyabr)
    day = _parse_uz_day(msg.text)
    if not day:
        await msg.answer("👆 Iltimos, yuqoridagi kalendardan kunni tanlang.")
        return
    await state.update_data(exreq_day=day)
    await state.set_state(UserState.exreq_kind)
    await msg.answer(_KIND_ASK.format(day=reports.uz_date(day)), reply_markup=kb.exreq_kind_kb())


@router.message(UserState.exreq_reason, F.text)
async def exreq_reason(msg: Message, state: FSMContext):
    emp = await db.get_employee_by_telegram(msg.from_user.id)
    data = await state.get_data()
    day = data.get("exreq_day")
    kind = data.get("exreq_kind")
    await state.clear()
    if not emp or not day or kind not in KIND_NAMES:
        await msg.answer("Qaytadan urinib ko'ring.", reply_markup=kb.user_menu())
        return
    reason = msg.text.strip()[:1000]
    req_id = await db.create_exempt_request(emp["id"], day, reason, kind)

    import admin_handlers
    fine = await reports.day_fine(emp, day, kind)
    role = await db.get_role(emp["id"])
    dep = ""
    if emp.get("department_id"):
        d = await db.get_department(emp["department_id"])
        dep = f" — 🏢 {d['name']}" if d else ""
    role_txt = f" ({db.ROLE_NAMES[role]})" if role else ""
    summary = await reports.daily_text(emp, day, for_admin=True)
    text = (f"📝 <b>Jarima hisoblamaslik so'rovi</b>\n\n"
            f"👤 {db.full_name(emp)}{role_txt}{dep}\n"
            f"📅 Sana: {reports.uz_date(day)}\n"
            f"🔖 Turi: <b>{KIND_NAMES[kind]}</b>\n"
            f"💰 Shu qism uchun jarima: <b>{reports.fmt_sum(fine)} so'm</b>\n"
            f"💬 Sabab: {reason}\n\n"
            f"— O'sha kungi qayd —\n{summary}")
    recipients = await admin_handlers.exreq_recipients(emp)
    sent_roles = set()
    for chat_id, rtype in recipients.items():
        try:
            m = await msg.bot.send_message(chat_id, text, reply_markup=kb.exreq_admin_kb(req_id))
            await db.add_exreq_message(req_id, chat_id, m.message_id, text)
            sent_roles.add(rtype)
        except Exception:
            pass
    if not sent_roles:
        await msg.answer("❌ So'rovni qabul qiladigan mas'ul topilmadi.", reply_markup=kb.user_menu())
        return
    who = []
    if "head" in sent_roles:
        who.append("bo'lim rahbaringizga")
    if "manager" in sent_roles:
        who.append("menejerga")
    if "admin" in sent_roles:
        who.append("adminga")
    await msg.answer(f"✅ So'rovingiz {', '.join(who)} yuborildi.\n"
                     f"🔖 {KIND_NAMES[kind]}\n"
                     f"💰 {reports.uz_date(day)} kungi jarima (shu qism): {reports.fmt_sum(fine)} so'm\n"
                     "Qaror chiqqach sizga xabar keladi.", reply_markup=kb.user_menu())
