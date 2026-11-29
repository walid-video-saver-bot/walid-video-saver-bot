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

# ffmpeg ثابت (فيه libass + harfbuzz + fribidi) لو الاستضافة مفيهاش ffmpeg
FFMPEG_STATIC_URL = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"
# خط عربي واضح (Amiri) - بنزّله مرة واحدة عشان libass يلاقيه على أي استضافة
FONT_URL = "https://github.com/google/fonts/raw/main/ofl/amiri/Amiri-Regular.ttf"

def _writable_base() -> str:
    """مسار قابل للكتابة على الاستضافة: /data لو موجود، وإلا /tmp. (هوم المستخدم للقراءة فقط)"""
    for cand in ("/data", tempfile.gettempdir()):
        try:
            os.makedirs(cand, exist_ok=True)
            probe = os.path.join(cand, ".write-probe")
            with open(probe, "w") as f:
                f.write("x")
            os.remove(probe)
            return cand
        except Exception:
            continue
    return tempfile.gettempdir()


_BOT_BASE = _writable_base()
LOCAL_BIN = os.path.join(_BOT_BASE, "bot-bin")
FONT_DIR = os.path.join(_BOT_BASE, "bot-fonts")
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


ANALYZE_SYSTEM = (
    "You analyze English video transcripts for a subtitle translator. "
    "Reply with ONLY a JSON object, no other text: "
    '{"domain": "<short topic in English>", "terms": ["<key technical or specialized term>", ...]} '
    "Include at most 12 terms: domain-specific words or names a general translator might get wrong."
)

CHUNK_SYSTEM = (
    "You are a professional English-to-Arabic subtitle translator. "
    "Translate the numbered lines into natural Modern Standard Arabic (فصحى مبسطة) for subtitles: "
    "context-aware and idiomatic, never word-for-word. "
    "Keep each translated line under about 42 Arabic characters when possible (subtitle reading speed). "
    "Use the provided glossary EXACTLY for the terms it lists; write names as commonly written in Arabic. "
    "Previous lines are context only: do NOT translate or number them. "
    "Reply with ONLY the translated numbered lines, keeping the exact same numbering."
)

REVIEW_SYSTEM = (
    "You are a senior Arabic subtitle reviewer. You get numbered lines with the English source and the Arabic translation. "
    "Fix literal translation, wrong or inconsistent terminology (use the provided glossary exactly), "
    "grammar mistakes, and over-long lines (about 42 Arabic characters max when possible). "
    "Reply with ONLY the final numbered Arabic lines, same numbering, including lines that were already fine."
)


def _or_request(messages, timeout=120):
    """طلب واحد على سلسلة نماذج OpenRouter المجانية. يرجّع نص الرد أو None."""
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
                json={"model": model, "messages": messages},
                timeout=timeout,
            )
            if resp.status_code != 200:
                print(f"subtitle: llm {model} HTTP {resp.status_code}: {resp.text[:200]}")
                continue
            reply = resp.json()["choices"][0]["message"]["content"].strip()
            if reply:
                return reply
        except Exception as e:
            print(f"subtitle: llm {model} failed: {e}")
    return None


def analyze_transcript(full_text):
    """تحليل واحد للنص كله قبل الترجمة: الموضوع + أهم المصطلحات. يرجّع (domain, terms)."""
    reply = _or_request([
        {"role": "system", "content": ANALYZE_SYSTEM},
        {"role": "user", "content": full_text[:6000]},
    ], timeout=60)
    if not reply:
        return None, []
    m = re.search(r"\{.*\}", reply, re.S)
    if not m:
        return None, []
    try:
        import json
        data = json.loads(m.group(0))
        domain = str(data.get("domain") or "").strip() or None
        terms = [str(t).strip() for t in (data.get("terms") or []) if str(t).strip()][:12]
        return domain, terms
    except Exception as e:
        print(f"subtitle: analyze parse failed: {e}")
        return None, []


def build_glossary(terms):
    """قاموس إنجليزي->عربي من ويكيبيديا (روابط اللغات بين المقالات): مصطلحات من مصدر حقيقي، مجاني ومن غير مفتاح."""
    glossary = {}
    terms = [t for t in terms if t][:12]
    if not terms:
        return glossary
    try:
        resp = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query", "format": "json",
                "prop": "langlinks", "lllang": "ar", "lllimit": "max",
                "redirects": "1",
                "titles": "|".join(terms),
            },
            headers=HTTP_HEADERS,
            timeout=20,
        )
        if resp.status_code != 200:
            print(f"subtitle: glossary HTTP {resp.status_code}")
            return glossary
        pages = (resp.json().get("query") or {}).get("pages") or {}
        for page in pages.values():
            en = (page.get("title") or "").strip()
            ll = page.get("langlinks") or []
            ar = (ll[0].get("*") or "").strip() if ll else ""
            ar = re.sub(r"\s*\((توضيح|disambiguation)\)$", "", ar).strip()
            if en and ar:
                glossary[en] = ar
    except Exception as e:
        print(f"subtitle: glossary lookup failed: {e}")
    if glossary:
        print(f"subtitle: glossary built with {len(glossary)} terms from Wikipedia")
    return glossary


