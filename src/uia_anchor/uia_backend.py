"""Windows UI Automation backend.

Uses the third-party ``uiautomation`` package lazily so the rest of the package can be
imported and unit-tested on any platform with a fake backend.
"""

from __future__ import annotations

import re
import sys
import time
from collections import deque
from typing import Any, Protocol

from uia_anchor.models import (
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    UIAElementAnchor,
    UIElement,
    normalize_text,
    tokenize,
)


class InterfaceError(RuntimeError):
    pass


class UIABackend(Protocol):
    """Minimal interface implemented by WindowsUIABackend and test fakes."""

    def probe_element_at_point(self, px: int, py: int) -> UIElement | None: ...

    def focused_element(self) -> UIElement | None: ...

    def all_elements(self, *, max_elements: int = 800, max_depth: int = 24) -> list[UIElement]: ...

    def search_elements(
        self,
        query: str,
        *,
        role: str = "",
        max_results: int = 18,
        elements: list[UIElement] | None = None,
    ) -> list[UIElement]: ...


_ROLE_SUFFIX_RE = re.compile(r"control$")
_EDITABLE_ROLES = frozenset({"edit", "textfield", "axtextfield", "axtextarea", "combobox", "searchbox", "document"})
_GENERIC_CONTAINER_ROLES = frozenset({"custom", "group", "pane", "document", "text", "unknown", ""})
_DPI_AWARENESS_SET = False


def enable_dpi_awareness() -> None:
    """Make the process per-monitor DPI aware so UIA and mouse coordinates share the same pixel space."""
    global _DPI_AWARENESS_SET
    if _DPI_AWARENESS_SET or sys.platform != "win32":
        return
    _DPI_AWARENESS_SET = True
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    except Exception:
        pass


def normalize_role(control_type_name: str) -> str:
    """Convert ``ButtonControl`` → ``button``."""
    raw = (control_type_name or "").strip().casefold()
    return _ROLE_SUFFIX_RE.sub("", raw).strip()


def format_runtime_id(raw: Any) -> str:
    if raw is None:
        return ""
    try:
        parts = [str(int(part)) for part in raw]
        return f"r:{'.'.join(parts[:8])}" if parts else ""
    except Exception:
        return ""


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        value = getattr(obj, name)
        return value() if callable(value) else value
    except Exception:
        return default


def _read_toggle_state(ctrl: Any, uia: Any) -> str:
    """Return UIA toggle state (``pressed=on`` / ``pressed=off``) or empty string."""
    state: Any = None
    getter = getattr(ctrl, "GetTogglePattern", None)
    if callable(getter):
        try:
            pattern = getter()
            if pattern is not None:
                state = getattr(pattern, "ToggleState", None)
        except Exception:
            state = None
    if state is None:
        try:
            pattern = ctrl.GetPattern(uia.PatternId.TogglePattern)
            if pattern is not None:
                state = getattr(pattern, "ToggleState", None)
        except Exception:
            state = None
    if state is None:
        return ""
    text = str(state).strip().casefold()
    try:
        number = int(state)
        if number == 1:
            return TOGGLE_ON
        if number == 0:
            return TOGGLE_OFF
    except Exception:
        pass
    if text in ("on", "true", "pressed", "checked"):
        return TOGGLE_ON
    if text in ("off", "false", "unpressed", "unchecked"):
        return TOGGLE_OFF
    return ""


def _read_value(ctrl: Any, uia: Any) -> str:
    for getter_name in ("GetValuePattern",):
        getter = getattr(ctrl, getter_name, None)
        if callable(getter):
            try:
                pattern = getter()
                if pattern is not None:
                    value = getattr(pattern, "Value", "")
                    if value is not None and str(value).strip():
                        return str(value).strip()[:512]
            except Exception:
                pass
    try:
        pattern = ctrl.GetPattern(uia.PatternId.ValuePattern)
        if pattern is not None:
            value = getattr(pattern, "Value", "")
            if value is not None and str(value).strip():
                return str(value).strip()[:512]
    except Exception:
        pass
    try:
        legacy = ctrl.GetLegacyIAccessiblePattern()
        if legacy is not None:
            value = getattr(legacy, "Value", "")
            if value is not None and str(value).strip():
                return str(value).strip()[:512]
    except Exception:
        pass
    return ""


