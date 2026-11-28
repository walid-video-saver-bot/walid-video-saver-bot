#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ترجمة الفيديوهات الإنجليزي لترجمة عربية ملصقة على الفيديو.

الخطوات:
1. ffmpeg بيطلّع الصوت من الفيديو
2. Deepgram (nova-3) بيسمّع الكلام الإنجليزي ويرجّعه مقسّم جُمل بتوقيت
3. ترجمة جوجل المجانية بتحوّل كل جملة للعربي
4. ffmpeg + libass بيحرق الترجمة على الفيديو بخط عربي

كل حاجة مجانية: Deepgram عليه رصيد مجاني، والترجمة من endpoint جوجل العام.
مفتاح Deepgram بييجي من متغير البيئة DEEPGRAM_API_KEY.
"""

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request

import requests

DEEPGRAM_API_KEY = os.environ.get("DEEPGRAM_API_KEY", "")
DG_URL = "https://api.deepgram.com/v1/listen"
GT_URL = "https://translate.googleapis.com/translate_a/single"

# ترجمة الذكاء الاصطناعي عبر OpenRouter (نماذج مجانية :free) - الأدق للمصطلحات.
# لو فشلت كل النماذج بنرجع لترجمة جوجل المجانية تلقائيًا.
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OR_URL = "https://openrouter.ai/api/v1/chat/completions"
OR_MODELS = [
    m.strip()
    for m in os.environ.get(
        "OPENROUTER_MODELS",
        "google/gemma-4-26b-a4b-it:free,"
        "nvidia/nemotron-3-ultra-550b-a55b:free,"
        "google/gemma-4-31b-it:free,"
        "baidu/ernie-5.5-flash-preview:free",
    ).split(",")
    if m.strip()
]
LLM_BATCH_SIZE = 25

# ffmpeg ثابت (فيه libass + harfbuzz + fribidi) لو الاستضافة مفيهاش ffmpeg
FFMPEG_STATIC_URL = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"
# خط عربي واضح (Amiri) - بنزّله مرة واحدة عشان libass يلاقيه على أي استضافة
FONT_URL = "https://github.com/google/fonts/raw/main/ofl/amiri/Amiri-Regular.ttf"

LOCAL_BIN = os.path.expanduser("~/.local/bin")
FONT_DIR = os.path.expanduser("~/.local/share/bot-fonts")
FONT_PATH = os.path.join(FONT_DIR, "Amiri-Regular.ttf")

# حد تيليجرام لتنزيل الملفات للبوتات: 20 ميجابايت
MAX_INPUT_SIZE = 19.5 * 1024 * 1024

HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) subtitle-bot"}


class SubtitleError(Exception):
    """خطأ متوقع ليه رسالة عربية جاهزة للمستخدم."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message


