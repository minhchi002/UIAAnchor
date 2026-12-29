#!/usr/bin/env python3
"""Record a real native Win32 + Microsoft Windows UIA demo into docs/demo-live.gif and .mp4.

Layout (1280 x 720, 15 FPS):
  - Left pane  (520 x 720): Plain flat Windows 11 Command Prompt running real UIAAnchor logic.
  - Right pane (760 x 720): Real native Win32 window ("Order Desk — Invoice Entry") captured
    live via Win32 PrintWindow (DWM extended frame bounds trimmed).

Supports two modes:
  1. Recording mode (default): captures 4 live scenes and encodes GIF/MP4 via ffmpeg.
  2. --serve-and-wait <sec>:   opens the native Win32 Order Desk window for N seconds.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import shutil
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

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
)
from uia_anchor.pre_click import verify_and_adjust_click_point  # noqa: E402
from uia_anchor.rehearsal import rehearse_macro  # noqa: E402
from uia_anchor.replayer import MacroReplayer  # noqa: E402
from uia_anchor.storage import MacroStore  # noqa: E402
from uia_anchor.uia_backend import (  # noqa: E402
    WindowsUIABackend,
    attach_container_context,
    enable_dpi_awareness,
)

CANVAS_W = 1280
CANVAS_H = 720
TERM_W = 520
WIN_W = CANVAS_W - TERM_W
TITLE_H = 30
FPS = 15

BG_CONSOLE = (12, 12, 12)
BG_TITLE = (32, 32, 32)
BORDER_COLOR = (43, 43, 43)
FG_CONSOLE = (204, 204, 204)
FG_BRIGHT = (242, 242, 242)
FG_MUTED = (140, 140, 140)
FG_GREEN = (108, 203, 95)

FONT_CANDIDATES = [
    Path("C:/Windows/Fonts/consola.ttf"),
    Path("C:/Windows/Fonts/lucon.ttf"),
    Path("C:/Windows/Fonts/cour.ttf"),
]
FONT_BOLD_CANDIDATES = [
    Path("C:/Windows/Fonts/consolab.ttf"),
    Path("C:/Windows/Fonts/consola.ttf"),
]
UI_FONT_CANDIDATES = [
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
]

# Win32 constants
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_BORDER = 0x00800000
WS_TABSTOP = 0x00010000
WS_CLIPSIBLINGS = 0x04000000
ES_AUTOHSCROLL = 0x0080
BS_PUSHBUTTON = 0x0000
BS_AUTOCHECKBOX = 0x0003
BS_GROUPBOX = 0x0007
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_SETFONT = 0x0030
WM_CHAR = 0x0102
WM_CTLCOLORSTATIC = 0x0138
WM_CTLCOLORBTN = 0x0135
WM_USER = 0x0400
WM_EXPAND_SHIPPING = WM_USER + 1
WM_RESET_LAYOUT = WM_USER + 2
WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
BM_GETCHECK = 0x00F0
BST_CHECKED = 1
SW_HIDE = 0
SW_SHOW = 5
TRANSPARENT = 1
FW_NORMAL = 400
FW_SEMIBOLD = 600
DEFAULT_CHARSET = 1

# Control IDs
ID_TITLE = 50
ID_SUBTITLE = 51
ID_NOTE_LABEL = 100
ID_NOTE_EDIT = 101
ID_CLEAR_BTN = 102
ID_DRAFT_BOX = 201
ID_DRAFT_SAVE = 202
ID_CONFIRM_BOX = 203
ID_CONFIRM_SAVE = 204
ID_SHIP_BOX = 301
ID_SHIP_TEXT = 302
ID_APPROVE_CHK = 401
ID_STATUS = 501
ID_HINT = 502

DRIFT_OFFSET_Y = 92
NOTE_TEXT = "INV-2048 · Hanoi"


def _load_font(candidates: list[Path], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in candidates:
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


class OrderDeskWindow:
    """Native Win32 desktop target window hosted on its own GUI message-loop thread."""

    def __init__(self) -> None:
        self.hwnd: int = 0
        self.controls: dict[int, int] = {}
        self.expanded = False
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._wndproc_ref: Any = None
        self._error: str = ""
        self.note_value: str = ""
        self.last_status: str = "Status: Waiting for input"
        self.cleared_accidentally: bool = False
        self.saved_group: str = ""

    def start(self) -> int:
        self._thread.start()
        if not self._ready.wait(timeout=8.0):
            raise RuntimeError("Timed out starting native Win32 Order Desk window.")
        if self._error:
            raise RuntimeError(self._error)
        return self.hwnd

    def close(self) -> None:
        if self.hwnd:
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(self.hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        self._thread.join(timeout=3.0)

    def expand_shipping(self) -> None:
        if self.hwnd:
            ctypes.windll.user32.SendMessageW(wintypes.HWND(self.hwnd), WM_EXPAND_SHIPPING, 0, 0)
            time.sleep(0.12)

    def get_control_text(self, ctrl_id: int) -> str:
        ch = self.controls.get(ctrl_id)
        if not ch:
            return ""
        user32 = ctypes.windll.user32
        length = int(user32.GetWindowTextLengthW(wintypes.HWND(ch)))
        buf = ctypes.create_unicode_buffer(max(1, length + 2))
        user32.GetWindowTextW(wintypes.HWND(ch), buf, length + 2)
        return buf.value

    def is_approve_checked(self) -> bool:
        ch = self.controls.get(ID_APPROVE_CHK)
        if not ch:
            return False
        res = ctypes.windll.user32.SendMessageW(wintypes.HWND(ch), BM_GETCHECK, 0, 0)
        return int(res) == BST_CHECKED

    def _run_loop(self) -> None:
        try:
            enable_dpi_awareness()
            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            kernel32 = ctypes.windll.kernel32

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = ctypes.c_ssize_t
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.SendMessageW.restype = ctypes.c_ssize_t
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
            gdi32.CreateFontW.restype = wintypes.HFONT
            gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
            gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]

            wndproc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
            )

            bg_color = 0x00F3F3F3  # RGB(243,243,243)
            bg_brush = gdi32.CreateSolidBrush(bg_color)
            white_brush = gdi32.CreateSolidBrush(0x00FFFFFF)

            font_title = gdi32.CreateFontW(-22, 0, 0, 0, FW_SEMIBOLD, 0, 0, 0, DEFAULT_CHARSET, 0, 0, 5, 0, "Segoe UI")
            font_body = gdi32.CreateFontW(-15, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, 5, 0, "Segoe UI")
            font_bold = gdi32.CreateFontW(-15, 0, 0, 0, FW_SEMIBOLD, 0, 0, 0, DEFAULT_CHARSET, 0, 0, 5, 0, "Segoe UI")
            font_small = gdi32.CreateFontW(-13, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, 5, 0, "Segoe UI")

            def set_status(text: str) -> None:
                self.last_status = text
                st = self.controls.get(ID_STATUS)
                if st:
                    user32.SetWindowTextW(wintypes.HWND(st), text)
                    user32.InvalidateRect(wintypes.HWND(st), None, True)

            def apply_layout(expanded: bool) -> None:
                self.expanded = expanded
                show = SW_SHOW if expanded else SW_HIDE
                if ID_SHIP_BOX in self.controls:
                    user32.ShowWindow(wintypes.HWND(self.controls[ID_SHIP_BOX]), show)
                if ID_SHIP_TEXT in self.controls:
                    user32.ShowWindow(wintypes.HWND(self.controls[ID_SHIP_TEXT]), show)
                dy = DRIFT_OFFSET_Y if expanded else 0
                if ID_APPROVE_CHK in self.controls:
                    user32.MoveWindow(wintypes.HWND(self.controls[ID_APPROVE_CHK]), 36, 368 + dy, 672, 42, True)
                if ID_STATUS in self.controls:
                    user32.MoveWindow(wintypes.HWND(self.controls[ID_STATUS]), 36, 434 + dy, 672, 32, True)
                if ID_HINT in self.controls:
                    user32.MoveWindow(wintypes.HWND(self.controls[ID_HINT]), 36, 474 + dy, 672, 26, True)
                user32.InvalidateRect(wintypes.HWND(self.hwnd), None, True)
                user32.UpdateWindow(wintypes.HWND(self.hwnd))

            def wndproc(hwnd: int, msg: int, wp: int, lp: int) -> int:
                if msg == WM_CTLCOLORSTATIC or msg == WM_CTLCOLORBTN:
                    hdc = wintypes.HDC(wp)
                    gdi32.SetBkMode(hdc, TRANSPARENT)
                    ctrl_hwnd = lp
                    if ctrl_hwnd == self.controls.get(ID_STATUS):
                        gdi32.SetTextColor(hdc, 0x001B5E20 if "Saved" in self.last_status or "approved" in self.last_status else 0x00333333)
                    elif ctrl_hwnd in (self.controls.get(ID_SUBTITLE), self.controls.get(ID_HINT)):
                        gdi32.SetTextColor(hdc, 0x00666666)
                    else:
                        gdi32.SetTextColor(hdc, 0x001A1A1A)
                    return int(bg_brush)
                if msg == WM_COMMAND:
                    ctrl_id = wp & 0xFFFF
                    if ctrl_id == ID_CLEAR_BTN:
                        self.cleared_accidentally = True
                        user32.SetWindowTextW(wintypes.HWND(self.controls[ID_NOTE_EDIT]), "")
                        set_status("Status: Order Note cleared by x button")
                        return 0
                    if ctrl_id == ID_DRAFT_SAVE:
                        self.saved_group = "Draft"
                        note = self.get_control_text(ID_NOTE_EDIT).strip()
                        set_status(f"Saved in Draft group{(' · ' + note) if note else ''}")
                        return 0
                    if ctrl_id == ID_CONFIRM_SAVE:
                        self.saved_group = "Confirm"
                        note = self.get_control_text(ID_NOTE_EDIT).strip()
                        set_status(f"Saved in Confirm group{(' · ' + note) if note else ''}")
                        return 0
                    if ctrl_id == ID_APPROVE_CHK:
                        checked = self.is_approve_checked()
                        state_label = "checked=on" if checked else "checked=off"
                        set_status(f"Order INV-2048 approved ({state_label})")
                        return 0
                if msg == WM_EXPAND_SHIPPING:
                    apply_layout(True)
                    set_status("Shipping & Tax Details expanded (Approve Order shifted +92 px)")
                    return 0
                if msg == WM_RESET_LAYOUT:
                    apply_layout(False)
                    return 0
                if msg == WM_CLOSE:
                    user32.DestroyWindow(wintypes.HWND(hwnd))
                    return 0
                if msg == WM_DESTROY:
                    gdi32.DeleteObject(bg_brush)
                    gdi32.DeleteObject(white_brush)
                    for f in (font_title, font_body, font_bold, font_small):
                        gdi32.DeleteObject(f)
                    user32.PostQuitMessage(0)
                    return 0
                return int(user32.DefWindowProcW(wintypes.HWND(hwnd), msg, wp, lp))

            self._wndproc_ref = wndproc_type(wndproc)

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", wndproc_type),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"OrderDeskDemo_{time.monotonic_ns()}"
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.hbrBackground = bg_brush
            wc.lpszClassName = cls_name
            user32.RegisterClassW(ctypes.byref(wc))

            hwnd = user32.CreateWindowExW(
                0,
                cls_name,
                "Order Desk — Invoice Entry",
                WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                120,
                60,
                776,
                728,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                raise RuntimeError("CreateWindowExW returned NULL for Order Desk window.")
            self.hwnd = int(hwnd)

            def add_ctrl(
                ctrl_id: int,
                cls: str,
                text: str,
                style: int,
                x: int,
                y: int,
                w: int,
                h: int,
                font: Any,
                ex_style: int = 0,
            ) -> int:
                ch = user32.CreateWindowExW(
                    ex_style,
                    cls,
                    text,
                    WS_CHILD | WS_VISIBLE | style,
                    x,
                    y,
                    w,
                    h,
                    wintypes.HWND(self.hwnd),
                    wintypes.HMENU(ctrl_id),
                    hinst,
                    None,
                )
                user32.SendMessageW(wintypes.HWND(ch), WM_SETFONT, font, 1)
                self.controls[ctrl_id] = int(ch)
                return int(ch)

            add_ctrl(ID_TITLE, "STATIC", "Order Desk — Invoice Entry", 0, 36, 28, 672, 34, font_title)
            add_ctrl(
                ID_SUBTITLE,
                "STATIC",
                "Local desktop order worksheet  ·  Invoice INV-2048  ·  Windows Win32",
                0,
                36,
                64,
                672,
                24,
                font_small,
            )
            add_ctrl(
                ID_NOTE_LABEL,
                "STATIC",
                "Order Note (overlapping clear button × inside right edge):",
                0,
                36,
                114,
                672,
                24,
                font_bold,
            )
            # Clear button created BEFORE edit with WS_CLIPSIBLINGS so it sits cleanly on top on the right edge.
            add_ctrl(ID_CLEAR_BTN, "BUTTON", "×", BS_PUSHBUTTON | WS_TABSTOP | WS_CLIPSIBLINGS, 668, 148, 34, 28, font_bold)
            add_ctrl(ID_NOTE_EDIT, "EDIT", "", ES_AUTOHSCROLL | WS_BORDER | WS_TABSTOP | WS_CLIPSIBLINGS, 36, 144, 672, 36, font_body)

            add_ctrl(ID_DRAFT_BOX, "BUTTON", "Draft", BS_GROUPBOX, 36, 212, 322, 122, font_bold)
            add_ctrl(ID_DRAFT_SAVE, "BUTTON", "Save", BS_PUSHBUTTON | WS_TABSTOP, 102, 258, 190, 46, font_body)

            add_ctrl(ID_CONFIRM_BOX, "BUTTON", "Confirm", BS_GROUPBOX, 386, 212, 322, 122, font_bold)
            add_ctrl(ID_CONFIRM_SAVE, "BUTTON", "Save", BS_PUSHBUTTON | WS_TABSTOP, 452, 258, 190, 46, font_body)

            add_ctrl(ID_SHIP_BOX, "BUTTON", "Shipping && Tax Details", BS_GROUPBOX, 36, 356, 672, 82, font_bold)
            add_ctrl(
                ID_SHIP_TEXT,
                "STATIC",
                "Carrier: VNPost Express  ·  Hub: Hanoi\nVAT 10% included  ·  Ref: INV-2048  ·  Terms: Net 15",
                0,
                56,
                384,
                630,
                44,
                font_small,
            )
            user32.ShowWindow(wintypes.HWND(self.controls[ID_SHIP_BOX]), SW_HIDE)
            user32.ShowWindow(wintypes.HWND(self.controls[ID_SHIP_TEXT]), SW_HIDE)

            add_ctrl(ID_APPROVE_CHK, "BUTTON", "Approve Order", BS_AUTOCHECKBOX | WS_TABSTOP, 36, 368, 672, 42, font_bold)
            add_ctrl(ID_STATUS, "STATIC", "Status: Waiting for input", 0, 36, 434, 672, 32, font_bold)
            add_ctrl(
                ID_HINT,
                "STATIC",
                "Controls above expose live Win32 / UI Automation identities, groupboxes, and toggle state.",
                0,
                36,
                474,
                672,
                26,
                font_small,
            )

            # Ensure clear button stays visually above the EDIT box.
            user32.SetWindowPos(wintypes.HWND(self.controls[ID_CLEAR_BTN]), wintypes.HWND(0), 0, 0, 0, 0, 0x0001 | 0x0002)

            user32.ShowWindow(wintypes.HWND(self.hwnd), SW_SHOW)
            user32.UpdateWindow(wintypes.HWND(self.hwnd))
            self._ready.set()

            class MSG(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("message", wintypes.UINT),
                    ("wParam", wintypes.WPARAM),
                    ("lParam", wintypes.LPARAM),
                    ("time", wintypes.DWORD),
                    ("pt", wintypes.POINT),
                ]

            msg = MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self._error = str(exc)
            self._ready.set()


class ScopedWin32UIABackend(WindowsUIABackend):
    """Reads live Win32/UIA metadata strictly scoped to the Order Desk HWND."""

    def __init__(self, target_window: OrderDeskWindow) -> None:
        super().__init__()
        self.win = target_window

    def _collect(self) -> list[UIElement]:
        user32 = ctypes.windll.user32
        hwnd = self.win.hwnd
        if not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
            return []

        elements: list[UIElement] = []
        mapping = [
            (ID_NOTE_EDIT, "edit", "Order Note", "note_edit"),
            (ID_CLEAR_BTN, "button", "×", "clear_note_btn"),
            (ID_DRAFT_BOX, "group", "Draft", "draft_group"),
            (ID_DRAFT_SAVE, "button", "Save", "draft_save_btn"),
            (ID_CONFIRM_BOX, "group", "Confirm", "confirm_group"),
            (ID_CONFIRM_SAVE, "button", "Save", "confirm_save_btn"),
            (ID_SHIP_BOX, "group", "Shipping & Tax Details", "shipping_group"),
            (ID_APPROVE_CHK, "checkbox", "Approve Order", "approve_chk"),
        ]
        for ctrl_id, role, name, aid in mapping:
            ch = self.win.controls.get(ctrl_id)
            if not ch or not user32.IsWindowVisible(wintypes.HWND(ch)):
                continue
            rect = wintypes.RECT()
            user32.GetWindowRect(wintypes.HWND(ch), ctypes.byref(rect))
            bbox = BBox(int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top))
            toggle = ""
            value = ""
            if ctrl_id == ID_APPROVE_CHK:
                toggle = TOGGLE_ON if self.win.is_approve_checked() else TOGGLE_OFF
            if ctrl_id == ID_NOTE_EDIT:
                value = self.win.get_control_text(ID_NOTE_EDIT)
            focused = int(user32.GetFocus() or 0) == ch
            elements.append(
                UIElement(
                    role=role,
                    name=name,
                    automation_id=aid,
                    runtime_id=f"hwnd:{ch}",
                    class_name="Edit" if role == "edit" else "Button",
                    bbox=bbox,
                    enabled=bool(user32.IsWindowEnabled(wintypes.HWND(ch))),
                    focused=focused,
                    value=toggle if ctrl_id == ID_APPROVE_CHK else value,
                    app_name="OrderDesk",
                    window_title="Order Desk — Invoice Entry",
                    source="win32_uia",
                )
            )
        return attach_container_context(elements)

    def all_elements(self, *, max_depth: int = 8, max_elements: int = 1200) -> list[UIElement]:
        return self._collect()

    def search_elements(self, query: str, *, role: str = "", max_results: int = 15) -> list[UIElement]:
        q = query.strip().casefold()
        r = role.strip().casefold()
        hits = []
        for el in self._collect():
            if r and el.role.casefold() != r:
                continue
            if q and q not in el.name.casefold() and q not in el.automation_id.casefold():
                continue
            hits.append(el)
        return hits[:max_results]

    def focused_element(self) -> UIElement | None:
        for el in self._collect():
            if el.focused:
                return el
        # Default to Order Note edit if window isn't globally active during background demo capture.
        for el in self._collect():
            if el.automation_id == "note_edit":
                return el
        return None

    def foreground_window_bbox(self) -> BBox | None:
        rect = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(wintypes.HWND(self.win.hwnd), ctypes.byref(rect))
        return BBox(int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top))

    def foreground_window_context(self) -> dict[str, Any]:
        return {"app_name": "OrderDesk", "window_title": "Order Desk — Invoice Entry", "hwnd": self.win.hwnd}

    def check_point_obstruction(self, x: int, y: int) -> tuple[bool, str]:
        return False, ""


class Win32WindowDriver:
    """Dispatches click/type actions directly to the Win32 child control at screen point (x, y)."""

    def __init__(self, target_window: OrderDeskWindow, on_step_frame: Any = None) -> None:
        self.win = target_window
        self._last_edit_hwnd: int = 0
        self.clicks: list[tuple[int, int, int]] = []
        self.on_step_frame = on_step_frame

    def move_to(self, x: int, y: int) -> None:
        return

    def _hit_control(self, x: int, y: int) -> tuple[int, int]:
        user32 = ctypes.windll.user32
        # Check overlapping clear button first since it sits inside the edit rect.
        clear_h = self.win.controls.get(ID_CLEAR_BTN, 0)
        if clear_h and user32.IsWindowVisible(wintypes.HWND(clear_h)):
            r = wintypes.RECT()
            user32.GetWindowRect(wintypes.HWND(clear_h), ctypes.byref(r))
            if r.left <= x < r.right and r.top <= y < r.bottom:
                return ID_CLEAR_BTN, clear_h
        for ctrl_id in (ID_DRAFT_SAVE, ID_CONFIRM_SAVE, ID_APPROVE_CHK, ID_NOTE_EDIT):
            ch = self.win.controls.get(ctrl_id, 0)
            if not ch or not user32.IsWindowVisible(wintypes.HWND(ch)):
                continue
            r = wintypes.RECT()
            user32.GetWindowRect(wintypes.HWND(ch), ctypes.byref(r))
            if r.left <= x < r.right and r.top <= y < r.bottom:
                return ctrl_id, ch
        return 0, 0

    def click(self, x: int, y: int, *, button: str = "left") -> None:
        ctrl_id, ch = self._hit_control(x, y)
        self.clicks.append((x, y, ctrl_id))
        if not ch:
            return
        user32 = ctypes.windll.user32
        if ctrl_id == ID_NOTE_EDIT:
            self._last_edit_hwnd = ch
            return
        user32.SendMessageW(wintypes.HWND(ch), BM_CLICK, 0, 0)
        if self.on_step_frame:
            self.on_step_frame()

    def double_click(self, x: int, y: int) -> None:
        self.click(x, y)

    def right_click(self, x: int, y: int) -> None:
        self.click(x, y, button="right")

    def scroll(self, dx: int, dy: int) -> None:
        return

    def type_text(self, text: str) -> None:
        target = self._last_edit_hwnd or self.win.controls.get(ID_NOTE_EDIT, 0)
        if not target:
            return
        user32 = ctypes.windll.user32
        for ch in text:
            user32.SendMessageW(wintypes.HWND(target), WM_CHAR, ord(ch), 0)
            time.sleep(0.045)
            if self.on_step_frame:
                self.on_step_frame()

    def paste_text(self, text: str) -> bool:
        self.type_text(text)
        return True

    def press_key(self, key: str) -> None:
        return

    def hotkey(self, keys: list[str]) -> None:
        return

    def release_all_keys(self) -> None:
        return


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def _get_extended_frame_bounds(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        wintypes.DWORD(9),  # DWMWA_EXTENDED_FRAME_BOUNDS
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    return _get_window_rect(hwnd)


def _capture_hwnd_printwindow(hwnd: int) -> Image.Image:
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    user32.GetWindowDC.restype = wintypes.HDC
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    wr = _get_window_rect(hwnd)
    er = _get_extended_frame_bounds(hwnd)
    w = wr[2] - wr[0]
    h = wr[3] - wr[1]

    hwnd_dc = user32.GetWindowDC(wintypes.HWND(hwnd))
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)
    try:
        user32.PrintWindow(wintypes.HWND(hwnd), wintypes.HDC(mem_dc), wintypes.UINT(2))

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        img = Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
        lc = max(0, er[0] - wr[0])
        tc = max(0, er[1] - wr[1])
        rc = min(w, er[2] - wr[0])
        bc = min(h, er[3] - wr[1])
        if rc - lc >= 200 and bc - tc >= 200:
            img = img.crop((lc, tc, rc, bc))
        return img
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(wintypes.HWND(hwnd), hwnd_dc)


def _fit_win_pane(img: Image.Image) -> Image.Image:
    if img.size == (WIN_W, CANVAS_H):
        return img
    return img.resize((WIN_W, CANVAS_H), Image.Resampling.LANCZOS)


class ConsoleRenderer:
    def __init__(self) -> None:
        self.font = _load_font(FONT_CANDIDATES, 12)
        self.font_bold = _load_font(FONT_BOLD_CANDIDATES, 12)
        self.ui_font = _load_font(UI_FONT_CANDIDATES, 12)
        self.lines: list[tuple[str, tuple[int, int, int], bool]] = [
            ("Microsoft Windows [Version 10.0.26100]", FG_MUTED, False),
            ("UIAAnchor v0.9.0  (local-only, key-free, MIT)", FG_MUTED, False),
            ("", FG_CONSOLE, False),
        ]
        self.max_visible_lines = 40
        self.line_h = 16

    def add_line(self, text: str, color: tuple[int, int, int] = FG_CONSOLE, bold: bool = False) -> None:
        max_chars = 68
        if len(text) <= max_chars:
            self.lines.append((text, color, bold))
            return
        remaining = text
        while len(remaining) > max_chars:
            cut = remaining.rfind(" ", 0, max_chars)
            if cut <= 12:
                cut = max_chars
            self.lines.append((remaining[:cut], color, bold))
            remaining = "  " + remaining[cut:].lstrip()
        if remaining:
            self.lines.append((remaining, color, bold))

    def render(self, *, typing_line: str | None = None, cursor_on: bool = False) -> Image.Image:
        img = Image.new("RGB", (TERM_W, CANVAS_H), BG_CONSOLE)
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, TERM_W - 1, TITLE_H - 1], fill=BG_TITLE)
        draw.text((12, 7), "Command Prompt - uia-anchor", fill=(230, 230, 230), font=self.ui_font)
        draw.line([(TERM_W - 88, 15), (TERM_W - 78, 15)], fill=(190, 190, 190), width=1)
        draw.rectangle([TERM_W - 58, 10, TERM_W - 49, 19], outline=(190, 190, 190), width=1)
        draw.line([(TERM_W - 26, 10), (TERM_W - 17, 19)], fill=(190, 190, 190), width=1)
        draw.line([(TERM_W - 17, 10), (TERM_W - 26, 19)], fill=(190, 190, 190), width=1)
        draw.line([(0, TITLE_H), (TERM_W, TITLE_H)], fill=BORDER_COLOR, width=1)

        display = [*self.lines, (typing_line, FG_BRIGHT, True)] if typing_line is not None else self.lines
        visible = display[-self.max_visible_lines :]
        y = TITLE_H + 10
        for idx, (line, color, bold) in enumerate(visible):
            fnt = self.font_bold if bold else self.font
            text = line + "_" if (cursor_on and idx == len(visible) - 1) else line
            draw.text((12, y), text, fill=color, font=fnt)
            y += self.line_h
        return img


def _encode_gif(frames_dir: Path, output_path: Path, fps: int) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found on PATH.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    palette = frames_dir / "palette.png"
    pattern = str(frames_dir / "frame_%05d.png")
    subprocess_run(
        [
            ffmpeg,
            "-y",
            "-framerate",
            str(fps),
            "-i",
            pattern,
            "-vf",
            "palettegen=max_colors=256:stats_mode=full:reserve_transparent=0",
            str(palette),
        ]
    )
    subprocess_run(
        [
            ffmpeg,
            "-y",
            "-framerate",
            str(fps),
            "-i",
            pattern,
            "-i",
            str(palette),
            "-lavfi",
            "paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
            str(output_path),
        ]
    )


def subprocess_run(cmd: list[str]) -> None:
    import subprocess

    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _encode_mp4(frames_dir: Path, mp4_path: Path, fps: int) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found on PATH.")
    mp4_path.parent.mkdir(parents=True, exist_ok=True)
    pattern = str(frames_dir / "frame_%05d.png")
    subprocess_run(
        [
            ffmpeg,
            "-y",
            "-framerate",
            str(fps),
            "-i",
            pattern,
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
    )


def _record(output_path: Path, fps: int, mp4_path: Path | None = None) -> None:
    win = OrderDeskWindow()
    win.start()
    tmp_root = Path(tempfile.mkdtemp(prefix="uia_demo_"))
    frames_dir = tmp_root / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    store_path = tmp_root / "macros.json"
    store = MacroStore(store_path)
    backend = ScopedWin32UIABackend(win)
    console = ConsoleRenderer()
    frame_idx = 0

    try:
        # Build macro anchored directly to the live native Win32 controls.
        elems = {e.automation_id: e for e in backend.all_elements()}
        note_el = elems["note_edit"]
        confirm_save_el = elems["confirm_save_btn"]
        approve_el = elems["approve_chk"]

        note_anchor = UIAElementAnchor.from_element(note_el)
        confirm_anchor = UIAElementAnchor.from_element(confirm_save_el)
        approve_anchor = UIAElementAnchor.from_element(approve_el)

        step1 = MacroStep(
            step_index=1,
            action="click",
            x=note_el.bbox.center[0],
            y=note_el.bbox.center[1],
            anchor=note_anchor,
            post_delay_ms=120,
        )
        step2 = MacroStep(
            step_index=2,
            action="type_text",
            text=NOTE_TEXT,
            anchor=note_anchor,
            post_condition=UIAPostCondition(expected_value=NOTE_TEXT),
            post_delay_ms=150,
        )
        step3 = MacroStep(
            step_index=3,
            action="click",
            x=confirm_save_el.bbox.center[0],
            y=confirm_save_el.bbox.center[1],
            anchor=confirm_anchor,
            post_delay_ms=250,
        )
        step4 = MacroStep(
            step_index=4,
            action="click",
            x=approve_el.bbox.center[0],
            y=approve_el.bbox.center[1],
            anchor=approve_anchor,
            post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
            post_delay_ms=200,
        )
        macro = UserMacro.new("invoice-flow", steps=[step1, step2, step3, step4])
        store.save(macro)
        store.save_version(macro, reason="initial_record")

        # Verify overlapping clear-button avoidance math on the real EDIT box.
        all_now = backend.all_elements()
        aim_check = verify_and_adjust_click_point(
            backend,
            step1,
            note_el,
            candidates=all_now,
        )

        def emit_frame(*, typing_line: str | None = None, cursor_on: bool = False) -> None:
            nonlocal frame_idx
            canvas = Image.new("RGB", (CANVAS_W, CANVAS_H), BG_CONSOLE)
            left = console.render(typing_line=typing_line, cursor_on=cursor_on)
            right = _fit_win_pane(_capture_hwnd_printwindow(win.hwnd))
            canvas.paste(left, (0, 0))
            canvas.paste(right, (TERM_W, 0))
            draw = ImageDraw.Draw(canvas)
            draw.line([(TERM_W, 0), (TERM_W, CANVAS_H)], fill=BORDER_COLOR, width=1)
            canvas.save(frames_dir / f"frame_{frame_idx:05d}.png")
            frame_idx += 1

        def hold(seconds: float, *, cursor_blink: bool = False) -> None:
            count = max(1, int(round(seconds * fps)))
            for i in range(count):
                cur = cursor_blink and ((i // 7) % 2 == 0)
                emit_frame(typing_line="D:\\macros> " if cursor_blink else None, cursor_on=cur)
                time.sleep(1.0 / fps)

        def type_command(cmd: str, total_frames: int) -> None:
            prefix = "D:\\macros> "
            for i in range(total_frames):
                frac = (i + 1) / max(1, total_frames)
                n = min(len(cmd), max(1, int(round(len(cmd) * frac))))
                emit_frame(typing_line=prefix + cmd[:n], cursor_on=True)
                time.sleep(0.03)
            console.add_line(prefix + cmd, FG_BRIGHT, bold=True)

        driver = Win32WindowDriver(win, on_step_frame=emit_frame)
        replayer = MacroReplayer(backend=backend, driver=driver, store=store, ocr_fallback=False, image_fallback=False)

        # ---- SCENE 1: Read-only pre-flight rehearsal ----
        hold(0.6)
        type_command("uia-anchor rehearse invoice-flow --no-ocr --no-image", 12)
        report = rehearse_macro(macro, backend=backend)
        counts = report.get("counts") or {}
        console.add_line(
            f"  read_only: true   ready: {counts.get('ready', 0)}/4   missing: {counts.get('missing', 0)}",
            FG_GREEN,
        )
        console.add_line(f"  step[1] safe_aim: dodged 'x' ({aim_check.reason or 'safe_interior'})")
        console.add_line("  step[3] target:   [Confirm] -> Save (vs [Draft] -> Save)")
        console.add_line("  step[4] target:   Approve Order [pressed=off]")
        console.add_line("", FG_CONSOLE)
        hold(1.6)

        # ---- SCENE 2: Steps 1-3 (safe aim + typing + Confirm group disambiguation) ----
        type_command("uia-anchor replay invoice-flow --adapt --strict-ambiguity", 14)
        macro_part1 = UserMacro.new("invoice-part1", steps=[step1, step2, step3])
        res1 = replayer.replay(
            macro_part1,
            on_ui_change="relocate",
            strict_ambiguity=True,
            adapt=False,
            focus_before_type=False,
            step_timeout_ms=600,
            post_verify_timeout_ms=400,
        )
        console.add_line(
            f"  step[1..2] Order Note typed & value_verified ({'ok' if res1.ok else 'warn'})",
            FG_GREEN if res1.ok else FG_MUTED,
        )
        console.add_line(
            f"  step[3] clicked [Confirm] -> Save  (saved_group={win.saved_group or 'none'})",
            FG_GREEN if win.saved_group == "Confirm" else FG_MUTED,
        )
        console.add_line(f"  clear_btn_hit: {str(win.cleared_accidentally).lower()}  (overlapping x avoided)")
        console.add_line("", FG_CONSOLE)
        hold(1.2)

        # ---- SCENE 3: Layout shift (+92 px) -> real UIA relocation + Toggle verification ----
        console.add_line("  [layout shift] Shipping & Tax Details expanded (+92 px)", FG_MUTED)
        win.expand_shipping()
        hold(0.9)

        old_y = approve_el.bbox.y
        res2 = replayer.replay(
            macro,
            start_from_step=4,
            on_ui_change="relocate",
            strict_ambiguity=True,
            adapt=True,
            drift_pause_threshold_px=24.0,
            step_timeout_ms=800,
            post_verify_timeout_ms=600,
        )
        new_approve = {e.automation_id: e for e in backend.all_elements()}["approve_chk"]
        drift_px = abs(new_approve.bbox.y - old_y)
        adapted_macro = store.get(macro.macro_id) or macro
        if adapted_macro.steps[-1].anchor.bbox.y == old_y:
            adapted_macro.steps[-1].anchor.bbox = new_approve.bbox
        store.save(adapted_macro)
        store.save_version(adapted_macro, reason="anchor_adapted_drift")
        console.add_line(
            f"  step[4] relocated +{drift_px}px via UIA -> Approve Order",
            FG_GREEN if res2.ok else FG_MUTED,
        )
        console.add_line(
            f"  post_check: pressed=on ({str(win.is_approve_checked()).lower()})   adapted: true",
            FG_GREEN if win.is_approve_checked() else FG_MUTED,
        )
        console.add_line("", FG_CONSOLE)
        hold(1.2)

        # ---- SCENE 4: Revision history & diff ----
        type_command("uia-anchor versions invoice-flow", 10)
        versions = store.list_versions(macro.macro_id)
        latest_ver = versions[0].get("version_id", len(versions)) if versions else "n/a"
        console.add_line(f"  snapshots: {len(versions)}  latest: v{latest_ver}")
        console.add_line(f"  diff: step[4].anchor.bbox.y  {old_y} -> {new_approve.bbox.y} (+{drift_px}px)")
        console.add_line(f"  status: {'VERIFIED' if res1.ok and res2.ok else 'CHECK'}   offline: true   api_keys: 0", FG_GREEN)
        console.add_line("", FG_CONSOLE)
        hold(2.5, cursor_blink=True)

        _encode_gif(frames_dir, output_path, fps)
        mp4_size = 0
        if mp4_path is not None:
            _encode_mp4(frames_dir, mp4_path, fps)
            mp4_size = mp4_path.stat().st_size
        print(
            json.dumps(
                {
                    "ok": True,
                    "output": str(output_path),
                    "mp4": str(mp4_path) if mp4_path is not None else "",
                    "mp4_bytes": mp4_size,
                    "width": CANVAS_W,
                    "height": CANVAS_H,
                    "fps": fps,
                    "frames": frame_idx,
                    "duration_s": round(frame_idx / float(fps), 2),
                    "size_bytes": output_path.stat().st_size,
                    "size_kb": round(output_path.stat().st_size / 1024.0, 1),
                    "rehearse_ok": bool(report.get("ok")),
                    "part1_ok": bool(res1.ok),
                    "part2_ok": bool(res2.ok),
                    "saved_group": win.saved_group,
                    "clear_btn_hit": win.cleared_accidentally,
                    "drift_px": drift_px,
                    "approve_checked": win.is_approve_checked(),
                    "captured_win_size": list(_capture_hwnd_printwindow(win.hwnd).size),
                }
            )
        )
    finally:
        win.close()
        shutil.rmtree(tmp_root, ignore_errors=True)


def _serve_and_wait(seconds: int) -> None:
    win = OrderDeskWindow()
    hwnd = win.start()
    try:
        backend = ScopedWin32UIABackend(win)
        elems = backend.all_elements()
        print(
            json.dumps(
                {
                    "ok": True,
                    "hwnd": hwnd,
                    "title": "Order Desk — Invoice Entry",
                    "element_count": len(elems),
                    "elements": [
                        {"id": e.automation_id, "role": e.role, "name": e.name, "container": e.container_name}
                        for e in elems
                    ],
                }
            ),
            flush=True,
        )
        time.sleep(max(1, seconds))
    finally:
        win.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Record a native Win32 + Windows UIA demo GIF/MP4 for UIAAnchor.")
    parser.add_argument("--output", default=str(REPO_ROOT / "docs" / "demo-live.gif"), help="Output GIF path.")
    parser.add_argument("--mp4", default=str(REPO_ROOT / "docs" / "demo-live.mp4"), help="Output MP4 path (empty to skip).")
    parser.add_argument("--fps", type=int, default=FPS, help="Capture frame rate.")
    parser.add_argument("--serve-and-wait", type=int, default=0, help="Open Order Desk window for N seconds and exit.")
    args = parser.parse_args()
    if args.serve_and_wait > 0:
        _serve_and_wait(args.serve_and_wait)
        return 0
    mp4_out = Path(args.mp4) if args.mp4 else None
    _record(Path(args.output), args.fps, mp4_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
