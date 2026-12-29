from __future__ import annotations

from collections.abc import Callable
from typing import Any

from uia_anchor.models import BBox, UIElement
from uia_anchor.uia_backend import rank_elements


class FakeBackend:
    """In-memory UIA backend used by unit tests (no Windows desktop needed)."""

    def __init__(
        self,
        elements: list[UIElement] | None = None,
        focused: UIElement | None = None,
        *,
        window_bbox: BBox | None = None,
        window_context: tuple[str, str] | None = None,
    ) -> None:
        self.elements: list[UIElement] = list(elements or [])
        self.focused: UIElement | None = focused
        self.window_bbox: BBox = window_bbox if window_bbox is not None else BBox()
        self.window_context: tuple[str, str] | None = window_context
        self.search_calls: int = 0
        self.focused_calls: int = 0
        self.probe_calls: int = 0
        self.all_elements_calls: int = 0

    def foreground_window_bbox(self) -> BBox:
        return BBox.from_dict(self.window_bbox.to_dict())

    def foreground_window_context(self) -> tuple[str, str]:
        if self.window_context is not None:
            return self.window_context
        return "", ""

    def probe_element_at_point(self, px: int, py: int) -> UIElement | None:
        self.probe_calls += 1
        hits = [el for el in self.elements if el.bbox.contains(px, py)]
        if not hits:
            return None
        return min(hits, key=lambda el: el.bbox.area)

    def focused_element(self) -> UIElement | None:
        self.focused_calls += 1
        return self.focused

    def all_elements(self, *, max_elements: int = 800, max_depth: int = 24) -> list[UIElement]:
        self.all_elements_calls += 1
        return list(self.elements)

    def search_elements(
        self,
        query: str,
        *,
        role: str = "",
        max_results: int = 18,
        elements: list[UIElement] | None = None,
    ) -> list[UIElement]:
        self.search_calls += 1
        pool = list(elements) if elements is not None else list(self.elements)
        return rank_elements(pool, query, role=role, max_results=max_results)


class FakeDriver:
    """Records input playback calls instead of touching the real mouse/keyboard."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.after_click: Callable[[int, int, str], None] | None = None
        self.release_all_calls: int = 0

    def move_to(self, x: int, y: int) -> None:
        self.events.append({"type": "move_to", "x": x, "y": y})

    def click(self, x: int, y: int, *, button: str = "left") -> None:
        self.events.append({"type": "click", "x": x, "y": y, "button": button})
        if self.after_click is not None:
            self.after_click(x, y, button)

    def double_click(self, x: int, y: int) -> None:
        self.events.append({"type": "double_click", "x": x, "y": y})

    def right_click(self, x: int, y: int) -> None:
        self.events.append({"type": "right_click", "x": x, "y": y})

    def scroll(self, dx: int, dy: int) -> None:
        self.events.append({"type": "scroll", "dx": dx, "dy": dy})

    def type_text(self, text: str) -> None:
        self.events.append({"type": "type_text", "text": text})

    def paste_text(self, text: str) -> bool:
        self.events.append({"type": "paste_text", "text": text})
        return True

    def press_key(self, key: str) -> None:
        self.events.append({"type": "press_key", "key": key})

    def hotkey(self, keys: list[str]) -> None:
        self.events.append({"type": "hotkey", "keys": list(keys)})

    def release_all_keys(self) -> None:
        self.release_all_calls += 1


def make_element(
    *,
    role: str = "button",
    name: str = "Submit",
    automation_id: str = "btnSubmit",
    runtime_id: str = "r:1.2.3",
    x: int = 10,
    y: int = 10,
    width: int = 100,
    height: int = 40,
    value: str = "",
    focused: bool = False,
    enabled: bool = True,
    is_password: bool = False,
    class_name: str = "Button",
    app_name: str = "DemoApp",
    window_title: str = "Demo Window",
) -> UIElement:
    return UIElement(
        role=role,
        name=name,
        value=value,
        automation_id=automation_id,
        runtime_id=runtime_id,
        class_name=class_name,
        bbox=BBox(x, y, width, height),
        enabled=enabled,
        focused=focused,
        is_password=is_password,
        app_name=app_name,
        window_title=window_title,
    )
