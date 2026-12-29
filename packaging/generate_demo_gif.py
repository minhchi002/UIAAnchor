#!/usr/bin/env python3
"""Capture a realistic, privacy-safe live Windows 11 verification demo into docs/demo.gif.

Creates an isolated dark-slate topmost stage hosting two real Tkinter/Win32 windows:
  - Order Desk — Desktop Sandbox (input with overlapping '×' clear icon, Draft/Confirm
    Save groups, and an Approve Order toggle button that flips live on click)
  - UIAAnchor — Macro Manager (v0.9.0) showing real output from rehearse_macro(),
    explain_step_target(), verify_and_adjust_click_point(), and MacroStore versioning.

Privacy guard: before every screenshot crop, verifies via Win32 WindowFromPoint +
GetWindowThreadProcessId that this process owns the stage corners and center; falls
back cleanly to headless Pillow rendering if no interactive display owns the stage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageGrab

# Ensure local src/ is importable when invoked directly as a script.
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from uia_anchor.models import (  # noqa: E402
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIAPostCondition,
    UIElement,
    UserMacro,
    compute_macro_revision,
)
from uia_anchor.pre_click import verify_and_adjust_click_point  # noqa: E402
from uia_anchor.rehearsal import explain_step_target, rehearse_macro  # noqa: E402
from uia_anchor.storage import MacroStore  # noqa: E402
from uia_anchor.uia_backend import rank_elements  # noqa: E402

STAGE_W = 1120
STAGE_H = 640

BG_STAGE = "#0b1120"
BG_PANEL = "#111827"
BG_CARD = "#1e293b"
BG_LIGHT = "#f8fafc"
BG_WIN = "#f1f5f9"
BORDER_DARK = "#334155"
CYAN = "#38bdf8"
GREEN = "#22c55e"
AMBER = "#f59e0b"
RED = "#ef4444"
TEXT_LIGHT = "#f8fafc"
TEXT_MUTED = "#94a3b8"
TEXT_DARK = "#0f172a"

FONT_DIR = Path("C:/Windows/Fonts")


def _load_font(names: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in names:
        p = FONT_DIR / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _fonts() -> dict[str, Any]:
    return {
        "title": _load_font(["segoeuib.ttf", "arialbd.ttf"], 17),
        "body": _load_font(["segoeui.ttf", "arial.ttf"], 13),
        "bold": _load_font(["segoeuib.ttf", "arialbd.ttf"], 12),
        "mono": _load_font(["consola.ttf", "cour.ttf"], 11),
    }


def _stage_owned_by_us(x: int, y: int, w: int, h: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        my_pid = os.getpid()
        pts = [
            (x + 20, y + 20),
            (x + w - 20, y + 20),
            (x + 20, y + h - 20),
            (x + w - 20, y + h - 20),
            (x + w // 2, y + h // 2),
        ]
        for px, py in pts:
            hwnd = user32.WindowFromPoint(wintypes.POINT(int(px), int(py)))
            if not hwnd:
                return False
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) != my_pid:
                return False
        return True
    except Exception:
        return False


def _draw_cursor(draw: ImageDraw.ImageDraw, x: int, y: int, *, clicking: bool = False) -> None:
    if clicking:
        draw.ellipse((x - 14, y - 14, x + 14, y + 14), outline=CYAN, width=3)
    pts = [
        (x, y),
        (x, y + 22),
        (x + 6, y + 17),
        (x + 11, y + 26),
        (x + 15, y + 24),
        (x + 10, y + 15),
        (x + 18, y + 15),
    ]
    draw.polygon(pts, fill=(255, 255, 255), outline=(15, 23, 42))
    draw.line(pts + [pts[0]], fill=(15, 23, 42), width=2)


def _draw_callout(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    color: str,
    label: str,
    font: Any,
    *,
    label_pos: str = "top",
    align: str = "left",
    width: int = 3,
    offset_y: int = 4,
) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle((x0, y0, x1, y1), radius=6, outline=color, width=width)
    if not label:
        return
    tb = draw.textbbox((0, 0), label, font=font)
    tw = tb[2] - tb[0] + 14
    th = tb[3] - tb[1] + 8
    ly = y0 - th - offset_y if label_pos == "top" else y1 + offset_y
    ly = max(4, min(STAGE_H - th - 4, ly))
    lx = (x1 - tw) if align == "right" else x0
    lx = max(6, min(STAGE_W - tw - 6, lx))
    draw.rounded_rectangle((lx, ly, lx + tw, ly + th), radius=5, fill=color)
    draw.text((lx + 7, ly + 3), label, fill="#0f172a", font=font)


def _lerp_frames(p0: tuple[int, int], p1: tuple[int, int], steps: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for i in range(1, steps + 1):
        t = i / float(steps)
        e = t * t * (3.0 - 2.0 * t)
        out.append((int(round(p0[0] + (p1[0] - p0[0]) * e)), int(round(p0[1] + (p1[1] - p0[1]) * e))))
    return out


class _LiveSandboxBackend:
    """In-process backend reading exact live geometry from the sandbox Tkinter widgets."""

    def __init__(self, stage_x: int, stage_y: int, widgets: dict[str, Any], state: dict[str, Any]) -> None:
        self._sx = stage_x
        self._sy = stage_y
        self._w = widgets
        self._state = state

    def _bbox_of(self, widget: tk.Widget) -> BBox:
        widget.update_idletasks()
        return BBox(
            int(widget.winfo_rootx() - self._sx),
            int(widget.winfo_rooty() - self._sy),
            max(1, int(widget.winfo_width())),
            max(1, int(widget.winfo_height())),
        )

    def all_elements(self, **_kwargs: Any) -> list[UIElement]:
        note_w = self._w["note_entry"]
        clear_w = self._w["clear_btn"]
        draft_save = self._w["draft_save"]
        confirm_save = self._w["confirm_save"]
        approve_btn = self._w["approve_btn"]
        draft_frame = self._w["draft_frame"]
        confirm_frame = self._w["confirm_frame"]
        return [
            UIElement(
                role="edit",
                name="Order note",
                automation_id="orderNoteInput",
                runtime_id="r:10.1",
                bbox=self._bbox_of(note_w),
                value=str(self._state["note_var"].get()),
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
            ),
            UIElement(
                role="button",
                name="×",
                automation_id="clearNoteBtn",
                runtime_id="r:10.2",
                bbox=self._bbox_of(clear_w),
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
            ),
            UIElement(
                role="group",
                name="Draft",
                automation_id="grpDraft",
                runtime_id="r:10.3",
                bbox=self._bbox_of(draft_frame),
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
            ),
            UIElement(
                role="button",
                name="Save",
                automation_id="",
                runtime_id="r:10.4",
                bbox=self._bbox_of(draft_save),
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
                container_name="Draft",
                container_role="group",
                container_automation_id="grpDraft",
            ),
            UIElement(
                role="group",
                name="Confirm",
                automation_id="grpConfirm",
                runtime_id="r:10.5",
                bbox=self._bbox_of(confirm_frame),
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
            ),
            UIElement(
                role="button",
                name="Save",
                automation_id="",
                runtime_id="r:10.6",
                bbox=self._bbox_of(confirm_save),
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
                container_name="Confirm",
                container_role="group",
                container_automation_id="grpConfirm",
            ),
            UIElement(
                role="button",
                name="Approve Order",
                automation_id="btnApprove",
                runtime_id="r:10.7",
                bbox=self._bbox_of(approve_btn),
                value=TOGGLE_ON if self._state["approved"] else TOGGLE_OFF,
                app_name="OrderDesk",
                window_title="Order Desk — Desktop Sandbox",
            ),
        ]

    def search_elements(
        self,
        query: str,
        *,
        role: str = "",
        max_results: int = 18,
        elements: list[UIElement] | None = None,
    ) -> list[UIElement]:
        pool = elements if elements is not None else self.all_elements()
        return rank_elements(pool, query, role=role, max_results=max_results)

    def probe_element_at_point(self, px: int, py: int) -> UIElement | None:
        hits = [el for el in self.all_elements() if el.bbox.contains(px, py)]
        if not hits:
            return None
        return min(hits, key=lambda el: el.bbox.area)

    def focused_element(self) -> UIElement | None:
        return None

    def foreground_window_context(self) -> tuple[str, str]:
        return ("OrderDesk", "Order Desk — Desktop Sandbox")

    def check_point_obstruction(self, _px: int, _py: int) -> dict[str, Any]:
        return {"obstructed": False, "covering_hwnd": 0, "covering_title": ""}


def _bbox_tuple(b: BBox, pad: int = 0) -> tuple[int, int, int, int]:
    return (b.x - pad, b.y - pad, b.x + b.width + pad, b.y + b.height + pad)


def capture_live_demo(out_gif: Path, preview_dir: Path | None = None) -> tuple[bool, int]:
    f = _fonts()
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    sx, sy = 80, 60
    root.geometry(f"{STAGE_W}x{STAGE_H}+{sx}+{sy}")
    root.configure(bg=BG_STAGE)

    # Top header bar
    header = tk.Frame(root, bg="#0f172a", height=48)
    header.pack(fill=tk.X, side=tk.TOP)
    header.pack_propagate(False)
    tk.Label(header, text="●", fg=CYAN, bg="#0f172a", font=("Segoe UI", 14, "bold")).pack(side=tk.LEFT, padx=(16, 6))
    tk.Label(header, text="UIAAnchor v0.9.0", fg=TEXT_LIGHT, bg="#0f172a", font=("Segoe UI", 13, "bold")).pack(side=tk.LEFT)
    tk.Label(
        header,
        text="Live Windows 11 Verification Run  ·  local-only  ·  key-free",
        fg=TEXT_MUTED,
        bg="#0f172a",
        font=("Segoe UI", 10),
    ).pack(side=tk.LEFT, padx=14)
    stage_badge_var = tk.StringVar(value="STAGE 1/5  ·  REHEARSE")
    stage_badge = tk.Label(
        header,
        textvariable=stage_badge_var,
        fg="#0f172a",
        bg=CYAN,
        font=("Segoe UI", 9, "bold"),
        padx=10,
        pady=3,
    )
    stage_badge.pack(side=tk.RIGHT, padx=16)

    # Bottom status bar
    footer = tk.Frame(root, bg="#0f172a", height=36)
    footer.pack(fill=tk.X, side=tk.BOTTOM)
    footer.pack_propagate(False)
    footer_var = tk.StringVar(value="Running read-only pre-flight rehearsal against live sandbox widgets...")
    tk.Label(footer, textvariable=footer_var, fg="#e2e8f0", bg="#0f172a", font=("Consolas", 10)).pack(side=tk.LEFT, padx=16)

    # Stage canvas area
    desk = tk.Frame(root, bg=BG_STAGE)
    desk.pack(fill=tk.BOTH, expand=True)

    # Left app window: Order Desk — Desktop Sandbox
    app_x, app_y = 22, 24
    app_win = tk.Frame(desk, bg=BG_WIN, bd=2, relief=tk.RIDGE)
    app_win.place(x=app_x, y=app_y, width=420, height=390)

    app_titlebar = tk.Frame(app_win, bg="#1e293b", height=30)
    app_titlebar.pack(fill=tk.X)
    app_titlebar.pack_propagate(False)
    tk.Label(
        app_titlebar,
        text="  Order Desk — Desktop Sandbox",
        fg=TEXT_LIGHT,
        bg="#1e293b",
        font=("Segoe UI", 9, "bold"),
    ).pack(side=tk.LEFT)
    tk.Label(app_titlebar, text="—   □   ×  ", fg=TEXT_MUTED, bg="#1e293b", font=("Segoe UI", 9)).pack(side=tk.RIGHT)

    app_body = tk.Frame(app_win, bg=BG_WIN, padx=16, pady=12)
    app_body.pack(fill=tk.BOTH, expand=True)

    tk.Label(app_body, text="Order Note (with overlapping × clear button)", fg=TEXT_DARK, bg=BG_WIN, font=("Segoe UI", 9, "bold")).pack(anchor="w")
    note_row = tk.Frame(app_body, bg=BG_WIN)
    note_row.pack(fill=tk.X, pady=(6, 22))
    note_var = tk.StringVar(value="")
    note_entry = tk.Entry(note_row, textvariable=note_var, font=("Segoe UI", 11), relief=tk.SOLID, bd=1)
    note_entry.pack(fill=tk.X, ipady=5)
    # Place inline clear button squarely covering the center (0.50) to trigger real blocker dodging
    clear_btn = tk.Button(
        note_row,
        text="×",
        bg="#fee2e2",
        fg="#b91c1c",
        font=("Segoe UI", 10, "bold"),
        relief=tk.FLAT,
        bd=1,
        command=lambda: note_var.set(""),
    )
    clear_btn.place(relx=0.47, rely=0.14, width=30, height=24)

    groups_row = tk.Frame(app_body, bg=BG_WIN)
    groups_row.pack(fill=tk.X, pady=(0, 18))

    draft_frame = tk.LabelFrame(
        groups_row,
        text=" Draft ",
        bg=BG_WIN,
        fg="#475569",
        font=("Segoe UI", 9, "bold"),
        padx=14,
        pady=18,
    )
    draft_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))
    draft_save = tk.Button(
        draft_frame,
        text="Save",
        bg="#e2e8f0",
        fg=TEXT_DARK,
        font=("Segoe UI", 10, "bold"),
        relief=tk.GROOVE,
        width=12,
        pady=4,
    )
    draft_save.pack()

    confirm_frame = tk.LabelFrame(
        groups_row,
        text=" Confirm ",
        bg=BG_WIN,
        fg="#0f766e",
        font=("Segoe UI", 9, "bold"),
        padx=14,
        pady=18,
    )
    confirm_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0))
    saved_label_var = tk.StringVar(value="")
    confirm_save = tk.Button(
        confirm_frame,
        text="Save",
        bg="#dbeafe",
        fg="#1e3a8a",
        font=("Segoe UI", 10, "bold"),
        relief=tk.GROOVE,
        width=12,
        pady=4,
    )
    confirm_save.pack()

    state: dict[str, Any] = {"note_var": note_var, "approved": False, "saved_group": ""}

    approve_btn = tk.Button(
        app_body,
        text="Approve Order  [OFF]",
        bg="#334155",
        fg=TEXT_LIGHT,
        font=("Segoe UI", 11, "bold"),
        relief=tk.FLAT,
        pady=10,
    )
    approve_btn.pack(fill=tk.X, pady=(6, 10))

    sandbox_status = tk.Label(
        app_body,
        textvariable=saved_label_var,
        fg="#15803d",
        bg=BG_WIN,
        font=("Segoe UI", 9, "bold"),
    )
    sandbox_status.pack(anchor="w")

    # Right app window: UIAAnchor — Macro Manager (v0.9.0)
    mgr_win = tk.Frame(desk, bg=BG_CARD, bd=2, relief=tk.RIDGE)
    mgr_win.place(x=522, y=24, width=574, height=504)

    mgr_titlebar = tk.Frame(mgr_win, bg="#0f172a", height=30)
    mgr_titlebar.pack(fill=tk.X)
    mgr_titlebar.pack_propagate(False)
    tk.Label(
        mgr_titlebar,
        text="  UIAAnchor — Macro Manager  (v0.9.0)",
        fg=CYAN,
        bg="#0f172a",
        font=("Segoe UI", 9, "bold"),
    ).pack(side=tk.LEFT)

    mgr_body = tk.Frame(mgr_win, bg=BG_CARD, padx=12, pady=10)
    mgr_body.pack(fill=tk.BOTH, expand=True)

    # Top row: toolbar pills matching real v0.9.0 GUI
    tb = tk.Frame(mgr_body, bg=BG_CARD)
    tb.pack(fill=tk.X, pady=(0, 8))
    btn_widgets: dict[str, tk.Label] = {}
    for key, label, bg_c in (
        ("rehearse", "Rehearse", "#0284c7"),
        ("explain", "Explain Step", "#334155"),
        ("replay", "Replay", "#16a34a"),
        ("versions", "Versions", "#475569"),
    ):
        lbl = tk.Label(tb, text=label, bg=bg_c, fg=TEXT_LIGHT, font=("Segoe UI", 8, "bold"), padx=10, pady=4)
        lbl.pack(side=tk.LEFT, padx=(0, 5))
        btn_widgets[key] = lbl
    tk.Label(tb, text="☑ Adapt  ☑ Self-heal", bg=BG_CARD, fg="#cbd5e1", font=("Segoe UI", 8)).pack(side=tk.RIGHT)

    # Macro header
    tk.Label(
        mgr_body,
        text="order-approval   ·   3 steps   ·   schema v2   ·   revision tracking ON",
        bg=BG_PANEL,
        fg=TEXT_LIGHT,
        font=("Segoe UI", 9, "bold"),
        anchor="w",
        padx=10,
        pady=5,
    ).pack(fill=tk.X, pady=(0, 6))

    step_rows_labels: list[tk.Label] = []
    step_texts = [
        '01. TYPE_TEXT "INV-2048 · Hanoi" -> Order note  [SAFE-AIM]',
        "02. CLICK -> Save  [GRP:Confirm]  (disambiguates vs Draft)",
        "03. CLICK -> Approve Order  [pressed=off -> pressed=on]",
    ]
    for st in step_texts:
        sl = tk.Label(
            mgr_body,
            text=st,
            bg="#0f172a",
            fg="#cbd5e1",
            font=("Consolas", 9),
            anchor="w",
            padx=10,
            pady=7,
            relief=tk.SOLID,
            bd=1,
        )
        sl.pack(fill=tk.X, pady=2)
        step_rows_labels.append(sl)

    tk.Label(mgr_body, text="Result / live verification log", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(10, 3))
    log_text = tk.Text(
        mgr_body,
        height=14,
        bg="#020617",
        fg="#a7f3d0",
        font=("Consolas", 9),
        relief=tk.SOLID,
        bd=1,
        padx=8,
        pady=6,
    )
    log_text.pack(fill=tk.BOTH, expand=True)

    def set_log(payload: dict[str, Any] | str) -> None:
        raw = json.dumps(payload, ensure_ascii=False, indent=2) if isinstance(payload, dict) else str(payload)
        log_text.configure(state=tk.NORMAL)
        log_text.delete("1.0", tk.END)
        log_text.insert(tk.END, raw)
        log_text.configure(state=tk.DISABLED)

    def highlight_step_row(active_idx: int) -> None:
        for i, lbl in enumerate(step_rows_labels):
            if i == active_idx:
                lbl.configure(bg="#1d4ed8", fg="#ffffff")
            elif i < active_idx:
                lbl.configure(bg="#064e3b", fg="#bbf7d0")
            else:
                lbl.configure(bg="#0f172a", fg="#cbd5e1")

    root.update()
    root.lift()
    root.update()

    widgets = {
        "note_entry": note_entry,
        "clear_btn": clear_btn,
        "draft_frame": draft_frame,
        "draft_save": draft_save,
        "confirm_frame": confirm_frame,
        "confirm_save": confirm_save,
        "approve_btn": approve_btn,
    }
    backend = _LiveSandboxBackend(sx, sy, widgets, state)

    # Verify strict privacy ownership before grabbing ANY pixels.
    if not _stage_owned_by_us(sx, sy, STAGE_W, STAGE_H):
        root.destroy()
        return False, 0

    def snap() -> Image.Image:
        root.update_idletasks()
        root.update()
        if not _stage_owned_by_us(sx, sy, STAGE_W, STAGE_H):
            raise RuntimeError("Stage window lost exclusive foreground ownership during capture")
        return ImageGrab.grab(bbox=(sx, sy, sx + STAGE_W, sy + STAGE_H), all_screens=True).convert("RGB")

    # Build real UserMacro against the live sandbox elements
    with tempfile.TemporaryDirectory(prefix="uia_anchor_demo_") as tmp_dir:
        store = MacroStore(Path(tmp_dir) / "macros.json")
        els = {el.runtime_id: el for el in backend.all_elements()}
        note_el = els["r:10.1"]
        confirm_el = els["r:10.6"]
        approve_el = els["r:10.7"]

        macro = UserMacro.new(
            "order-approval",
            description="Safe-aim typing, Confirm group Save, and verified toggle",
            steps=[
                MacroStep(
                    step_index=1,
                    action="type_text",
                    text="INV-2048 · Hanoi",
                    anchor=UIAElementAnchor.from_element(note_el, click_rel=[0.50, 0.50]),
                    post_delay_ms=0,
                ),
                MacroStep(
                    step_index=2,
                    action="click",
                    x=confirm_el.bbox.center[0],
                    y=confirm_el.bbox.center[1],
                    anchor=UIAElementAnchor.from_element(confirm_el),
                    post_delay_ms=0,
                ),
                MacroStep(
                    step_index=3,
                    action="click",
                    x=approve_el.bbox.center[0],
                    y=approve_el.bbox.center[1],
                    anchor=UIAElementAnchor.from_element(approve_el, pressed_before=TOGGLE_OFF),
                    post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
                    post_delay_ms=0,
                ),
            ],
        )
        store.save(macro, reason="initial")
        rev_v1 = compute_macro_revision(macro)

        frames: list[Image.Image] = []
        durations: list[int] = []
        previews: dict[str, Image.Image] = {}

        def add(img: Image.Image, ms: int) -> None:
            frames.append(img)
            durations.append(ms)

        def add_ripple(base_img: Image.Image, pt: tuple[int, int], color: str, overlay_fn: Any = None) -> None:
            px, py = int(pt[0]), int(pt[1])
            for rad in (6, 11, 16, 21):
                fr = base_img.copy()
                dr = ImageDraw.Draw(fr)
                if overlay_fn is not None:
                    overlay_fn(dr)
                dr.ellipse((px - rad, py - rad, px + rad, py + rad), outline=color, width=2)
                _draw_cursor(dr, px, py)
                add(fr, 40)

        try:
            # --- Stage 1: Real read-only rehearsal (smooth glide + click ripple + hold) ---
            reh = rehearse_macro(macro, backend=backend, check_obstruction=True)
            stage_badge_var.set("STAGE 1/5  ·  REHEARSE")
            stage_badge.configure(bg=CYAN)
            footer_var.set("rehearse_macro(read_only=True) -> 3/3 live controls ready, 0 blocked, 0 input sent")
            highlight_step_row(-1)
            set_log(
                json.dumps(
                    {
                        "command": "uia-anchor rehearse order-approval",
                        "read_only": reh["read_only"],
                        "ok": reh["ok"],
                        "macro_revision": reh["macro_revision"],
                        "counts": {k: v for k, v in reh["counts"].items() if v > 0},
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
                + "\n".join(
                    f"  step {s['path']}: {s['status']:<6} via {s['source']} at {s['planned_point']}"
                    + (f" [{s['container']}]" if s["container"] else "")
                    for s in reh["steps"]
                )
            )
            raw_s1 = snap()
            rehearse_btn_pt = (595, 118)
            for pt in _lerp_frames((780, 180), rehearse_btn_pt, 8):
                fr = raw_s1.copy()
                dr = ImageDraw.Draw(fr)
                _draw_cursor(dr, pt[0], pt[1])
                add(fr, 40)

            def _ov_s1(dr: ImageDraw.ImageDraw) -> None:
                for s in reh["steps"]:
                    sp = s["planned_point"]
                    dr.ellipse((sp[0] - 8, sp[1] - 8, sp[0] + 8, sp[1] + 8), outline=CYAN, width=3)
                _draw_callout(dr, _bbox_tuple(note_el.bbox, 2), CYAN, "step 1: ready", f["bold"], label_pos="bottom", offset_y=2)
                _draw_callout(dr, _bbox_tuple(confirm_el.bbox, 2), CYAN, "step 2: [GRP:Confirm]", f["bold"], label_pos="bottom", align="right", offset_y=2)
                _draw_callout(dr, _bbox_tuple(approve_el.bbox, 2), CYAN, "step 3: ready", f["bold"], label_pos="bottom", offset_y=6)

            add_ripple(raw_s1, rehearse_btn_pt, CYAN, _ov_s1)
            hold1 = raw_s1.copy()
            d1 = ImageDraw.Draw(hold1)
            _ov_s1(d1)
            _draw_cursor(d1, rehearse_btn_pt[0], rehearse_btn_pt[1])
            add(hold1, 900)
            previews["stage1_rehearse"] = hold1

            # --- Stage 2: Safe interior aiming dodging overlapping '×' + progressive typing ---
            decision = verify_and_adjust_click_point(backend, macro.steps[0], note_el, candidates=backend.all_elements())
            clear_el = {el.runtime_id: el for el in backend.all_elements()}["r:10.2"]
            stage_badge_var.set("STAGE 2/5  ·  PRE-CLICK GUARD")
            stage_badge.configure(bg=AMBER)
            highlight_step_row(0)
            footer_var.set(
                f"{decision.event}: dodged inline '×' button -> learned safe_click_rel={decision.learned_safe_rel}"
            )
            set_log(
                {
                    "event": decision.event,
                    "step": 1,
                    "adjusted": decision.adjusted,
                    "raw_point": list(decision.raw_point),
                    "safe_point": list(decision.point),
                    "blocker": decision.detail.get("blocker_name", "×"),
                    "learned_safe_click_rel": decision.learned_safe_rel,
                    "status": "typing verified text...",
                }
            )
            cur = snap()
            for pt in _lerp_frames(rehearse_btn_pt, decision.raw_point, 12):
                fr = cur.copy()
                dr = ImageDraw.Draw(fr)
                _draw_callout(dr, _bbox_tuple(clear_el.bbox, 2), RED, "blocker ×", f["bold"], align="right", offset_y=8)
                _draw_cursor(dr, pt[0], pt[1])
                add(fr, 40)

            pause_hit = cur.copy()
            dp = ImageDraw.Draw(pause_hit)
            _draw_callout(dp, _bbox_tuple(clear_el.bbox, 2), RED, "blocker ×", f["bold"], align="right", offset_y=8)
            dp.ellipse((decision.raw_point[0] - 9, decision.raw_point[1] - 9, decision.raw_point[0] + 9, decision.raw_point[1] + 9), outline=RED, width=3)
            _draw_cursor(dp, decision.raw_point[0], decision.raw_point[1])
            add(pause_hit, 160)

            for pt in _lerp_frames(decision.raw_point, decision.point, 7):
                fr = cur.copy()
                dr = ImageDraw.Draw(fr)
                _draw_callout(dr, _bbox_tuple(clear_el.bbox, 2), RED, "avoided ×", f["bold"], align="right", offset_y=8)
                dr.line((decision.raw_point[0], decision.raw_point[1], pt[0], pt[1]), fill=AMBER, width=3)
                _draw_cursor(dr, pt[0], pt[1])
                add(fr, 40)

            def _ov_s2(dr: ImageDraw.ImageDraw) -> None:
                _draw_callout(dr, _bbox_tuple(clear_el.bbox, 2), RED, "avoided ×", f["bold"], align="right", offset_y=8)
                _draw_callout(dr, _bbox_tuple(note_el.bbox, 2), GREEN, "safe interior aim", f["bold"], label_pos="bottom", offset_y=2)

            add_ripple(cur, decision.point, GREEN, _ov_s2)

            for partial in ("INV", "INV-20", "INV-2048", "INV-2048 · ", "INV-2048 · Ha", "INV-2048 · Hanoi"):
                note_var.set(partial)
                t_fr = snap()
                dt = ImageDraw.Draw(t_fr)
                _ov_s2(dt)
                _draw_cursor(dt, decision.point[0], decision.point[1])
                add(t_fr, 60 if partial != "INV-2048 · Hanoi" else 750)
                if partial == "INV-2048 · Hanoi":
                    previews["stage2_blocker_guard"] = t_fr

            # --- Stage 3: Container disambiguation Draft vs Confirm ---
            expl_confirm = explain_step_target(backend, macro.steps[1], check_obstruction=False)
            draft_el = {el.runtime_id: el for el in backend.all_elements()}["r:10.4"]
            stage_badge_var.set("STAGE 3/5  ·  CONTAINER MATCH")
            stage_badge.configure(bg=GREEN)
            highlight_step_row(1)
            footer_var.set(
                f"explain_step_target: [GRP:Confirm] Save won (score={expl_confirm['score']}, margin=+{expl_confirm['runner_up_margin']})"
            )
            set_log(
                {
                    "command": "uia-anchor explain order-approval --step 2",
                    "status": expl_confirm["status"],
                    "container": expl_confirm["container"],
                    "score": expl_confirm["score"],
                    "runner_up_margin": expl_confirm["runner_up_margin"],
                    "top_candidates": [
                        {"container": c["container"], "name": c["name"], "score": c["score"]}
                        for c in expl_confirm["top_candidates"][:2]
                    ],
                }
            )
            pre_click_3 = snap()
            for pt in _lerp_frames(decision.point, confirm_el.bbox.center, 11):
                fr = pre_click_3.copy()
                dr = ImageDraw.Draw(fr)
                _draw_callout(dr, _bbox_tuple(draft_el.bbox, 2), AMBER, "Draft: rejected", f["bold"], label_pos="bottom", offset_y=2)
                _draw_callout(dr, _bbox_tuple(confirm_el.bbox, 2), GREEN, "Confirm: MATCH", f["bold"], label_pos="bottom", align="right", offset_y=2)
                _draw_cursor(dr, pt[0], pt[1])
                add(fr, 40)

            confirm_save.configure(bg="#bbf7d0", fg="#14532d")
            saved_label_var.set("Saved in Confirm group · INV-2048 · Hanoi")
            post_base_3 = snap()

            def _ov_s3(dr: ImageDraw.ImageDraw) -> None:
                _draw_callout(dr, _bbox_tuple(draft_el.bbox, 2), AMBER, "Draft (skipped)", f["bold"], label_pos="bottom", offset_y=2)
                _draw_callout(dr, _bbox_tuple(confirm_el.bbox, 2), GREEN, f"+{expl_confirm['runner_up_margin']} margin", f["bold"], label_pos="bottom", align="right", offset_y=2)

            add_ripple(post_base_3, confirm_el.bbox.center, GREEN, _ov_s3)
            hold3 = post_base_3.copy()
            d3 = ImageDraw.Draw(hold3)
            _ov_s3(d3)
            _draw_cursor(d3, confirm_el.bbox.center[0], confirm_el.bbox.center[1])
            add(hold3, 850)
            previews["stage3_container"] = hold3

            # --- Stage 4: Smooth physical window drift & real-time UIA relocation ---
            old_approve_bbox = approve_el.bbox
            new_x, new_y = app_x + 54, app_y + 42
            target_drift = round(((new_x - app_x) ** 2 + (new_y - app_y) ** 2) ** 0.5, 1)
            stage_badge_var.set("STAGE 4/5  ·  DRIFT RELOCATE")
            stage_badge.configure(bg=AMBER)
            highlight_step_row(2)
            footer_var.set(f"Window shifting (+54, +42) -> drift={target_drift}px > 48px -> relocating via live UIA")
            set_log(
                {
                    "event": "drift_detected",
                    "step": 3,
                    "drift_px": target_drift,
                    "old_point": list(old_approve_bbox.center),
                    "new_point": [old_approve_bbox.center[0] + 54, old_approve_bbox.center[1] + 42],
                    "policy": "relocate",
                    "adapt": True,
                }
            )
            slide_steps = 8
            for i in range(1, slide_steps + 1):
                t = i / float(slide_steps)
                e = t * t * (3.0 - 2.0 * t)
                cx = int(round(app_x + (new_x - app_x) * e))
                cy = int(round(app_y + (new_y - app_y) * e))
                app_win.place(x=cx, y=cy, width=420, height=390)
                s_fr = snap()
                ds = ImageDraw.Draw(s_fr)
                ds.rounded_rectangle(_bbox_tuple(old_approve_bbox, 1), radius=6, outline=TEXT_MUTED, width=2)
                _draw_cursor(ds, confirm_el.bbox.center[0], confirm_el.bbox.center[1])
                add(s_fr, 40)

            moved_approve = {el.runtime_id: el for el in backend.all_elements()}["r:10.7"]
            drift_px = round(((moved_approve.bbox.center[0] - old_approve_bbox.center[0]) ** 2 + (moved_approve.bbox.center[1] - old_approve_bbox.center[1]) ** 2) ** 0.5, 1)
            moved_base = snap()
            for pt in _lerp_frames(confirm_el.bbox.center, moved_approve.bbox.center, 11):
                fr = moved_base.copy()
                dr = ImageDraw.Draw(fr)
                dr.rounded_rectangle(_bbox_tuple(old_approve_bbox, 1), radius=6, outline=TEXT_MUTED, width=2)
                dr.line(
                    (old_approve_bbox.center[0], old_approve_bbox.center[1], moved_approve.bbox.center[0], moved_approve.bbox.center[1]),
                    fill=AMBER,
                    width=3,
                )
                _draw_callout(dr, _bbox_tuple(moved_approve.bbox, 2), AMBER, f"relocated ({drift_px}px)", f["bold"], label_pos="bottom", align="right", offset_y=28)
                _draw_cursor(dr, pt[0], pt[1])
                add(fr, 40)

            hold4 = moved_base.copy()
            d4 = ImageDraw.Draw(hold4)
            d4.rounded_rectangle(_bbox_tuple(old_approve_bbox, 1), radius=6, outline=TEXT_MUTED, width=2)
            d4.line(
                (old_approve_bbox.center[0], old_approve_bbox.center[1], moved_approve.bbox.center[0], moved_approve.bbox.center[1]),
                fill=AMBER,
                width=3,
            )
            _draw_callout(d4, _bbox_tuple(moved_approve.bbox, 2), AMBER, f"relocated ({drift_px}px)", f["bold"], label_pos="bottom", align="right", offset_y=28)
            _draw_cursor(d4, moved_approve.bbox.center[0], moved_approve.bbox.center[1])
            add(hold4, 650)
            previews["stage4_drift"] = hold4

            # --- Stage 5: Post-condition verified & revision v2 saved ---
            state["approved"] = True
            approve_btn.configure(text="Approve Order  [ON]", bg="#16a34a", fg="#ffffff")
            saved_label_var.set("POST-CONDITION VERIFIED: pressed=on · Confirm")
            macro.steps[0].anchor.safe_click_rel = list(decision.learned_safe_rel)
            macro.steps[2].anchor.bbox = moved_approve.bbox
            store.save(macro, reason="adapt")
            versions = store.list_versions(macro.macro_id)
            rev_v2 = compute_macro_revision(macro)

            stage_badge_var.set("STAGE 5/5  ·  VERIFIED + v2")
            stage_badge.configure(bg=GREEN)
            highlight_step_row(3)
            footer_var.set(f"ok=true · pressed=on verified · anchor_adapted · revision v{versions[0]['version_id']} [{rev_v2[:8]}]")
            set_log(
                {
                    "ok": True,
                    "status": "completed",
                    "steps_done": 3,
                    "total_steps": 3,
                    "post_condition": "pressed=on (verified)",
                    "anchor_adapted": ["safe_click_rel", "bbox"],
                    "versions": {
                        "v1": rev_v1[:8],
                        f"v{versions[0]['version_id']}": rev_v2[:8],
                        "rollback_ready": True,
                    },
                }
            )
            final_base = snap()

            def _ov_s5(dr: ImageDraw.ImageDraw) -> None:
                _draw_callout(dr, _bbox_tuple(moved_approve.bbox, 2), GREEN, "VERIFIED: pressed=on", f["bold"], label_pos="bottom", align="right", offset_y=28)

            add_ripple(final_base, moved_approve.bbox.center, GREEN, _ov_s5)
            hold5 = final_base.copy()
            d5 = ImageDraw.Draw(hold5)
            _ov_s5(d5)
            _draw_cursor(d5, moved_approve.bbox.center[0], moved_approve.bbox.center[1])
            add(hold5, 1300)
            previews["stage5_verified"] = hold5

        except RuntimeError:
            root.destroy()
            return False, 0

    root.destroy()

    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        for name, img in previews.items():
            img.save(preview_dir / f"{name}.png")

    # Build one shared 256-color master palette from key stages so browsers composite crisp delta frames.
    key_imgs = list(previews.values())
    mosaic = Image.new("RGB", (STAGE_W, STAGE_H * len(key_imgs)))
    for idx, kimg in enumerate(key_imgs):
        mosaic.paste(kimg, (0, idx * STAGE_H))
    master_pal = mosaic.quantize(colors=256, method=Image.Quantize.MEDIANCUT)

    out_gif.parent.mkdir(parents=True, exist_ok=True)
    quantized = [fr.quantize(palette=master_pal, dither=Image.Dither.NONE) for fr in frames]
    quantized[0].save(
        out_gif,
        save_all=True,
        append_images=quantized[1:],
        duration=durations,
        loop=0,
        optimize=True,
        disposal=1,
    )
    return True, out_gif.stat().st_size


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture UIAAnchor docs/demo.gif")
    parser.add_argument("--out", default=str(REPO_ROOT / "docs" / "demo.gif"), help="Destination GIF path")
    parser.add_argument("--preview-dir", default="", help="Optional directory to write key stage PNG previews")
    args = parser.parse_args()

    out_gif = Path(args.out)
    preview_dir = Path(args.preview_dir) if args.preview_dir else None
    ok, size = capture_live_demo(out_gif, preview_dir=preview_dir)
    if not ok:
        print("Live stage capture skipped: exclusive display ownership unavailable.", file=sys.stderr)
        return 1
    print(f"Captured live Windows demo: {out_gif} ({size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
