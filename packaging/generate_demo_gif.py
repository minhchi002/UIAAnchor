#!/usr/bin/env python3
"""Generate the illustrative docs/demo.gif preview using Pillow (no screen capture needed)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 960, 540
BG = (15, 23, 42)
PANEL = (30, 41, 59)
PANEL_2 = (51, 65, 85)
BORDER = (71, 85, 105)
TEXT = (248, 250, 252)
MUTED = (148, 163, 184)
ACCENT = (56, 189, 248)
GREEN = (34, 197, 94)
AMBER = (245, 158, 11)
RED = (248, 113, 113)
PURPLE = (167, 139, 250)

FONT_DIR = Path("C:/Windows/Fonts")


def _font(names: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in names:
        path = FONT_DIR / name
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def fonts() -> dict[str, ImageFont.ImageFont]:
    return {
        "title": _font(["segoeuib.ttf", "arialbd.ttf"], 34),
        "h2": _font(["segoeuib.ttf", "arialbd.ttf"], 20),
        "body": _font(["segoeui.ttf", "arial.ttf"], 15),
        "small": _font(["segoeui.ttf", "arial.ttf"], 13),
        "mono": _font(["consola.ttf", "cour.ttf"], 13),
        "badge": _font(["segoeuib.ttf", "arialbd.ttf"], 12),
    }


def rrect(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], fill, outline=None, radius: int = 12, width: int = 1) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def draw_badge(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, fill, fg, f: ImageFont.ImageFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=f)
    w = bbox[2] - bbox[0] + 20
    rrect(draw, (x, y, x + w, y + 26), fill=fill, radius=13)
    draw.text((x + 10, y + 5), text, fill=fg, font=f)
    return x + w + 8


def cursor(draw: ImageDraw.ImageDraw, x: int, y: int) -> None:
    pts = [(x, y), (x, y + 24), (x + 7, y + 18), (x + 12, y + 28), (x + 17, y + 25), (x + 12, y + 16), (x + 21, y + 16)]
    draw.polygon(pts, fill=(255, 255, 255), outline=(15, 23, 42))
    draw.line(pts + [pts[0]], fill=(15, 23, 42), width=2)


def base_frame(f: dict[str, ImageFont.ImageFont]) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    # Header
    draw.ellipse((26, 24, 46, 44), fill=ACCENT)
    draw.text((58, 20), "UIAAnchor", fill=TEXT, font=f["h2"])
    draw.text((196, 25), "Record once. Replay reliably with real-time UIA verification.", fill=MUTED, font=f["small"])
    body = "Windows · local-only · key-free"
    tw = draw.textlength(body, font=f["small"])
    draw.text((W - tw - 28, 25), body, fill=MUTED, font=f["small"])
    draw.line((0, 64, W, 64), fill=(30, 41, 59), width=1)
    return img, draw


def step_row(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    n: int,
    title: str,
    target: str,
    badges: list[tuple[str, tuple[int, int, int], tuple[int, int, int]]],
    f: dict[str, ImageFont.ImageFont],
    *,
    highlighted: bool = False,
    dim: bool = False,
) -> None:
    fill = (37, 99, 235) if highlighted else PANEL
    outline = ACCENT if highlighted else BORDER
    rrect(draw, (x, y, x + w, y + 60), fill=fill, outline=outline, width=2 if highlighted else 1, radius=10)
    num_color = (255, 255, 255) if highlighted else ACCENT
    draw.text((x + 14, y + 19), f"{n:02d}", fill=num_color, font=f["mono"])
    draw.text((x + 50, y + 11), title, fill=TEXT if not dim else MUTED, font=f["body"])
    draw.text((x + 50, y + 34), target, fill=(219, 234, 254) if not dim else MUTED, font=f["small"])
    bx = x + w - 12
    for label, bg, fg in reversed(badges):
        tw = draw.textlength(label, font=f["badge"]) + 20
        bx -= int(tw)
        draw_badge(draw, bx, y + 17, label, bg, fg, f["badge"])
        bx -= 6


def frame_hero(f: dict[str, ImageFont.ImageFont]) -> Image.Image:
    img, draw = base_frame(f)
    draw.text((48, 128), "Record once.", fill=TEXT, font=f["title"])
    draw.text((48, 176), "Replay reliably.", fill=ACCENT, font=f["title"])
    draw.text((48, 232), "Anchors each action to live Windows UI Automation controls,", fill=MUTED, font=f["body"])
    draw.text((48, 256), "verifies pressed states, and relocates on UI drift.", fill=MUTED, font=f["body"])
    x = 48
    for text, color in (
        ("UIA anchors", (14, 116, 144)),
        ("Offline OCR", (21, 128, 61)),
        ("Image template", (109, 40, 217)),
        ("Dry-run", (180, 83, 9)),
        ("Drag-drop GUI", (190, 24, 93)),
    ):
        x = draw_badge(draw, x, 312, text, color, (255, 255, 255), f["badge"])
    rrect(draw, (48, 374, 912, 486), fill=PANEL, outline=BORDER, radius=14)
    draw.text((72, 392), "Why UIAAnchor?", fill=TEXT, font=f["h2"])
    draw.text((72, 426), "UIA  ->  OCR text  ->  image template fallback  ->  pause / relocate / fail", fill=MUTED, font=f["body"])
    draw.text((72, 452), "No AI provider · no API keys · no network calls", fill=GREEN, font=f["small"])
    draw.text((W - 240, 500), "Illustrative demo animation", fill=(100, 116, 139), font=f["small"])
    return img


def frame_record(f: dict[str, ImageFont.ImageFont], step_count: int = 3) -> Image.Image:
    img, draw = base_frame(f)
    # Sidebar
    rrect(draw, (24, 86, 252, 512), fill=PANEL, outline=BORDER, radius=12)
    draw.text((42, 102), "Macros", fill=TEXT, font=f["h2"])
    rrect(draw, (38, 140, 238, 168), fill=PANEL_2, radius=8)
    draw.text((50, 147), "Filter: sign-in", fill=MUTED, font=f["small"])
    items = ["sign-in  (3)", "export-report  (8)", "tiktok-reply  (5)"]
    for idx, item in enumerate(items):
        y = 186 + idx * 44
        if idx == 0:
            rrect(draw, (38, y, 238, y + 34), fill=(30, 64, 175), outline=ACCENT, radius=8)
        draw.text((52, y + 7), item, fill=TEXT if idx == 0 else MUTED, font=f["body"])
    rrect(draw, (38, 430, 238, 470), fill=(153, 27, 27), outline=RED, radius=10)
    draw.text((74, 441), "● Recording…", fill=TEXT, font=f["body"])

    # Steps panel
    rrect(draw, (272, 86, 936, 512), fill=PANEL, outline=BORDER, radius=12)
    draw.text((292, 102), "sign-in — recorded steps", fill=TEXT, font=f["h2"])
    draw.text((856, 104), "Drag steps to reorder", fill=MUTED, font=f["small"])

    steps = [
        ("CLICK  @ (420, 310)", "Sign in  ·  button  ·  r:42.12345.1", [("UIA", (14, 116, 144), (255, 255, 255)), ("pressed=off", (71, 85, 105), (226, 232, 240))]),
        ("TYPE_TEXT  \"alice@demo.local\"", "edit  ·  automation_id=emailInput", [("UIA", (14, 116, 144), (255, 255, 255))]),
        ("CLICK  @ (720, 442)", "Submit  ·  button  ·  automation_id=btnSubmit", [("UIA", (14, 116, 144), (255, 255, 255)), ("IMG", (109, 40, 217), (255, 255, 255))]),
    ]
    for idx in range(step_count):
        title, target, badges = steps[idx]
        step_row(draw, 292, 146 + idx * 76, 624, idx + 1, title, target, badges, f)
    if step_count >= 2:
        draw.text((292, 392), "OCR + image template captured for fallback", fill=GREEN, font=f["small"])
        draw.text((292, 416), "sensitive fields are skipped automatically", fill=MUTED, font=f["small"])
    cursor(draw, 744, 380)
    draw.text((W - 240, 500), "1 · Record human actions", fill=(100, 116, 139), font=f["small"])
    return img


def frame_drag(f: dict[str, ImageFont.ImageFont], offset: int) -> Image.Image:
    img, draw = base_frame(f)
    rrect(draw, (24, 86, 252, 512), fill=PANEL, outline=BORDER, radius=12)
    draw.text((42, 102), "Macros", fill=TEXT, font=f["h2"])
    rrect(draw, (38, 140, 238, 168), fill=PANEL_2, radius=8)
    draw.text((50, 147), "Filter: sign-in", fill=MUTED, font=f["small"])
    for idx, item in enumerate(["sign-in  (3)", "export-report  (8)", "tiktok-reply  (5)"]):
        y = 186 + idx * 44
        if idx == 0:
            rrect(draw, (38, y, 238, y + 34), fill=(30, 64, 175), outline=ACCENT, radius=8)
        draw.text((52, y + 7), item, fill=TEXT if idx == 0 else MUTED, font=f["body"])
    draw.text((42, 360), "Drag a row to reorder.", fill=MUTED, font=f["small"])
    draw.text((42, 382), "Release = auto-save.", fill=GREEN, font=f["small"])

    rrect(draw, (272, 86, 936, 512), fill=PANEL, outline=BORDER, radius=12)
    draw.text((292, 102), "sign-in — drag to reorder", fill=TEXT, font=f["h2"])
    titles = [
        ("CLICK  @ (420, 310)", "Sign in  ·  r:42.12345.1", [("UIA", (14, 116, 144), (255, 255, 255))]),
        ("CLICK  @ (720, 442)", "Submit  ·  btnSubmit", [("UIA", (14, 116, 144), (255, 255, 255)), ("IMG", (109, 40, 217), (255, 255, 255))]),
        ("TYPE_TEXT  \"alice@demo.local\"", "edit  ·  emailInput", [("UIA", (14, 116, 144), (255, 255, 255))]),
    ]
    y_positions = [146, 222 + offset, 298 - offset]
    for idx in range(3):
        title, target, badges = titles[idx]
        step_row(
            draw,
            292,
            y_positions[idx],
            624,
            idx + 1,
            title,
            target,
            badges,
            f,
            highlighted=idx == 1,
        )
    cursor(draw, 800, 236 + offset)
    draw.text((292, 404), "Dropped: order saved · Undo with Ctrl+Z", fill=GREEN, font=f["small"])
    draw.text((W - 260, 500), "2 · Drag-and-drop reorder + undo", fill=(100, 116, 139), font=f["small"])
    return img


def frame_replay(f: dict[str, ImageFont.ImageFont], stage: int) -> Image.Image:
    img, draw = base_frame(f)
    # Left status
    rrect(draw, (24, 86, 340, 512), fill=PANEL, outline=BORDER, radius=12)
    draw.text((44, 102), "Replay", fill=TEXT, font=f["h2"])
    lines = [
        ("Macro", "sign-in"),
        ("Policy", "relocate"),
        ("Fallbacks", "UIA → OCR → image"),
        ("Dry-run", "not active"),
        ("Adapt anchors", "ON" if stage >= 2 else "off"),
    ]
    for idx, (k, v) in enumerate(lines):
        y = 148 + idx * 38
        draw.text((44, y), k, fill=MUTED, font=f["small"])
        draw.text((160, y), v, fill=ACCENT if k == "Adapt anchors" and stage >= 2 else TEXT, font=f["small"])
    rrect(draw, (44, 380, 320, 476), fill=(20, 83, 45) if stage >= 2 else (120, 53, 15), outline=GREEN if stage >= 2 else AMBER, radius=10)
    status = "Completed · verified" if stage >= 2 else ("Relocating target…" if stage == 1 else "UIA target shifted")
    draw.text((62, 398), status, fill=TEXT, font=f["body"])
    sub = "Anchor adapted + saved" if stage >= 2 else ("OCR / image fallback" if stage == 1 else "drift 96px > 48px")
    draw.text((62, 432), sub, fill=MUTED, font=f["small"])

    # Right log panel
    rrect(draw, (360, 86, 936, 512), fill=PANEL, outline=BORDER, radius=12)
    draw.text((380, 102), "Replay log", fill=TEXT, font=f["h2"])
    rows = [
        ("step 1", "CLICK Sign in", "step_ok · drift 0px", GREEN),
        ("step 2", "CLICK Submit", "anchor_missing → OCR → image_fallback_used", AMBER),
        ("step 3", "verify post-condition", "pressed=on · focus verified", GREEN),
    ]
    for idx, (num, action, detail, color) in enumerate(rows[: 1 + stage]):
        y = 148 + idx * 72
        rrect(draw, (382, y, 914, y + 58), fill=(15, 23, 42), outline=BORDER, radius=10)
        draw.text((398, y + 9), num, fill=MUTED, font=f["small"])
        draw.text((464, y + 9), action, fill=TEXT, font=f["body"])
        draw.text((398, y + 33), detail, fill=color, font=f["small"])
    if stage >= 1:
        rrect(draw, (382, 380, 914, 444), fill=(15, 23, 42), outline=ACCENT, radius=10)
        draw.text((398, 392), "Fallback chain", fill=ACCENT, font=f["badge"])
        x = 398
        for label, color in (("UIA", (14, 116, 144)), ("OCR text", (21, 128, 61)), ("Image template", (109, 40, 217))):
            x = draw_badge(draw, x, 408, label, color, (255, 255, 255), f["badge"])
        draw.text((668, 415), "→ click matched point", fill=MUTED, font=f["small"])
    if stage >= 2:
        draw.text((398, 464), "anchor_adapted: bbox, runtime_id, ocr_bbox, image_bbox", fill=GREEN, font=f["small"])
    cursor(draw, 884, 360)
    draw.text((W - 260, 500), "3 · Verified replay + adaptive anchors", fill=(100, 116, 139), font=f["small"])
    return img


def main() -> None:
    f = fonts()
    frames = [
        frame_hero(f),
        frame_record(f, 1),
        frame_record(f, 2),
        frame_record(f, 3),
        frame_drag(f, 0),
        frame_drag(f, 28),
        frame_replay(f, 0),
        frame_replay(f, 1),
        frame_replay(f, 2),
        frame_replay(f, 2),
    ]
    durations = [1600, 750, 700, 1300, 450, 1100, 1100, 1300, 1400, 1600]
    out = Path(__file__).resolve().parents[1] / "docs" / "demo.gif"
    out.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        out,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
        disposal=2,
    )
    # Also emit a static preview for social/readme fallback.
    preview = out.with_suffix(".png")
    frames[0].save(preview)
    print(f"Wrote {out} ({out.stat().st_size} bytes) and {preview}")


if __name__ == "__main__":
    main()
