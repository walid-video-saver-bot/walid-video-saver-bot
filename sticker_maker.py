"""Photo to Telegram sticker conversion (512x512 transparent WebP)."""

import os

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