class WindowsUIABackend:
    """Live Windows UIA implementation backed by ``uiautomation``."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise InterfaceError("WindowsUIABackend is only available on Windows.")
        try:
            import uiautomation as auto  # type: ignore
        except Exception as exc:  # pragma: no cover - exercised only without dependency
            raise InterfaceError(
                "Missing dependency 'uiautomation'. Install with: pip install uia-anchor"
            ) from exc
        enable_dpi_awareness()
        self._auto = auto

    # ------------------------------------------------------------------ internal conversion
    def foreground_window_context(self) -> tuple[str, str]:
        """Return ``(app_name, window_title)`` for the foreground window."""
        return self._window_context()

    def _window_context(self) -> tuple[str, str]:
        try:
            fg = self._auto.GetForegroundControl()
            if fg is None:
                return "", ""
            title = str(_safe_attr(fg, "Name", "") or "").strip()[:160]
            app = str(_safe_attr(fg, "ClassName", "") or "").strip()[:120]
            return app, title
        except Exception:
            return "", ""

    def _element_from_control(self, ctrl: Any, *, context: tuple[str, str] | None = None) -> UIElement | None:
        if ctrl is None:
            return None
        try:
            rect = ctrl.BoundingRectangle
            left = int(rect.left)
            top = int(rect.top)
            right = int(rect.right)
            bottom = int(rect.bottom)
        except Exception:
            left = top = right = bottom = 0
        bbox = BBox(left, top, max(0, right - left), max(0, bottom - top))
        ctype_name = str(_safe_attr(ctrl, "ControlTypeName", "") or "")
        role = normalize_role(ctype_name)
        ctype_id = 0
        try:
            ctype_id = int(getattr(ctrl, "ControlType", 0) or 0)
        except Exception:
            ctype_id = 0
        app_name, window_title = context if context is not None else self._window_context()
        toggle = _read_toggle_state(ctrl, self._auto)
        value = _read_value(ctrl, self._auto)
        if not value and toggle:
            value = toggle
        return UIElement(
            role=role,
            name=str(_safe_attr(ctrl, "Name", "") or "").strip()[:160],
            value=value,
            automation_id=str(_safe_attr(ctrl, "AutomationId", "") or "").strip()[:120],
            runtime_id=format_runtime_id(_safe_attr(ctrl, "GetRuntimeId", None)),
            control_type_id=ctype_id,
            class_name=str(_safe_attr(ctrl, "ClassName", "") or "").strip()[:120],
            bbox=bbox,
            enabled=bool(_safe_attr(ctrl, "IsEnabled", True)),
            focused=bool(_safe_attr(ctrl, "HasKeyboardFocus", False)),
            is_password=bool(_safe_attr(ctrl, "IsPassword", False)),
            app_name=app_name,
            window_title=window_title,
            source="uia",
        )

    def _promote_meaningful(self, ctrl: Any, element: UIElement) -> tuple[Any, UIElement]:
        """If a point hit lands on an unnamed text leaf, walk a few ancestors up."""
        current_ctrl = ctrl
        current_el = element
        for _ in range(3):
            if current_el.name or current_el.automation_id or current_el.role in (
                "button",
                "edit",
                "checkbox",
                "radiobutton",
                "combobox",
                "menuitem",
                "tabitem",
                "hyperlink",
                "listitem",
                "treeitem",
                "splitbutton",
                "slider",
                "spinner",
            ):
                break
            parent = _safe_attr(current_ctrl, "GetParentControl", None)
            if parent is None:
                break
            candidate = self._element_from_control(parent)
            if candidate is None:
                break
            # Prefer editable ancestors for containers holding an input.
            if candidate.role == "window":
                break
            current_ctrl, current_el = parent, candidate
        return current_ctrl, current_el

    # ------------------------------------------------------------------ public backend API
    def probe_element_at_point(self, px: int, py: int) -> UIElement | None:
        try:
            ctrl = self._auto.ControlFromPoint(int(px), int(py))
            if ctrl is None:
                return None
            element = self._element_from_control(ctrl)
            if element is None:
                return None
            _, promoted = self._promote_meaningful(ctrl, element)
            # Prefer the focused editable control when the point lands on its wrapper/container.
            # This avoids anchoring `chat-input-container` instead of the real focused `edit` inside it.
            if promoted.role not in _EDITABLE_ROLES:
                try:
                    focused_ctrl = self._auto.GetFocusedControl()
                    focused_el = self._element_from_control(focused_ctrl) if focused_ctrl is not None else None
                except Exception:
                    focused_el = None
                if (
                    focused_el is not None
                    and focused_el.role in _EDITABLE_ROLES
                    and promoted.role in _GENERIC_CONTAINER_ROLES
                    and focused_el.bbox.area > 0
                    and focused_el.bbox.contains(int(px), int(py), pad=2)
                ):
                    return focused_el
            return promoted
        except Exception:
            return None

    def focused_element(self) -> UIElement | None:
        try:
            ctrl = self._auto.GetFocusedControl()
            if ctrl is None:
                return None
            return self._element_from_control(ctrl)
        except Exception:
            return None

    def all_elements(self, *, max_elements: int = 800, max_depth: int = 24) -> list[UIElement]:
        context = self._window_context()
        try:
            root = self._auto.GetForegroundControl()
        except Exception:
            return []
        if root is None:
            return []
        out: list[UIElement] = []
        queue: deque[tuple[Any, int]] = deque([(root, 0)])
        while queue and len(out) < max(1, min(2000, max_elements)):
            ctrl, depth = queue.popleft()
            element = self._element_from_control(ctrl, context=context)
            if element is not None and element.bbox.width > 0 and element.bbox.height > 0:
                out.append(element)
            if depth >= max_depth:
                continue
            try:
                children = ctrl.GetChildren() or []
            except Exception:
                children = []
            for child in children:
                queue.append((child, depth + 1))
        return out

    def search_elements(
        self,
        query: str,
        *,
        role: str = "",
        max_results: int = 18,
        elements: list[UIElement] | None = None,
    ) -> list[UIElement]:
        candidates = elements if elements is not None else self.all_elements()
        return rank_elements(candidates, query, role=role, max_results=max_results)


def score_element_match(element: UIElement, query: str, *, role: str = "") -> float:
    q_fold = normalize_text(query)
    role_fold = normalize_role(role) if role else ""
    if role_fold and normalize_role(element.role) != role_fold:
        return 0.0
    if not q_fold:
        return 1.0 if role_fold else 0.0
    name_fold = normalize_text(element.name)
    aid_fold = normalize_text(element.automation_id)
    cls_fold = normalize_text(element.class_name)
    role_name = normalize_text(element.role)

    score = 0.0
    if name_fold == q_fold:
        score += 100.0
    elif q_fold in name_fold:
        score += 62.0
    elif name_fold and name_fold in q_fold:
        score += 44.0
    if aid_fold and (aid_fold == q_fold or q_fold in aid_fold):
        score += 56.0
    if cls_fold and q_fold in cls_fold:
        score += 20.0
    if role_fold and role_name == normalize_role(role_fold):
        score += 28.0
    q_tokens = tokenize(query)
    hay_tokens = tokenize(f"{element.name} {element.automation_id} {element.role}")
    if q_tokens and hay_tokens:
        overlap = len(q_tokens & hay_tokens) / len(q_tokens)
        score += 38.0 * overlap
    if element.is_password:
        score -= 5.0
    return max(0.0, score)


def rank_elements(
    elements: list[UIElement],
    query: str,
    *,
    role: str = "",
    max_results: int = 18,
) -> list[UIElement]:
    scored: list[tuple[float, UIElement]] = []
    for element in elements:
        score = score_element_match(element, query, role=role)
        if score > 0.0:
            scored.append((score, element))
    scored.sort(key=lambda item: (-item[0], item[1].bbox.y, item[1].bbox.x))
    return [el for _, el in scored[: max(1, min(50, int(max_results)))]]


# ---------------------------------------------------------------------- anchors / verification helpers
def element_center(element: UIElement) -> tuple[int, int]:
    return element.bbox.center


def element_pressed_state(element: UIElement | None) -> str:
    if element is None:
        return ""
    value = (element.value or "").strip().casefold()
    if value in (TOGGLE_ON, TOGGLE_OFF):
        return value
    return ""


def anchor_matches_element(anchor: UIAElementAnchor, element: UIElement) -> bool:
    if anchor.runtime_id and element.runtime_id and anchor.runtime_id == element.runtime_id:
        return True
    if anchor.automation_id and element.automation_id and anchor.automation_id == element.automation_id:
        if not anchor.role or not element.role or normalize_role(anchor.role) == normalize_role(element.role):
            return True
    if anchor.name and normalize_text(anchor.name) == normalize_text(element.name):
        if not anchor.role or normalize_role(anchor.role) == normalize_role(element.role):
            return True
    return False


def score_anchor_candidate(anchor: UIAElementAnchor, element: UIElement, *, click_x: int = 0, click_y: int = 0) -> float:
    """Rank a live control against a recorded anchor; higher is better."""
    score = 0.0
    if anchor.runtime_id and element.runtime_id:
        if anchor.runtime_id == element.runtime_id:
            score += 64.0
        else:
            score -= 8.0
    if anchor.automation_id and element.automation_id:
        if anchor.automation_id == element.automation_id:
            score += 52.0
        elif normalize_text(anchor.automation_id) == normalize_text(element.automation_id):
            score += 44.0
    anchor_role = normalize_role(anchor.role)
    elem_role = normalize_role(element.role)
    if anchor_role and elem_role:
        if anchor_role == elem_role:
            score += 18.0
        else:
            score -= 10.0
    a_name = normalize_text(anchor.name)
    e_name = normalize_text(element.name)
    if a_name and e_name:
        if a_name == e_name:
            score += 38.0
        elif a_name in e_name or e_name in a_name:
            score += 20.0
        else:
            a_tokens = tokenize(anchor.name)
            e_tokens = tokenize(element.name)
            if a_tokens and e_tokens:
                overlap = len(a_tokens & e_tokens) / len(a_tokens | e_tokens)
                score += 26.0 * overlap
    if anchor.class_name and element.class_name and anchor.class_name == element.class_name:
        score += 12.0
    if anchor.control_type_id and element.control_type_id and anchor.control_type_id == element.control_type_id:
        score += 8.0
    if anchor.bbox.area > 0 and element.bbox.area > 0 and anchor.bbox.contains(click_x, click_y, pad=24):
        if element.bbox.contains(click_x, click_y, pad=32):
            score += 10.0
    elif anchor.bbox.area > 0 and element.bbox.area > 0:
        # Nearby geometry helps distinguish repeated toolbar controls but never dominates semantics.
        dist = anchor.bbox.distance_to(*element.bbox.center)
        score += max(0.0, 8.0 - min(8.0, dist / 180.0))
    if anchor.app_name and element.app_name and normalize_text(anchor.app_name) == normalize_text(element.app_name):
        score += 3.0
    if anchor.window_title and element.window_title and normalize_text(anchor.window_title) == normalize_text(element.window_title):
        score += 3.0
    return score


def resolve_anchor_live(
    backend: UIABackend,
    anchor: UIAElementAnchor,
    *,
    click_x: int = 0,
    click_y: int = 0,
    elements: list[UIElement] | None = None,
    min_score: float = 28.0,
    max_results: int = 80,
) -> tuple[UIElement | None, float, list[UIElement]]:
    """Locate the live element best matching an anchor using UIA search plus semantic scoring."""
    candidates: list[UIElement] = []
    if elements is not None:
        candidates = list(elements)
    else:
        queries: list[str] = []
        if anchor.name:
            queries.append(anchor.name)
        if anchor.automation_id:
            queries.append(anchor.automation_id)
        found_by_query: list[UIElement] = []
        for query in queries:
            try:
                found_by_query.extend(
                    backend.search_elements(query, role=anchor.role, max_results=max_results)
                )
            except Exception:
                pass
        seen: set[tuple[Any, ...]] = set()
        raw_candidates: list[UIElement] = []
        for el in found_by_query:
            key = (el.runtime_id, el.automation_id, el.name, el.bbox.x, el.bbox.y, el.bbox.width, el.bbox.height)
            if key not in seen:
                seen.add(key)
                raw_candidates.append(el)
        # Also include exact runtime_id matches when the high-level search missed a hidden sibling.
        if anchor.runtime_id and not any(el.runtime_id == anchor.runtime_id for el in raw_candidates):
            try:
                for el in backend.all_elements():
                    if el.runtime_id and el.runtime_id == anchor.runtime_id:
                        raw_candidates.append(el)
            except Exception:
                pass
        if not raw_candidates and not queries:
            try:
                raw_candidates = backend.all_elements()
            except Exception:
                raw_candidates = []
        candidates = raw_candidates

    best: UIElement | None = None
    best_score = -1e9
    for el in candidates:
        sc = score_anchor_candidate(anchor, el, click_x=click_x, click_y=click_y)
        if sc > best_score:
            best_score = sc
            best = el
    if best is None or best_score < min_score:
        return None, best_score, candidates
    return best, best_score, candidates


def wait_for_element(
    backend: UIABackend,
    anchor: UIAElementAnchor,
    *,
    timeout_ms: int = 1500,
    poll_ms: int = 80,
    click_x: int = 0,
    click_y: int = 0,
    min_score: float = 28.0,
) -> tuple[UIElement | None, float]:
    """Poll for a matching control; useful after UI transitions/animations."""
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    last_score = -1e9
    while True:
        found, score, _ = resolve_anchor_live(
            backend, anchor, click_x=click_x, click_y=click_y, min_score=min_score
        )
        last_score = score
        if found is not None:
            return found, score
        if time.monotonic() >= deadline:
            return None, last_score
        time.sleep(max(0.01, poll_ms / 1000.0))
