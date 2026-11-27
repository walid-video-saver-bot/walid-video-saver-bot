#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
التشغيل المشترك: بوت تحميل الفيديوهات + بوت وظايف الجيولوجيا
الاتنين شغالين مع بعض في نفس العملية عشان يفضلوا على الخطة المجانية.
"""

import threading

import jobs_bot
import video_bot


def main():
    t = threading.Thread(target=jobs_bot.run_jobs_bot, daemon=True)
    t.start()
    # بوت الفيديو في الـ main thread (فيه سيرفر الصحة كمان)
    video_bot.main()


if __name__ == "__main__":
    main()
