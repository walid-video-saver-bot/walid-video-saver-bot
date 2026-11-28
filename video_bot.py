#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت تيليجرام لتحميل الفيديوهات
ابعتله لينك فيديو من يوتيوب أو تيك توك أو انستجرام أو فيسبوك أو X (تويتر)
وهو يديك اختيارات الجودة ويحمّل اللي تختاره ويبعتهولك في الشات.
وكمان: ابعته ملف فيديو إنجليزي من غير ترجمة وهو يرجعهولك بترجمة عربي على الفيديو.
"""

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

import yt_dlp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputSticker, Update
from telegram.constants import ChatAction, StickerFormat
from telegram.error import BadRequest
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

# مساعد يوتيوب: PO-token عشان نعدّي فحص البوتات (بيتجهز في start.sh على الاستضافة)
POT_SERVER_HOME = os.environ.get("POT_SERVER_HOME", os.path.expanduser("~/pot-server"))
POT_SCRIPT = os.path.join(POT_SERVER_HOME, "build", "generate_once.js")


def _is_youtube(url: str) -> bool:
    return "youtube.com" in url or "youtu.be" in url


def _is_twitter(url: str) -> bool:
    return "twitter.com" in url or "x.com" in url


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
    for client in YOUTUBE_CLIENTS:
        opts = dict(BASE_YDL_OPTS)
        opts.update(extra)
        if client:
            opts["extractor_args"] = {"youtube": {"player_client": [client]}}
        yield client, opts


def get_video_title(url: str) -> str:
    """يجيب اسم الفيديو (وبيتأكد إن اللينك شغال) من غير تحميل."""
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
    raise last_err


def download_video(url: str, work_dir: str, choice: str) -> str:
    """يحمّل الفيديو/الصوت بالجودة المطلوبة ويرجع مسار الملف."""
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
        raise last_err

    for name in os.listdir(work_dir):
        if name.startswith("video."):
            return os.path.join(work_dir, name)
    raise RuntimeError("الملف اتنزّل بس مش لاقيه")


def friendly_download_error(err) -> str:
    """رسالة عربية واضحة على قد نوع المشكلة."""
    s = str(err).lower()
    if "no video could be found" in s or "protected" in s or "private" in s:
        return ("الفيديو ده مش متاح 🔒\n"
                "يمكن اتحذف، أو الحساب مقفول/برايفت، أو المنصة مانعة الوصول ليه.")
    if "sign in to confirm" in s:
        return ("يوتيوب رافض السيرفر دلوقتي 🤖\n"
                "دي مشكلة من يوتيوب نفسه مع السيرفرات، بنشتغل عليها. جرب تاني بعد شوية.")
    if "login" in s or "sign in" in s or "empty media response" in s or "rate-limit" in s:
        return ("المنصة دي محتاجة تسجيل دخول من السيرفر وده مش متاح عندنا دلوقتي 😕\n"
                "إنستجرام بالذات بيقفل التحميل من غير حساب مسجل.")
    return ("مقدرتش أحمّل الفيديو ده 😕\n"
            "ممكن الفيديو يكون خاص/محمي، أو الموقع رافض التحميل دلوقتي. جرب لينك تاني.")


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
        "ولو عندك فيديو إنجليزي من غير ترجمة: ابعتهولي كملف وأنا أرجعهولك "
        "بترجمة عربي محروقة على الفيديو 🇪🇬 (لحد 20 ميجابايت، ده حد تيليجرام).\n\n"
        "وكمان: ابعتلي أي صورة وأحوّلهالك لاستيكر وأضيفه للباكدج بتاعتك 🎨\n\n"
        "ولو كتبلي أي كلام، مساعد الذكاء الاصطناعي هيرد عليك 🤖\n\n"
        "ملحوظة: أقصى حجم للإرسال 50 ميجابايت، ولو الفيديو أكبر بنزّل لجودة أقل لوحدي."
    )


# ============================================================
#  تنبيه الخصوصية لأول استخدام لميزة الترجمة
# ============================================================
PRIVACY_NOTICE = (
    "قبل أول ترجمة، ثانية واحدة 🙏\n"
    "عشان أحط ترجمة عربي على الفيديو:\n"
    "• الصوت بيتبعت لخدمة Deepgram عشان تسمع الكلام وتفرّغه نص.\n"
    "• النص بيتبعت لخدمة ترجمة بالذكاء الاصطناعي (ولو مش متاحة، جوجل ترجمة).\n"
    "فخلي الفيديوهات عادية: متبعتش حاجة خاصة أو فيها معلومات حساسة.\n\n"
    "دوس ✅ تحت وهيبدأ ترجمة الفيديو اللي بعته على طول."
)

PRIVACY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "privacy_seen.json")
_privacy_cache = None


def _privacy_load():
    global _privacy_cache
    if _privacy_cache is None:
        try:
            import json
            with open(PRIVACY_FILE, encoding="utf-8") as f:
                _privacy_cache = set(json.load(f).get("chat_ids", []))
        except Exception:
            _privacy_cache = set()
    return _privacy_cache


def _privacy_seen(chat_id) -> bool:
    return chat_id in _privacy_load()


def _privacy_mark(chat_id):
    seen = _privacy_load()
    seen.add(chat_id)
    try:
        import json
        with open(PRIVACY_FILE, "w", encoding="utf-8") as f:
            json.dump({"chat_ids": sorted(seen)}, f)
    except Exception as e:
        print(f"privacy file save failed: {e}")


# ============================================================
#  تحويل الصور لاستيكرز (512x512 WebP + باكدج خاصة بكل يوزر)
# ============================================================
STICKER_EMOJIS = ["🔥", "😂", "❤️"]


async def _ensure_sticker_pack(update: Update, context: ContextTypes.DEFAULT_TYPE, webp_path: str) -> str:
    """نضيف الاستيكر لباكدج اليوزر، وننشئها أول مرة. بترجع لينك الباكدج أو ''."""
    user = update.effective_user
    bot_user = await context.bot.get_me()
    name = f"pack_{user.id}_by_{bot_user.username}"
    with open(webp_path, "rb") as f:
        data = f.read()
    link = f"t.me/addstickers/{name}"
    try:
        await context.bot.add_sticker_to_set(
            user_id=user.id, name=name,
            sticker=InputSticker(data, STICKER_EMOJIS, format=StickerFormat.STATIC),
        )
        return link
    except BadRequest as e:
        msg = str(e).lower()
        if "too much" in msg or "full" in msg:
            await update.message.reply_text(
                "الباكدج بتاعتك مليانة (120 استيكر) 🙂 امسح شوية منها وابعت تاني."
            )
            return ""
        if "invalid" not in msg:
            raise
    # الباكدج لسه مش موجودة: ننشئها بأول استيكر
    title = (("استيكرز " + (user.first_name or "")).strip() or "استيكرز")[:60]
    await context.bot.create_new_sticker_set(
        user_id=user.id, name=name, title=title,
        stickers=[InputSticker(data, STICKER_EMOJIS, format=StickerFormat.STATIC)],
        sticker_type="regular",
    )
    return link


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """صورة (مضغوطة أو كملف) -> استيكر WebP + إضافة للباكدج."""
    message = update.message
    if message is None:
        return
    media = None
    if message.photo:
        media = message.photo[-1]
    elif message.document and (message.document.mime_type or "").startswith("image/"):
        media = message.document
    if media is None:
        return
    size = getattr(media, "file_size", 0) or 0
    if size and size > 20 * 1024 * 1024:
        await message.reply_text("الصورة أكبر من 20 ميجابايت 📦 تيليجرام مش بيسمحلي أنزّلها. ابعت صورة أصغر.")
        return
    status = await message.reply_text("⏳ ثانية، بحوّل الصورة لاستيكر...")
    src = webp = None
    try:
        tg_file = await media.get_file()
        src = os.path.join(tempfile.gettempdir(), f"st_{uuid.uuid4().hex}.img")
        webp = src + ".webp"
        await tg_file.download_to_drive(custom_path=src)
        from sticker_maker import make_sticker
        await asyncio.to_thread(make_sticker, src, webp)
        with open(webp, "rb") as f:
            await message.reply_sticker(f)
        try:
            link = await _ensure_sticker_pack(update, context, webp)
            if link:
                await _safe_edit(status, f"تم ✅ الاستيكر فوق، وضفته كمان للباكدج بتاعتك: {link}")
        except Exception as e:
            print(f"sticker pack add failed: {e}")
            await _safe_edit(status, "تم ✅ الاستيكر فوق. (معرفتش أضيفه للباكدج المرة دي)")
    except Exception as e:
        print(f"sticker convert failed: {e}")
        try:
            await _safe_edit(status, "حصلت مشكلة وأنا بحوّل الصورة دي 😕 جرب صورة تانية.")
        except Exception:
            pass
    finally:
        for p in (src, webp):
            try:
                if p and os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


async def handle_video_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """اليوزر بعت ملف فيديو. أول مرة: تنبيه خصوصية + زرار موافقة قبل أي معالجة."""
    message = update.message
    if message is None:
        return
    media = message.video or message.document
    file_id = getattr(media, "file_id", None)
    size = getattr(media, "file_size", 0) or 0
    if not file_id:
        return

    if not _privacy_seen(message.chat_id):
        context.user_data["sub_pending_file"] = (file_id, size)
        buttons = [[InlineKeyboardButton("✅ موافق، ابدأ الترجمة", callback_data="sub|ok")]]
        await message.reply_text(PRIVACY_NOTICE, reply_markup=InlineKeyboardMarkup(buttons))
        return

    await _process_subtitle(message.chat, None, file_id, size, context)


async def handle_sub_consent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """اليوزر وافق على تنبيه الخصوصية: نعلّم إنه شافه ونكمل معالجة الفيديو."""
    query = update.callback_query
    if query is None or query.message is None:
        return
    await query.answer()
    chat_id = query.message.chat_id
    _privacy_mark(chat_id)
    data = context.user_data.pop("sub_pending_file", None)
    if not data:
        await query.edit_message_text("ابعت الفيديو تاني 🙂 وهتلاقي نفس الزرار.")
        return
    file_id, size = data
    status = await query.edit_message_text("تمام ✅ وصلني الفيديو، ببدأ الشغل عليه...")
    await _process_subtitle(query.message.chat, status, file_id, size, context)


async def _process_subtitle(chat, status, file_id, size, context):
    """الترجمة نفسها: تنزيل الفيديو، التفريغ، الترجمة، الحرق، الإرسال."""
    import subtitle_pipeline

    if not subtitle_pipeline.DEEPGRAM_API_KEY.strip():
        text = "ميزة الترجمة لسه بتتجهز 🙏 جرب بعدين."
        if status:
            await _safe_edit(status, text)
        else:
            await chat.send_message(text)
        return

    if size and size > subtitle_pipeline.MAX_INPUT_SIZE:
        text = (
            "الفيديو ده أكبر من 20 ميجابايت 📦\n"
            "تيليجرام مش بيسمح للبوتات تنزّل ملفات أكبر من كده. "
            "لو تقدر تبعت نسخة أصغر أو فيديو أقصر هقدر أترجمهولك."
        )
        if status:
            await _safe_edit(status, text)
        else:
            await chat.send_message(text)
        return

    if status is None:
        status = await chat.send_message("وصلني الفيديو ✅ ببدأ الشغل عليه...")
    stop_event = asyncio.Event()
    action_task = asyncio.create_task(send_action_loop(chat, stop_event))

    work_dir = tempfile.mkdtemp(prefix="subbot_")
    try:
        tg_file = await context.bot.get_file(file_id)
        input_path = os.path.join(work_dir, "input_video.mp4")
        await tg_file.download_to_drive(input_path)

        stage_texts = {
            "extract": "بطلّع الصوت وبنقّيه من الضوضاء... 🎬",
            "transcribe": "بسمع الكلام وبفرّغه إنجليزي... 🎧",
            "translate": "بترجم بالعربي بالذكاء الاصطناعي... 🤖",
            "burn": "بحط الترجمة على الفيديو (دي بتاخد وقت)... 🔥",
        }

        loop = asyncio.get_running_loop()

        def on_stage(stage):
            text = stage_texts.get(stage)
            if text:
                asyncio.run_coroutine_threadsafe(_safe_edit(status, text), loop)

        try:
            out_path, srt_path = await asyncio.wait_for(
                asyncio.to_thread(
                    subtitle_pipeline.subtitle_video, input_path, work_dir, on_stage
                ),
                timeout=1800,
            )
        except asyncio.TimeoutError:
            await status.edit_text("الفيديو ده طويل أوي وخد وقت أكتر من اللازم ⏱️ جرب فيديو أقصر.")
            return
        except subtitle_pipeline.SubtitleError as e:
            await status.edit_text(e.user_message)
            return
        except Exception as e:
            print(f"subtitle pipeline crashed: {e}")
            await status.edit_text("حصلت مشكلة غير متوقعة وأنا بترجم 😕 جرب تاني بعد شوية.")
            return

        if os.path.getsize(out_path) > MAX_FILE_SIZE:
            await status.edit_text(
                "الفيديو بعد الترجمة طلع أكبر من 50 ميجابايت ومش هقدر أبعته 📦 "
                "جرب فيديو أقصر."
            )
            return

        try:
            with open(out_path, "rb") as f:
                await chat.send_video(
                    video=f,
                    supports_streaming=True,
                    caption="اتفضل الفيديو بترجمة عربي ✅",
                    read_timeout=300,
                    write_timeout=300,
                )
            with open(srt_path, "rb") as f:
                await chat.send_document(
                    document=f,
                    filename="arabic.srt",
                    caption="وده ملف الترجمة لوحده لو حبيت تستخدمه 📄",
                    read_timeout=120,
                    write_timeout=120,
                )
            await status.edit_text("خلصت ✅ الفيديو بترجمة عربي وصلك فوق.")
        except Exception:
            await status.edit_text("الترجمة خلصت بس حصلت مشكلة وأنا ببعت الفيديو 😕 جرب تاني.")
    finally:
        stop_event.set()
        action_task.cancel()
        shutil.rmtree(work_dir, ignore_errors=True)


async def _safe_edit(message, text):
    try:
        await message.edit_text(text)
    except Exception:
        pass


# ============================================================
#  مساعد الذكاء الاصطناعي للشات العادي (حد يومي عشان الكوتا المجانية)
# ============================================================
AI_CHAT_DAILY_CAP = 25
AI_QUOTA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_chat_quota.json")
_ai_quota_cache = None


def _ai_quota_load():
    global _ai_quota_cache
    today = time.strftime("%Y-%m-%d")
    if _ai_quota_cache is None or _ai_quota_cache.get("date") != today:
        try:
            import json
            with open(AI_QUOTA_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _ai_quota_cache = data if data.get("date") == today else {"date": today, "count": 0}
        except Exception:
            _ai_quota_cache = {"date": today, "count": 0}
    return _ai_quota_cache


def _ai_quota_ok() -> bool:
    return _ai_quota_load()["count"] < AI_CHAT_DAILY_CAP


def _ai_quota_bump():
    q = _ai_quota_load()
    q["count"] += 1
    try:
        import json
        with open(AI_QUOTA_FILE, "w", encoding="utf-8") as f:
            json.dump(q, f)
    except Exception as e:
        print(f"ai quota save failed: {e}")


async def handle_ai_chat(message, context, text):
    """رسالة نصية من غير لينك: المساعد يرد بالمصري، بحد يومي عشان الترجمة تاخد أولوية الكوتا."""
    import subtitle_pipeline
    if not subtitle_pipeline.OPENROUTER_API_KEY.strip():
        await message.reply_text(
            "المساعد لسه بيتجهّز 🙂 دلوقتي ابعتلي لينك فيديو أحمّلهولك، أو فيديو إنجليزي أترجمهولك، أو صورة أعملهالك استيكر."
        )
        return
    if not _ai_quota_ok():
        await message.reply_text(
            "المساعد وصل للحد المجاني النهارده 🙂 هيرجع يرد عليك بكرة. "
            "التحميل والترجمة والاستيكرز شغالين عادي."
        )
        return
    history = context.user_data.setdefault("ai_history", [])
    history.append({"role": "user", "content": text[:2000]})
    reply = await asyncio.to_thread(subtitle_pipeline.ai_chat_reply, history[-9:])
    if reply is None:
        await message.reply_text("المساعد مش راد عليا دلوقتي 😕 جرب بعد شوية.")
        return
    _ai_quota_bump()
    history.append({"role": "assistant", "content": reply[:2000]})
    del context.user_data["ai_history"][:-8]
    await message.reply_text(reply[:4000])


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if message is None:
        return
    text = message.text or message.caption or ""

    urls = URL_RE.findall(text)
    if not urls:
        if text.strip():
            await handle_ai_chat(message, context, text)
        else:
            await message.reply_text(
                "ابعتلي لينك فيديو أحمّلهولك، أو فيديو إنجليزي أترجمهولك، أو صورة أعملهالك استيكر 🙂"
            )
        return

    url = urls[0]

    # نتأكد إن اللينك شغال ونجيب اسمه قبل ما نظهر الأزرار
    try:
        title = await asyncio.wait_for(
            asyncio.to_thread(get_video_title, url), timeout=120
        )
    except Exception as e:
        await message.reply_text(friendly_download_error(e))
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
            await chat.send_message(friendly_download_error(e))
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


def _ensure_pot_helper():
    """يجهّز مساعد يوتيوب (deno + سكربت PO-token) في الخلفية. لو فشل، البوت يفضل شغال عادي."""
    try:
        import urllib.request
        import zipfile

        deno_bin = os.path.expanduser("~/.local/bin")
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
        pot_dir = os.path.expanduser("~/pot-server")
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
    """يشغّل بوت الوظايف في ثريد لوحده + يجهّز مساعد يوتيوب، من غير ما يوقّف بوت الفيديو."""
    try:
        import jobs_bot
        if os.environ.get("JOBS_BOT_TOKEN", "").strip():
            threading.Thread(target=jobs_bot.run_jobs_bot, daemon=True).start()
            print("jobs bot thread started")
    except Exception as e:
        print(f"jobs bot failed to start: {e}")
    threading.Thread(target=_ensure_pot_helper, daemon=True).start()
    try:
        import subtitle_pipeline
        threading.Thread(target=subtitle_pipeline.ensure_tools, daemon=True).start()
    except Exception as e:
        print(f"subtitle tools setup failed to start: {e}")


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
    app.add_handler(CallbackQueryHandler(handle_sub_consent, pattern=r"^sub\|"))
    app.add_handler(MessageHandler(
        (filters.VIDEO | filters.Document.VIDEO) & ~filters.COMMAND, handle_video_file
    ))
    app.add_handler(MessageHandler(
        (filters.PHOTO | filters.Document.IMAGE) & ~filters.COMMAND, handle_photo
    ))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_message))

    print("البوت شغال دلوقتي ✅ ... سيب النافذة مفتوحة عشان يفضل شغال")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
