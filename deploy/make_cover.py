#!/usr/bin/env python3
"""Genera assets/cover.png (1600x900, PIL) para el README público (T64)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SHOT = ROOT / "deploy" / "assets" / "e2e" / "t63_miniapp.png"
OUT = ROOT / "assets" / "cover.png"
BG = (11, 15, 20)          # #0b0f14
TEXT = (241, 245, 249)
MUTED = (148, 163, 184)
ACCENT = (59, 130, 246)    # #3B82F6
GREEN = (34, 197, 94)


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    names = ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold else ["DejaVuSans.ttf"]
    for n in names:
        for base in ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu",
                     "/usr/share/fonts/truetype/liberation"):
            p = Path(base) / n
            if p.is_file():
                return ImageFont.truetype(str(p), size)
    try:
        return ImageFont.truetype(names[0], size)
    except Exception:
        return ImageFont.load_default()


def main() -> int:
    W, H = 1600, 900
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    # subtle gradient/glow on the right side
    glow = Image.new("RGB", (W, H), BG)
    gd = ImageDraw.Draw(glow)
    for r in range(420, 0, -20):
        alpha = int(10 + (420 - r) * 0.035)
        gd.ellipse([1260 - r, 470 - r, 1260 + r, 470 + r],
                   fill=(min(BG[0] + alpha, 255), min(BG[1] + alpha + 8, 255),
                         min(BG[2] + alpha + 20, 255)))
    img = Image.blend(img, glow, 0.55)
    d = ImageDraw.Draw(img)

    left = 84
    d.text((left, 126), "GrocerClaw", font=_font(104, bold=True), fill=TEXT)
    d.text((left, 256), "— your groceries & household agent",
           font=_font(48, bold=True), fill=ACCENT)
    d.text((left, 344), "OpenClaw + OpenShell  ·  100% local  ·  no GPU required",
           font=_font(30), fill=TEXT)
    d.text((left, 398), "Groceries, pantry, budgets, receipts, flyers, recipes, voice & PWA — "
                        "operated from Telegram.",
           font=_font(24), fill=MUTED)
    # tag pills (all true, no invented metrics)
    tags = ["MIT License", "Python 3.10+", "Local-first", "Confirm-before-write",
            "OpenShell sandbox"]
    x = left
    y = 474
    for tag in tags:
        f = _font(20, bold=True)
        try:
            box = d.textbbox((0, 0), tag, font=f)
            tw = box[2] - box[0]
            th = box[3] - box[1]
        except Exception:
            tw, th = len(tag) * 12, 22
        pad_x, pad_y = 16, 9
        w = tw + pad_x * 2
        h = th + pad_y * 2
        d.rounded_rectangle([x, y, x + w, y + h], radius=12,
                            fill=(17, 24, 39), outline=(51, 65, 85), width=2)
        d.text((x + pad_x, y + pad_y - 2), tag, font=f, fill=TEXT)
        x += w + 12
        if x > 980:
            x = left
            y += h + 12

    # right: real PWA screenshot (deploy/assets/e2e/t63_miniapp.png), ~380px high
    if SHOT.is_file():
        shot = Image.open(SHOT).convert("RGB")
        target_h = 380
        target_w = int(round(shot.width * target_h / shot.height))
        shot = shot.resize((target_w, target_h), Image.LANCZOS)
        pad = 10
        frame_w, frame_h = target_w + pad * 2, target_h + pad * 2
        fx = W - frame_w - 92
        fy = (H - frame_h) // 2 + 8
        # shadow
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        sd.rounded_rectangle([fx + 12, fy + 18, fx + frame_w + 12, fy + frame_h + 18],
                             radius=26, fill=(0, 0, 0, 170))
        shadow = shadow.filter(ImageFilter.GaussianBlur(18))
        base = img.convert("RGBA")
        base.alpha_composite(shadow)
        img = base.convert("RGB")
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([fx, fy, fx + frame_w, fy + frame_h], radius=24,
                            fill=(248, 250, 252), outline=ACCENT, width=3)
        img.paste(shot, (fx + pad, fy + pad))
        d = ImageDraw.Draw(img)
        _cap = "Mini App / PWA (real screenshot)"
        _tw = d.textlength(_cap, font=_font(20))
        _x = fx + max(0, (frame_w - _tw) // 2)
        if _x + _tw > W - 10:
            _x = max(10, W - 10 - _tw)
        d.text((_x, fy + frame_h + 18), _cap, font=_font(20), fill=MUTED)

    # footer strip
    d.line([(left, 806), (W - left, 806)], fill=(30, 41, 59), width=2)
    d.text((left, 828), "github.com/jasonjimnz/grocerclaw-openclaw",
           font=_font(23, bold=True), fill=TEXT)
    d.text((W - 380, 828), "OpenClaw Challenge · Round 2",
           font=_font(21), fill=MUTED)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, format="PNG")
    print(f"cover written: {OUT} ({img.size[0]}x{img.size[1]}, {OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
