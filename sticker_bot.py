#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت الاستيكرز: ابعتله صورة وهو يحوّلها لاستيكر 512×512 ويضيفه لباكدج خاصة بيك.
بيشتغل في ثريد جوه نفس عملية بوت التحميل (خطة الاستضافة المجانية).
"""

import asyncio
import os
import tempfile
import uuid

from telegram import InputSticker, Update
from telegram.constants import StickerFormat
from telegram.error import BadRequest
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

STICKER_BOT_TOKEN = os.environ.get("STICKER_BOT_TOKEN", "")


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "أهلاً 👋 أنا بوت الاستيكرز.\n"
        "ابعتلي أي صورة وأنا أحوّلهالك لاستيكر وأضيفه للباكدج الخاصة بيك 🎨"
    )


async def _safe_edit(message, text):
    try:
        await message.edit_text(text)
    except Exception:
        pass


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

async def handle_other(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await update.message.reply_text("ابعتلي صورة وأنا أحوّلهالك لاستيكر 🙂")


def run_sticker_bot():
    if not STICKER_BOT_TOKEN.strip():
        print("STICKER_BOT_TOKEN مش موجود - بوت الاستيكرز مش هيشتغل")
        return
    app = ApplicationBuilder().token(STICKER_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(MessageHandler(
        (filters.PHOTO | filters.Document.IMAGE) & ~filters.COMMAND, handle_photo
    ))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_other))
    print("بوت الاستيكرز شغال ✅")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    run_sticker_bot()
