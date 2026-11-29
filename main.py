#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
التشغيل المشترك: بوت تحميل الفيديوهات + بوت وظايف الجيولوجيا + بوت الترجمة + بوت الاستيكرز.
كلهم شغالين مع بعض في نفس العملية عشان يفضلوا على الخطة المجانية.
كل بوت ليه توكن لوحده في متغيرات البيئة، واللي توكنه مش موجود بيتخطى بهدوء.
"""

import threading

try:
    import dl_api
except Exception as e:
    print("dl_api not started:", e)

import jobs_bot
import sticker_bot
import subtitle_bot
import video_bot


def main():
    threading.Thread(target=jobs_bot.run_jobs_bot, daemon=True).start()
    threading.Thread(target=subtitle_bot.run_subtitle_bot, daemon=True).start()
    threading.Thread(target=sticker_bot.run_sticker_bot, daemon=True).start()
    # بوت الفيديو في الـ main thread (فيه سيرفر الصحة كمان)
    video_bot.main()


if __name__ == "__main__":
    main()
