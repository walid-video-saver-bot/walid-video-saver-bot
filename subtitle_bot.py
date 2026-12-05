#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت ترجمة الفيديوهات: ابعتله فيديو إنجليزي وهو يرجعهولك بترجمة عربي محروقة على الفيديو.
بيشتغل في ثريد جوه نفس عملية بوت التحميل (خطة الاستضافة المجانية).
"""

import asyncio
import os
import re
import shutil
import tempfile
import threading
import time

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

SUBTITLE_BOT_TOKEN = os.environ.get("SUBTITLE_BOT_TOKEN", "")

# حد تيليجرام لإرسال الملفات من البوتات: 50 ميجابايت
MAX_FILE_SIZE = 49 * 1024 * 1024

# ============================================================
#  روابط الفيديو: البوت ينزّل الفيديو بنفسه على السيرفر
#  (تيليجرام بيمنع البوتات من تنزيل ملفات أكبر من 20 ميجا،
#   فاللينك بيلف على الحد ده)
# ============================================================
MAX_LINK_SECONDS = 600                  # أقصى طول فيديو: 10 دقايق
MAX_LINK_BYTES = 200 * 1024 * 1024      # أقصى حجم بعد التنزيل
LINK_URL_RE = re.compile(r"https?://[^\s<>\"']+")
LINK_QUALITY = "480"                    # جودة خفيفة مناسبة لرام 256 ميجا


class LinkError(Exception):
    """خطأ في لينك الفيديو، ومعاه رسالة جاهزة للمستخدم."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message


def _first_url(text):
    """أول لينك في الرسالة، أو None."""
    m = LINK_URL_RE.search(text or "")
    return m.group(0) if m else None


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "أهلاً 👋 أنا بوت ترجمة الفيديوهات.\n"
        "ابعتلي ملف فيديو (حتى 20 ميجابايت) أو لينك فيديو (تيك توك، إنستجرام، "
        "إكس، فيسبوك...) وأنا أترجمه بالذكاء الاصطناعي وأرجعهولك "
        "بترجمة عربي محروقة على الفيديو، ومعاه ملف الترجمة كمان 📄\n"
        "لو الفيديو فيه ترجمة جاهزة (subtitles) هستخدمها هي وأترجمها لعربي.\n"
        "اللينك بيشتغل لحد 10 دقايق فيديو."
    )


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




# ============================================================
#  تنبيه الخصوصية لأول استخدام لميزة الترجمة
# ============================================================
PRIVACY_NOTICE = (
    "قبل أول ترجمة، ثانية واحدة 🙏\n"
    "عشان أحط ترجمة عربي على الفيديو:\n"
    "• الصوت بيتبعت لخدمة Deepgram عشان تسمع الكلام وتفرّغه نص "
    "(ولو الفيديو فيه ترجمة جاهزة هستخدمها بدل الصوت).\n"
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
    link = context.user_data.pop("sub_pending_link", None)
    data = context.user_data.pop("sub_pending_file", None)
    if link:
        status = await query.edit_message_text("تمام ✅ هبدأ أنزّل الفيديو من اللينك...")
        await _process_subtitle(query.message.chat, status, None, 0, context, link=link)
        return
    if not data:
        await query.edit_message_text("ابعت الفيديو تاني 🙂 وهتلاقي نفس الزرار.")
        return
    file_id, size = data
    status = await query.edit_message_text("تمام ✅ وصلني الفيديو، ببدأ الشغل عليه...")
    await _process_subtitle(query.message.chat, status, file_id, size, context)


async def _heartbeat(status, state, stop):
    """يعدّل رسالة الحالة كل 45 ثانية عشان يبان إن الشغل ماشي مش واقف.
    (سيرفر الاستضافة بطيء، والفيديو الدقيقتين ممكن ياخد وقت طويل في الحرق.)"""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=45)
        except asyncio.TimeoutError:
            pass
        if stop.is_set():
            break
        mins, secs = divmod(int(time.monotonic() - state["start"]), 60)
        label = state.get("label") or "بشتغل على الفيديو..."
        try:
            await status.edit_text(f"{label}\n⏳ شغال بقالي {mins}:{secs:02d}، فاضل شوية")
        except Exception:
            pass


