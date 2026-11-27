#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت تيليجرام لتحميل الفيديوهات
ابعتله لينك فيديو من يوتيوب أو تيك توك أو انستجرام أو فيسبوك أو X (تويتر)
وهو هيحمّل الفيديو ويبعتهولك في الشات على طول.
"""

import asyncio
import os
import re
import shutil
import tempfile

import yt_dlp
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ============================================================
#  حط توكن البوت بتاعك هنا بين علامتي التنصيص
#  (هتجيبه من @BotFather على تيليجرام - شوف ملف التعليمات)
#  مثال: BOT_TOKEN = "123456789:AAxxxxxxxxxxxxxxxxxxxxxxxxx"
# ============================================================
BOT_TOKEN = os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN", "PASTE_YOUR_BOT_TOKEN_HERE")

# حد تيليجرام لإرسال الملفات من البوتات: 50 ميجابايت
MAX_FILE_SIZE = 49 * 1024 * 1024

# مدة أقصاها 10 دقايق لتحميل فيديو واحد
DOWNLOAD_TIMEOUT = 600

URL_RE = re.compile(r"https?://[^\s<>\"']+")


def download_video(url: str, work_dir: str) -> str:
    """يحمّل الفيديو ويرجع مسار الملف. بيشتغل في thread منفصل."""
    outtmpl = os.path.join(work_dir, "video.%(ext)s")
    ydl_opts = {
        # نحاول نجيب أحسن جودة mp4 تحت 50 ميجا، ولو مفيش نجيب أحسن جودة
        # وهنفحص الحجم بعدين
        "format": (
            "best[filesize<50M][ext=mp4]/"
            "best[filesize<50M]/"
            "bv*[height<=720][ext=mp4]+ba[ext=m4a]/"
            "bv*[height<=720]+ba/"
            "best[ext=mp4]/best"
        ),
        "merge_output_format": "mp4",
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    # يوتيوب بيعمل bot-check على سيرفرات الكلاود، فنجرّب clients مختلفة
    clients = [None, "mweb", "tv", "android", "web_safari"]
    last_err = None
    for client in clients:
        opts = dict(ydl_opts)
        if client:
            opts["extractor_args"] = {"youtube": {"player_client": [client]}}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            break
        except Exception as e:
            last_err = e
            print(f"download failed with player_client={client}: {e}")
    else:
        raise last_err

    for name in os.listdir(work_dir):
        if name.startswith("video."):
            return os.path.join(work_dir, name)
    raise RuntimeError("الملف اتنزّل بس مش لاقيه")


async def send_action_loop(chat, stop_event: asyncio.Event):
    """يفضل يبعت 'جاري التحميل...' لحد ما الفيديو يجهز."""
    while not stop_event.is_set():
        try:
            await chat.send_action(ChatAction.UPLOAD_VIDEO)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4)
        except asyncio.TimeoutError:
            pass


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "أهلاً بيك! 👋\n\n"
        "ابعتلي لينك أي فيديو من يوتيوب أو تيك توك أو انستجرام أو فيسبوك أو X "
        "وأنا هحمّلهولك وأبعته هنا على طول.\n\n"
        "ملحوظة: أقصى حجم للفيديو 50 ميجابايت (ده حد تيليجرام نفسه)."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if message is None:
        return
    text = message.text or message.caption or ""

    urls = URL_RE.findall(text)
    if not urls:
        await message.reply_text(
            "ده مش لينك 🙂\n"
            "ابعتلي لينك فيديو (بيبدأ بـ http أو https) وأنا هحمّلهولك."
        )
        return

    url = urls[0]

    stop_event = asyncio.Event()
    action_task = asyncio.create_task(send_action_loop(message.chat, stop_event))

    work_dir = tempfile.mkdtemp(prefix="vidbot_")
    try:
        try:
            file_path = await asyncio.wait_for(
                asyncio.to_thread(download_video, url, work_dir),
                timeout=DOWNLOAD_TIMEOUT,
            )
        except asyncio.TimeoutError:
            await message.reply_text(
                "التحميل خد وقت طويل أوي واتلغى ⏱️ جرب فيديو أقصر أو لينك تاني."
            )
            return
        except Exception:
            await message.reply_text(
                "مقدرتش أحمّل الفيديو ده 😕\n"
                "ممكن اللينك يكون غلط، أو الفيديو خاص/محمي، أو الموقع رافض التحميل دلوقتي. "
                "اتأكد من اللينك وجرب تاني."
            )
            return

        size = os.path.getsize(file_path)
        if size > MAX_FILE_SIZE:
            await message.reply_text(
                "الفيديو ده أكبر من 50 ميجابايت 📦\n"
                "تيليجرام مش بيسمح للبوتات تبعت ملفات أكبر من كده، للأسف مش هقدر أبعته."
            )
            return

        try:
            with open(file_path, "rb") as f:
                await message.reply_video(
                    video=f,
                    supports_streaming=True,
                    read_timeout=120,
                    write_timeout=120,
                )
        except Exception:
            await message.reply_text(
                "الفيديو اتنزّل بس حصلت مشكلة وأنا ببعته 😕 جرب تاني بعد شوية."
            )
    finally:
        stop_event.set()
        action_task.cancel()
        shutil.rmtree(work_dir, ignore_errors=True)


def start_health_server():
    """خادم HTTP صغير لصفحة الصحة - منصة الاستضافة بتتأكد بيه إن البوت شغال."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("ok".encode("utf-8"))

        def log_message(self, *args):
            pass

    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Health server listening on port {port}")


def main():
    if BOT_TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE" or not BOT_TOKEN.strip():
        print("=" * 50)
        print("لازم تحط توكن البوت الأول!")
        print("افتح ملف video_bot.py وحط التوكن في السطر اللي فوق")
        print("BOT_TOKEN = \"التوكن هنا\"")
        print("=" * 50)
        return

    start_health_server()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_message))

    print("البوت شغال دلوقتي ✅ ... سيب النافذة مفتوحة عشان يفضل شغال")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
