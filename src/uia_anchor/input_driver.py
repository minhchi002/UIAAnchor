"""Input playback driver abstraction (pynput on Windows, fakeable in tests)."""

from __future__ import annotations

import sys
import time
from typing import Any, Protocol

from uia_anchor.recorder import normalize_key_name
from uia_anchor.uia_backend import enable_dpi_awareness

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _get_clipboard_unicode() -> str | None:  # pragma: no cover - OS clipboard call
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        user32.CloseClipboard()


def _set_clipboard_unicode(text: str) -> bool:  # pragma: no cover - OS clipboard call
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    buf = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(buf)
    if not user32.OpenClipboard(None):
        return False
    handle = None
    try:
        if not user32.EmptyClipboard():
            return False
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, size)
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            handle = None
            return False
        try:
            ctypes.memmove(ptr, buf, size)
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            handle = None
            return False
        handle = None  # ownership transferred to Windows clipboard
        return True
    except Exception:
        if handle:
            kernel32.GlobalFree(handle)
        return False
    finally:
        user32.CloseClipboard()


class InputDriver(Protocol):
    def move_to(self, x: int, y: int) -> None: ...

    def click(self, x: int, y: int, *, button: str = "left") -> None: ...

    def double_click(self, x: int, y: int) -> None: ...

    def right_click(self, x: int, y: int) -> None: ...

    def scroll(self, dx: int, dy: int) -> None: ...

    def type_text(self, text: str) -> None: ...

    def paste_text(self, text: str) -> bool: ...

    def press_key(self, key: str) -> None: ...

    def hotkey(self, keys: list[str]) -> None: ...

    def release_all_keys(self) -> None: ...


class PynputInputDriver:
    """Real OS input synthesis via ``pynput``."""

    def __init__(self, *, key_delay_ms: int = 12, click_hold_ms: int = 30) -> None:
        try:
            from pynput import keyboard, mouse  # type: ignore
        except Exception as exc:  # pragma: no cover - optional dependency only
            raise RuntimeError("Missing dependency 'pynput'. Install with: pip install uia-anchor") from exc
        self._kb_mod = keyboard
        self._mouse_mod = mouse
        enable_dpi_awareness()
        self._mouse = mouse.Controller()
        self._keyboard = keyboard.Controller()
        self._key_delay = max(0.0, key_delay_ms / 1000.0)
        self._click_hold = max(0.0, click_hold_ms / 1000.0)
        self._held_keys: list[Any] = []

    @staticmethod
    def _button(name: str):  # pragma: no cover - tiny wrapper
        from pynput.mouse import Button  # type: ignore

        mapping = {"left": Button.left, "right": Button.right, "middle": Button.middle}
        return mapping.get((name or "left").casefold(), Button.left)

    def move_to(self, x: int, y: int) -> None:  # pragma: no cover - OS call
        self._mouse.position = (int(x), int(y))

    def click(self, x: int, y: int, *, button: str = "left") -> None:  # pragma: no cover - OS call
        import time

        self._mouse.position = (int(x), int(y))
        time.sleep(0.015)
        self._mouse.press(self._button(button))
        if self._click_hold:
            time.sleep(self._click_hold)
        self._mouse.release(self._button(button))

    def double_click(self, x: int, y: int) -> None:  # pragma: no cover - OS call
        self.click(x, y, button="left")
        self.click(x, y, button="left")

    def right_click(self, x: int, y: int) -> None:  # pragma: no cover - OS call
        self.click(x, y, button="right")

    def scroll(self, dx: int, dy: int) -> None:  # pragma: no cover - OS call
        # pynput expects vertical then horizontal scroll.
        if dy:
            self._mouse.scroll(0, int(dy))
        if dx:
            self._mouse.scroll(int(dx), 0)

    def type_text(self, text: str) -> None:  # pragma: no cover - OS call
        self._keyboard.type(text)

    def paste_text(self, text: str) -> bool:  # pragma: no cover - OS call
        if not text:
            return True
        if sys.platform != "win32":
            self.type_text(text)
            return True
        previous = _get_clipboard_unicode()
        if not _set_clipboard_unicode(text):
            self.type_text(text)
            return False
        try:
            self.hotkey(["ctrl", "v"])
            time.sleep(0.03)
            return True
        finally:
            if previous is not None:
                _set_clipboard_unicode(previous)

    def _key_for_name(self, name: str):  # pragma: no cover - OS call
        key_mod = self._kb_mod.Key
        norm = normalize_key_name(name)
        mapping = {
            "enter": key_mod.enter,
            "tab": key_mod.tab,
            "escape": key_mod.esc,
            "backspace": key_mod.backspace,
            "delete": key_mod.delete,
            "insert": key_mod.insert,
            "home": key_mod.home,
            "end": key_mod.end,
            "page_up": key_mod.page_up,
            "page_down": key_mod.page_down,
            "up": key_mod.up,
            "down": key_mod.down,
            "left": key_mod.left,
            "right": key_mod.right,
            "space": key_mod.space,
            "ctrl": key_mod.ctrl_l,
            "alt": key_mod.alt_l,
            "shift": key_mod.shift_l,
            "win": key_mod.cmd_l,
        }
        for idx in range(1, 21):
            mapping[f"f{idx}"] = getattr(key_mod, f"f{idx}", None)
        if norm in mapping and mapping[norm] is not None:
            return mapping[norm]
        if len(name) == 1:
            return self._kb_mod.KeyCode.from_char(name)
        if len(norm) == 1:
            return self._kb_mod.KeyCode.from_char(norm)
        raise ValueError(f"Unsupported key for playback: {name!r}")

    def press_key(self, key: str) -> None:  # pragma: no cover - OS call
        target = self._key_for_name(key)
        self._keyboard.press(target)
        self._held_keys.append(target)
        try:
            if self._key_delay:
                time.sleep(self._key_delay)
        finally:
            try:
                self._keyboard.release(target)
            finally:
                if target in self._held_keys:
                    self._held_keys.remove(target)

    def hotkey(self, keys: list[str]) -> None:  # pragma: no cover - OS call
        if not keys:
            return
        normalized = [normalize_key_name(key) for key in keys]
        has_shift = "shift" in normalized[:-1]
        resolved = []
        for idx, key in enumerate(keys):
            if has_shift and idx == len(keys) - 1 and len(key) == 1 and key.isalpha():
                resolved.append(self._kb_mod.KeyCode.from_char(key.lower()))
            else:
                resolved.append(self._key_for_name(key))
        pressed: list[Any] = []
        try:
            for key in resolved:
                self._keyboard.press(key)
                pressed.append(key)
                self._held_keys.append(key)
                if self._key_delay:
                    time.sleep(self._key_delay)
        finally:
            for key in reversed(pressed):
                try:
                    self._keyboard.release(key)
                except Exception:
                    pass
                if key in self._held_keys:
                    self._held_keys.remove(key)

    def release_all_keys(self) -> None:  # pragma: no cover - OS call
        for key in reversed(list(self._held_keys)):
            try:
                self._keyboard.release(key)
            except Exception:
                pass
        self._held_keys.clear()
        key_mod = self._kb_mod.Key
        for mod_name in ("ctrl_l", "ctrl_r", "alt_l", "alt_r", "shift_l", "shift_r", "cmd_l", "cmd_r"):
            mod_key = getattr(key_mod, mod_name, None)
            if mod_key is not None:
                try:
                    self._keyboard.release(mod_key)
                except Exception:
                    pass
