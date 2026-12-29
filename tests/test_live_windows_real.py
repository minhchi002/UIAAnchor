from __future__ import annotations

import json
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.models import (
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIAPostCondition,
    UIElement,
    UserMacro,
    is_web_root_document,
)
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import (
    WindowsUIABackend,
    _bulk_all_elements,
    _read_value,
)
from uia_anchor.verify import expected_value_matches

_WIN32_FIXTURE_SCRIPT = r"""
import ctypes, json, time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_BORDER = 0x00800000
WS_EX_TOPMOST = 0x00000008
ES_PASSWORD = 0x0020
ES_AUTOHSCROLL = 0x0080
WM_DESTROY = 0x0002
WM_TIMER = 0x0113

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]

class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]

@WNDPROC
def wndproc(hwnd, msg, wp, lp):
    if msg == WM_TIMER or msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wp, lp)

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.restype = wintypes.HWND

hinst = kernel32.GetModuleHandleW(None)
cls_name = f"UIAAnchorProbe_{time.monotonic_ns()}"
wc = WNDCLASSW()
wc.lpfnWndProc = wndproc
wc.hInstance = hinst
wc.hbrBackground = wintypes.HBRUSH(6)
wc.lpszClassName = cls_name
user32.RegisterClassW(ctypes.byref(wc))

top = user32.CreateWindowExW(
    WS_EX_TOPMOST, cls_name, "UIAAnchorLiveProbe",
    WS_OVERLAPPEDWINDOW | WS_VISIBLE,
    120, 120, 380, 220, None, None, hinst, None,
)
normal = user32.CreateWindowExW(
    0, "EDIT", "sample-value",
    WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL,
    20, 16, 300, 30, top, None, hinst, None,
)
secret = user32.CreateWindowExW(
    0, "EDIT", "placeholder",
    WS_CHILD | WS_VISIBLE | WS_BORDER | ES_PASSWORD | ES_AUTOHSCROLL,
    20, 60, 300, 30, top, None, hinst, None,
)
btn = user32.CreateWindowExW(
    0, "BUTTON", "Confirm Action",
    WS_CHILD | WS_VISIBLE,
    20, 108, 180, 38, top, None, hinst, None,
)

def rect_of(hwnd):
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]

user32.ShowWindow(top, 5)
user32.UpdateWindow(top)
user32.SetTimer(top, 1, 6000, None)
print(json.dumps({
    "top_hwnd": int(top),
    "normal": rect_of(normal),
    "secret": rect_of(secret),
    "button": rect_of(btn),
}), flush=True)

msg = MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
"""


def test_is_web_root_document_classification() -> None:
    edge_doc = make_element(
        role="document",
        name="Example Page",
        automation_id="RootWebArea",
        value="https://example.com/page",
    )
    electron_doc = make_element(
        role="document",
        name="App Shell",
        automation_id="",
        value="file:///app/index.html",
    )
    rich_doc = make_element(
        role="document",
        name="Document Editor",
        automation_id="EditorBody",
        value="Hello world",
    )
    plain_edit = make_element(
        role="edit",
        name="Address and search bar",
        automation_id="view_1012",
        value="https://example.com/page",
    )
    assert is_web_root_document(edge_doc) is True
    assert is_web_root_document(electron_doc) is True
    assert is_web_root_document(rich_doc) is False
    assert is_web_root_document(plain_edit) is False
    assert is_web_root_document(None) is False


def test_expected_value_matches_normalizes_browser_omnibox_urls() -> None:
    addr = make_element(role="edit", name="Address bar", value="example.com/trending")
    ok, note = expected_value_matches(
        UIAPostCondition(expected_value="https://example.com/trending"),
        addr,
    )
    assert ok is True
    assert note == "value_verified"

    ok_slash, note_slash = expected_value_matches(
        UIAPostCondition(expected_value="https://example.com/trending/"),
        addr,
    )
    assert ok_slash is True
    assert note_slash == "value_verified"

    addr_query = make_element(role="edit", name="Address bar", value="example.com/trending?lang=python")
    ok_q, note_q = expected_value_matches(
        UIAPostCondition(expected_value="https://example.com/trending"),
        addr_query,
    )
    assert ok_q is True
    assert note_q == "value_verified"

    addr_wrong_path = make_element(role="edit", name="Address bar", value="example.com/settings")
    bad_path, bad_path_note = expected_value_matches(
        UIAPostCondition(expected_value="https://example.com/trending"),
        addr_wrong_path,
    )
    assert bad_path is False
    assert bad_path_note == "value_mismatch"

    addr_hijack = make_element(role="edit", name="Address bar", value="example.com.invalid/home")
    bad_host, bad_host_note = expected_value_matches(
        UIAPostCondition(expected_value="https://example.com"),
        addr_hijack,
    )
    assert bad_host is False
    assert bad_host_note == "value_mismatch"


