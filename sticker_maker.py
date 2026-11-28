"""Photo to Telegram sticker conversion (512x512 transparent WebP)."""

import io
import json
import os
import time

import requests

CUTOUT_URL = os.environ.get("CUTOUT_URL", "")
CUTOUT_MAX_BYTES = 8 * 1024 * 1024

SIZE = 512
MAX_BYTES = 512 * 1024  # Telegram static sticker limit


def make_sticker(src_path: str, dst_path: str) -> int:
    """Convert an image to a 512x512 transparent WebP sticker. Returns byte size."""
    from PIL import Image, ImageOps

    img = Image.open(src_path)
    img = ImageOps.exif_transpose(img)  # honor phone-camera rotation
    img = img.convert("RGBA")
    w, h = img.size
    if not w or not h:
        raise ValueError("empty image")
    scale = SIZE / max(w, h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    if (nw, nh) != (w, h):
        img = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    canvas.paste(img, ((SIZE - nw) // 2, (SIZE - nh) // 2), img)
    for quality in (90, 80, 70, 55, 40):
        canvas.save(dst_path, "WEBP", quality=quality, method=6)
        if os.path.getsize(dst_path) <= MAX_BYTES:
            break
    return os.path.getsize(dst_path)


def _shrink_for_cutout(src_path: str) -> bytes:
    """يجهّز الصورة للإرسال لخدمة شيل الخلفية (حد 8 ميجا)."""
    from PIL import Image, ImageOps

    data = open(src_path, "rb").read()
    if len(data) <= CUTOUT_MAX_BYTES:
        return data
    img = Image.open(src_path)
    img = ImageOps.exif_transpose(img).convert("RGB")
    for side in (1920, 1280, 960):
        w, h = img.size
        scale = side / max(w, h)
        resized = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, "JPEG", quality=88)
        if buf.tell() <= CUTOUT_MAX_BYTES:
            return buf.getvalue()
    raise RuntimeError("image too big even after shrinking")


def _cutout_once(image_bytes: bytes, model: str):
    """طلب واحد لخدمة شيل الخلفية. يرجّع (png_bytes, coverage أو None)."""
    resp = requests.post(
        CUTOUT_URL.strip(),
        files={"file": ("photo.jpg", image_bytes, "image/jpeg")},
        data={"model": model},
        timeout=90,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"cutout HTTP {resp.status_code}")
    coverage = None
    try:
        stats = resp.headers.get("X-Cutout-Stats") or ""
        if stats:
            coverage = float(json.loads(stats).get("coverage"))
    except Exception:
        pass
    return resp.content, coverage


def cutout_background(src_path: str, dst_path: str) -> None:
    """يشيل خلفية الصورة عن طريق خدمة المعالجة الخارجية ويحفظ PNG شفاف.
    بيرمي استثناء عند أي فشل - البوت بيكمل بالاستيكر العادي من غير شيل خلفية."""
    if not CUTOUT_URL.strip():
        raise RuntimeError("cutout endpoint not configured")
    image_bytes = _shrink_for_cutout(src_path)
    png = None
    for model in ("person", "general"):
        for attempt in range(2):  # محاولة تانية بعد 5 ثواني (مزدحم أو cold start)
            try:
                png, coverage = _cutout_once(image_bytes, model)
                break
            except Exception as e:
                print(f"cutout {model} attempt {attempt + 1} failed: {e}")
                if attempt == 0:
                    time.sleep(5)
        else:
            if model == "person":
                continue  # جرب الموديل العام
            raise RuntimeError("cutout service failed")
        if png is None:
            continue
        # موديل الأشخاص رجّع صورة فاضية تقريبًا؟ جرب العام
        if model == "person" and coverage is not None and coverage < 0.02:
            print(f"cutout person coverage too low ({coverage}), trying general")
            png = None
            continue
        break
    if not png:
        raise RuntimeError("cutout returned nothing usable")
    with open(dst_path, "wb") as f:
        f.write(png)
