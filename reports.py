"""
Hisobotlarni hisoblash va matn ko'rinishida chiqarish (o'zbekcha).
"""
import datetime as dt
import db
from config import TZ
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side


def fmt_duration(minutes: int) -> str:
    minutes = max(0, int(minutes))
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h} soat {m} daqiqa"
    if h:
        return f"{h} soat"
    return f"{m} daqiqa"


def _parse_hm(s: str) -> dt.time:
    try:
        hh, mm = str(s).split(":")
        return dt.time(int(hh), int(mm))
    except Exception:
        return dt.time(8, 0)


def _to_naive(d):
    """Vaqt zonali va zonasiz vaqtlarni bir xil (mahalliy, zonasiz) ko'rinishga keltiradi."""
    if d.tzinfo is not None:
        d = d.replace(tzinfo=None)
    return d


UZ_MONTHS = ["", "yanvar", "fevral", "mart", "aprel", "may", "iyun",
             "iyul", "avgust", "sentyabr", "oktyabr", "noyabr", "dekabr"]


def uz_date(day_str):
    """'2026-09-04' -> '4-sentyabr 2026'"""
    y, m, d = day_str.split("-")
    return f"{int(d)}-{UZ_MONTHS[int(m)]} {y}"


UZ_WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba",
               "juma", "shanba", "yakshanba"]


def uz_weekday(day_str):
    """'2026-09-04' -> 'juma'"""
    d = dt.datetime.strptime(day_str, "%Y-%m-%d")
    return UZ_WEEKDAYS[d.weekday()]


def fmt_sum(x):
    return f"{int(x):,}".replace(",", " ")


def fine_rate(count):
    """Oy davomida nechanchi marta kech qolganiga qarab 1 daqiqa jarimasi (so'm):
    1-2-3-marta → 1000, 4-5-6-marta → 3000, 7-martadan → 5000."""
    if count <= 3:
        return 1000
    if count <= 6:
        return 3000
    return 5000


class _Series(list):
    """Kunlar ro'yxati + davr boshlanishidan oldin shu oyda necha marta kech qolgani (prior)."""
    prior = None


async def _apply_schedule(emp, day, r, ctx):
    """Ustoz (O'quv bo'limi) bo'lsa: dars vaqtidan 5 daqiqa oldin kelishi kerak.
    Manba: avval rasm orqali belgilangan jadval (shu oy uchun), bo'lmasa Excel jadvali.
    Dars yo'q kun = dam olish."""
    r["kerakli_min"] = None
    if not ctx or not ctx.get("is_lesson"):
        return
    if db.manual_day(emp, day):
        # Qo'lda yozilgan ish vaqti dars jadvalidan ustun (kechikish compute_day'da hisoblangan)
        e = db.emp_on_day(emp, day)
        if db.has_schedule(e):
            h, m = map(int, e["work_start"].split(":"))
            r["kerakli_min"] = h * 60 + m
        else:
            r["dam_olish"] = True
        return
    if day[:7] in ctx.get("manual_months", set()):
        lesson_min = ctx["manual"].get(day)
    elif ctx.get("sched_name"):
        lesson_min = await db.lesson_start_min(ctx["sched_name"], day)
    else:
        return
    r["erta_min"] = 0
    r["lesson_based"] = True     # kechikish dars jadvali bo'yicha (faqat Excel'da ko'rinadi)
    if lesson_min is None:
        r["kechikish_min"] = 0
        r["kech_qoldi"] = False
        r["dam_olish"] = True   # dars yo'q kun — vaqt kechirimi ham hisoblamaydi
    else:
        need = lesson_min - 5
        r["kerakli_min"] = need
        if emp["count_late"] and r["kirish"]:
            km = r["kirish"].hour * 60 + r["kirish"].minute
            late = max(0, km - need)
            r["kechikish_min"] = late
            r["kech_qoldi"] = late > 0
        else:
            r["kechikish_min"] = 0
            r["kech_qoldi"] = False


def _hide_lesson_late(r):
    """Botda ko'rsatish uchun: dars jadvali bo'yicha kechikish/jarima ko'rsatilmaydi (faqat Excel'da)."""
    if r and r.get("lesson_based"):
        r["kechikish_min"] = 0
        r["kech_qoldi"] = False


def _apply_exemption(emp, day, r, exempt_map):
    """Kechirim qo'llaydi. Qaytaradi: None | ('out', None) | ('day', None) | ('time', from_min).
    'out'  -> faqat vaqtli ketish hisoblanmaydi (kech qolish odatdagidek).
    'day'  -> kech qolish hisoblanmaydi (scope 'all' bo'lsa vaqtli ketish ham).
    'time' -> kechikish admin kiritgan vaqtdan boshlab hisoblanadi."""
    if day not in exempt_map:
        return None
    ex = exempt_map[day]
    if ex.early:
        r["erta_min"] = 0
    if not ex.late:
        return ("out", None)
    from_min = ex.from_min
    if from_min is None:
        r["kechikish_min"] = 0
        r["kech_qoldi"] = False
        return ("day", None)
    # vaqt bo'yicha
    if r.get("dam_olish") or not emp["count_late"] or not r.get("kirish"):
        r["kechikish_min"] = 0
        r["kech_qoldi"] = False
    else:
        km = r["kirish"].hour * 60 + r["kirish"].minute
        late = max(0, km - from_min)
        r["kechikish_min"] = late
        r["kech_qoldi"] = late > 0
        if r.get("kerakli_min") is not None:
            r["kerakli_min"] = from_min
    return ("time", from_min)


