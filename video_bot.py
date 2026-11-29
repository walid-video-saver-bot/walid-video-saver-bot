#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت تيليجرام لتحميل الفيديوهات
ابعتله لينك فيديو من يوتيوب أو تيك توك أو انستجرام أو فيسبوك أو X (تويتر)
وهو يديك اختيارات الجودة ويحمّل اللي تختاره ويبعتهولك في الشات.

"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid

import yt_dlp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ============================================================
#  التوكن بييجي من متغيرات البيئة في الاستضافة (مش محفوظ في الكود)
# ============================================================
BOT_TOKEN = os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN", "PASTE_YOUR_BOT_TOKEN_HERE")

# حد تيليجرام لإرسال الملفات من البوتات: 50 ميجابايت
MAX_FILE_SIZE = 49 * 1024 * 1024

# مدة أقصاها 10 دقايق لتحميل فيديو واحد
DOWNLOAD_TIMEOUT = 600

URL_RE = re.compile(r"https?://[^\s<>\"']+")

# اختيارات الجودة اللي بتظهر كأزرار
QUALITY_CHOICES = [
    ("best", "⭐ أعلى جودة"),
    ("720", "📺 متوسطة 720p"),
    ("480", "📱 خفيفة 480p"),
    ("audio", "🎵 صوت بس"),
]

# فورمات yt-dlp لكل اختيار (mp4 مفضل عشان يشتغل على كل الأجهزة)
FORMAT_SELECTORS = {
    "best": (
        "best[filesize<50M][ext=mp4]/best[filesize<50M]/"
        "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/best[ext=mp4]/best"
    ),
    "720": (
        "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/"
        "best[height<=720][ext=mp4]/best[height<=720]/best"
    ),
    "480": (
        "bv*[height<=480][ext=mp4]+ba[ext=m4a]/bv*[height<=480]+ba/"
        "best[height<=480][ext=mp4]/best[height<=480]/best"
    ),
    "audio": "bestaudio[ext=m4a]/bestaudio/best",
}

# ترتيب التنزيل التلقائي لو الملف طلع أكبر من 50 ميجا
FALLBACK_ORDER = {"best": ["best", "720", "480", "audio"], "720": ["720", "480", "audio"], "480": ["480", "audio"], "audio": ["audio"]}

# يوتيوب بيعمل bot-check على سيرفرات الكلاود، فبنجرب clients كتير بالترتيب
YOUTUBE_CLIENTS = [
    None, "mweb", "tv", "android", "web_safari",
    "ios", "web_embedded", "tv_embedded", "android_vr", "web_creator",
]

BASE_YDL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "socket_timeout": 30,
    "retries": 3,
}

# ============================================================
#  حماية السيرفر (256 ميجا رام بس): تحميل واحد في نفس الوقت
# ============================================================
_HEAVY_LOCK = threading.Semaphore(1)

# يوتيوب محجوب من IP الاستضافة: بعد أول فشل بنرفض الطلبات بسرعة نص ساعة
# بدل ما كل طلب يحرق محاولات كتير ويوقّع التطبيق
_YT_BLOCKED_UNTIL = 0.0
_YT_BLOCK_SECONDS = 1800
YT_DOWN_MESSAGE = "❌ المنصة رافضة التحميل دلوقتي، جرب تاني بعد شوية."


def _yt_in_cooldown() -> bool:
    return time.time() < _YT_BLOCKED_UNTIL


def _yt_note_failure() -> None:
    global _YT_BLOCKED_UNTIL
    _YT_BLOCKED_UNTIL = time.time() + _YT_BLOCK_SECONDS

# مساعد يوتيوب: PO-token عشان نعدّي فحص البوتات (بيتجهز في start.sh على الاستضافة)
def _writable_base() -> str:
    """مسار قابل للكتابة على الاستضافة: /data لو موجود، وإلا /tmp. (هوم المستخدم للقراءة فقط)"""
    for cand in ("/data", tempfile.gettempdir()):
        try:
            probe = os.path.join(cand, ".write-probe")
            with open(probe, "w") as f:
                f.write("x")
            os.remove(probe)
            return cand
        except Exception:
            continue
    return tempfile.gettempdir()