def _probe_link(url):
    """معلومات الفيديو (المدة والاسم) من غير تحميل."""
    import video_bot

    if video_bot._is_youtube(url) and video_bot._yt_in_cooldown():
        raise LinkError(video_bot.YT_DOWN_MESSAGE)
    last_err = None
    for _client, opts in video_bot._opts_with_client({"skip_download": True}, url):
        try:
            with video_bot.yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if info and info.get("entries"):
                info = info["entries"][0]
            return info or {}
        except Exception as e:
            last_err = e
            print(f"link probe failed: {e}")
    raise LinkError(video_bot.friendly_download_error(last_err, url))


def _pick_sub_langs(info):
    """لغات الترجمة الجاهزة المتاحة للفيديو: إنجليزي لو موجود، وإلا أول لغة ترجمة يدوية."""
    subs = (info or {}).get("subtitles") or {}
    auto = (info or {}).get("automatic_captions") or {}
    manual = list(subs.keys())
    for pref in ("en", "en-US", "en-GB", "en-orig"):
        for key in manual:
            if key.lower() == pref.lower():
                return [key]
    for key in manual:
        if key.lower().startswith("en"):
            return [key]
    if manual:
        return [manual[0]]
    for key in auto.keys():
        if key.lower().startswith("en"):
            return [key]
    return []


def _grab_subs(url, work_dir, info):
    """ينزّل ملف الترجمة الجاهز للفيديو (لو موجود) ويرجّع مساره."""
    import video_bot

    langs = _pick_sub_langs(info)
    if not langs:
        return None
    opts_extra = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": langs,
        "subtitlesformat": "srt/vtt/best",
        "outtmpl": os.path.join(work_dir, "subs.%(ext)s"),
    }
    for _client, opts in video_bot._opts_with_client(opts_extra, url):
        try:
            with video_bot.yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except Exception as e:
            print(f"subtitle: subs fetch failed ({langs}): {e}")
            continue
        for name in sorted(os.listdir(work_dir)):
            if name.startswith("subs.") and name.lower().endswith((".srt", ".vtt")):
                return os.path.join(work_dir, name)
    return None


