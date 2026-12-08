from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

Category = Literal[
    "event_report",
    "quote_claim",
    "stat_claim",
    "satire_commentary",
    "rhetorical",
    "pure_opinion",
    "soft_politics",
    "promo",
    "meta_noise",
    "empty",
    "unknown",
]

# Writer bylines on @MilitaryTodayIR (and similar) — NOT weapon names in body text.
# Only strip these from trailing signature lines; body "HIMARS rocket" must stay.
_AUTHOR_BYLINES = (
    "HIMARS",
    "Leopard",
    "Lancer",
    "Abrams",
    "Patriot",
    "General",
    "HI",
    "𝑮𝒆𝒏𝒆𝒓𝒂𝒍",
)
_SIGNATURE_RE = re.compile(
    r"(?i)\b(" + "|".join(_AUTHOR_BYLINES) + r"|F-?\d{2})\b|✍|✍️|@\w+"
)
_BYLINE_LINE_RE = re.compile(
    r"(?is)^[\s\W]*("
    + "|".join(_AUTHOR_BYLINES)
    + r"|F-?\d{2}"
    + r")(?:\s*[✍✍️])?\s*(?:@\w+)?\s*$"
)

_EMOJI_NOISE_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U00002B00-\U00002BFF"
    "\U0000200D\U0000FE0F"
    "]+"
)

# Keep laugh/sarcasm markers before emoji scrub (used on raw text).
_HUMOR_EMOJI = re.compile(r"[😂🤣😅😆😁🫠💀]|😂|🤣")

# --- positive: hard / checkable news ---
_EVENT_VERBS = re.compile(
    r"(?:"
    r"حمل[ه‌ه]|شلیک|انفجار|حمله\s*ور[د]|بمباران|ترور|اشغال|پیشروی|عقب[\u200c\s]*نشینی|"
    r"کشته|زخمی|بازداشت|توقیف|سرنگون|منهدم|تخریب|رهگیری|تحریم|"
    r"اعلام\s*کرد(?:ند|ه|ه‌اند)?|"
    r"گزارش\s*(?:داد|کرد)(?:ند|ه|ه‌اند)?|"
    r"تأیید\s*کرد(?:ند|ه|ه‌اند)?|تایید\s*کرد(?:ند|ه|ه‌اند)?|"
    r"موافقت\s*کرد(?:ند|ه|ه‌اند)?|"
    r"تصمیم\s*گرفت(?:ند|ه|ه‌اند)?(?!ید)|"
    r"وارد\s*(?:شد(?:ند|ه|ه‌اند)?|می\s*شود)|اعزام|"
    r"آزمایش\s*(?:کرد|تسلیح)|منتقل\s*شد|رسید(?:ند|ه‌اند)?|"
    r"attack(?:ed|s)?|struck|killed|wounded|launched|shot\s+down|"
    r"announced|reported|confirmed|deployed"
    r")",
    re.I,
)

_MIL_DOMAIN = re.compile(
    r"(?:"
    r"موشک|پهپاد|تانک|جنگنده|ناو|ناوچه|بمب|توپخانه|پدافند|رادار|"
    r"ارتش|سپاه|نیروی\s*(?:هوایی|دریایی|زمینی)|تیپ|لشکر|گردان|"
    r"پرواز|هواپیما|رجیستر|رهگیری\s*پرواز|تشریفاتی|"
    r"غزه|لبنان|سوریه|اوکراین|روسیه|اسرائیل|حماس|حزب[\u200c\s]*الله|"
    r"ناتو|پنتاگون|IDF|CCA|AMRAAM|F-?\d{2}|HIMARS|"
    r"جنگ|نبرد|جبهه|خط\s*مقدم|آتش[\u200c\s]*بس|مذاکر(?:ه|ات)\s*صلح|"
    r"تحریم\s*نظامی|مانور|رزمایش|پایگاه\s*(?:هوایی|نظامی)|"
    r"Gaza|Ukraine|Israel|Lebanon|Syria|Russia|Pentagon|NATO|"
    r"flight|aircraft|ADS-?B"
    r")",
    re.I,
)

