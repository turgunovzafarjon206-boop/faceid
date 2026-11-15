"""Guruh buyruqlari: bot guruhga qo'shilib ADMIN qilinsa, javobni o'sha guruhga yuboradi.

  /jarima <filial> [oy]   — filial xodimlarining shu oydagi jarimalari
  /jamoa  <filial>        — filial xodimlari ro'yxati
  /hafta [o'tgan | sana] [filial] — shu haftada kech qolgan va vaqtli ketganlar
  /oy    [oy] [filial]           — shu oyda kech qolgan va vaqtli ketganlar

Oy ko'rinishlari: sentyabr | sentyabr 2026 | 09.2026 | 2026-09 | (yozilmasa — joriy oy)

Kim ishlata oladi: bot adminlari va guruh adminlari.
Hamma a'zolarga ochish uchun Railway Variables: GROUP_CMD_ALL = 1
"""
import os
import re
import datetime as dt

from aiogram import Router, F
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

import db
import reports
from config import TZ

router = Router()

ALLOW_ALL = os.getenv("GROUP_CMD_ALL", "").strip() == "1"
_ADMIN_STATUSES = (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)

UZ_MONTH_KEYS = {
    "yanvar": 1, "fevral": 2, "mart": 3, "aprel": 4, "may": 5, "iyun": 6,
    "iyul": 7, "avgust": 8, "sentyabr": 9, "oktyabr": 10, "noyabr": 11, "dekabr": 12,
    "январь": 1, "февраль": 2, "март": 3, "апрель": 4, "май": 5, "июнь": 6,
    "июль": 7, "август": 8, "сентябрь": 9, "октябрь": 10, "ноябрь": 11, "декабрь": 12,
}


def _norm(s):
    s = str(s).lower()
    for ch in "'`ʻʼ’‘":
        s = s.replace(ch, "")
    return " ".join(s.split())


def _month_from_word(w):
    w = _norm(w)
    if len(w) < 3:
        return None
    hits = {m for k, m in UZ_MONTH_KEYS.items() if k.startswith(w) or w.startswith(k)}
    return hits.pop() if len(hits) == 1 else None


def parse_branch_and_month(args):
    """'Uchtepa filiali sentyabr 2026' -> ('Uchtepa filiali', '2026-09')."""
    toks = (args or "").split()
    now = dt.datetime.now(TZ)
    year, month = None, None
    if toks:
        t = toks[-1]
        m1 = re.fullmatch(r"(\d{1,2})[./-](20\d{2})", t)          # 09.2026
        m2 = re.fullmatch(r"(20\d{2})[./-](\d{1,2})", t)          # 2026-09
        if m1 and 1 <= int(m1.group(1)) <= 12:
            month, year = int(m1.group(1)), int(m1.group(2)); toks.pop()
        elif m2 and 1 <= int(m2.group(2)) <= 12:
            year, month = int(m2.group(1)), int(m2.group(2)); toks.pop()
        else:
            if re.fullmatch(r"20\d{2}", t) and len(toks) >= 2:  # ... sentyabr 2026
                year = int(t); toks.pop()
            if toks:
                mw = _month_from_word(toks[-1])
                if mw:
                    month = mw; toks.pop()
                elif year is not None:                          # yil bor, oy yo'q — qaytaramiz
                    toks.append(str(year)); year = None
    if month is None:
        month, year = now.month, now.year
    elif year is None:
        year = now.year
    return " ".join(toks).strip(), f"{year}-{month:02d}"


async def find_branch(query):
    """Qaytaradi: (branch | None, variantlar_ro'yxati)."""
    branches = await db.list_branches()
    q = _norm(query)
    if not q:
        return None, branches
    strip_w = lambda s: _norm(s).replace("filiali", "").replace("filial", "").strip()
    exact = [b for b in branches if _norm(b["name"]) == q or strip_w(b["name"]) == strip_w(q)]
    if len(exact) == 1:
        return exact[0], []
    part = [b for b in branches
            if q in _norm(b["name"]) or (strip_w(q) and strip_w(q) in _norm(b["name"]))]
    if len(part) == 1:
        return part[0], []
    return None, (part or branches)


async def _allowed(msg: Message):
    """Bot guruhda admin bo'lishi va chaqiruvchi ruxsatga ega bo'lishi kerak."""
    import admin_handlers
    if msg.chat.type == ChatType.PRIVATE:
        if admin_handlers.is_admin(msg.from_user.id):
            return True
        await msg.answer("⛔ Bu buyruq faqat adminlar uchun.")
        return False
    try:
        me = await msg.bot.get_chat_member(msg.chat.id, msg.bot.id)
        if me.status not in _ADMIN_STATUSES:
            await msg.answer("⚠️ Buyruqlar ishlashi uchun meni bu guruhda ADMIN qiling.")
            return False
    except Exception:
        return False
    if ALLOW_ALL or admin_handlers.is_admin(msg.from_user.id):
        return True
    try:
        who = await msg.bot.get_chat_member(msg.chat.id, msg.from_user.id)
        if who.status in _ADMIN_STATUSES:
            return True
    except Exception:
        pass
    await msg.answer("⛔ Bu buyruq faqat guruh adminlari uchun.")
    return False