async def _download_link(url, work_dir, hb_state):
    """ينزّل فيديو اللينك على السيرفر ويرجّع (مسار الفيديو، مسار ملف الترجمة أو None)."""
    import video_bot

    def note(text):
        hb_state["label"] = text

    if not video_bot._HEAVY_LOCK.acquire(blocking=False):
        raise LinkError("فيه فيديو تاني بيتحمّل دلوقتي ⏳ استنى شوية وجرب تاني.")
    try:
        note("بشوف اللينك وأتأكد من طول الفيديو... 🔎")
        info = await asyncio.wait_for(asyncio.to_thread(_probe_link, url), timeout=240)
        duration = info.get("duration")
        if duration and float(duration) > MAX_LINK_SECONDS:
            mins = max(1, int(float(duration) // 60))
            raise LinkError(
                f"الفيديو ده طوله {mins} دقيقة، وأنا بترجم لحد "
                f"{MAX_LINK_SECONDS // 60} دقايق على السيرفر ده 📏\n"
                "ابعت فيديو أقصر أو جزء منه."
            )
        subs_path = None
        if _pick_sub_langs(info):
            note("بلاقي ترجمة جاهزة على الفيديو... 📝")
            try:
                subs_path = await asyncio.wait_for(
                    asyncio.to_thread(_grab_subs, url, work_dir, info), timeout=180
                )
            except Exception as e:
                print(f"subtitle: subs grab skipped: {e}")
                subs_path = None
        title = (info.get("title") or "").strip()
        note(("بنزّل الفيديو: " + title[:60] + " ⬇️") if title else "بنزّل الفيديو... ⬇️")
        path = await asyncio.wait_for(
            asyncio.to_thread(video_bot.download_video, url, work_dir, LINK_QUALITY),
            timeout=900,
        )
        if os.path.getsize(path) > MAX_LINK_BYTES:
            raise LinkError("الفيديو نزل بس حجمه كبير أوي على السيرفر ده 📦 جرب فيديو أقصر.")
        return path, subs_path
    except asyncio.TimeoutError:
        raise LinkError("التنزيل خد وقت أطول من اللازم ⏱️ جرب فيديو أقصر أو تاني بعد شوية.")
    finally:
        video_bot._HEAVY_LOCK.release()


async def _process_subtitle(chat, status, file_id, size, context, link=None):
    """الترجمة نفسها: تنزيل الفيديو (من تيليجرام أو من لينك)، التفريغ، الترجمة، الحرق، الإرسال."""
    import subtitle_pipeline

    if not subtitle_pipeline.DEEPGRAM_API_KEY.strip():
        text = "ميزة الترجمة لسه بتتجهز 🙏 جرب بعدين."
        if status:
            await _safe_edit(status, text)
        else:
            await chat.send_message(text)
        return

    if not link and size and size > subtitle_pipeline.MAX_INPUT_SIZE:
        text = (
            "الفيديو ده أكبر من 20 ميجابايت 📦\n"
            "تيليجرام مش بيسمح للبوتات تنزّل ملفات أكبر من كده. "
            "ابعتلي لينك الفيديو بدل الملف وأنا أنزّله بنفسي (لحد 10 دقايق)، "
            "أو ابعت نسخة أصغر."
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

    # نبض: نطمن المستخدم إن الشغل شغال، مش واقف
    hb_state = {"start": time.monotonic(), "label": "وصلني الفيديو ✅ ببدأ الشغل عليه..."}
    hb_stop = asyncio.Event()
    hb_task = asyncio.create_task(_heartbeat(status, hb_state, hb_stop))

    work_dir = tempfile.mkdtemp(prefix="subbot_")
    loop = asyncio.get_running_loop()
    try:
        if link:
            try:
                input_path, subs_path = await _download_link(link, work_dir, hb_state)
            except LinkError as e:
                await _safe_edit(status, e.user_message)
                return
        else:
            subs_path = None
            tg_file = await context.bot.get_file(file_id)
            input_path = os.path.join(work_dir, "input_video.mp4")
            await tg_file.download_to_drive(input_path)

        stage_texts = {
            "subs": "بشوف لو الفيديو فيه ترجمة جاهزة أستخدمها... 📝",
            "extract": "بطلّع الصوت وبنقّيه من الضوضاء... 🎬",
            "transcribe": "بسمع الكلام وبفرّغه إنجليزي... 🎧",
            "translate": "بترجم بالعربي بالذكاء الاصطناعي... 🤖",
            "burn": "بحط الترجمة على الفيديو (دي بتاخد وقت)... 🔥",
        }

        def on_stage(stage):
            text = stage_texts.get(stage)
            if text:
                hb_state["label"] = text
                asyncio.run_coroutine_threadsafe(_safe_edit(status, text), loop)

        try:
            out_path, srt_path = await asyncio.wait_for(
                asyncio.to_thread(
                    subtitle_pipeline.subtitle_video, input_path, work_dir, on_stage, subs_path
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

        hb_stop.set()  # الترجمة خلصت، نوقف النبض قبل رسالة النهاية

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
        hb_stop.set()
        hb_task.cancel()
        stop_event.set()
        action_task.cancel()
        shutil.rmtree(work_dir, ignore_errors=True)


async def _safe_edit(message, text):
    try:
        await message.edit_text(text)
    except Exception:
        pass

async def handle_other(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message:
        return
    text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    url = _first_url(text)
    if url:
        if not _privacy_seen(message.chat_id):
            context.user_data["sub_pending_link"] = url
            buttons = [[InlineKeyboardButton("✅ موافق، ابدأ الترجمة", callback_data="sub|ok")]]
            await message.reply_text(PRIVACY_NOTICE, reply_markup=InlineKeyboardMarkup(buttons))
            return
        await _process_subtitle(message.chat, None, None, 0, context, link=url)
        return
    await message.reply_text(
        "ابعتلي ملف فيديو إنجليزي (حتى 20 ميجابايت) أو لينك فيديو "
        "(تيك توك، إنستجرام، إكس...) وأنا أترجمهولك بالعربي 🙂"
    )


def run_subtitle_bot():
    if not SUBTITLE_BOT_TOKEN.strip():
        print("SUBTITLE_BOT_TOKEN مش موجود - بوت الترجمة مش هيشتغل")
        return
    try:
        import subtitle_pipeline
        threading.Thread(target=subtitle_pipeline.ensure_tools, daemon=True).start()
    except Exception as e:
        print(f"subtitle tools setup failed to start: {e}")
    app = ApplicationBuilder().token(SUBTITLE_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CallbackQueryHandler(handle_sub_consent, pattern=r"^sub\|"))
    app.add_handler(MessageHandler(
        (filters.VIDEO | filters.Document.VIDEO) & ~filters.COMMAND, handle_video_file
    ))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_other))
    print("بوت الترجمة شغال ✅")
    app.run_polling(allowed_updates=Update.ALL_TYPES, stop_signals=())


if __name__ == "__main__":
    run_subtitle_bot()