def test_read_value_text_pattern_fallback_and_privacy_guards() -> None:
    uia_stub = SimpleNamespace(PatternId=SimpleNamespace(ValuePattern=10002, TextPattern=10014))

    class _Range:
        def __init__(self, text: str) -> None:
            self._text = text

        def GetText(self, _limit: int) -> str:
            return self._text

    class _TextCtrl:
        def __init__(self, text: str, *, is_password: bool = False, automation_id: str = "") -> None:
            self._text = text
            self.IsPassword = is_password
            self.AutomationId = automation_id

        def GetValuePattern(self) -> Any:
            return None

        def GetPattern(self, _pid: int) -> Any:
            return None

        def GetLegacyIAccessiblePattern(self) -> Any:
            return None

        def GetTextPattern(self) -> Any:
            return SimpleNamespace(DocumentRange=_Range(self._text))

    assert _read_value(_TextCtrl("Draft body text"), uia_stub) == "Draft body text"
    assert _read_value(_TextCtrl("secret-value", is_password=True), uia_stub) == ""
    assert _read_value(_TextCtrl("Huge web DOM text", automation_id="RootWebArea"), uia_stub) == ""


def test_replayer_rejects_root_web_area_focus_for_editable_anchor(tmp_path) -> None:
    edit = make_element(role="edit", name="Search", automation_id="searchBox", runtime_id="r:1", x=10, y=10, width=200, height=30)
    web_doc = make_element(role="document", name="Home", automation_id="RootWebArea", value="https://example.com", runtime_id="r:doc", x=0, y=0, width=1000, height=800, focused=True)
    backend = FakeBackend([edit, web_doc], focused=web_doc)
    driver = FakeDriver()
    anchor = UIAElementAnchor.from_element(edit)
    macro = UserMacro.new("doc-reject", steps=[MacroStep(step_index=1, action="type_text", text="hello", anchor=anchor)])

    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, on_ui_change="fail", verify_post_actions=False, step_timeout_ms=50)
    assert result.ok is False
    assert result.reason == "non_editable_focus"
    assert all(ev["type"] != "type_text" for ev in driver.events)


def test_replayer_polls_delayed_focus_transfer_before_typing(tmp_path) -> None:
    btn = make_element(role="button", name="Open Search", automation_id="openBtn", runtime_id="r:b", x=10, y=10, width=80, height=30, focused=True)
    search_box = make_element(role="edit", name="Search", automation_id="searchBox", runtime_id="r:e", x=120, y=10, width=200, height=30, focused=False)

    class _DelayedFocusBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__([btn, search_box], focused=btn)
            self._focus_calls = 0

        def focused_element(self) -> UIElement | None:
            self._focus_calls += 1
            if self._focus_calls <= 2:
                return btn
            return make_element(
                role="edit",
                name="Search",
                automation_id="searchBox",
                runtime_id="r:e",
                x=120,
                y=10,
                width=200,
                height=30,
                focused=True,
            )

    backend = _DelayedFocusBackend()
    driver = FakeDriver()
    anchor = UIAElementAnchor.from_element(search_box)
    macro = UserMacro.new("delayed-focus", steps=[MacroStep(step_index=1, action="type_text", text="query", anchor=anchor)])
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))

    started = time.monotonic()
    result = replayer.replay(macro, on_ui_change="fail", verify_post_actions=False, step_timeout_ms=50)
    elapsed = time.monotonic() - started
    assert result.ok is True
    assert elapsed >= 0.14
    assert any(ev["type"] == "type_text" and ev["text"] == "query" for ev in driver.events)