def _branch_hint(variants, cmd):
    if not variants:
        return "❌ Hali birorta filial yaratilmagan."
    names = "\n".join(f"• {b['name']}" for b in variants[:30])
    return (f"Filialni aniqlab bo'lmadi. Mavjud filiallar:\n{names}\n\n"
            f"Misol: <code>/{cmd} {variants[0]['name']}</code>")


async def _send_long(msg, text):
    for i in range(0, len(text), 3900):
        await msg.answer(text[i:i + 3900])


@router.message(Command("jarima"))
async def cmd_jarima(msg: Message, command: CommandObject):
    if not await _allowed(msg):
        return
    query, ym = parse_branch_and_month(command.args)
    branch, variants = await find_branch(query)
    if not branch:
        await msg.answer(_branch_hint(variants, "jarima") +
                         " sentyabr\n(oy yozilmasa — joriy oy)")
        return
    first, last = reports.month_bounds(ym)
    y, m = ym.split("-")
    title = f"{reports.UZ_MONTHS[int(m)]} {y}"
    emps = await db.branch_members(branch["id"])
    if not emps:
        await msg.answer(f"🏬 {branch['name']}: xodim yo'q.")
        return
    wait = await msg.answer("⏳ Hisoblanmoqda...")
    fined, clean = [], []
    grand = 0
    for e in emps:
        series = await reports._late_series(e, first, last, for_bot=True)
        _, total = reports._apply_fines(series)
        if not e["count_late"]:
            total = 0
        days = len(series)                                   # ishlagan kunlar
        worked = sum(r["ishlangan_min"] for _, r, _ in series)  # ishlagan vaqt (daqiqa)
        item = (total, db.full_name(e), days, worked)
        if total > 0:
            fined.append(item)
            grand += total
        else:
            clean.append(item)
    fined.sort(key=lambda x: (-x[0], x[1].lower()))
    clean.sort(key=lambda x: x[1].lower())

    def line(n, item):
        total, name, days, worked = item
        dur = reports.fmt_duration(worked) if worked else "0 daqiqa"
        money = f"<b>{reports.fmt_sum(total)} so'm</b>" if total else "0 so'm ✅"
        return f"{n}. {name} — {money} ({days} kun, {dur})"

    lines = [f"💰 <b>Jarimalar — {branch['name']}</b>", f"🗓 {title}\n"]
    n = 0
    for item in fined + clean:
        n += 1
        lines.append(line(n, item))
    lines.append(f"\n💵 Jami jarima: <b>{reports.fmt_sum(grand)} so'm</b>")
    lines.append(f"🔴 Jarimali: {len(fined)} ta | ✅ Jarimasiz: {len(clean)} ta")
    try:
        await wait.delete()
    except Exception:
        pass
    await _send_long(msg, "\n".join(lines))


@router.message(Command("jamoa"))
async def cmd_jamoa(msg: Message, command: CommandObject):
    if not await _allowed(msg):
        return
    branch, variants = await find_branch(command.args or "")
    if not branch:
        await msg.answer(_branch_hint(variants, "jamoa"))
        return
    emps = await db.branch_members(branch["id"])
    if not emps:
        await msg.answer(f"🏬 {branch['name']}: xodim yo'q.")
        return
    deps = {}
    lines = [f"👥 <b>{branch['name']}</b> — {len(emps)} ta xodim\n"]
    for i, e in enumerate(emps, 1):
        dep = ""
        if e.get("department_id"):
            if e["department_id"] not in deps:
                d = await db.get_department(e["department_id"])
                deps[e["department_id"]] = d["name"] if d else ""
            dep = deps[e["department_id"]]
        link = "🟢" if e["telegram_id"] else "🔴"
        extra = f" — {dep}" if dep else ""
        if db.position_label(e):
            extra = f" · 💼 {db.position_label(e)}" + extra
        lines.append(f"{i}. {link} {db.full_name(e)}{extra} ({db.schedule_label(e)})")
    linked = sum(1 for e in emps if e["telegram_id"])
    lines.append(f"\n🟢 Botga ulangan: {linked} | 🔴 Ulanmagan: {len(emps) - linked}")
    await _send_long(msg, "\n".join(lines))



# ==================== /hafta va /oy ====================
_PREV_WORDS = {"otgan", "oldingi", "otkan", "utgan", "прошлый", "прошлая", "-1"}
_DATE_RE = re.compile(
    r"\b(20\d{2}-\d{1,2}-\d{1,2}|\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?|\d{1,2}\s*[- ]\s*[^\W\d_][\w'ʻʼ‘’`]*)")