def _glossary_text(glossary):
    if not glossary:
        return "(empty)"
    return "\n".join(f"- {en}: {ar}" for en, ar in glossary.items())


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


def _llm_translate_chunk(texts, context_lines, domain, glossary):
    """ترجمة مجموعة أسطر بسياق اللي قبلها والقاموس. يرجّع list ترجمات أو None."""
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))
    user_parts = []
    if domain:
        user_parts.append(f"Video topic: {domain}")
    user_parts.append("Glossary (use these Arabic terms exactly):\n" + _glossary_text(glossary))
    if context_lines:
        ctx = "\n".join(f"  {t}" for t in context_lines)
        user_parts.append("Previous lines (context only, do NOT translate):\n" + ctx)
    user_parts.append("Translate these numbered lines:\n" + numbered)
    reply = _or_request([
        {"role": "system", "content": CHUNK_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ])
    if reply is None:
        return None
    parsed = _parse_numbered(reply, len(texts))
    if len(parsed) >= max(1, int(len(texts) * 0.8)):
        return [parsed.get(i) for i in range(1, len(texts) + 1)]
    print(f"subtitle: llm chunk parsed {len(parsed)}/{len(texts)} lines")
    return None


def _llm_review_batch(pairs, domain, glossary):
    """مراجعة دفعة من (الأصل، الترجمة): اتساق المصطلحات والطبيعية والطول. يرجّع list أو None."""
    numbered = "\n".join(
        f"{i}. EN: {en}\n    AR: {ar}" for i, (en, ar) in enumerate(pairs, 1)
    )
    user_parts = []
    if domain:
        user_parts.append(f"Video topic: {domain}")
    user_parts.append("Glossary (use these Arabic terms exactly):\n" + _glossary_text(glossary))
    user_parts.append("Review and finalize these numbered lines:\n" + numbered)
    reply = _or_request([
        {"role": "system", "content": REVIEW_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ])
    if reply is None:
        return None
    parsed = _parse_numbered(reply, len(pairs))
    if len(parsed) >= max(1, int(len(pairs) * 0.8)):
        return [parsed.get(i) for i in range(1, len(pairs) + 1)]
    print(f"subtitle: review parsed {len(parsed)}/{len(pairs)} lines")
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


LLM_CHUNK_SIZE = 15       # سطر في كل طلب ترجمة (سياق أوضح من الدفعات الكبيرة)
LLM_CONTEXT_LINES = 3     # أسطر سابقة بتتبعت كسياق بس
LLM_REVIEW_BATCH = 30     # سطر في كل طلب مراجعة


def translate_utterances(utterances):
    """يضيف مفتاح 'ar' لكل جملة: تحليل الموضوع + قاموس ويكيبيديا + ترجمة بالسياق + مراجعة أخيرة.
    جوجل احتياطي أخير لأي سطر ناقص. لو كل الخدمات وقعت يوقف برسالة واضحة."""
    used_llm = False
    texts = [u["text"] for u in utterances]

    domain, glossary = None, {}
    if OPENROUTER_API_KEY.strip() and texts:
        domain, terms = analyze_transcript(" ".join(texts))
        if domain:
            print(f"subtitle: video domain: {domain}")
        if terms:
            glossary = build_glossary(terms)

    # ترجمة على دفعات صغيرة، كل دفعة معاها سياق الأسطر اللي قبلها
    for start in range(0, len(utterances), LLM_CHUNK_SIZE):
        chunk = utterances[start:start + LLM_CHUNK_SIZE]
        ctx = texts[max(0, start - LLM_CONTEXT_LINES):start]
        translated = _llm_translate_chunk([u["text"] for u in chunk], ctx, domain, glossary)
        if translated is not None:
            used_llm = True
            for u, ar in zip(chunk, translated):
                u["ar"] = ar if ar else None
        else:
            for u in chunk:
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

    # مراجعة أخيرة للاتساق والطبيعية (لو الترجمة الذكية اشتغلت)
    if used_llm:
        reviewed = 0
        for start in range(0, len(utterances), LLM_REVIEW_BATCH):
            batch = utterances[start:start + LLM_REVIEW_BATCH]
            fixed = _llm_review_batch([(u["text"], u["ar"]) for u in batch], domain, glossary)
            if fixed is not None:
                for u, ar in zip(batch, fixed):
                    if ar:
                        u["ar"] = ar
                        reviewed += 1
        if reviewed:
            print(f"subtitle: review pass finalized {reviewed} lines")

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