async def _late_series(emp, day_from, day_to, for_bot=False):
    """Kunlar bo'yicha (day, r, late) ketma-ketligi (tartibda).
    for_bot=True — botdagi matnlar uchun: dars jadvali bo'yicha kechikish hisobga olinmaydi."""
    # Oy boshidan olamiz: jarima oy davomidagi kech qolishlar soniga bog'liq
    month_start = day_from[:8] + "01"
    rows = await db.events_between(emp["id"], month_start, day_to)
    by_day = {}
    for day, etype, ts in rows:
        by_day.setdefault(day, []).append((etype, ts))
    exempt_map = await db.exempt_map_for(emp["id"])
    sched_name = await db.lesson_context(emp)
    series = _Series()
    series.prior = {}
    series.early_fine = (await db.get_setting("early_fine", "1")) != "0"
    series.hidden = set()   # botda yashirilgan, lekin sanaladigan dars kechikishlari
    for day in sorted(by_day):
        r = compute_day(emp, by_day[day])
        if not r:
            continue
        await _apply_schedule(emp, day, r, sched_name)
        _apply_exemption(emp, day, r, exempt_map)
        if not emp["count_late"]:
            r["erta_min"] = 0
        had = r["kechikish_min"] if emp["count_late"] else 0
        if for_bot:
            _hide_lesson_late(r)
        late = r["kechikish_min"] if emp["count_late"] else 0
        hidden = had > 0 and late == 0
        if day < day_from:          # davrdan oldingi kunlar faqat sanash uchun
            n_prior = (1 if had > 0 else 0) + (1 if series.early_fine and r.get("erta_min", 0) > 0 else 0)
            if n_prior:
                series.prior[day[:7]] = series.prior.get(day[:7], 0) + n_prior
            continue
        if hidden:
            series.hidden.add(day)
        series.append((day, r, late))
    return series


def _apply_fines(series):
    """Jarima OY DAVOMIDAGI kech qolish va vaqtli ketishlar soniga qarab (orada vaqtida kelsa ham nolga tushmaydi;
    har oy boshida qaytadan sanaladi): 1-2-3-marta → 1000/daq, 4-5-6-marta → 3000/daq, 7+ → 5000/daq.
    Qaytaradi: {day: (fine, nechanchi_marta, rate)}, total."""
    prior = dict(getattr(series, "prior", None) or {})
    counts = {}
    total = 0
    info = {}
    early_on = getattr(series, "early_fine", True)
    parts = {}
    for day, r, late in series:
        ym = day[:7]
        if ym not in counts:
            counts[ym] = prior.get(ym, 0)
        fine = 0
        rate = 0
        late_fine = early_fine = 0
        if late > 0:
            counts[ym] += 1
            rate = fine_rate(counts[ym])
            late_fine = late * rate
            fine += late_fine
        elif day in getattr(series, "hidden", ()):
            counts[ym] += 1
        # Vaqtli ketish — kech qolish bilan bir xil hisob (bir xil tarif, umumiy sanoq)
        early = r.get("erta_min", 0) if early_on else 0
        if early > 0:
            counts[ym] += 1
            rate = fine_rate(counts[ym])
            early_fine = early * rate
            fine += early_fine
        info[day] = (fine, counts[ym], rate)
        parts[day] = (late_fine, early_fine)
        total += fine
    try:
        series.parts = parts          # {day: (kirish jarimasi, chiqish jarimasi)}
    except AttributeError:
        pass
    return info, total


def _month_bounds(day_str):
    y, m, _ = day_str.split("-")
    import calendar
    last = calendar.monthrange(int(y), int(m))[1]
    return f"{y}-{m}-01", f"{y}-{m}-{last:02d}"


async def show_fine_for(emp, for_admin=False):
    """Jarima shu xodimga ko'rinadimi? Admin har doim ko'radi."""
    if for_admin:
        return True
    v = await db.get_setting("fine_deps")
    if v == "all":
        return True
    if not v:
        return False
    ids = set()
    for x in v.split(","):
        x = x.strip()
        if x.isdigit():
            ids.add(int(x))
    return emp.get("department_id") in ids


async def show_over_for(emp, for_admin=False):
    """Ortiqcha ish vaqti shu xodimga ko'rinadimi? Admin har doim ko'radi."""
    if for_admin:
        return True
    v = await db.get_setting("over_deps")
    if v == "all":
        return True
    if not v:
        return False
    ids = set()
    for x in v.split(","):
        x = x.strip()
        if x.isdigit():
            ids.add(int(x))
    return emp.get("department_id") in ids


def months_list(n=12):
    """Oxirgi n oy: [(label, 'YYYY-MM'), ...] (yangi -> eski)."""
    now = dt.datetime.now()
    out = []
    y, m = now.year, now.month
    for _ in range(n):
        out.append((f"{UZ_MONTHS[m]} {y}", f"{y}-{m:02d}"))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return out


def month_bounds(ym):
    """'2026-09' -> ('2026-09-01', '2026-09-30')"""
    import calendar
    y, m = ym.split("-")
    last = calendar.monthrange(int(y), int(m))[1]
    return f"{y}-{m}-01", f"{y}-{m}-{last:02d}"