def _parse_week_args(args):
    """'/hafta' — joriy hafta; 'o'tgan' — o'tgan hafta; sana (10.11, 10-noyabr, 2026-11-10) — o'sha hafta.
    Qaytaradi: (dushanba, yakshanba, qolgan_matn)."""
    import admin_handlers
    text = args or ""
    today = dt.datetime.now(TZ).date()
    base = today
    toks = text.split()
    rest = [t for t in toks if _norm(t) not in _PREV_WORDS]
    if len(rest) != len(toks):
        base = today - dt.timedelta(days=7)
    text = " ".join(rest)
    for m in _DATE_RE.finditer(text):
        days, bad = admin_handlers._parse_days(m.group(0))
        if days and not bad:
            base = dt.date.fromisoformat(days[0])
            text = (text[:m.start()] + text[m.end():]).strip()
            break
    mon = base - dt.timedelta(days=base.weekday())
    return mon, mon + dt.timedelta(days=6), " ".join(text.split())


async def _discipline_scope(msg, query, cmd):
    """Qaysi xodimlar: filial yozilgan bo'lsa — o'sha filial; kech qolganlar guruhida — tanlangan filiallar."""
    if query:
        branch, variants = await find_branch(query)
        if not branch:
            await msg.answer(_branch_hint(variants, cmd))
            return None, None
        return await db.branch_members(branch["id"]), f"🏬 {branch['name']}"
    emps = await db.list_employees()
    gid = await db.get_setting("late_group_id")
    if gid and str(msg.chat.id) == str(gid):
        emps = [e for e in emps if await reports.late_group_allows(e)]
        import admin_handlers
        label = await admin_handlers._lg_branches_label()
        return emps, (f"🏬 Filiallar: {label}" if label != "hammasi" else "")
    return emps, ""


async def _send_discipline(msg, emps, day_from, day_to, title, note):
    wait = await msg.answer("⏳ Hisoblanmoqda...")
    today = dt.datetime.now(TZ).strftime("%Y-%m-%d")
    late, early = await reports.discipline_lists(emps, day_from, min(day_to, today))
    try:
        await wait.delete()
    except Exception:
        pass
    text = reports.discipline_text(title, late, early, note)
    # Uzun ro'yxatni qator chegarasida bo'lib yuboramiz
    chunk = ""
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > 3900:
            await msg.answer(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        await msg.answer(chunk)


@router.message(Command("hafta"))
async def cmd_hafta(msg: Message, command: CommandObject):
    if not await _allowed(msg):
        return
    mon, sun, query = _parse_week_args(command.args)
    emps, note = await _discipline_scope(msg, query, "hafta")
    if emps is None:
        return
    title = (f"Hafta: {mon.day}-{reports.UZ_MONTHS[mon.month]} – "
             f"{sun.day}-{reports.UZ_MONTHS[sun.month]} {sun.year}")
    await _send_discipline(msg, emps, mon.isoformat(), sun.isoformat(), title, note)


@router.message(Command("oy"))
async def cmd_oy(msg: Message, command: CommandObject):
    if not await _allowed(msg):
        return
    args = command.args or ""
    toks = args.split()
    prev = any(_norm(t) in _PREV_WORDS for t in toks)
    toks = [t for t in toks if _norm(t) not in _PREV_WORDS]
    # Oy va yil istalgan joyda yozilishi mumkin: "/oy noyabr Uchtepa" yoki "/oy Uchtepa noyabr"
    now = dt.datetime.now(TZ)
    month = year = None
    rest = []
    for t in toks:
        m1 = re.fullmatch(r"(\d{1,2})[./-](20\d{2})", t)
        m2 = re.fullmatch(r"(20\d{2})[./-](\d{1,2})", t)
        if month is None and m1 and 1 <= int(m1.group(1)) <= 12:
            month, year = int(m1.group(1)), int(m1.group(2))
        elif month is None and m2 and 1 <= int(m2.group(2)) <= 12:
            year, month = int(m2.group(1)), int(m2.group(2))
        elif year is None and re.fullmatch(r"20\d{2}", t):
            year = int(t)
        elif month is None and _month_from_word(t):
            month = _month_from_word(t)
        else:
            rest.append(t)
    query = " ".join(rest)
    ym = f"{year or now.year}-{(month or now.month):02d}"
    if prev:
        y, m = map(int, ym.split("-"))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        ym = f"{y}-{m:02d}"
    emps, note = await _discipline_scope(msg, query, "oy")
    if emps is None:
        return
    first, last = reports.month_bounds(ym)
    y, m = ym.split("-")
    await _send_discipline(msg, emps, first, last, f"Oy: {reports.UZ_MONTHS[int(m)]} {y}", note)