def test_bulk_all_elements_caches_is_password_and_skips_empty_layout_nodes() -> None:
    ui_mod = SimpleNamespace(
        TreeScope_Descendants=4,
        UIA_NamePropertyId=30005,
        UIA_ControlTypePropertyId=30003,
        UIA_BoundingRectanglePropertyId=30001,
        UIA_IsEnabledPropertyId=30010,
        UIA_IsOffscreenPropertyId=30022,
        UIA_HasKeyboardFocusPropertyId=30008,
        UIA_AutomationIdPropertyId=30011,
        UIA_RuntimeIdPropertyId=30000,
        UIA_ClassNamePropertyId=30012,
        UIA_IsTogglePatternAvailablePropertyId=30041,
        UIA_ToggleToggleStatePropertyId=30086,
        UIA_IsValuePatternAvailablePropertyId=30043,
        UIA_ValueValuePropertyId=30045,
        UIA_IsPasswordPropertyId=30019,
    )

    class _FakeEl:
        def __init__(self, props: dict[int, Any]) -> None:
            self._props = props

        def GetCachedPropertyValue(self, pid: int) -> Any:
            return self._props.get(pid)

    items = [
        _FakeEl({30001: (0, 0, 400, 300), 30003: 50033, 30005: "", 30011: "", 30010: True, 30019: False}),  # empty pane -> skip
        _FakeEl({30001: (0, 0, 300, 200), 30003: 50026, 30005: "", 30011: "", 30010: True, 30019: False}),  # empty group -> skip
        _FakeEl({30001: (10, 10, 200, 30), 30003: 50004, 30005: "PIN", 30011: "pinBox", 30010: True, 30019: True}),  # password -> keep
        _FakeEl({30001: (10, 50, 120, 32), 30003: 50000, 30005: "Save", 30011: "saveBtn", 30010: True, 30019: False}),  # button -> keep
    ]

    class _FakeArr:
        Length = len(items)

        def GetElement(self, idx: int) -> _FakeEl:
            return items[idx]

    class _FakeWin:
        def FindAllBuildCache(self, _scope: int, _cond: Any, _cache: Any) -> _FakeArr:
            return _FakeArr()

    uia = SimpleNamespace(ElementFromHandle=lambda _hwnd: _FakeWin())
    out = _bulk_all_elements(1234, ("TestApp", "TestWindow"), handle=(ui_mod, uia, object(), object()))
    assert out is not None
    assert len(out) == 2
    assert out[0].name == "PIN"
    assert out[0].is_password is True
    assert out[0].source == "uia_bulk"
    assert out[1].name == "Save"
    assert out[1].is_password is False