_BOT_BASE = _writable_base()
POT_SERVER_HOME = os.environ.get("POT_SERVER_HOME", os.path.join(_BOT_BASE, "pot-server"))
POT_SCRIPT = os.path.join(POT_SERVER_HOME, "build", "generate_once.js")


def _is_youtube(url: str) -> bool:
    return "youtube.com" in url or "youtu.be" in url


def _is_twitter(url: str) -> bool:
    return "twitter.com" in url or "x.com" in url


TWITTER_STATUS_RE = re.compile(r"/status(?:es)?/(\d+)")


def _twitter_status_id(url: str):
    m = TWITTER_STATUS_RE.search(url)
    return m.group(1) if m else None


def _fxtwitter_tweet(url: str) -> dict:
    """فولباك مجاني لتغريدات X اللي yt-dlp بيرفضها من غير تسجيل دخول (المحتوى الحساس)."""
    status_id = _twitter_status_id(url)
    if not status_id:
        raise RuntimeError("fxtwitter: no status id in url")
    api = f"https://api.fxtwitter.com/i/status/{status_id}"
    req = urllib.request.Request(api, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if data.get("code") != 200 or not data.get("tweet"):
        raise RuntimeError(f"fxtwitter: {data.get('message') or 'no tweet'}")
    return data["tweet"]


def _is_twitter_no_video(err) -> bool:
    return "no video could be found" in str(err).lower()


def _ffmpeg_bin():
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        from subtitle_pipeline import ensure_ffmpeg
        return ensure_ffmpeg()
    except Exception:
        return None


def _download_twitter_direct(url: str, work_dir: str, choice: str) -> str:
    """تحميل مباشر لفيديو تغريدة عن طريق fxtwitter لما yt-dlp يتمنع (محتوى حساس)."""
    tweet = _fxtwitter_tweet(url)
    videos = (tweet.get("media") or {}).get("videos") or []
    video_url = videos[0].get("url") if videos else None
    if not video_url:
        raise RuntimeError("No video could be found in this tweet")
    tmp_path = os.path.join(work_dir, "video_direct.mp4")
    req = urllib.request.Request(video_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp_path, "wb") as f:
        shutil.copyfileobj(r, f)
    if choice == "audio":
        ffmpeg = _ffmpeg_bin()
        if not ffmpeg:
            raise RuntimeError("audio conversion unavailable")
        out = os.path.join(work_dir, "video.m4a")
        subprocess.run(
            [ffmpeg, "-y", "-i", tmp_path, "-vn", "-c:a", "aac", "-b:a", "128k", out],
            check=True, capture_output=True, timeout=180,
        )
        return out
    out = os.path.join(work_dir, "video.mp4")
    os.replace(tmp_path, out)
    return out


def _pot_available() -> bool:
    return os.path.isfile(POT_SCRIPT) and (shutil.which("deno") or shutil.which("node"))


def _opts_with_client(extra, url: str = ""):
    """يرجع نسخ من خيارات yt-dlp مع إضافة خيارات معينة، وكل مرة client مختلف ليوتيوب."""
    if url and _is_youtube(url) and _pot_available():
        opts = dict(BASE_YDL_OPTS)
        opts.update(extra)
        opts["extractor_args"] = {
            "youtubepot-bgutilscript": {"server_home": [POT_SERVER_HOME]},
        }
        yield "pot", opts
    clients = YOUTUBE_CLIENTS
    if url and _is_youtube(url) and not _pot_available():
        # من غير مساعد PO-token يوتيوب بيرفض على طول: محاولات أقل عشان الرام
        clients = YOUTUBE_CLIENTS[:3]
    for client in clients:
        opts = dict(BASE_YDL_OPTS)
        opts.update(extra)
        if url and _is_youtube(url):
            opts["retries"] = 1
            opts["socket_timeout"] = 15
        if client:
            opts["extractor_args"] = {"youtube": {"player_client": [client]}}
        yield client, opts


def get_video_title(url: str) -> str:
    """يجيب اسم الفيديو (وبيتأكد إن اللينك شغال) من غير تحميل."""
    if _is_youtube(url) and _yt_in_cooldown():
        raise RuntimeError("youtube: blocked (cooldown, skipped)")
    last_err = None
    rounds = 2 if _is_twitter(url) else 1
    for _ in range(rounds):
        for client, opts in _opts_with_client({"skip_download": True}, url):
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                return (info or {}).get("title") or "فيديو"
            except Exception as e:
                last_err = e
                print(f"info failed with player_client={client}: {e}")
    if _is_twitter(url) and _is_twitter_no_video(last_err):
        try:
            tweet = _fxtwitter_tweet(url)
            text = (tweet.get("text") or "").strip()
            return text or "فيديو"
        except Exception as e:
            print(f"fxtwitter title fallback failed: {e}")
    raise last_err


def download_video(url: str, work_dir: str, choice: str) -> str:
    """يحمّل الفيديو/الصوت بالجودة المطلوبة ويرجع مسار الملف."""
    if _is_youtube(url) and _yt_in_cooldown():
        raise RuntimeError("youtube: blocked (cooldown, skipped)")
    outtmpl = os.path.join(work_dir, "video.%(ext)s")
    selector = FORMAT_SELECTORS.get(choice, FORMAT_SELECTORS["best"])
    last_err = None
    rounds = 2 if _is_twitter(url) else 1
    for _ in range(rounds):
        for client, opts in _opts_with_client({
            "format": selector,
            "merge_output_format": "mp4",
            "outtmpl": outtmpl,
        }, url):
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([url])
                break
            except Exception as e:
                last_err = e
                print(f"download failed with player_client={client}: {e}")
        else:
            continue
        break
    else:
        if _is_twitter(url) and _is_twitter_no_video(last_err):
            print("yt-dlp blocked by sensitive-content wall, trying fxtwitter direct")
            return _download_twitter_direct(url, work_dir, choice)
        raise last_err

    for name in os.listdir(work_dir):
        if name.startswith("video."):
            return os.path.join(work_dir, name)
    raise RuntimeError("الملف اتنزّل بس مش لاقيه")


# صياغة الأخطاء غير المعروفة بالذكاء الاصطناعي، بحد يومي صغير عشان كوتا الترجمة ليها الأولوية
_ERR_AI_USAGE = {"date": "", "count": 0}
_ERR_AI_DAILY_CAP = 25


def _ai_phrase_error(err):
    """يصيغ سبب خطأ غير معروف بالعامية المصرية. يرجّع None لو الذكاء الاصطناعي مش متاح."""
    today = time.strftime("%Y-%m-%d")
    if _ERR_AI_USAGE["date"] != today:
        _ERR_AI_USAGE["date"] = today
        _ERR_AI_USAGE["count"] = 0
    if _ERR_AI_USAGE["count"] >= _ERR_AI_DAILY_CAP:
        return None
    try:
        from subtitle_pipeline import _or_request
    except Exception:
        return None
    reply = _or_request([
        {"role": "system", "content": (
            "إنت بتوصل سبب فشل تحميل فيديو لمستخدم بوت تيليجرام، بالعامية المصرية، "
            "في جملة أو اتنين كحد أقصى، من غير مقدمات. ابدأ بإيموجي مناسب. "
            "لو السبب غامض، قول إن المنصة رافضة التحميل دلوقتي وخلاص."
        )},
        {"role": "user", "content": f"الخطأ التقني اللي حصل: {str(err)[:400]}"},
    ], timeout=20)
    if reply:
        _ERR_AI_USAGE["count"] += 1
        return reply.strip()
    return None


def friendly_download_error(err, url: str = "") -> str:
    """رسالة بالعامية بتوضح سبب فشل التحميل بالظبط، على قد نوع المشكلة."""
    s = str(err).lower()
    if "youtube:" in s and "skipped" in s:
        return YT_DOWN_MESSAGE
    if "fxtwitter" in s:
        return ("التغريدة دي مش متاحة ❌\n"
                "غالبًا اتحذفت، أو الحساب اتقفل/اتحظر.")
    if "no video could be found" in s and _is_twitter(url):
        return ("اللينك ده مفيهوش فيديو قابل للتحميل 🎬\n"
                "يمكن التغريدة صور بس، أو تويتر مانع الوصول ليها (محتوى حساس/حساب مقفول).")
    if "no video could be found" in s or "no video" in s:
        return "اللينك ده مفيهوش فيديو 🎬 يمكن البوست صور أو نص بس."
    if "private" in s or "protected" in s:
        return ("الفيديو ده برايفت 🔒\n"
                "الحساب مقفول، ومفيش غير متابعينه يقدروا يشوفوه.")
    if "has been removed" in s or "deleted" in s or "no longer available" in s or "removed by" in s:
        return ("الفيديو اتحذف 🗑️\n"
                "اللينك شغال، بس الفيديو نفسه مش موجود على المنصة.")
    if "confirm your age" in s or "age-restricted" in s or "age restricted" in s:
        return ("الفيديو عليه قيد عمري 🔞\n"
                "المنصة بتطلب حساب مسجل بعمر معين، والبوت مش بيسجل دخول.")
    if "sign in to confirm" in s or "not a bot" in s:
        return ("يوتيوب رافض السيرفر دلوقتي 🤖\n"
                "يوتيوب شاكك إن الطلبات آلية. جرب تاني بعد شوية.")
    if "rate-limit" in s or "rate limit" in s or "too many requests" in s or " 429" in s:
        return ("المنصة وقفت الطلبات مؤقتًا ⏳\n"
                "طلبات كتير في وقت قصير. جرب بعد شوية.")
    if "login" in s or "sign in" in s or "empty media response" in s:
        return ("المنصة دي محتاجة تسجيل دخول 👤\n"
                "زي إنستجرام مثلًا، بتقفل التحميل من غير حساب مسجل.")
    if "not available in your country" in s or "geo-restricted" in s or "geo restricted" in s or "region" in s:
        return ("الفيديو محجوب جغرافيًا 🌍\n"
                "المحتوى ده مش متاح في منطقة السيرفر.")
    if "unsupported url" in s or "unsupported" in s:
        return ("الموقع ده مش مدعوم 🚫\n"
                "البوت بيحمّل من يوتيوب وتيك توك وفيسبوك وإنستجرام وX بس.")
    if "404" in s:
        return ("اللينك مش موجود ❌\n"
                "اتأكد إن اللينك سليم ومكتمل.")
    if "timed out" in s or "timeout" in s:
        return ("الاتصال بالمنصة خد وقت طويل وقطع ⏱️\n"
                "جرب تاني بعد شوية.")
    ai = _ai_phrase_error(err)
    if ai:
        return ai
    return ("مقدرتش أحمّل الفيديو ده 😕\n"
            "السبب التقني: " + str(err)[:150])


def download_with_fallback(url: str, work_dir: str, choice: str):
    """يحمّل بالجودة المطلوبة، ولو الملف أكبر من حد تيليجرام ينزّل لجودة أقل لوحده.
    يرجع (مسار الملف، الجودة اللي اتنزّل بيها فعلاً)."""
    for current in FALLBACK_ORDER.get(choice, [choice]):
        sub_dir = os.path.join(work_dir, current)
        os.makedirs(sub_dir, exist_ok=True)
        file_path = download_video(url, sub_dir, current)
        if os.path.getsize(file_path) <= MAX_FILE_SIZE:
            return file_path, current
        print(f"file too big for telegram at quality={current}, stepping down")
    return file_path, current  # آخر محاولة (audio) - هيتفحص حجمها برضه بره


async def send_action_loop(chat, stop_event: asyncio.Event, action=ChatAction.UPLOAD_VIDEO):
    """يفضل يبعت 'جاري التحميل...' لحد ما الملف يجهز."""
    while not stop_event.is_set():
        try:
            await chat.send_action(action)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4)
        except asyncio.TimeoutError:
            pass


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "أهلاً بيك! 👋\n\n"
        "ابعتلي لينك أي فيديو من يوتيوب أو تيك توك أو فيسبوك أو X، "
        "وهديك اختيارات الجودة: أعلى جودة، أو متوسطة، أو خفيفة، أو صوت بس 🎵\n\n"
        "ملحوظة: أقصى حجم للإرسال 50 ميجابايت، ولو الفيديو أكبر بنزّل لجودة أقل لوحدي."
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

    # نتأكد إن اللينك شغال ونجيب اسمه قبل ما نظهر الأزرار
    try:
        title = await asyncio.wait_for(
            asyncio.to_thread(get_video_title, url), timeout=120
        )
    except Exception as e:
        if _is_youtube(url):
            _yt_note_failure()
        await message.reply_text(await asyncio.to_thread(friendly_download_error, e, url))
        return

    # نخزن اللينك عشان زرار الجودة يعرف هو أنهي فيديو
    key = uuid.uuid4().hex[:8]
    context.user_data.setdefault("pending", {})[key] = url
    if len(context.user_data["pending"]) > 10:
        # تنضيف بسيط: نسيب آخر 10 لينكات بس
        for old_key in list(context.user_data["pending"].keys())[:-10]:
            context.user_data["pending"].pop(old_key, None)

    buttons = [
        [InlineKeyboardButton(label, callback_data=f"q|{key}|{choice}")]
        for choice, label in QUALITY_CHOICES
    ]
    short_title = title if len(title) <= 60 else title[:57] + "..."
    await message.reply_text(
        f"🎬 {short_title}\n\nاختار الجودة اللي تعجبك:",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def handle_quality(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or query.message is None:
        return
    await query.answer()

    try:
        _, key, choice = query.data.split("|", 2)
    except (ValueError, AttributeError):
        await query.edit_message_text("حصلت مشكلة في الاختيار ده 😕 ابعت اللينك تاني.")
        return

    url = (context.user_data.get("pending") or {}).pop(key, None)
    if not url:
        await query.edit_message_text("اللينك ده خلص من الذاكرة 🙂 ابعته تاني واختار على طول.")
        return

    if not _HEAVY_LOCK.acquire(blocking=False):
        await query.edit_message_text(
            "في فيديو تاني بيتحمّل دلوقتي ⏳ استنى شوية وجرب تاني."
        )
        return

    label = dict(QUALITY_CHOICES).get(choice, choice)
    await query.edit_message_text(f"بيتحمّل دلوقتي ({label})... ⏳")

    chat = query.message.chat
    stop_event = asyncio.Event()
    action = ChatAction.UPLOAD_VOICE if choice == "audio" else ChatAction.UPLOAD_VIDEO
    action_task = asyncio.create_task(send_action_loop(chat, stop_event, action))

    work_dir = tempfile.mkdtemp(prefix="vidbot_")
    try:
        try:
            file_path, used_choice = await asyncio.wait_for(
                asyncio.to_thread(download_with_fallback, url, work_dir, choice),
                timeout=DOWNLOAD_TIMEOUT,
            )
        except asyncio.TimeoutError:
            await chat.send_message(
                "التحميل خد وقت طويل أوي واتلغى ⏱️ جرب فيديو أقصر أو لينك تاني."
            )
            return
        except Exception as e:
            if _is_youtube(url):
                _yt_note_failure()
            await chat.send_message(await asyncio.to_thread(friendly_download_error, e, url))
            return

        size = os.path.getsize(file_path)
        if size > MAX_FILE_SIZE:
            await chat.send_message(
                "حتى أخف نسخة من الفيديو ده أكبر من 50 ميجابايت 📦\n"
                "تيليجرام مش بيسمح للبوتات تبعت ملفات أكبر من كده، للأسف مش هقدر أبعته."
            )
            return

        try:
            with open(file_path, "rb") as f:
                if used_choice == "audio":
                    await chat.send_audio(
                        audio=f,
                        read_timeout=180,
                        write_timeout=180,
                    )
                else:
                    await chat.send_video(
                        video=f,
                        supports_streaming=True,
                        read_timeout=180,
                        write_timeout=180,
                    )
            note = ""
            if used_choice != choice:
                used_label = dict(QUALITY_CHOICES).get(used_choice, used_choice)
                note = f" (نزّلت لـ{used_label} عشان الحجم)"
            await query.edit_message_text(f"اتفضل ✅{note}")
        except Exception:
            await chat.send_message(
                "الملف اتنزّل بس حصلت مشكلة وأنا ببعته 😕 جرب تاني بعد شوية."
            )
    finally:
        stop_event.set()
        action_task.cancel()
        shutil.rmtree(work_dir, ignore_errors=True)
        _HEAVY_LOCK.release()


def start_health_server():
    """خادم HTTP صغير لصفحة الصحة - منصة الاستضافة بتتأكد بيه إن البوت شغال."""
    # لو dl_api شغال، هو اللي ماسك البورت (سيرفر واحد بس يقدر يسمع على PORT)
    try:
        import dl_api
        if getattr(dl_api, "STARTED", False):
            print("health: dl_api owns the web port ✅")
            return
    except Exception as e:
        print("health: dl_api not available:", e)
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


def _ensure_pot_helper():
    """يجهّز مساعد يوتيوب (deno + سكربت PO-token) في الخلفية. لو فشل، البوت يفضل شغال عادي."""
    try:
        import urllib.request
        import zipfile

        deno_bin = os.path.join(_BOT_BASE, "bot-bin")
        deno = os.path.join(deno_bin, "deno")
        os.makedirs(deno_bin, exist_ok=True)
        if not os.path.isfile(deno):
            print("pot: downloading deno...")
            urllib.request.urlretrieve(
                "https://github.com/denoland/deno/releases/download/v2.9.8/deno-x86_64-unknown-linux-gnu.zip",
                "/tmp/deno.zip",
            )
            with zipfile.ZipFile("/tmp/deno.zip") as z:
                z.extractall(deno_bin)
            os.chmod(deno, 0o755)
        os.environ["PATH"] = deno_bin + os.pathsep + os.environ.get("PATH", "")
        src_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pot-server")
        pot_dir = POT_SERVER_HOME
        if not os.path.isfile(os.path.join(pot_dir, "build", "generate_once.js")):
            shutil.copytree(src_dir, pot_dir, dirs_exist_ok=True)
        if not os.path.isdir(os.path.join(pot_dir, "node_modules")):
            print("pot: deno install (دقيقة أو اتنين)...")
            subprocess.run(
                [deno, "install", "--allow-scripts=npm:canvas"],
                cwd=pot_dir, timeout=900,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        print("pot helper ready ✅")
    except Exception as e:
        print(f"pot helper setup failed (youtube may stay blocked): {e}")


def _start_side_services():
    """يجهّز مساعد يوتيوب في ثريد، من غير ما يوقّف بوت الفيديو. (البوتات التانية بيشغّلها main.py)"""
    threading.Thread(target=_ensure_pot_helper, daemon=True).start()


def main():
    if BOT_TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE" or not BOT_TOKEN.strip():
        print("=" * 50)
        print("لازم تحط توكن البوت الأول!")
        print("BOT_TOKEN في متغيرات البيئة")
        print("=" * 50)
        return

    start_health_server()
    _start_side_services()
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CallbackQueryHandler(handle_quality, pattern=r"^q\|"))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_message))

    print("البوت شغال دلوقتي ✅ ... سيب النافذة مفتوحة عشان يفضل شغال")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