def ensure_ffmpeg():
    """يرجع مسار ffmpeg. لو مش موجود على الجهاز، ينزّل نسخة ثابتة مرة واحدة."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    target = os.path.join(LOCAL_BIN, "ffmpeg")
    if os.path.isfile(target):
        return target
    try:
        os.makedirs(LOCAL_BIN, exist_ok=True)
        archive = os.path.join(tempfile.gettempdir(), "ffmpeg-static.tar.xz")
        print("subtitle: downloading static ffmpeg...")
        req = urllib.request.Request(FFMPEG_STATIC_URL, headers=HTTP_HEADERS)
        with urllib.request.urlopen(req, timeout=300) as r, open(archive, "wb") as f:
            shutil.copyfileobj(r, f)
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                if member.name.endswith("/ffmpeg"):
                    member.name = "ffmpeg"
                    tar.extract(member, LOCAL_BIN)
                    break
        os.chmod(target, 0o755)
        os.remove(archive)
        print("subtitle: static ffmpeg ready")
        return target
    except Exception as e:
        print(f"subtitle: static ffmpeg download failed: {e}")
        return None


def ensure_font():
    """ينزّل الخط العربي مرة واحدة ويرجع مساره (أو None لو فشل)."""
    if os.path.isfile(FONT_PATH):
        return FONT_PATH
    try:
        os.makedirs(FONT_DIR, exist_ok=True)
        req = urllib.request.Request(FONT_URL, headers=HTTP_HEADERS)
        with urllib.request.urlopen(req, timeout=120) as r, open(FONT_PATH, "wb") as f:
            shutil.copyfileobj(r, f)
        print("subtitle: arabic font ready")
        return FONT_PATH
    except Exception as e:
        print(f"subtitle: font download failed: {e}")
        return None


def ensure_tools():
    """تجهيز في الخلفية عند بدء التشغيل: ffmpeg + الخط."""
    ensure_ffmpeg()
    ensure_font()


def extract_audio(ffmpeg, video_path, audio_path):
    """يطلّع الصوت مضغوط mp3 مونو 16kHz مع تنقية من الضوضاء وتظبيط المستوى -
    عشان التفريغ يطلع أدق حتى لو صوت الفيديو وحش."""
    cleanup = "highpass=f=70,lowpass=f=11000,afftdn=nf=-25:nt=w,dynaudnorm=f=150:g=15"
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", video_path, "-vn", "-ac", "1", "-ar", "16000",
        "-af", cleanup,
        "-codec:a", "libmp3lame", "-q:a", "5", audio_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0 or not os.path.isfile(audio_path):
        raise SubtitleError("مقدرتش أطلّع الصوت من الفيديو ده 😕 جرب فيديو تاني.")


def transcribe(audio_path):
    """يبعت الصوت لـ Deepgram ويرجّع الجُمل: [{'start','end','text'}] بالثواني."""
    if not DEEPGRAM_API_KEY.strip():
        raise SubtitleError("ميزة الترجمة لسه بتتجهز، جرب بعدين 🙏")
    params = {
        "model": "nova-3",
        "language": "en",
        "smart_format": "true",
        "utterances": "true",
        "punctuate": "true",
    }
    url = DG_URL + "?" + urllib.parse.urlencode(params)
    with open(audio_path, "rb") as f:
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Token {DEEPGRAM_API_KEY.strip()}",
                "Content-Type": "audio/mpeg",
            },
            data=f,
            timeout=300,
        )
    if resp.status_code != 200:
        print(f"subtitle: deepgram HTTP {resp.status_code}: {resp.text[:300]}")
        raise SubtitleError("خدمة تفريغ الكلام مشغولة دلوقتي 😕 جرب تاني بعد شوية.")
    data = resp.json()
    utterances = (data.get("results") or {}).get("utterances") or []
    out = []
    for u in utterances:
        text = (u.get("transcript") or "").strip()
        if text:
            out.append({"start": float(u["start"]), "end": float(u["end"]), "text": text})
    if not out:
        raise SubtitleError("مفيش كلام إنجليزي واضح في الفيديو ده 🤷 جرب فيديو فيه كلام.")
    return out


LLM_SYSTEM_PROMPT = (
    "You are a professional subtitle translator from English to Arabic. "
    "Translate each numbered line into clear Modern Standard Arabic (فصحى مبسطة) "
    "suitable for subtitles: natural, accurate, and concise. "
    "Keep technical and scientific terms precise (geology, engineering, medicine...); "
    "use the correct Arabic term and transliterate only when there is no common Arabic equivalent. "
    "Reply with ONLY the numbered Arabic lines, keeping the exact same numbering."
)


def _parse_numbered(reply, expected_count):
    """يقرأ رد النموذج المرقّم ويرجّع dict: رقم السطر -> الترجمة."""
    out = {}
    for line in reply.splitlines():
        m = re.match(r"^\s*(\d+)\s*[.\)\:-]\s*(.+?)\s*$", line)
        if m:
            idx = int(m.group(1))
            if 1 <= idx <= expected_count:
                out[idx] = m.group(2)
    return out


def _llm_translate_batch(texts):
    """يترجم دفعة جُمل بنموذج مجاني من OpenRouter. يرجّع list ترجمات أو None."""
    if not OPENROUTER_API_KEY.strip():
        return None
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))
    for model in OR_MODELS:
        try:
            resp = requests.post(
                OR_URL,
                headers={
                    "Authorization": f"Bearer {OPENROUTER_API_KEY.strip()}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": LLM_SYSTEM_PROMPT},
                        {"role": "user", "content": numbered},
                    ],
                },
                timeout=120,
            )
            if resp.status_code != 200:
                print(f"subtitle: llm {model} HTTP {resp.status_code}: {resp.text[:200]}")
                continue
            data = resp.json()
            reply = data["choices"][0]["message"]["content"]
            parsed = _parse_numbered(reply, len(texts))
            if len(parsed) >= max(1, int(len(texts) * 0.8)):
                return [parsed.get(i) for i in range(1, len(texts) + 1)]
            print(f"subtitle: llm {model} parsed {len(parsed)}/{len(texts)} lines")
        except Exception as e:
            print(f"subtitle: llm {model} failed: {e}")
    return None


CHAT_SYSTEM_PROMPT = (
    "أنت مساعد ودود بترد بالعربي المصري في بوت تليجرام. "
    "ردودك قصيرة وطبيعية ومن غير أي رموز تنسيق (ممنوع النجوم والماركداون) لأنك في شات عادي. "
    "البوت بيحمّل فيديوهات من لينكات يوتيوب وتيك توك وفيسبوك وتويتر، "
    "وبيترجم الفيديوهات الإنجليزي للعربي على الفيديو، وبيحوّل الصور لاستيكرز. "
    "رد على قد السؤال ومتطوّلش."
)


def ai_chat_reply(history):
    """يرد على رسالة شات بنموذج مجاني من OpenRouter. history = [{role, content}]. يرجّع نص أو None."""
    if not OPENROUTER_API_KEY.strip():
        return None
    for model in OR_MODELS:
        try:
            resp = requests.post(
                OR_URL,
                headers={
                    "Authorization": f"Bearer {OPENROUTER_API_KEY.strip()}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "system", "content": CHAT_SYSTEM_PROMPT}] + list(history),
                },
                timeout=60,
            )
            if resp.status_code != 200:
                print(f"chat: llm {model} HTTP {resp.status_code}: {resp.text[:200]}")
                continue
            reply = resp.json()["choices"][0]["message"]["content"].strip()
            if reply:
                return reply
        except Exception as e:
            print(f"chat: llm {model} failed: {e}")
    return None


def _translate_one(text):
    """يترجم جملة إنجليزي لعربي بالـ endpoint المجاني بتاع جوجل."""
    resp = requests.get(
        GT_URL,
        params={"client": "gtx", "sl": "en", "tl": "ar", "dt": "t", "q": text},
        headers=HTTP_HEADERS,
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"translate HTTP {resp.status_code}")
    data = resp.json()
    return "".join(part[0] for part in data[0] if part and part[0]).strip()


def translate_utterances(utterances):
    """يضيف مفتاح 'ar' لكل جملة: ذكاء اصطناعي أولًا، وجوجل كاحتياطي.
    لو الاتنين وقعوا تمامًا يوقف برسالة واضحة."""
    used_llm = False
    for start in range(0, len(utterances), LLM_BATCH_SIZE):
        batch = utterances[start:start + LLM_BATCH_SIZE]
        translated = _llm_translate_batch([u["text"] for u in batch])
        if translated is not None:
            used_llm = True
            for u, ar in zip(batch, translated):
                if ar:
                    u["ar"] = ar
                else:
                    u["ar"] = None  # سطر ناقص من رد النموذج - يتكمل بجوجل تحت
        else:
            for u in batch:
                u["ar"] = None

    # أي سطر من غير ترجمة ذكية يتكمل بجوجل
    failures = 0
    for u in utterances:
        if u.get("ar"):
            continue
        try:
            u["ar"] = _translate_one(u["text"])
            failures = 0
        except Exception as e:
            print(f"subtitle: translate failed for one line: {e}")
            failures += 1
            if failures >= 4:
                raise SubtitleError("خدمة الترجمة مش راضية دلوقتي 😕 جرب تاني بعد شوية.")
            u["ar"] = u["text"]  # سطر أو اتنين بالإنجليزي أحسن من لاشيء
    if used_llm:
        print("subtitle: translation via AI (OpenRouter)")
    else:
        print("subtitle: translation via Google fallback")
    return utterances


def _srt_time(seconds):
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(utterances, srt_path):
    """يكتب ملف SRT عربي UTF-8."""
    with open(srt_path, "w", encoding="utf-8") as f:
        for i, u in enumerate(utterances, 1):
            f.write(f"{i}\n{_srt_time(u['start'])} --> {_srt_time(u['end'])}\n{u['ar']}\n\n")
    return srt_path


def burn_subtitles(ffmpeg, video_path, srt_path, out_path):
    """يحرق الترجمة على الفيديو بخط عربي، ويحافظ على حجم معقول وسرعة كويسة."""
    font_dir = FONT_DIR if os.path.isfile(FONT_PATH) else None
    style = (
        "FontName=Amiri,FontSize=20,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H80000000,BorderStyle=1,Outline=2,Shadow=0,"
        "Alignment=2,MarginV=35"
    )
    vf = f"subtitles='{srt_path}'"
    if font_dir:
        vf += f":fontsdir='{font_dir}'"
    vf += f":force_style='{style}'"
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", video_path, "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        out_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if result.returncode != 0 or not os.path.isfile(out_path):
        print(f"subtitle: burn failed: {result.stderr[-400:]}")
        raise SubtitleError("حصلت مشكلة وأنا بحط الترجمة على الفيديو 😕 جرب فيديو أقصر.")
    return out_path


def subtitle_video(video_path, work_dir, status_cb=None):
    """الخط كله: فيديو إنجليزي -> (فيديو عليه ترجمة عربي، ملف srt).
    status_cb بتتنده باسم كل مرحلة: extract / transcribe / translate / burn."""
    def stage(name):
        if status_cb:
            try:
                status_cb(name)
            except Exception:
                pass

    ffmpeg = ensure_ffmpeg()
    if not ffmpeg:
        raise SubtitleError("أدوات الترجمة لسه بتتجهز على السيرفر، جرب بعد دقايق 🙏")
    ensure_font()
    audio_path = os.path.join(work_dir, "audio.mp3")
    srt_path = os.path.join(work_dir, "arabic.srt")
    out_path = os.path.join(work_dir, "subtitled.mp4")

    stage("extract")
    extract_audio(ffmpeg, video_path, audio_path)
    stage("transcribe")
    utterances = transcribe(audio_path)
    stage("translate")
    translate_utterances(utterances)
    build_srt(utterances, srt_path)
    stage("burn")
    burn_subtitles(ffmpeg, video_path, srt_path, out_path)
    return out_path, srt_path