_ACTOR_ORGS = re.compile(
    r"(?:"
    r"وزارت|ارتش|سپاه|نیروی\s*هوایی|نیروی\s*دریایی|پنتاگون|کاخ\s*سفید|"
    r"کابینه|سخنگو|رئیس[\u200c\s]*جمهور|نخست[\u200c\s]*وزیر|کنست|معاون\s*اول|"
    r"وزیر\s*امور\s*خارجه|وزیر\s*خارجه|وزیر\s*دفاع|"
    r"ناتو|حماس|حزب[\u200c\s]*الله|IDF|Reuters|رویترز|AP|AFP|"
    r"Pentagon|White\s+House|Netanyahu|نتانیاهو|ترامپ|Trump|"
    r"پزشکیان|عارف|عراقچی|Araghchi"
    r")",
    re.I,
)

_STAT_RE = re.compile(
    r"(?:"
    r"\d{1,3}(?:,\d{3})+|"
    r"\d+(?:\.\d+)?\s*(?:هزار|میلیون|میلیارد|درصد|٪|%)|"
    r"\d+\s*(?:فروند|نفر|کشته|زخمی|موشک|پهپاد|بمب|تانک|هواپیما)"
    r")"
)

_PLACE_HINT = re.compile(
    r"(?:"
    r"غزه|اوکراین|ایران|اسرائیل|لبنان|سوریه|عراق|یمن|روسیه|آمریکا|"
    r"تهران|تل[\u200c\s]*آویو|کی[یئ]ف|دمشق|بیروت|نوار\s*غزه|"
    r"Gaza|Ukraine|Iran|Israel|Lebanon|Syria|Russia|Nevada|Kerch"
    r")",
    re.I,
)

_NEWS_STRUCTURE = re.compile(
    r"[🔺◾️♦️❌⭕️🔴🟡🟢]|طبق\s*گزارش|به\s*نقل\s*از|خبرگزاری"
)

# --- negative: satire / rhetorical / soft / promo ---
_RHETORICAL = re.compile(
    r"(?:"
    r"چیشد|چی\s*شد|مگه(?:\s*نه)?|یعنی\s*چ[یئ]|آخه\s|"
    r"چرا\s+(?:باید|نباید|تصمیم|فکر)|"
    r"راضی\s*هستید|یا\s*بگم|بیشتر\s*تلاش\s*کنه|"
    r"باورش\s*سخت\s*است|"
    r"[؟!?]{2,}|"
    r"!\s*[؟?]|\?\s*!"
    r")"
)

_MOCKERY = re.compile(
    r"(?:"
    r"مسخره|مضحک|خنده‌?دار|جوک|طنز|به\s*به|دمت\s*گرم|"
    r"کاش|انگار|ظاهراً\s*یادش|خودشونو?\s*گم|"
    r"ایلان\s*ماسک\s*ایرانی|پوشالی|"
    r"به\s*مسلخ|از\s*بیخ\s*اشتباه|حضرات|"
    r"هعی\s*(?:مسخره|میان)|قصه\s*میگ(?:ن|ویند)|"
    r"lol|lmao|rofl"
    r")",
    re.I,
)

_SECOND_PERSON = re.compile(
    r"(?:"
    r"خودتون|شما\s+(?:که|هم|دیگه)|تصمیم\s*گرفتید|"
    r"مقایسه\s*کنید|فکر\s*می‌کنید|یادتان|یادتون|"
    r"رو\s*می\s*بینید|می\s*بینید\.\.|راضی\s*هستید"
    r")"
)

_SARCASTIC_REINTERPRET = re.compile(
    r"(?:"
    r"منظورش|منظورشان|یعنی\s*همون|"
    r"منظورش\s*از|ترجمه[:：]|به\s*زبان\s*ساده‌?|"
    r"یعنی\s*(?:دلار|موفقیت|همون)"
    r")"
)

_OPINION_MARKERS = re.compile(
    r"(?:"
    r"به\s*نظرم|به\s*عقید[ه‌ه]|تحلیل\s*من|من\s*فکر\s*می‌کنم|"
    r"باید\s*(?:بگم|گفت)|حرف\s*حساب|نکته\s*اینه|"
    r"افتخار\s*می‌کنم|باید\s*خودمونو|"
    r"به\s*فکر\s*مردم|درد\s*مردم"
    r")"
)

