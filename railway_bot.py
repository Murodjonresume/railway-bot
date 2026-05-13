"""
O'zbekiston Temir Yo'llari - Chipta Monitoring Telegram Bot
============================================================
Ishlatish:
  pip install requests python-telegram-bot schedule

Sozlash:
  1. BOT_TOKEN — 8955812120:AAGaOclpO3TSzpfC_KkMf1EijwqqhgtwqV8
  2. CHAT_ID   — 5154997233

Botga buyruqlar:
  /start Toshkent Samarqand 15.06.2025   — monitoring boshlash
  /status                                 — hozirgi holat
  /stop                                   — to'xtatish
"""

import os
import time
import logging
import schedule
import threading
import requests
from datetime import datetime
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

# ─── SOZLAMALAR ──────────────────────────────────────────────────────────────
BOT_TOKEN = "8955812120:AAGaOclpO3TSzpfC_KkMf1EijwqqhgtwqV8"   # @BotFather dan
CHAT_ID   = 5154997233                       # @userinfobot dan (raqam)
CHECK_INTERVAL_SECONDS = 60                 # 1 daqiqa

# ─── LOGGING ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("railway_bot.log", encoding="utf-8"),
    ]
)
log = logging.getLogger(__name__)

# ─── HOLAT ───────────────────────────────────────────────────────────────────
monitoring = {
    "active":     False,
    "from_city":  "",
    "to_city":    "",
    "date":       "",       # format: DD.MM.YYYY
    "found":      False,
    "check_count": 0,
    "last_check": None,
}

# ─── SHAHAR KODLARI (eticket.railway.uz) ─────────────────────────────────────
# Asosiy shaharlar. Kerak bo'lsa qo'shing.
CITY_CODES = {
    "toshkent":    2900000,
    "samarqand":   2900600,
    "buxoro":      2901300,
    "navoiy":      2901200,
    "qarshi":      2901700,
    "termiz":      2902100,
    "farg'ona":    2900900,
    "andijon":     2900700,
    "namangan":    2900800,
    "nukus":       2902500,
    "urganch":     2902300,
    "xiva":        2902400,
    "jizzax":      2900400,
    "guliston":    2900300,
}

def get_city_code(name: str) -> int | None:
    """Shahar nomidan kod qaytaradi (kichik harf bilan taqqoslash)."""
    return CITY_CODES.get(name.strip().lower())

# ─── API SO'ROV ───────────────────────────────────────────────────────────────
API_URL = "https://eticket.railway.uz/api/v1/trains/availability"

HEADERS = {
    "Accept":          "application/json, text/plain, */*",
    "Accept-Language": "uz-UZ,uz;q=0.9,ru;q=0.8",
    "Content-Type":    "application/json",
    "Origin":          "https://eticket.railway.uz",
    "Referer":         "https://eticket.railway.uz/uz/pages/trains-page",
    "User-Agent":      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0.0.0 Safari/537.36",
}

