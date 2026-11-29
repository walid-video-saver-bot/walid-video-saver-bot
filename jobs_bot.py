#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت وظايف الجيولوجيا
بيدوّر كل شوية على وظايف الجيولوجيا في مصر (بترول، تعدين، محاجر، مياه جوفية)
ويبعت الجديد منها للمشتركين.
"""

import html as html_module
import json
import os
import re
import urllib.request

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)

JOBS_BOT_TOKEN = os.environ.get("JOBS_BOT_TOKEN", "")

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs_data")
SEEN_FILE = os.path.join(DATA_DIR, "seen.json")
SUBS_FILE = os.path.join(DATA_DIR, "subscribers.json")

# كل كام ثانية يدوّر على وظايف جديدة (٣ ساعات)
CHECK_INTERVAL = 3 * 60 * 60

# محرك بحث Tanqeeb (بيفتح من السيرفرات عادي، مش زي Wuzzuf اللي عليه حماية)
SOURCES = [
    "https://egypt.tanqeeb.com/jobs/search?keywords=geologist",
    "https://egypt.tanqeeb.com/jobs/search?keywords=geology",
    "https://egypt.tanqeeb.com/jobs/search?keywords=mining%20engineer",
    "https://egypt.tanqeeb.com/jobs/search?keywords=hydrogeologist",
    "https://egypt.tanqeeb.com/jobs/search?keywords=petroleum%20geologist",
    "https://egypt.tanqeeb.com/jobs/search?keywords=geotechnical",
    "https://egypt.tanqeeb.com/s/jobs/Geologist-Jobs",
]
BASE_URL = "https://egypt.tanqeeb.com"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# كلمات لازم يكون فيها حاجة منها في عنوان الوظيفة عشان تبقى في المجال
FIELD_WORDS = re.compile(
    r"geolog|geophysic|geotech|mining|mine|quarr|hydrogeo|petrole|"
    r"exploration|drilling|core.?log|geochem|seismic|reservoir|"
    r"جيولوج|جيوفيز|تعدين|محاجر|بترول|حفر|مياه جوفية",
    re.IGNORECASE,
)

ARTICLE_RE = re.compile(r'<article id="JOB-[^"]*"([^>]*)>', re.DOTALL)


def _attr(attrs: str, name: str) -> str:
    m = re.search(name + r'="([^"]*)"', attrs)
    return html_module.unescape(m.group(1).strip()) if m else ""


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def fetch_page(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ar,en"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_jobs(page_html: str):
    """يطلّع (لينك، عنوان) لكل وظيفة في الصفحة."""
    jobs = {}
    for attrs in ARTICLE_RE.findall(page_html):
        url = _attr(attrs, "data-job-url")
        title = _attr(attrs, "data-job-name")
        company = _attr(attrs, "data-job-company")
        if not url or not title:
            continue
        if url.startswith("/"):
            url = BASE_URL + url
        label = f"{title} - {company}" if company else title
        # نفس اللينك ممكن يتكرر في الصفحة
        jobs[url] = label
    return list(jobs.items())


def collect_jobs():
    """يجمع كل الوظايف من كل المصادر، مع فلترة عناوين برة المجال."""
    found = {}
    for src in SOURCES:
        try:
            html = fetch_page(src)
        except Exception as e:
            print(f"source failed {src}: {e}")
            continue
        for link, title in parse_jobs(html):
            if FIELD_WORDS.search(title):
                found[link] = title
    return found


def format_job(title: str, link: str) -> str:
    return f"💼 {title}\n🔗 {link}"


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    subs = _load_json(SUBS_FILE, [])
    if chat_id not in subs:
        subs.append(chat_id)
        _save_json(SUBS_FILE, subs)
    await update.message.reply_text(
        "أهلاً بيك يا دكتور 👋⛏️\n\n"
        "أنا بوت وظايف الجيولوجيا. كل شوية بدوّر على وظايف جديدة في مصر في مجالك: "
        "بترول، تعدين، محاجر، تحاليل، ومياه جوفية، وأول ما ألاقي حاجة مناسبة أبعتهالك هنا على طول.\n\n"
        "لو عاوز تشوف الموجود دلوقتي ابعت /jobs"
    )


async def handle_jobs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import asyncio
    await update.message.reply_text("ثانية واحدة بدوّر 👀...")
    try:
        jobs = await asyncio.to_thread(collect_jobs)
    except Exception:
        jobs = {}
    if not jobs:
        await update.message.reply_text(
            "مفيش وظايف جديدة لاقيتها دلوقتي 😕 جرب تاني بعدين، وأنا هبعتلك أول ما يظهر جديد."
        )
        return
    items = list(jobs.items())[:7]
    text = "أحدث الوظايف اللي لقيتها 👇\n\n" + "\n\n".join(
        format_job(t, l) for l, t in items
    )
    await update.message.reply_text(text)


async def check_new_jobs(context):
    """بتشتغل كل CHECK_INTERVAL: تدوّر وتبعت الوظايف الجديدة للمشتركين."""
    import asyncio
    try:
        jobs = await asyncio.to_thread(collect_jobs)
        seen = _load_json(SEEN_FILE, {})
        new = {l: t for l, t in jobs.items() if l not in seen}
        if not new:
            return
        subs = _load_json(SUBS_FILE, [])
        if subs:
            text = "🚨 وظايف جديدة في مجالك نزلت دلوقتي:\n\n" + "\n\n".join(
                format_job(t, l) for l, t in list(new.items())[:7]
            )
            for chat_id in subs:
                try:
                    await context.bot.send_message(chat_id=chat_id, text=text)
                except Exception as e:
                    print(f"send to {chat_id} failed: {e}")
        seen.update(new)
        # نخلي الملف ميكبرش أوي
        if len(seen) > 2000:
            seen = dict(list(seen.items())[-1500:])
        _save_json(SEEN_FILE, seen)
    except Exception as e:
        print(f"watcher error: {e}")


def run_jobs_bot():
    if not JOBS_BOT_TOKEN.strip():
        print("JOBS_BOT_TOKEN مش موجود - بوت الوظايف مش هيشتغل")
        return
    app = ApplicationBuilder().token(JOBS_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CommandHandler("jobs", handle_jobs))

    # أول تشغيل: نسجّل الموجود دلوقتي كـ "اتشاف" عشان منبعتش كوم قديم مرة واحدة
    if not os.path.exists(SEEN_FILE):
        try:
            existing = collect_jobs()
            _save_json(SEEN_FILE, existing)
            print(f"jobs bot: seeded {len(existing)} existing jobs as seen")
        except Exception as e:
            print(f"seed failed: {e}")

    app.job_queue.run_repeating(check_new_jobs, interval=CHECK_INTERVAL, first=300)
    print("بوت الوظايف شغال دلوقتي ✅")
    app.run_polling(allowed_updates=Update.ALL_TYPES, stop_signals=())


if __name__ == "__main__":
    run_jobs_bot()