_SOFT_POLITICS = re.compile(
    r"(?:"
    r"ابهت\s*(?:نظام|کشور)|معیشت|نون\s*شب|"
    r"لباس\s*گرم|کاپشن|چراغ\s*مطالعه|اتاق\s*تاریک|"
    r"صرفه‌?جویی\s*(?:در\s*)?(?:مصرف\s*)?انرژی|"
    r"نفسشون\s*از\s*جای\s*گرم|گزافه‌?\s*گویی|"
    r"اسکناس\s*\d+\s*تومان|ارزش\s*پول\s*ملی|"
    r"دلار\s*(?:در\s*)?آستان[ه‌ه]|دلار\s*\d|"
    r"#اقتصاد|سقوط\s*ارزش\s*پول"
    r")"
)

_PROMO = re.compile(
    r"(?:"
    r"VPN|HotSpot|تعرفه\s*سرویس|تست\s*رایگان|"
    r"خریدت?\s*رو\s*انجام|خرید\s*و\s*دریافت|"
    r"تبلیغات\s*فوق|مورد\s*تأیید\s*کانال|مورد\s*تایید\s*کانال|"
    r"پینگ\s*مناسب|سرویس\s*VIP|نامحدود\s*(?:تک|دو)\s*کاربر|"
    r"عضویت\s*در\s*کانال\s*تست|پشتیبانی\s*تمام\s*وقت|"
    r"اینترنت\s*سریع\s*و\s*پایدار"
    r")",
    re.I,
)

_META_NOISE = re.compile(
    r"(?:"
    r"live\s*stream\s*scheduled|scheduled\s*for|"
    r"پادکست|گفتگوی\s*آنلاین|سخنران|مجری\s*برنامه|"
    r"شرکت\s*کنند[ه‌ه]\s*در\s*لایو|با\s*تشکر\s*از\s*مخاطبین|"
    r"موضوع\s*:|مدیریت\s*و\s*مجری|"
    r"عضویت|کانال\s*ما|لینک\s*عضویت|"
    r"نظرسنجی|پول‌?خواهی"
    r")",
    re.I,
)

_LIFESTYLE_QUOTE = re.compile(
    r"(?:"
    r"میخوابم|می‌خوابم|با\s*کاپشن|با\s*لباس\s*گرم|"
    r"از\s*کرسی\s*استفاده|صندلی.*صرفه‌?جویی"
    r")"
)


@dataclass
class TriageResult:
    """Schema-based pre-AI gate: is this post a checkable news claim?"""

    worth_analyze: bool
    category: Category
    score: int  # 0-100 claimability
    reasons: list[str] = field(default_factory=list)
    signals: dict[str, int] = field(default_factory=dict)

    @property
    def status_tag(self) -> str:
        return f"skipped:{self.category}"


def _strip_trailing_bylines(text: str) -> str:
    """Drop author signature / @handle lines at the end only."""
    lines = (text or "").splitlines()
    while lines:
        s = lines[-1].strip()
        if not s:
            lines.pop()
            continue
        if re.fullmatch(r"@\w+", s):
            lines.pop()
            continue
        if _BYLINE_LINE_RE.match(s):
            lines.pop()
            continue
        # "HIMARS ✍" or "Leopard✍" possibly with extra spaces
        compact = re.sub(r"\s+", " ", s)
        if _SIGNATURE_RE.fullmatch(compact) or _BYLINE_LINE_RE.match(compact):
            lines.pop()
            continue
        break
    return "\n".join(lines)