def compute_day(emp, events):
    """
    events: [(event_type, ts_iso), ...] shu kun uchun.
    Faqat kirish yoki faqat chiqish bo'lsa: bori olinadi, yo'g'i None,
    ish vaqti 0. Kech qolish faqat KIRISH bo'lsa hisoblanadi.
    """
    if not events:
        return None
    emp = db.emp_on_day(emp, str(events[0][1])[:10])   # lavozimning hafta kuni grafigi
    times = [(t, _to_naive(dt.datetime.fromisoformat(ts))) for t, ts in events]
    ins = [d for t, d in times if t == "in"]
    outs = [d for t, d in times if t == "out"]

    first_in = min(ins) if ins else None
    last_out = max(outs) if outs else None

    # Ish vaqti faqat kirish va chiqish ikkalasi bo'lsa hisoblanadi
    worked = 0
    if first_in and last_out and last_out > first_in:
        worked = int((last_out - first_in).total_seconds() // 60)

    # Kech qolish faqat KIRISH bo'lsa
    late_min = 0
    if emp["count_late"] and first_in and db.has_schedule(emp):
        ws = _parse_hm(emp["work_start"])
        start_dt = first_in.replace(hour=ws.hour, minute=ws.minute,
                                    second=0, microsecond=0)
        grace = int(emp.get("grace_minutes") or 0)
        limit = start_dt + dt.timedelta(minutes=grace)
        if first_in > limit:
            late_min = int((first_in - start_dt).total_seconds() // 60)

    # Ish grafigidan ortiqcha ishlangan: grafikdan OLDIN (ish boshlanishidan oldin kelgan)
    # + grafikdan KEYIN (ish tugagandan keyin ketgan)
    over_before = over_after = 0
    if last_out and db.has_schedule(emp):
        we = _parse_hm(emp["work_end"])
        end_dt = last_out.replace(hour=we.hour, minute=we.minute,
                                  second=0, microsecond=0)
        if last_out > end_dt:
            over_after = int((last_out - end_dt).total_seconds() // 60)
    if first_in and last_out and last_out > first_in and db.has_schedule(emp):
        ws0 = _parse_hm(emp["work_start"])
        start_dt = first_in.replace(hour=ws0.hour, minute=ws0.minute, second=0, microsecond=0)
        if first_in < start_dt:
            over_before = int((min(start_dt, last_out) - first_in).total_seconds() // 60)
    overtime = over_before + over_after

    # Vaqtli ketish: kunning oxirgi qaydi 'chiqish' va u ish tugashidan oldin (tungi smena emas)
    early = 0
    if db.has_schedule(emp) and times:
        ws_, we_ = _parse_hm(emp["work_start"]), _parse_hm(emp["work_end"])
        end_min = we_.hour * 60 + we_.minute
        last_t, last_ts = max(times, key=lambda x: x[1])[0], max(t[1] for t in times)
        if end_min > ws_.hour * 60 + ws_.minute and last_t == "out":
            diff = end_min - (last_ts.hour * 60 + last_ts.minute)
            now = dt.datetime.now(TZ)
            today_open = (last_ts.date() == now.date() and now.hour * 60 + now.minute < end_min + 2)
            if diff > 0 and not today_open:      # bugun ish vaqti tugamaguncha hisoblanmaydi
                early = diff

    return {
        "kirish": first_in,
        "chiqish": last_out,
        "ishlangan_min": worked,
        "kechikish_min": late_min,
        "kech_qoldi": late_min > 0,
        "ortiqcha_min": overtime,
        "ortiqcha_oldin": over_before,
        "ortiqcha_keyin": over_after,
        "erta_min": early,
    }


async def daily_text(emp, day: str, for_admin=False) -> str:
    emp = db.emp_on_day(emp, day)
    events = await db.events_for_day(emp["id"], day)
    r = compute_day(emp, events)
    head = f"👤 {db.full_name(emp)}\n📅 Sana: {uz_date(day)}\n"
    if not r:
        return head + "\nBu kuni hech qanday qayd yo'q."
    kirish = r["kirish"].strftime("%H:%M") if r["kirish"] else "-"
    chiqish = r["chiqish"].strftime("%H:%M") if r["chiqish"] else "-"
    # Dars jadvali (ustozlar) — dars vaqtidan 5 daqiqa oldin
    sched_name = await db.lesson_context(emp)
    await _apply_schedule(emp, day, r, sched_name)
    # Kechirim (kun yoki vaqt bo'yicha)
    had_late = r["kechikish_min"] > 0
    had_early = r.get("erta_min", 0) > 0
    exempt_map = await db.exempt_map_for(emp["id"])
    ex = _apply_exemption(emp, day, r, exempt_map)
    lesson_day = bool(r.get("lesson_based"))
    _hide_lesson_late(r)
    txt = head + (f"\n🟢 Kirish: {kirish}\n🔴 Chiqish: {chiqish}")
    if emp["count_late"] and db.has_schedule(emp) and not lesson_day:
        if r["kechikish_min"] > 0:
            note = ""
            if ex and ex[0] == "time":
                note = f" (hisob {ex[1] // 60:02d}:{ex[1] % 60:02d} dan)"
            txt += f"\n❗️Kech qolish: {r['kechikish_min']} daqiqa{note}"
        elif ex and ex[0] in ("day", "time") and had_late:
            txt += "\n⏰ Kech qolish: hisobga olinmadi (kechirim) ✅"
        else:
            txt += "\n⏰ Kech qolish: yo'q ✅"
    txt += f"\n⏱ Ishlangan vaqt: {fmt_duration(r['ishlangan_min'])}"
    if emp["count_late"] and r.get("erta_min", 0) > 0:
        txt += f"\n🏃 Vaqtli ketish: {fmt_duration(r['erta_min'])}"
    elif emp["count_late"] and had_early and day in exempt_map and exempt_map[day].early:
        txt += "\n🏃 Vaqtli ketish: hisobga olinmadi (kechirim) ✅"
    if for_admin and r.get("ortiqcha_min", 0) > 0:
        txt += f"\n✅ Ortiqcha ishlangan: {fmt_duration(r['ortiqcha_min'])}{_over_split(r)}"

    # Jarima (oy boshidan shu kungacha necha marta kech qolgani bo'yicha)
    if emp["count_late"] and (r["kechikish_min"] > 0 or r.get("erta_min", 0) > 0):
        show = await show_fine_for(emp, for_admin)
        if show:
            mf, mt = _month_bounds(day)
            series = await _late_series(emp, mf, day, for_bot=True)
            info, _ = _apply_fines(series)
            fine = info.get(day, (0, 0, 0))[0]
            if fine:
                txt += f"\n💰 Jarima: {fmt_sum(fine)} so'm"
    return txt


def _over_split(r):
    """'(oldin 30 daqiqa + keyin 1 soat)' — ikkalasi ham bo'lsa."""
    b, a = r.get("ortiqcha_oldin", 0), r.get("ortiqcha_keyin", 0)
    if b and a:
        return f" (oldin {fmt_duration(b)} + keyin {fmt_duration(a)})"
    if b:
        return " (grafikdan oldin)"
    if a:
        return " (grafikdan keyin)"
    return ""


async def period_text(emp, day_from: str, day_to: str, title: str, for_admin=False) -> str:
    series = await _late_series(emp, day_from, day_to, for_bot=True)
    info, fine_total = _apply_fines(series)

    worked_total = 0
    late_total = 0
    late_days = 0
    worked_days = 0
    early_total = 0
    early_days = 0
    over_total = 0
    over_sum = {"ortiqcha_oldin": 0, "ortiqcha_keyin": 0}
    lines = []
    for day, r, late in series:
        worked_days += 1
        over = r.get("ortiqcha_min", 0) if for_admin else 0
        over_total += over
        if over:
            for k in over_sum:
                over_sum[k] += r.get(k, 0)
        worked_total += r["ishlangan_min"]
        late_total += late
        early = r.get("erta_min", 0)
        early_total += early
        if early > 0:
            early_days += 1
        if late > 0:
            late_days += 1
        kirish = r["kirish"].strftime("%H:%M") if r["kirish"] else "-"
        chiqish = r["chiqish"].strftime("%H:%M") if r["chiqish"] else "-"
        late_part = f"❗️Kech qolish {late} daqiqa" if late > 0 else ""
        over_part = f" 🏃Vaqtli ketish {fmt_duration(early)}" if early > 0 else ""
        if over > 0:
            over_part += f" ✅Ortiqcha {fmt_duration(over)}{_over_split(r)}"
        lines.append(f"{uz_date(day)} {kirish}-{chiqish} | "
                     f"{fmt_duration(r['ishlangan_min'])}{late_part}{over_part}")

    head = (f"👤 {db.full_name(emp)}\n"
            f"🗓 {title} ({uz_date(day_from)} … {uz_date(day_to)})\n\n")
    summary = (
        f"📊 Umumiy natija:\n"
        f"✅ Ishlagan kun: {worked_days} kun\n"
        f"⏱ Ishlagan vaqt: {fmt_duration(worked_total)}\n"
    )
    if for_admin and over_total > 0:
        summary += f"✅ Ortiqcha ishlangan: {fmt_duration(over_total)}{_over_split(over_sum)}\n"
    if emp["count_late"] and (late_total or db.has_schedule(emp) or emp.get("week_sched")):
        summary += (f"⏰ Kech qolish vaqti: {fmt_duration(late_total)}\n"
                    f"🔴 Kech qolgan kun: {late_days} kun\n"
                    f"🏃 Vaqtli ketish vaqti: {fmt_duration(early_total)}\n"
                    f"🔴 Vaqtli ketgan kun: {early_days} kun\n")
        show = await show_fine_for(emp, for_admin)
        if show and fine_total:
            summary += f"💰 Jami jarima: {fmt_sum(fine_total)} so'm\n"
    detail = "\n".join(lines) if lines else "Qayd yo'q."
    return head + summary + "\n" + detail


# ==================== EXCEL HISOBOT ====================
_HEAD_FILL = PatternFill("solid", fgColor="2F5496")
_HEAD_FONT = Font(color="FFFFFF", bold=True)
_CENTER = Alignment(horizontal="center", vertical="center")
_THIN = Side(style="thin", color="BFBFBF")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


def _style_header(ws, ncols):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = _HEAD_FILL
        cell.font = _HEAD_FONT
        cell.alignment = _CENTER
        cell.border = _BORDER


def _autosize(ws):
    for col in ws.columns:
        width = max((len(str(c.value)) for c in col if c.value is not None), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(width + 3, 40)


def _safe_sheet_name(name, used):
    for ch in r'[]:*?/\\':
        name = name.replace(ch, " ")
    name = name.strip()[:28] or "Xodim"
    base = name
    i = 1
    while name.lower() in used:
        i += 1
        name = f"{base} {i}"[:31]
    used.add(name.lower())
    return name


async def build_period_excel(employees, day_from, day_to, title):
    """1-list: umumiy. Keyingi listlar: har bir xodim uchun kunlik + oylik jami."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Umumiy"
    ws.append(["Xodim", "Lavozim", "Telefon", "Bo'lim", "Filial", "Ishlagan kun", "Ishlangan vaqt",
               "Soat (jami)", "Kech qolgan kun", "Kech qolish (daqiqa)", "Vaqtli ketgan kun",
               "Vaqtli ketish (daqiqa)", "Ortiqcha ishlangan", "Jarima (so'm)"])

    used_names = {"umumiy"}
    # bo'lim nomlari keshi
    dep_cache = {}

    async def dep_name(dep_id):
        if not dep_id:
            return ""
        if dep_id not in dep_cache:
            d = await db.get_department(dep_id)
            dep_cache[dep_id] = d["name"] if d else ""
        return dep_cache[dep_id]

    br_cache = {}

    async def br_name(branch_id):
        if not branch_id:
            return ""
        if branch_id not in br_cache:
            b = await db.get_branch(branch_id)
            br_cache[branch_id] = b["name"] if b else ""
        return br_cache[branch_id]

    for emp in employees:
        series = await _late_series(emp, day_from, day_to)
        info, fine_total = _apply_fines(series)
        worked_total = late_total = late_days = worked_days = 0

        # xodim uchun alohida list
        sheet = wb.create_sheet(_safe_sheet_name(db.full_name(emp), used_names))
        _dep = await dep_name(emp.get('department_id')) or "Bo'limsiz"
        _br = await br_name(emp.get('branch_id')) or "Filialsiz"
        _pos = f"  |  💼 {db.position_label(emp)}" if db.position_label(emp) else ""
        sheet.append([f"👤 {db.full_name(emp)}{_pos}  |  📞 {emp['phone']}  |  🏢 {_dep}  |  🏬 {_br}"])
        sheet.append(["Sana", "Hafta kuni", "Darsga kelish vaqti", "Kirish", "Chiqish",
                      "Ishlangan vaqt", "Kechikish (daqiqa)", "Vaqtli ketish (daqiqa)",
                      "Ortiqcha (daqiqa)", "Jarima (so'm)"])

        early_total = early_days = over_total = over_b = over_a = 0
        # Oldindan belgilangan dars kunlari (FaceID qaydi hali bo'lmasa ham qator chiqadi)
        lesson_days = await db.lesson_days_in_range(emp, day_from, day_to)
        by_day = {day: (r, late) for day, r, late in series}
        for day in sorted(set(by_day) | set(lesson_days)):
            if day not in by_day:
                need = lesson_days[day] - 5
                sheet.append([uz_date(day), uz_weekday(day),
                              f"{need // 60:02d}:{need % 60:02d}",
                              "-", "-", "-", 0, 0, 0, 0])
                continue
            r, late = by_day[day]
            worked_days += 1
            worked_total += r["ishlangan_min"]
            late_total += late
            early = r.get("erta_min", 0)
            early_total += early
            over = r.get("ortiqcha_min", 0)
            over_total += over
            over_b += r.get("ortiqcha_oldin", 0)
            over_a += r.get("ortiqcha_keyin", 0)
            if early > 0:
                early_days += 1
            if late > 0:
                late_days += 1
            fine = info.get(day, (0, 0, 0))[0] if emp["count_late"] else 0
            need = r.get("kerakli_min")
            need_str = f"{need // 60:02d}:{need % 60:02d}" if need is not None else "-"
            sheet.append([
                uz_date(day),
                uz_weekday(day),
                need_str,
                r["kirish"].strftime("%H:%M") if r["kirish"] else "-",
                r["chiqish"].strftime("%H:%M") if r["chiqish"] else "-",
                fmt_duration(r["ishlangan_min"]),
                late,
                early,
                over,
                fine,
            ])

        # oylik jami (pastda)
        sheet.append([])
        sheet.append(["OYLIK JAMI:"])
        sheet.append(["Ishlagan kun", worked_days])
        sheet.append(["Umumiy ishlangan vaqt", fmt_duration(worked_total)])
        sheet.append(["Soat (jami)", round(worked_total / 60, 1)])
        sheet.append(["Kech qolgan kun", late_days])
        sheet.append(["Jami kechikish (daqiqa)", late_total])
        sheet.append(["Vaqtli ketgan kun", early_days])
        sheet.append(["Jami vaqtli ketish (daqiqa)", early_total])
        sheet.append(["Ortiqcha ishlangan (jami)", fmt_duration(over_total)])
        sheet.append(["  — grafikdan oldin", fmt_duration(over_b)])
        sheet.append(["  — grafikdan keyin", fmt_duration(over_a)])
        sheet.append(["Jami jarima (so'm)", fine_total if emp["count_late"] else 0])

        # sarlavha (2-qator) bezaklari
        for c in range(1, 11):
            cell = sheet.cell(row=2, column=c)
            cell.fill = _HEAD_FILL
            cell.font = _HEAD_FONT
            cell.alignment = _CENTER
        _autosize(sheet)

        # umumiy varaqqa qator
        ws.append([
            db.full_name(emp), db.position_label(emp) or "", emp["phone"],
            await dep_name(emp.get("department_id")),
            await br_name(emp.get("branch_id")),
            worked_days, fmt_duration(worked_total), round(worked_total / 60, 1),
            late_days, late_total, early_days, early_total, fmt_duration(over_total),
            fine_total if emp["count_late"] else 0,
        ])

    _style_header(ws, 14)
    _autosize(ws)
    ws.freeze_panes = "A2"

    safe = title.replace(" ", "_").replace("'", "")
    path = f"/tmp/{safe}_{day_from}_{day_to}.xlsx"
    wb.save(path)
    return path


# ==================== BILDIRISHNOMA MATNI (tahrirlanadigan) ====================
import string as _string


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def safe_format(template, **kwargs):
    """Shablonni to'ldiradi; noma'lum {joy} bo'lsa xato bermaydi, bo'sh qoldiradi."""
    try:
        return _string.Formatter().vformat(template, (), _SafeDict(**kwargs))
    except Exception:
        return template


async def notify_text(emp, etype, ts):
    """Xodimga yuboriladigan kirish/chiqish xabari (admin tahrirlagan shablon bilan)."""
    day = ts.strftime("%Y-%m-%d")
    emp = db.emp_on_day(emp, day)
    events = await db.events_for_day(emp["id"], day)
    r = compute_day(emp, events) or {}
    # Dars jadvali (ustozlar)
    if r:
        sched_name = await db.lesson_context(emp)
        await _apply_schedule(emp, day, r, sched_name)
        _apply_exemption(emp, day, r, await db.exempt_map_for(emp["id"]))
        _hide_lesson_late(r)
    worked = fmt_duration(r.get("ishlangan_min", 0))
    late_min = r.get("kechikish_min", 0)

    late = ""
    if etype == "in" and emp["count_late"] and late_min > 0:
        late = f"\n⏰ Siz {fmt_duration(late_min)} kech qoldingiz."
        if await show_fine_for(emp):
            mf, _ = _month_bounds(day)
            series = await _late_series(emp, mf, day, for_bot=True)
            info, _ = _apply_fines(series)
            fine = info.get(day, (0, 0, 0))[0]
            if fine:
                late += f"\n💰 Jarima: {fmt_sum(fine)} so'm"

    if etype == "in":
        tpl = await db.get_template("tpl_in", db.DEFAULT_TPL_IN)
    else:
        tpl = await db.get_template("tpl_out", db.DEFAULT_TPL_OUT)

    return safe_format(
        tpl,
        name=db.full_name(emp),
        time=ts.strftime("%H:%M"),
        date=ts.strftime("%d.%m.%Y"),
        worked=worked,
        late=late,
        late_min=late_min,
    )


# ==================== XODIMLAR MA'LUMOTI (Excel eksport) ====================
async def build_employees_excel():
    """Barcha xodimlar: username, telefon, bo'lim, grafik, ulanish + har bir ma'lumot talabi bo'yicha holat.
    2-varaq: to'liq to'ldirmaganlar. Fayl yo'lini qaytaradi."""
    emps = await db.list_employees()          # alifbo tartibida
    reqs = sorted(await db.list_data_requests(), key=lambda r: r["id"])

    dep_cache = {}

    async def dep_name(dep_id):
        if not dep_id:
            return "Bo'limsiz"
        if dep_id not in dep_cache:
            d = await db.get_department(dep_id)
            dep_cache[dep_id] = d["name"] if d else "Bo'limsiz"
        return dep_cache[dep_id]

    wb = Workbook()
    ws = wb.active
    ws.title = "Xodimlar"
    headers = ["№", "Username", "Lavozim", "Telefon", "Bo'lim", "Ish grafigi",
               "Kechikish", "Telegram"] + [r["title"] for r in reqs]
    ws.append(headers)

    connected = 0
    for i, emp in enumerate(emps, 1):
        subs = {s["req_id"]: s for s in await db.employee_submissions(emp["id"])}
        if emp["telegram_id"]:
            connected += 1
        row = [
            i, db.full_name(emp), db.position_label(emp) or "", emp["phone"],
            await dep_name(emp.get("department_id")),
            db.schedule_label(emp),
            "hisoblanadi" if emp["count_late"] else "hisoblanmaydi",
            "🟢 ulangan" if emp["telegram_id"] else "🔴 ulanmagan",
        ]
        for rq in reqs:
            if not db._emp_matches_dep(emp, rq["dep_id"]):
                row.append("—")            # bu xodimga talab qilinmaydi
                continue
            s = subs.get(rq["id"])
            if not s:
                row.append("❌ to'ldirilmagan")
            elif s["kind"] == "text":
                row.append(s["content"])
            elif s["kind"] == "photo":
                row.append("✅ rasm yuborilgan")
            else:
                row.append("✅ fayl yuborilgan")
        ws.append(row)

    _style_header(ws, len(headers))
    _autosize(ws)
    ws.freeze_panes = "C2"

    # jami qatori
    ws.append([])
    ws.append(["", f"Jami: {len(emps)} ta xodim", "", "", "", "", "",
               f"Ulangan: {connected}, ulanmagan: {len(emps) - connected}"])

    # 2-varaq: to'liq to'ldirmaganlar
    ws2 = wb.create_sheet("To'ldirmaganlar")
    ws2.append(["Username", "Telefon", "Bo'lim", "Yetishmayotgan ma'lumotlar"])
    for item in await db.incomplete_report():
        e = item["emp"]
        ws2.append([db.full_name(e), e["phone"], await dep_name(e.get("department_id")),
                    ", ".join(item["missing"])])
    _style_header(ws2, 4)
    _autosize(ws2)

    today = dt.datetime.now().strftime("%Y-%m-%d")
    path = f"/tmp/Xodimlar_malumoti_{today}.xlsx"
    wb.save(path)
    return path


async def day_fine(emp, day, part=None):
    """Xodimning shu kungi jarimasi (so'm). Oy boshidan shu kungacha necha marta kech qolgani hisobga olinadi.
    part='in' — faqat kirish (kech qolish), 'out' — faqat chiqish (vaqtli ketish) jarimasi."""
    if not emp.get("count_late"):
        return 0
    first, _ = _month_bounds(day)
    series = await _late_series(emp, first, day)
    info, _ = _apply_fines(series)
    if part in ("in", "out"):
        lf, ef = getattr(series, "parts", {}).get(day, (0, 0))
        return lf if part == "in" else ef
    return info.get(day, (0, 0, 0))[0]



# ==================== Kech qolganlar guruhiga xabar ====================
async def late_alert_text(emp, day):
    """Belgilangan ish vaqtidan kech qolgan bo'lsa — guruh uchun matn, aks holda None.
    Dars jadvali bo'yicha kechikish (ustozlar) bu yerda hisobga olinmaydi."""
    emp = db.emp_on_day(emp, day)
    if not emp.get("count_late") or not db.has_schedule(emp):
        return None
    events = await db.events_for_day(emp["id"], day)
    r = compute_day(emp, events)
    if not r or not r.get("kirish"):
        return None
    await _apply_schedule(emp, day, r, await db.lesson_context(emp))
    if r.get("lesson_based"):
        return None
    _apply_exemption(emp, day, r, await db.exempt_map_for(emp["id"]))
    late = r.get("kechikish_min", 0)
    if late <= 0:
        return None
    vals = await _alert_values(emp, day)
    vals.update(came=r["kirish"].strftime("%H:%M"), late=fmt_duration(late), late_min=str(late))
    tpl = await db.get_template("tpl_late", db.DEFAULT_TPL_LATE)
    return render_group_tpl(tpl, vals)


GROUP_TPL_KEYS = ["name", "position", "department", "branch", "date", "start", "end",
                  "came", "late", "late_min", "left", "early", "early_min"]


async def _alert_values(emp, day):
    import html
    emp = db.emp_on_day(emp, day)
    dep = br = ""
    if emp.get("department_id"):
        d = await db.get_department(emp["department_id"])
        dep = d["name"] if d else ""
    if emp.get("branch_id"):
        b = await db.get_branch(emp["branch_id"])
        br = b["name"] if b else ""
    vals = {"name": db.full_name(emp), "position": db.position_label(emp) or "",
            "department": dep, "branch": br, "date": uz_date(day),
            "start": emp.get("work_start") or "", "end": emp.get("work_end") or ""}
    return {k: html.escape(str(v)) for k, v in vals.items()}


def render_group_tpl(tpl, vals):
    """Shablonni to'ldiradi. Qatordagi barcha belgilar bo'sh bo'lsa (masalan lavozimi yo'q) —
    o'sha qator butunlay tashlab yuboriladi."""
    import re
    out = []
    for line in str(tpl).split("\n"):
        keys = re.findall(r"\{(\w+)\}", line)
        known = [k for k in keys if k in GROUP_TPL_KEYS]
        if known and all(not str(vals.get(k, "")).strip() for k in known):
            continue
        out.append(safe_format(line, **{k: vals.get(k, "") for k in GROUP_TPL_KEYS}))
    return "\n".join(out).strip()


async def send_group_html(bot, chat_id, text):
    """HTML bilan yuboradi; shablondagi HTML xato bo'lsa — oddiy matn sifatida qayta yuboradi."""
    try:
        await bot.send_message(int(chat_id), text)
    except Exception as e:
        if "parse" in str(e).lower() or "entit" in str(e).lower() or "tag" in str(e).lower():
            await bot.send_message(int(chat_id), text, parse_mode=None)
        else:
            raise


async def early_leave_text(emp, day):
    """Ish grafigi tugashidan oldin ketib, qaytib kelmagan bo'lsa — guruh uchun matn, aks holda None.
    Tushlikka chiqib qaytib kelganlar hisoblanmaydi (kunning oxirgi qaydi 'chiqish' bo'lishi kerak)."""
    emp = db.emp_on_day(emp, day)
    if not emp.get("count_late") or not db.has_schedule(emp):
        return None
    ws, we = _parse_hm(emp["work_start"]), _parse_hm(emp["work_end"])
    end_min = we.hour * 60 + we.minute
    if end_min <= ws.hour * 60 + ws.minute:
        return None                      # tungi smena — hisoblanmaydi
    events = await db.events_for_day(emp["id"], day)
    if not events:
        return None
    times = sorted(((_to_naive(dt.datetime.fromisoformat(ts)), t) for t, ts in events), key=lambda x: x[0])
    last_ts, last_type = times[-1]
    if last_type != "out":
        return None
    out_min = last_ts.hour * 60 + last_ts.minute
    early = end_min - out_min
    if early <= 0:
        return None
    r = compute_day(emp, events)
    if r:
        await _apply_schedule(emp, day, r, await db.lesson_context(emp))
        if r.get("lesson_based"):
            return None
    ex = (await db.exempt_map_for(emp["id"])).get(day)
    if ex and ex.early:                  # chiqishga kechirim berilgan
        return None
    vals = await _alert_values(emp, day)
    vals.update(left=last_ts.strftime("%H:%M"), early=fmt_duration(early), early_min=str(early))
    tpl = await db.get_template("tpl_early", db.DEFAULT_TPL_EARLY)
    return render_group_tpl(tpl, vals)


async def early_leave_loop(bot):
    """Har daqiqada: ish vaqti tugagan xodimlarni tekshiradi (tugashidan 2–40 daqiqa ichida).
    Erta ketib qaytmaganlar haqida kech qolganlar guruhiga bir marta xabar yuboradi."""
    import asyncio
    import logging
    log = logging.getLogger("early_leave")
    await asyncio.sleep(20)
    while True:
        try:
            groups = await db.list_late_groups()
            if groups:
                now = dt.datetime.now(TZ)
                day = now.strftime("%Y-%m-%d")
                now_min = now.hour * 60 + now.minute
                for emp in await db.list_employees():
                    emp = db.emp_on_day(emp, day)
                    if not db.has_schedule(emp):
                        continue
                    we = _parse_hm(emp["work_end"])
                    end_min = we.hour * 60 + we.minute
                    if not (end_min + 2 <= now_min <= end_min + 40):
                        continue
                    targets = [g for g in groups if db.late_group_covers(g, emp)]
                    if not targets:
                        continue
                    text = await early_leave_text(emp, day)
                    if not text or not await db.mark_early_alert(emp["id"], day):
                        continue
                    if not await _send_to_groups(bot, targets, text, log):
                        await db.unmark_early_alert(emp["id"], day)
        except Exception as e:
            log.warning("Erta ketish tekshiruvida xato: %s", e)
        await asyncio.sleep(60)


async def _send_to_groups(bot, groups, text, log):
    """Har bir guruhga yuboradi. Kamida bittasiga yetsa — True."""
    ok = False
    for g in groups:
        try:
            await send_group_html(bot, g["chat_id"], text)
            ok = True
        except Exception as e:
            log.warning("Guruhga yuborilmadi (%s): %s", g["title"], e)
    return ok


async def late_groups_for(emp):
    """Xodim haqidagi xabar boradigan guruhlar (filiallari bo'yicha)."""
    return [g for g in await db.list_late_groups() if db.late_group_covers(g, emp)]


async def maybe_send_late_alert(bot, emp, etype, ts):
    """Kirish qayd etilganda: xodim kech qolgan bo'lsa, uning filialiga mos guruh(lar)ga bir marta xabar yuboradi."""
    import logging
    log = logging.getLogger("late_alert")
    try:
        if etype != "in":
            return
        day = ts.strftime("%Y-%m-%d")
        if day != dt.datetime.now(TZ).strftime("%Y-%m-%d"):
            return          # eski (tarixdan o'qilgan) qaydlar uchun yuborilmaydi
        targets = await late_groups_for(emp)
        if not targets:
            return          # bu filial hech qaysi guruhga yuborilmaydi
        text = await late_alert_text(emp, day)
        if not text:
            return
        if not await db.mark_late_alert(emp["id"], day):
            return          # bugun allaqachon yuborilgan
        if not await _send_to_groups(bot, targets, text, log):
            await db.unmark_late_alert(emp["id"], day)
    except Exception as e:
        log.warning("Kechikish xabari xatosi: %s", e)



# ==================== /hafta va /oy: kech qolgan va erta ketganlar ro'yxati ====================
def short_date(day):
    d = dt.datetime.strptime(day, "%Y-%m-%d")
    return f"{d.day}-{UZ_MONTHS[d.month]} ({UZ_WEEKDAYS[d.weekday()][:3]})"


def _mins_label(m):
    return f"{m} daqiqa" if m < 60 else f"{m} daqiqa ({fmt_duration(m)})"


async def discipline_lists(emps, day_from, day_to):
    """Belgilangan ish vaqti bo'yicha: kech qolishlar va erta ketishlar (har biri alohida).
    Qaytaradi: (late, early) — {emp_id: (emp, [(day, ish_vaqti, haqiqiy_vaqt, daqiqa), ...])}.
    Guruh xabarlaridagi qoidalar bilan bir xil: grafiksiz / kechikishi hisoblanmaydiganlar,
    kechirimli kunlar va ustozlarning dars jadvali bo'yicha kunlari kirmaydi."""
    now = dt.datetime.now(TZ)
    today, now_min = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute
    late, early = {}, {}
    for base in emps:
        if not base.get("count_late") or not (db.has_schedule(base) or base.get("week_sched")):
            continue
        rows = await db.events_between(base["id"], day_from, day_to)
        if not rows:
            continue
        by_day = {}
        for day, etype, ts in rows:
            by_day.setdefault(day, []).append((etype, ts))
        exempt_map = await db.exempt_map_for(base["id"])
        ctx = await db.lesson_context(base)
        for day in sorted(by_day):
            evs = by_day[day]
            emp = db.emp_on_day(base, day)
            if not db.has_schedule(emp):
                continue
            ws, we = _parse_hm(emp["work_start"]), _parse_hm(emp["work_end"])
            end_min = we.hour * 60 + we.minute
            night = end_min <= ws.hour * 60 + ws.minute
            r = compute_day(emp, evs)
            if not r:
                continue
            await _apply_schedule(emp, day, r, ctx)
            if r.get("lesson_based"):
                continue
            ex = exempt_map.get(day)
            _apply_exemption(emp, day, r, exempt_map)
            if r.get("kechikish_min", 0) > 0 and r.get("kirish"):
                late.setdefault(base["id"], (base, []))[1].append(
                    (day, emp["work_start"], r["kirish"].strftime("%H:%M"), r["kechikish_min"]))
            # Erta ketish: kunning oxirgi qaydi 'chiqish' va u ish tugashidan oldin
            if night or (ex and ex.early):
                continue
            if day == today and now_min < end_min + 2:
                continue                  # bugun ish vaqti hali tugamagan
            times = sorted(((_to_naive(dt.datetime.fromisoformat(ts)), t) for t, ts in evs),
                           key=lambda x: x[0])
            last_ts, last_type = times[-1]
            if last_type != "out":
                continue
            diff = end_min - (last_ts.hour * 60 + last_ts.minute)
            if diff > 0:
                early.setdefault(base["id"], (base, []))[1].append(
                    (day, emp["work_end"], last_ts.strftime("%H:%M"), diff))
    return late, early


def discipline_text(title, late, early, note=""):
    def block(data, kind):
        items = sorted(data.values(), key=lambda x: (-len(x[1]), -sum(i[3] for i in x[1]),
                                                     db.full_name(x[0]).lower()))
        out = []
        for n, (emp, occ) in enumerate(items, 1):
            total = sum(i[3] for i in occ)
            pos = f" ({db.position_label(emp)})" if db.position_label(emp) else ""
            out.append(f"\n{n}. <b>{db.full_name(emp)}</b>{pos} — {len(occ)} marta, jami {fmt_duration(total)}")
            for day, need, real, mins in occ:
                if kind == "late":
                    out.append(f"   • {short_date(day)}: {_mins_label(mins)} kech — ish {need}, keldi {real}")
                else:
                    out.append(f"   • {short_date(day)}: {_mins_label(mins)} oldin — ish {need} gacha, ketdi {real}")
        return out

    lines = [f"📊 <b>{title}</b>"]
    if note:
        lines.append(note)
    n_late = sum(len(v[1]) for v in late.values())
    lines.append(f"\n⏰ <b>KECH QOLGANLAR</b> — {len(late)} kishi, {n_late} marta")
    lines += block(late, "late") if late else ["   ✅ Kech qolgan yo'q"]
    n_early = sum(len(v[1]) for v in early.values())
    lines.append(f"\n\n🏃 <b>VAQTLI KETGANLAR</b> — {len(early)} kishi, {n_early} marta")
    lines += block(early, "early") if early else ["   ✅ Vaqtli ketgan yo'q"]
    return "\n".join(lines)