def check_tickets(from_code: int, to_code: int, date: str) -> dict:
    """
    API dan chipta mavjudligini tekshiradi.
    date formati: DD.MM.YYYY
    Qaytaradi: {"available": bool, "trains": list, "error": str|None}
    """
    payload = {
        "depStation": from_code,
        "arrStation": to_code,
        "depDate":    date,
        "passengers": [{"type": "ADULT", "count": 1}],
    }

    try:
        resp = requests.post(API_URL, json=payload, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        trains = data.get("trains") or data.get("data") or []
        available_trains = []

        for t in trains:
            # Har xil joy turlarini tekshiramiz
            seats = (
                t.get("freeSeats") or
                t.get("availableSeats") or
                t.get("seats") or
                0
            )
            if seats and int(seats) > 0:
                available_trains.append({
                    "train_number": t.get("trainNumber") or t.get("number", "?"),
                    "departure":    t.get("depTime") or t.get("departureTime", "?"),
                    "arrival":      t.get("arrTime") or t.get("arrivalTime", "?"),
                    "seats":        seats,
                    "price":        t.get("minPrice") or t.get("price", "?"),
                })

        return {"available": len(available_trains) > 0, "trains": available_trains, "error": None}

    except requests.exceptions.HTTPError as e:
        # Agar API topilmasa, scraping usuliga o'tamiz
        log.warning(f"API xato {e.response.status_code}, scraping…")
        return check_tickets_scraping(from_code, to_code, date)
    except Exception as e:
        log.error(f"So'rovda xato: {e}")
        return {"available": False, "trains": [], "error": str(e)}


def check_tickets_scraping(from_code: int, to_code: int, date: str) -> dict:
    """
    Agar asosiy API ishlamasa, boshqa endpoint sinab ko'radi.
    """
    fallback_urls = [
        "https://eticket.railway.uz/api/trains/search",
        "https://eticket.railway.uz/api/v2/search",
    ]
    payload = {
        "from": from_code,
        "to":   to_code,
        "date": date,
    }
    for url in fallback_urls:
        try:
            r = requests.post(url, json=payload, headers=HEADERS, timeout=15)
            if r.status_code == 200:
                data = r.json()
                trains = data.get("trains") or data.get("result") or []
                return {"available": len(trains) > 0, "trains": trains, "error": None}
        except Exception:
            continue
    return {"available": False, "trains": [], "error": "API topilmadi"}


# ─── TELEGRAM XABAR YUBORISH ──────────────────────────────────────────────────
_bot_app = None   # global ApplicationBuilder instance

async def send_message(text: str):
    """Berilgan chatga xabar yuboradi."""
    if _bot_app:
        await _bot_app.bot.send_message(
            chat_id=CHAT_ID,
            text=text,
            parse_mode="HTML"
        )

def send_message_sync(text: str):
    """Sinxron wrapper (schedule thread uchun)."""
    import asyncio
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(send_message(text))
    finally:
        loop.close()


# ─── ASOSIY TEKSHIRUV ─────────────────────────────────────────────────────────
def run_check():
    """Har daqiqada chaqiriladigan asosiy funksiya."""
    if not monitoring["active"] or monitoring["found"]:
        return

    monitoring["check_count"] += 1
    monitoring["last_check"] = datetime.now().strftime("%H:%M:%S")
    log.info(f"#{monitoring['check_count']} tekshiruv | "
             f"{monitoring['from_city']} → {monitoring['to_city']} | "
             f"{monitoring['date']}")

    from_code = get_city_code(monitoring["from_city"])
    to_code   = get_city_code(monitoring["to_city"])

    result = check_tickets(from_code, to_code, monitoring["date"])

    if result["error"]:
        log.warning(f"Xato: {result['error']}")
        if monitoring["check_count"] % 10 == 0:   # har 10 daqiqada xato xabari
            send_message_sync(f"⚠️ Xato: {result['error']}\nTekshiruv davom etmoqda…")
        return

    if result["available"]:
        monitoring["active"] = False
        monitoring["found"]  = True
        log.info("✅ CHIPTA TOPILDI!")

        trains_text = ""
        for t in result["trains"][:5]:   # maksimal 5 ta ko'rsatamiz
            trains_text += (
                f"\n🚆 <b>Poyezd {t['train_number']}</b>\n"
                f"   🕐 {t['departure']} → {t['arrival']}\n"
                f"   💺 Joy: {t['seats']} ta\n"
                f"   💰 Narx: {t['price']} so'm\n"
            )

        msg = (
            f"🎉 <b>CHIPTA TOPILDI!</b>\n"
            f"{'─'*30}\n"
            f"📍 {monitoring['from_city'].title()} → {monitoring['to_city'].title()}\n"
            f"📅 {monitoring['date']}\n"
            f"{trains_text}\n"
            f"🔗 Sotib olish: https://eticket.railway.uz\n\n"
            f"✅ Monitoring to'xtatildi."
        )
        send_message_sync(msg)
    else:
        # Har 15 daqiqada "hali yo'q" eslatmasi
        if monitoring["check_count"] % 15 == 0:
            send_message_sync(
                f"ℹ️ #{monitoring['check_count']}-tekshiruv — chipta hali yo'q.\n"
                f"📍 {monitoring['from_city'].title()} → {monitoring['to_city'].title()} | {monitoring['date']}\n"
                f"🔄 Davom etmoqda…"
            )


# ─── TELEGRAM BUYRUQLARI ──────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /start Toshkent Samarqand 15.06.2025
    """
    args = context.args
    if len(args) < 3:
        await update.message.reply_text(
            "❌ Noto'g'ri format.\n\n"
            "To'g'ri ishlatish:\n"
            "<code>/start Toshkent Samarqand 15.06.2025</code>\n\n"
            "Mavjud shaharlar: Toshkent, Samarqand, Buxoro, Navoiy, "
            "Qarshi, Termiz, Farg'ona, Andijon, Namangan, Nukus, "
            "Urganch, Xiva, Jizzax, Guliston",
            parse_mode="HTML"
        )
        return

    from_city = args[0]
    to_city   = args[1]
    date      = args[2]   # DD.MM.YYYY

    # Shahar kodlarini tekshirish
    if not get_city_code(from_city):
        await update.message.reply_text(f"❌ '{from_city}' shahri topilmadi. Ro'yxatni /help dan ko'ring.")
        return
    if not get_city_code(to_city):
        await update.message.reply_text(f"❌ '{to_city}' shahri topilmadi.")
        return

    # Sana formatini tekshirish
    try:
        datetime.strptime(date, "%d.%m.%Y")
    except ValueError:
        await update.message.reply_text("❌ Sana formati noto'g'ri. DD.MM.YYYY bo'lishi kerak, masalan: 15.06.2025")
        return

    # Monitoringni sozlash
    monitoring.update({
        "active":      True,
        "from_city":   from_city.lower(),
        "to_city":     to_city.lower(),
        "date":        date,
        "found":       False,
        "check_count": 0,
        "last_check":  None,
    })

    await update.message.reply_text(
        f"✅ <b>Monitoring boshlandi!</b>\n"
        f"{'─'*30}\n"
        f"📍 {from_city.title()} → {to_city.title()}\n"
        f"📅 {date}\n"
        f"⏱ Har {CHECK_INTERVAL_SECONDS} soniyada tekshiriladi\n\n"
        f"Chipta topilsa darhol xabar olasiz!\n"
        f"To'xtatish uchun: /stop",
        parse_mode="HTML"
    )
    log.info(f"Monitoring boshlandi: {from_city} → {to_city} | {date}")


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/stop — monitoringni to'xtatish."""
    if not monitoring["active"]:
        await update.message.reply_text("ℹ️ Monitoring allaqachon to'xtatilgan.")
        return

    monitoring["active"] = False
    await update.message.reply_text(
        f"🛑 Monitoring to'xtatildi.\n"
        f"Jami {monitoring['check_count']} ta tekshiruv bajarildi."
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/status — hozirgi holat."""
    if not monitoring["active"] and not monitoring["from_city"]:
        await update.message.reply_text("ℹ️ Hech qanday monitoring ishlamayapti.\n/start bilan boshlang.")
        return

    status = "🟢 Faol" if monitoring["active"] else ("✅ Chipta topildi" if monitoring["found"] else "🔴 To'xtatilgan")
    await update.message.reply_text(
        f"📊 <b>Holat</b>\n"
        f"{'─'*25}\n"
        f"Status: {status}\n"
        f"📍 {monitoring['from_city'].title()} → {monitoring['to_city'].title()}\n"
        f"📅 {monitoring['date']}\n"
        f"🔢 Tekshiruvlar: {monitoring['check_count']}\n"
        f"🕐 Oxirgi tekshiruv: {monitoring['last_check'] or '—'}",
        parse_mode="HTML"
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/help"""
    await update.message.reply_text(
        "🤖 <b>Railway Chipta Monitoring Bot</b>\n\n"
        "<b>Buyruqlar:</b>\n"
        "/start [dan] [ga] [sana] — monitoring boshlash\n"
        "  Misol: <code>/start Toshkent Samarqand 20.06.2025</code>\n\n"
        "/stop — to'xtatish\n"
        "/status — holat ko'rish\n"
        "/help — yordam\n\n"
        "<b>Mavjud shaharlar:</b>\n"
        "Toshkent, Samarqand, Buxoro, Navoiy, Qarshi,\n"
        "Termiz, Farg'ona, Andijon, Namangan, Nukus,\n"
        "Urganch, Xiva, Jizzax, Guliston",
        parse_mode="HTML"
    )


# ─── SCHEDULE THREAD ─────────────────────────────────────────────────────────
def schedule_thread():
    """Alohida threadda schedule ishlatadi."""
    schedule.every(CHECK_INTERVAL_SECONDS).seconds.do(run_check)
    while True:
        schedule.run_pending()
        time.sleep(1)


# ─── MAIN ─────────────────────────────────────────────────────────────────────
def main():
    global _bot_app

    log.info("Bot ishga tushmoqda…")

    # Schedule threadni boshlash
    t = threading.Thread(target=schedule_thread, daemon=True)
    t.start()

    # Telegram bot
    _bot_app = ApplicationBuilder().token(BOT_TOKEN).build()
    _bot_app.add_handler(CommandHandler("start",  cmd_start))
    _bot_app.add_handler(CommandHandler("stop",   cmd_stop))
    _bot_app.add_handler(CommandHandler("status", cmd_status))
    _bot_app.add_handler(CommandHandler("help",   cmd_help))

    log.info("Bot tayyor. Telegram da /help yozing.")
    _bot_app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