def _normalize(text: str) -> str:
    # Remove writer bylines first (end of post), keep weapon names inside body.
    t = _strip_trailing_bylines(text or "")
    t = _EMOJI_NOISE_RE.sub(" ", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _is_signature_line(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return True
    if re.fullmatch(r"@\w+", s):
        return True
    if _BYLINE_LINE_RE.match(s):
        return True
    compact = re.sub(r"\s+", " ", s)
    if _SIGNATURE_RE.fullmatch(compact):
        return True
    stripped = _SIGNATURE_RE.sub(" ", s)
    stripped = _EMOJI_NOISE_RE.sub(" ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    return len(stripped) < 3


def _punchline_hit(raw: str) -> bool:
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    while lines and _is_signature_line(lines[-1]):
        lines.pop()
    if len(lines) < 2:
        return False
    for last in lines[-2:]:
        last_n = _normalize(last)
        if not last_n:
            continue
        if (
            _RHETORICAL.search(last)
            or _RHETORICAL.search(last_n)
            or _MOCKERY.search(last_n)
            or _SECOND_PERSON.search(last_n)
            or _SARCASTIC_REINTERPRET.search(last_n)
            or last_n.endswith(("؟", "?", "!"))
            or last_n.startswith("منظورش")
        ):
            return True
    return False


# Role/office words (not a closed name list) — structure of attribution
_ROLE_WORD = re.compile(
    r"(?:"
    r"وزیر|رئیس|نخست[\u200c\s]*وزیر|سخنگو|فرمانده|دبیر|معاون|"
    r"نماینده|مقام|دبیرکل|سفیر|ملک|پادشاه|رئیس[\u200c\s]*جمهور|"
    r"minister|president|spokesman|commander|secretary|ambassador"
    r")",
    re.I,
)
# Specific tokens that make a claim searchable without knowing the topic
_SPECIFIC_TOKEN = re.compile(
    r"(?:"
    r"\b[A-Z0-9]{1,2}-[A-Z0-9]{3,5}\b|"  # regs / codes
    r"\b[A-Z]{2,}[A-Z0-9-]{2,}\b|"  # APKWS, CENTCOM, BBJ…
    r"\d{1,2}\s*(?:ژانویه|فوریه|مارس|آوریل|مه|مه|ژوئن|ژوئیه|اوت|سپتامبر|اکتبر|نوامبر|دسامبر)|"
    r"\d{1,2}\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b|"
    r"۲۰\d{2}|20\d{2}"
    r")",
    re.I,
)


def triage_text(text: str, *, threshold: int = 40) -> TriageResult:
    """
    Topic-agnostic gate: is there a *checkable claim*, or only junk/satire/promo?

    We do NOT decide the subject (planes, missiles, oil, …). Subject discovery
    and search queries belong to the AI browser_search step.
    """
    raw = (text or "").strip()
    if not raw or len(raw) < 12:
        return TriageResult(False, "empty", 0, ["متن خالی/خیلی کوتاه"], {"len": 0})

    cleaned = _normalize(raw)
    if len(cleaned) < 10:
        return TriageResult(False, "empty", 0, ["بعد از پاکسازی چیزی نماند"], {"len": 0})

    signals: dict[str, int] = {"len": len(cleaned)}
    score = 40
    reasons: list[str] = []

    # --- hard rejects (shape, not topic) ---
    if _PROMO.search(raw) or _PROMO.search(cleaned):
        return TriageResult(False, "promo", 0, ["تبلیغ/فروش سرویس"], {"len": len(cleaned), "promo": 1})
    if _META_NOISE.search(raw) or _META_NOISE.search(cleaned):
        return TriageResult(False, "meta_noise", 0, ["پادکست/لایو/متای کانال"], {"len": len(cleaned), "meta": 1})

    # --- claim-structure positives (topic-agnostic) ---
    quote_like = bool(re.search(r"[«»\"].{8,}|:\s*.{12,}", cleaned))
    if quote_like:
        score += 12
        signals["quote_like"] = 1
        reasons.append("ساختار نقل‌قول/اسناد")

    if _ROLE_WORD.search(cleaned):
        score += 10
        signals["role"] = 1
        reasons.append("نقش/سمت در متن")

    if _EVENT_VERBS.search(cleaned):
        score += 14
        signals["event_verb"] = 1
        reasons.append("فعل رویدادی")

    if _STAT_RE.search(cleaned):
        score += 12
        signals["stat"] = 1
        reasons.append("عدد/آمار")

    if _SPECIFIC_TOKEN.search(raw) or _SPECIFIC_TOKEN.search(cleaned):
        score += 10
        signals["specific_token"] = 1
        reasons.append("شناسه/تاریخ مشخص")

    if _NEWS_STRUCTURE.search(raw):
        score += 6
        signals["news_structure"] = 1
        reasons.append("قالب خبری")

    # Optional soft boosts from known mil/place lexicons — NEVER a gate
    if _MIL_DOMAIN.search(cleaned):
        score += 4
        signals["mil_hint"] = 1
    if _PLACE_HINT.search(cleaned):
        score += 3
        signals["place_hint"] = 1
    if _ACTOR_ORGS.search(cleaned):
        score += 3
        signals["known_actor_hint"] = 1

    if len(cleaned) >= 160:
        score += 6
        signals["long"] = 1
    elif len(cleaned) < 60:
        score -= 10
        signals["short"] = 1

    # Assertive claim if structure says so — independent of emoji / topic list
    assertive = (
        signals.get("quote_like", 0)
        + signals.get("event_verb", 0)
        + signals.get("stat", 0)
        + signals.get("specific_token", 0)
        + signals.get("role", 0)
    )
    signals["assertive"] = assertive
    if assertive >= 2:
        score += 8
        reasons.append("ادعای قابل‌بررسی")

    # --- negatives: only kill when claim structure is weak ---
    rhetorical = bool(_RHETORICAL.search(cleaned) or _RHETORICAL.search(raw))
    mockery = bool(_MOCKERY.search(cleaned) or _MOCKERY.search(raw))
    second_person = bool(_SECOND_PERSON.search(cleaned))
    opinion = bool(_OPINION_MARKERS.search(cleaned))
    soft = bool(_SOFT_POLITICS.search(cleaned) or _SOFT_POLITICS.search(raw))
    reinterpret = bool(_SARCASTIC_REINTERPRET.search(cleaned))
    humor = bool(_HUMOR_EMOJI.search(raw))
    lifestyle = bool(_LIFESTYLE_QUOTE.search(cleaned))
    punchline = _punchline_hit(raw)

    if rhetorical:
        score -= 18 if assertive < 2 else 6
        signals["rhetorical"] = 1
        reasons.append("لحن بلاغی")
    if mockery:
        score -= 22 if assertive < 2 else 8
        signals["mockery"] = 1
        reasons.append("مسخره/نیش")
    if second_person:
        score -= 16 if assertive < 2 else 4
        signals["second_person"] = 1
        reasons.append("خطاب مخاطب")
    if opinion:
        score -= 14 if assertive < 2 else 4
        signals["opinion"] = 1
        reasons.append("نظر شخصی")
    if soft and assertive < 2:
        score -= 16
        signals["soft_politics"] = 1
        reasons.append("سیاست نرم بدون ادعا")
    if reinterpret:
        score -= 22 if assertive < 2 else 6
        signals["reinterpret"] = 1
        reasons.append("بازتفسیر طعنه‌آمیز")
    if humor:
        # Emoji alone never decides — only matters with weak claim + satire cues
        if assertive >= 2 and not (mockery or reinterpret or punchline):
            score -= 2
            signals["humor_emoji"] = 1
            reasons.append("ایموجی تزئینی")
        else:
            score -= 16
            signals["humor_emoji"] = 1
            reasons.append("ایموجی طنز")
    if lifestyle and assertive < 2:
        score -= 16
        signals["lifestyle"] = 1
        reasons.append("سبک‌زندگی")
    if punchline and assertive < 2:
        score -= 16
        signals["punchline"] = 1
        reasons.append("ضربه آخر طنز")

    score = max(0, min(100, score))

    # Category from *shape*, not from topic vocabulary
    if (mockery or reinterpret) and assertive < 2:
        category: Category = "satire_commentary"
    elif punchline and humor and assertive < 2:
        category = "satire_commentary"
    elif rhetorical and assertive < 2:
        category = "rhetorical"
    elif soft and assertive < 2:
        category = "soft_politics"
    elif (opinion or second_person or lifestyle) and assertive < 2:
        category = "pure_opinion"
    elif signals.get("stat") and score >= threshold:
        category = "stat_claim"
    elif quote_like and score >= threshold:
        category = "quote_claim"
    elif score >= threshold and assertive >= 1:
        category = "event_report"
    else:
        category = "unknown"

    skip_cats = {
        "satire_commentary",
        "rhetorical",
        "pure_opinion",
        "soft_politics",
        "promo",
        "meta_noise",
        "empty",
    }
    worth = score >= threshold and category not in skip_cats and assertive >= 1

    if not worth and not reasons:
        reasons.append("ادعا/ساختار قابل‌بررسی دیده نشد")

    seen: set[str] = set()
    uniq: list[str] = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            uniq.append(r)

    return TriageResult(
        worth_analyze=worth,
        category=category,
        score=score,
        reasons=uniq[:8],
        signals=signals,
    )