@pytest.mark.skipif(sys.platform != "win32", reason="Live Windows UIA test requires Windows")
def test_live_windows_uia_bulk_password_and_template_match() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", _WIN32_FIXTURE_SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if not line:
            pytest.skip("Native Win32 display unavailable in this session")
        info = json.loads(line)
        top_hwnd = int(info.get("top_hwnd") or 0)
        if not top_hwnd:
            pytest.skip("Could not resolve native HWND for probe window")

        time.sleep(0.15)
        backend = WindowsUIABackend()
        bulk = _bulk_all_elements(top_hwnd, ("UIAAnchorProbe", "UIAAnchorLiveProbe"), max_elements=120)
        if not bulk:
            pytest.skip("UIA bulk query returned empty for probe window")
        assert all(el.source == "uia_bulk" for el in bulk)

        nx, ny, nw, nh = info["normal"]
        normal_center = (nx + nw // 2, ny + nh // 2)
        probed_normal = backend.probe_element_at_point(*normal_center)
        assert probed_normal is not None
        assert probed_normal.is_password is False

        sx, sy, sw, sh = info["secret"]
        secret_center = (sx + sw // 2, sy + sh // 2)
        probed_secret = backend.probe_element_at_point(*secret_center)
        assert probed_secret is not None
        assert probed_secret.is_password is True

        matching_bulk_secret = [
            el for el in bulk if el.bbox.area > 0 and el.bbox.contains(secret_center[0], secret_center[1], pad=2)
        ]
        assert matching_bulk_secret, "Expected bulk UIA to include native password EDIT control"
        assert any(el.is_password for el in matching_bulk_secret)

        bx, by, bw, bh = info["button"]
        btn_bbox = BBox(bx, by, bw, bh)
        assert any(el.role == "button" and el.name == "Confirm Action" for el in bulk)
        try:
            from uia_anchor.vision_backend import get_default_visual_backend
        except Exception:
            pytest.skip("vision_backend unavailable")
        vis = get_default_visual_backend()
        if vis is None:
            pytest.skip("Pillow/numpy visual backend unavailable")
        tpl = vis.capture_template(btn_bbox.center[0], btn_bbox.center[1], width=min(120, btn_bbox.width), height=min(40, btn_bbox.height))
        assert tpl is not None and tpl.template_b64, "Expected non-empty template capture for labeled Win32 button"
        match = vis.find_template(tpl.template_b64, prefer_point=btn_bbox.center, min_score=0.85)
        assert match is not None
        assert float(match.score) >= 0.85
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


_WIN32_GROUPBOX_FIXTURE_SCRIPT = r"""
import ctypes, json, time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_CHILD = 0x40000000
WS_EX_TOPMOST = 0x00000008
BS_GROUPBOX = 0x00000007
WM_DESTROY = 0x0002
WM_TIMER = 0x0113

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]

class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]

@WNDPROC
def wndproc(hwnd, msg, wp, lp):
    if msg == WM_TIMER or msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wp, lp)

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.restype = wintypes.HWND

hinst = kernel32.GetModuleHandleW(None)
cls_name = f"UIAAnchorGroupProbe_{time.monotonic_ns()}"
wc = WNDCLASSW()
wc.lpfnWndProc = wndproc
wc.hInstance = hinst
wc.hbrBackground = wintypes.HBRUSH(6)
wc.lpszClassName = cls_name
user32.RegisterClassW(ctypes.byref(wc))

top = user32.CreateWindowExW(
    WS_EX_TOPMOST, cls_name, "UIAAnchorGroupProbe",
    WS_OVERLAPPEDWINDOW | WS_VISIBLE,
    140, 140, 460, 200, None, None, hinst, None,
)
grp1 = user32.CreateWindowExW(
    0, "BUTTON", "Bản nháp",
    WS_CHILD | WS_VISIBLE | BS_GROUPBOX,
    12, 12, 200, 120, top, None, hinst, None,
)
btn1 = user32.CreateWindowExW(
    0, "BUTTON", "Lưu",
    WS_CHILD | WS_VISIBLE,
    40, 56, 120, 36, top, None, hinst, None,
)
grp2 = user32.CreateWindowExW(
    0, "BUTTON", "Xác nhận",
    WS_CHILD | WS_VISIBLE | BS_GROUPBOX,
    230, 12, 200, 120, top, None, hinst, None,
)
btn2 = user32.CreateWindowExW(
    0, "BUTTON", "Lưu",
    WS_CHILD | WS_VISIBLE,
    260, 56, 120, 36, top, None, hinst, None,
)

def rect_of(hwnd):
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]

user32.ShowWindow(top, 5)
user32.UpdateWindow(top)
user32.SetTimer(top, 1, 6000, None)
print(json.dumps({
    "top_hwnd": int(top),
    "grp1": rect_of(grp1),
    "btn1": rect_of(btn1),
    "grp2": rect_of(grp2),
    "btn2": rect_of(btn2),
}), flush=True)

msg = MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Live Windows UIA test requires Windows")
def test_live_windows_win32_groupbox_container_disambiguation() -> None:
    from uia_anchor.rehearsal import rehearse_macro
    from uia_anchor.uia_backend import _enum_win32_children_fallback, resolve_anchor_live

    proc = subprocess.Popen(
        [sys.executable, "-c", _WIN32_GROUPBOX_FIXTURE_SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if not line:
            pytest.skip("Native Win32 display unavailable in this session")
        info = json.loads(line)
        top_hwnd = int(info.get("top_hwnd") or 0)
        if not top_hwnd:
            pytest.skip("Could not resolve native HWND for groupbox probe")
        time.sleep(0.15)
        ctx = ("UIAAnchorGroupProbe", "UIAAnchorGroupProbe")
        elements = _enum_win32_children_fallback(top_hwnd, ctx, max_elements=60)
        if not elements:
            pytest.skip("EnumChildWindows returned empty")
        groups = [el for el in elements if el.role == "group" and el.name in ("Bản nháp", "Xác nhận")]
        assert len(groups) == 2
        saves = [el for el in elements if el.role == "button" and el.name == "Lưu"]
        assert len(saves) == 2
        draft_btn = next(el for el in saves if el.container_name == "Bản nháp")
        confirm_btn = next(el for el in saves if el.container_name == "Xác nhận")
        assert draft_btn is not confirm_btn

        target_anchor = UIAElementAnchor(role="button", name="Lưu", container_name="Xác nhận")
        backend = FakeBackend(elements)
        found, _score, _cands = resolve_anchor_live(backend, target_anchor, min_score=20.0)
        assert found is confirm_btn

        macro = UserMacro.new(
            "live-grp",
            steps=[MacroStep(step_index=1, action="click", x=confirm_btn.bbox.center[0], y=confirm_btn.bbox.center[1], anchor=target_anchor)],
        )
        rep = rehearse_macro(macro, backend=backend, check_obstruction=False)
        assert rep["ok"] is True
        assert rep["steps"][0]["container"] == "Xác nhận"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
