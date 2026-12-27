"""Input playback driver abstraction (pynput on Windows, fakeable in tests)."""

from __future__ import annotations

from typing import Protocol

from uia_anchor.recorder import normalize_key_name
from uia_anchor.uia_backend import enable_dpi_awareness


class InputDriver(Protocol):
    def move_to(self, x: int, y: int) -> None: ...

    def click(self, x: int, y: int, *, button: str = "left") -> None: ...

    def double_click(self, x: int, y: int) -> None: ...

    def right_click(self, x: int, y: int) -> None: ...

    def scroll(self, dx: int, dy: int) -> None: ...

    def type_text(self, text: str) -> None: ...

    def press_key(self, key: str) -> None: ...

    def hotkey(self, keys: list[str]) -> None: ...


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
        import time

        target = self._key_for_name(key)
        self._keyboard.press(target)
        if self._key_delay:
            time.sleep(self._key_delay)
        self._keyboard.release(target)

    def hotkey(self, keys: list[str]) -> None:  # pragma: no cover - OS call
        import time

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
        pressed = []
        try:
            for key in resolved:
                self._keyboard.press(key)
                pressed.append(key)
                if self._key_delay:
                    time.sleep(self._key_delay)
        finally:
            for key in reversed(pressed):
                try:
                    self._keyboard.release(key)
                except Exception:
                    pass
