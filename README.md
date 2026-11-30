# بات راستی‌آزمایی خبر تلگرام (کاملاً رایگان)

خبرهای کانال‌های عمومی مثل `@MILITARYTODAYIR` را می‌خواند، با جستجوی وب شواهد جمع می‌کند، با AI رایگان تحلیل/راستی‌آزمایی می‌کند، و **همه** خبرهای بررسی‌شده را (تأییدشده یا نشده) با امتیاز و دلیل در کانال مقصد منتشر می‌کند.

## استک رایگان (نتیجه تحقیق)

| بخش | انتخاب رایگان | جایگزین |
|---|---|---|
| خواندن کانال عمومی | اسکرپ `t.me/s/USERNAME` (بدون API و بدون شماره) | Telethon (نیاز به اکانت) / APIهای پولی |
| جستجوی شواهد | `ddgs` + Google News RSS | Tavily (۱۰۰۰/ماه) / Serper (۲۵۰۰ یک‌بار) |
| هوش مصنوعی | **Groq** (پیشنهاد اول) | Gemini Free / OpenRouter `:free` |
| انتشار | Bot API رسمی تلگرام | — |
| اجرا زمان‌بندی‌شده | GitHub Actions cron | اجرای لوکال `loop` / Oracle Always Free VM |

### نکته مهم درباره Bot API
بات معمولی **نمی‌تواند** تاریخچه کانال دیگران را بخواند مگر ادمین باشد. برای کانال عمومیِ دیگران، خواندن از پیش‌نمایش وب (`t.me/s/...`) بهترین مسیر کاملاً رایگان است. `@MILITARYTODAYIR` این پیش‌نمایش را دارد.

### محدودیت واقعیت‌سنجی
هیچ AI رایگانی «حقیقت مطلق» جنگ/نظامی را تضمین نمی‌کند. بات بر اساس شواهد وب حکم می‌دهد و نتیجه (امتیاز + دلایل) را روی کانال می‌نویسد — حتی اگر تأییدنشده باشد.

## راه‌اندازی سریع

### ۱) وابستگی‌ها
```bash
cd telegram-news-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### ۲) کلیدها (همه رایگان)

1. **ربات تلگرام:** [@BotFather](https://t.me/BotFather) → `/newbot` → توکن را در `TELEGRAM_BOT_TOKEN` بگذار.
2. **کانال مقصد:** مثلاً `@trust_news_military` — بات را **ادمین** کن (Post + Change info)، `DEST_CHANNEL` را همان بگذار، بعد یک‌بار `python -m src.main setup-channel`. برای **Comments** در تلگرام: Manage → Discussion → ساخت/وصل گروه. برای **Reactions**: Manage → Reactions را روشن کن.
3. **AI (حداقل یکی):**
   - Groq: [console.groq.com](https://console.groq.com) → `GROQ_API_KEY`
   - یا Gemini: [aistudio.google.com/apikey](https://aistudio.google.com/apikey) → `GEMINI_API_KEY`
   - یا OpenRouter مدل‌های `:free`: [openrouter.ai](https://openrouter.ai) → `OPENROUTER_API_KEY`

### ۳) اولین اجرا (مهم)
برای اینکه همه اخبار قدیمی یک‌دفعه منتشر نشوند:
```bash
python -m src.main bootstrap
```

سپس تست خشک:
```bash
python -m src.main once --dry-run --limit 2
```

اجرای واقعی:
```bash
python -m src.main once --limit 3
```

حلقه مداوم روی سیستم خودت:
```bash
python -m src.main loop
```

## افزودن منبع جدید

### از فایل
`sources.yaml`:
```yaml
sources:
  - id: militarytodayir
    type: telegram_web
    handle: MILITARYTODAYIR
    enabled: true

  - id: another
    type: telegram_web
    handle: SomePublicChannel
    enabled: true
```

### از CLI
```bash
python -m src.main add-source SomePublicChannel
python -m src.main list-sources
```

### از ربات ادمین
`ADMIN_CHAT_ID` را در `.env` بگذار، بعد:
```bash
python -m src.main admin-bot
```
دستورات:
- `/addsource @channel`
- `/sources`
- `/run`
- `/bootstrap`

## اجرای رایگان روی GitHub Actions

1. ریپو را بساز و پوش کن.
2. در Settings → Secrets این‌ها را اضافه کن:
   - `TELEGRAM_BOT_TOKEN`
   - `DEST_CHANNEL`
   - `GROQ_API_KEY` (یا Gemini/OpenRouter)
   - اختیاری: `ADMIN_CHAT_ID`
3. Workflow فایل `.github/workflows/poll.yml` منابع را چک می‌کند؛ پست‌های جدید را تحلیل و همه را با نتیجهٔ راستی‌آزمایی منتشر می‌کند.
   (برای کانال دیگران webhook لحظه‌ای وجود ندارد؛ ۵ دقیقه حداقل فاصله رایگان GitHub Actions است.)
4. برای جلوگیری از خاموش شدن cron در ریپوی عمومی بعد از ۶۰ روز بی‌فعالیتی، ماهی یک کامیت کوچک بزن یا دستی `workflow_dispatch` کن.

## جریان کار

```
sources.yaml
    ↓
خواندن t.me/s/channel
    ↓
پایگاه داده SQLite (`data/newsbot.db`) — پست‌ها، صف، تحلیل‌ها، مشترکین (اسکیما: `src/schema.sql`)
    ↓
جستجوی شواهد (ddgs + Google News RSS)
    ↓
تحلیل AI (Groq → Gemini → OpenRouter)
    ↓
انتشار در کانال مقصد (با امتیاز و حکم؛ تأییدشده یا تأییدنشده)
```

## دستورات CLI

| دستور | کار |
|---|---|
| `once` | یک دور بررسی |
| `loop` | حلقه مداوم |
| `bootstrap` | علامت‌زدن اخبار فعلی بدون تحلیل |
| `add-source` | افزودن کانال |
| `list-sources` | لیست منابع |
| `admin-bot` / `bot` | ربات تلگرام (`/start`, `/situation`) |
| `serve-miniapp` | Situation Board (FastAPI + UI) |

## Situation Board (Neural Mini App)

پروداکشن روی **GitHub Pages** (همین ریپو):

- URL: `https://mohmedi-reza.github.io/telegram-news-bot/`
- گراف عصبی روابط + تحلیل AI هر ۲۴ ساعت
- دکمه روی پست‌های کانال + پست پین‌شده
- Workflow: `.github/workflows/deploy-miniapp.yml` (بعد از poll یا دستی)

```bash
# لوکال
python -m src.main serve-miniapp --port 8080

# تحلیل روزانه
python -m src.main briefing

# پست پین Situation در کانال + Menu Button
python -m src.main publish-board
```

Variable: `MINIAPP_URL=https://mohmedi-reza.github.io/telegram-news-bot/`

در BotFather یک‌بار Mini App با همین URL بساز (`/newapp`).

شاخص تنش و گراف **پیش‌بینی قطعی جنگ نیستند**؛ از خبرهای راستی‌آزمایی‌شده ساخته می‌شوند.

## هزینه‌ها

اگر فقط از مسیرهای پیشنهادی استفاده کنی: **۰ تومان**.  
کارت بانکی برای Groq/Gemini/OpenRouter روی پلن رایگان لازم نیست (برای ارتقا شاید بخواهند، ولی برای شروع رایگان کافی است).
