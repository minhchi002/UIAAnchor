"""Data models for UIAAnchor macros, anchors, post-conditions and replay results."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any

CURRENT_SCHEMA_VERSION = 2
CONTROL_FLOW_AND_DATA_ACTIONS = frozenset(
    {
        "if",
        "loop",
        "break",
        "continue",
        "set_var",
        "increment_var",
        "parse_int",
        "load_table",
        "write_table",
        "append_row",
        "export_csv",
    }
)

TOGGLE_ON = "pressed=on"
TOGGLE_OFF = "pressed=off"

_EDITABLE_ROLES = frozenset(
    {"edit", "textfield", "axtextfield", "axtextarea", "combobox", "searchbox", "document"}
)
_WEB_URL_PREFIXES = ("http://", "https://", "file://", "data:", "chrome://", "edge://", "about:")


def is_web_root_document(element: UIElement | None) -> bool:
    """Return True when a UIA element is a Chromium/Electron RootWebArea page document."""
    if element is None:
        return False
    role = (element.role or "").strip().casefold()
    if role.endswith("control"):
        role = role[:-7]
    if role != "document":
        return False
    if (element.automation_id or "").strip() == "RootWebArea":
        return True
    val = (element.value or "").strip().casefold()
    return bool(val and val.startswith(_WEB_URL_PREFIXES))
_OPPOSITE_POLARITY_PAIRS: tuple[tuple[str, str], ...] = (
    ("like", "unlike"),
    ("like", "dislike"),
    ("thich", "bo thich"),
    ("thich", "khong thich"),
    ("subscribe", "unsubscribe"),
    ("dang ky", "huy dang ky"),
    ("follow", "unfollow"),
    ("theo doi", "bo theo doi"),
    ("play", "pause"),
    ("phat", "tam dung"),
    ("mute", "unmute"),
    ("tat tieng", "bat tieng"),
    ("on", "off"),
    ("bat", "tat"),
    ("enable", "disable"),
    ("kich hoat", "vo hieu hoa"),
    ("show", "hide"),
    ("hien", "an"),
    ("expand", "collapse"),
    ("mo rong", "thu gon"),
    ("pin", "unpin"),
    ("ghim", "bo ghim"),
    ("lock", "unlock"),
    ("khoa", "mo khoa"),
)


def normalize_text(text: str) -> str:
    """Case-fold and strip Vietnamese/Unicode accents for fuzzy UIA matching."""
    raw = (text or "").casefold().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", raw)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip()


def tokenize(text: str, *, min_len: int = 2) -> set[str]:
    return {tok for tok in normalize_text(text).split() if len(tok) >= min_len}


_DYNAMIC_COUNTER_RE = re.compile(r"\(?[+-]?\d+(?:[.,]\d+)*%?\)?")


def compute_family_key(name: str) -> str:
    """Normalize dynamic counters (e.g. ``'Like 999'`` -> ``'like #'``) without merging opposite polarities."""
    norm = normalize_text(name)
    if not norm:
        return ""
    if not re.search(r"\d", norm):
        return norm
    replaced = _DYNAMIC_COUNTER_RE.sub("#", norm)
    collapsed = re.sub(r"\s+", " ", replaced).strip()
    if not re.search(r"[a-z]", collapsed):
        return ""
    return collapsed


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", normalize_text(text))


def _parse_pressed(value: str | None) -> str:
    raw = (value or "").strip().casefold()
    if raw in (TOGGLE_ON, "on", "true", "pressed", "checked"):
        return TOGGLE_ON
    if raw in (TOGGLE_OFF, "off", "false", "unpressed", "unchecked"):
        return TOGGLE_OFF
    return ""


def _int_field(raw: dict[str, Any], key: str, default: int) -> int:
    value = raw.get(key)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _word_phrase(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", normalize_text(text)).strip()


def _contains_phrase(words_text: str, phrase: str) -> bool:
    return bool(words_text and phrase and f" {phrase} " in f" {words_text} ")


def _opposite_polarity(name_a: str, name_b: str) -> bool:
    a_words = _word_phrase(name_a)
    b_words = _word_phrase(name_b)
    if not a_words or not b_words or a_words == b_words:
        return False
    for left, right in _OPPOSITE_POLARITY_PAIRS:
        if _contains_phrase(right, left):
            a_side = "right" if _contains_phrase(a_words, right) else ("left" if _contains_phrase(a_words, left) else "")
            b_side = "right" if _contains_phrase(b_words, right) else ("left" if _contains_phrase(b_words, left) else "")
        else:
            a_l, a_r = _contains_phrase(a_words, left), _contains_phrase(a_words, right)
            b_l, b_r = _contains_phrase(b_words, left), _contains_phrase(b_words, right)
            a_side = "left" if (a_l and not a_r) else ("right" if (a_r and not a_l) else "")
            b_side = "left" if (b_l and not b_r) else ("right" if (b_r and not b_l) else "")
        if a_side and b_side and a_side != b_side:
            return True
    return False


has_opposite_polarity = _opposite_polarity


def _parse_click_rel(raw: Any) -> list[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return []
    out: list[float] = []
    for value in raw[:2]:
        try:
            num = float(value)
        except (TypeError, ValueError):
            return []
        if not math.isfinite(num) or not (0.0 <= num <= 1.0):
            return []
        out.append(round(num, 4))
    return out if len(out) == 2 else []


def migrate_macro_data(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Migrate a macro dictionary from schema v1 (or unspecified) to schema v2."""
    data = dict(raw) if isinstance(raw, dict) else {}
    version = 1
    try:
        version = int(data.get("schema_version") or 1)
    except (TypeError, ValueError):
        version = 1
    if version < 1:
        version = 1
    raw_steps = data.get("steps")
    if isinstance(raw_steps, list):
        migrated_steps: list[Any] = []
        for item in raw_steps:
            if not isinstance(item, dict):
                continue
            step_copy = dict(item)
            anchor_raw = step_copy.get("anchor")
            if isinstance(anchor_raw, dict):
                anchor_copy = dict(anchor_raw)
                anchor_copy.setdefault("click_rel", [])
                anchor_copy.setdefault("window_bbox", {"x": 0, "y": 0, "width": 0, "height": 0})
                anchor_copy.setdefault("semantic_target", "")
                anchor_copy.setdefault("vlm_bbox", {"x": 0, "y": 0, "width": 0, "height": 0})
                anchor_copy.setdefault("container_name", "")
                anchor_copy.setdefault("container_role", "")
                anchor_copy.setdefault("container_automation_id", "")
                anchor_copy.setdefault("safe_click_rel", [])
                step_copy["anchor"] = anchor_copy
            step_copy.setdefault("clear_first", False)
            step_copy.setdefault("target_description", "")
            migrated_steps.append(step_copy)
        data["steps"] = migrated_steps
    data["schema_version"] = CURRENT_SCHEMA_VERSION if version <= CURRENT_SCHEMA_VERSION else version
    return data


@dataclass
class BBox:
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    @property
    def center(self) -> tuple[int, int]:
        return int(round(self.x + self.width / 2.0)), int(round(self.y + self.height / 2.0))

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    def contains(self, px: int, py: int, *, pad: int = 0) -> bool:
        return (
            self.x - pad <= px <= self.x + self.width + pad
            and self.y - pad <= py <= self.y + self.height + pad
        )

    def distance_to(self, px: int, py: int) -> float:
        cx, cy = self.center
        return math.hypot(px - cx, py - cy)

    def to_dict(self) -> dict[str, int]:
        return {"x": int(self.x), "y": int(self.y), "width": int(self.width), "height": int(self.height)}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> BBox:
        raw = data if isinstance(data, dict) else {}
        return cls(
            x=int(raw.get("x") or 0),
            y=int(raw.get("y") or 0),
            width=int(raw.get("width") or 0),
            height=int(raw.get("height") or 0),
        )


@dataclass
class UIElement:
    """Normalized snapshot of a Windows UIA control."""

    role: str = ""
    name: str = ""
    value: str = ""
    automation_id: str = ""
    runtime_id: str = ""
    control_type_id: int = 0
    class_name: str = ""
    bbox: BBox = field(default_factory=BBox)
    enabled: bool = True
    focused: bool = False
    is_password: bool = False
    app_name: str = ""
    window_title: str = ""
    source: str = "uia"
    container_name: str = ""
    container_role: str = ""
    container_automation_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "name": self.name,
            "value": self.value,
            "automation_id": self.automation_id,
            "runtime_id": self.runtime_id,
            "control_type_id": self.control_type_id,
            "class_name": self.class_name,
            "bbox": self.bbox.to_dict(),
            "enabled": self.enabled,
            "focused": self.focused,
            "is_password": self.is_password,
            "app_name": self.app_name,
            "window_title": self.window_title,
            "source": self.source,
            "container_name": self.container_name,
            "container_role": self.container_role,
            "container_automation_id": self.container_automation_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> UIElement:
        raw = data if isinstance(data, dict) else {}
        return cls(
            role=str(raw.get("role") or ""),
            name=str(raw.get("name") or ""),
            value=str(raw.get("value") or ""),
            automation_id=str(raw.get("automation_id") or ""),
            runtime_id=str(raw.get("runtime_id") or ""),
            control_type_id=int(raw.get("control_type_id") or 0),
            class_name=str(raw.get("class_name") or ""),
            bbox=BBox.from_dict(raw.get("bbox") if isinstance(raw.get("bbox"), dict) else {}),
            enabled=bool(raw.get("enabled", True)),
            focused=bool(raw.get("focused", False)),
            is_password=bool(raw.get("is_password", False)),
            app_name=str(raw.get("app_name") or ""),
            window_title=str(raw.get("window_title") or ""),
            source=str(raw.get("source") or "uia"),
            container_name=str(raw.get("container_name") or "")[:160],
            container_role=str(raw.get("container_role") or "")[:48],
            container_automation_id=str(raw.get("container_automation_id") or "")[:120],
        )


@dataclass
class UIAElementAnchor:
    """Semantic identity captured for a single control at record time."""

    name: str = ""
    role: str = ""
    automation_id: str = ""
    runtime_id: str = ""
    control_type_id: int = 0
    class_name: str = ""
    app_name: str = ""
    window_title: str = ""
    role_ordinal: int = 0
    bbox: BBox = field(default_factory=BBox)
    pressed_before: str = ""
    is_password: bool = False
    sensitive: bool = False
    ocr_text: str = ""
    ocr_bbox: BBox = field(default_factory=BBox)
    image_template: str = ""
    image_bbox: BBox = field(default_factory=BBox)
    image_offset: list[int] = field(default_factory=list)
    click_rel: list[float] = field(default_factory=list)
    window_bbox: BBox = field(default_factory=BBox)
    semantic_target: str = ""
    vlm_bbox: BBox = field(default_factory=BBox)
    container_name: str = ""
    container_role: str = ""
    container_automation_id: str = ""
    safe_click_rel: list[float] = field(default_factory=list)
    heal_count: int = 0
    last_heal_source: str = ""

    @classmethod
    def from_element(
        cls,
        element: UIElement,
        *,
        ordinal: int = 0,
        pressed_before: str = "",
        sensitive: bool = False,
        ocr_text: str = "",
        ocr_bbox: BBox | None = None,
        image_template: str = "",
        image_bbox: BBox | None = None,
        image_offset: list[int] | None = None,
        click_rel: list[float] | None = None,
        window_bbox: BBox | None = None,
        semantic_target: str = "",
        vlm_bbox: BBox | None = None,
        container_name: str | None = None,
        container_role: str | None = None,
        container_automation_id: str | None = None,
        safe_click_rel: list[float] | None = None,
    ) -> UIAElementAnchor:
        c_name = element.container_name if container_name is None else container_name
        c_role = element.container_role if container_role is None else container_role
        c_aid = element.container_automation_id if container_automation_id is None else container_automation_id
        return cls(
            name=(element.name or "").strip()[:160],
            role=(element.role or "").strip().casefold()[:48],
            automation_id=(element.automation_id or "").strip()[:120],
            runtime_id=(element.runtime_id or "").strip()[:80],
            control_type_id=int(element.control_type_id or 0),
            class_name=(element.class_name or "").strip()[:120],
            app_name=(element.app_name or "").strip()[:120],
            window_title=(element.window_title or "").strip()[:160],
            role_ordinal=int(ordinal or 0),
            bbox=BBox.from_dict(element.bbox.to_dict()),
            pressed_before=_parse_pressed(pressed_before or element.value),
            is_password=bool(element.is_password),
            sensitive=bool(sensitive),
            ocr_text=(ocr_text or "").strip()[:160],
            ocr_bbox=BBox.from_dict(ocr_bbox.to_dict()) if ocr_bbox is not None else BBox(),
            image_template=str(image_template or "")[:20000],
            image_bbox=BBox.from_dict(image_bbox.to_dict()) if image_bbox is not None else BBox(),
            image_offset=[int(v) for v in (image_offset or [])[:2]],
            click_rel=_parse_click_rel(click_rel),
            window_bbox=BBox.from_dict(window_bbox.to_dict()) if window_bbox is not None else BBox(),
            semantic_target=(semantic_target or "").strip()[:240],
            vlm_bbox=BBox.from_dict(vlm_bbox.to_dict()) if vlm_bbox is not None else BBox(),
            container_name=(c_name or "").strip()[:160],
            container_role=(c_role or "").strip().casefold()[:48],
            container_automation_id=(c_aid or "").strip()[:120],
            safe_click_rel=_parse_click_rel(safe_click_rel),
        )

    @property
    def display_name(self) -> str:
        return self.name or self.automation_id or self.semantic_target or self.role or "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "automation_id": self.automation_id,
            "runtime_id": self.runtime_id,
            "control_type_id": self.control_type_id,
            "class_name": self.class_name,
            "app_name": self.app_name,
            "window_title": self.window_title,
            "role_ordinal": self.role_ordinal,
            "bbox": self.bbox.to_dict(),
            "pressed_before": self.pressed_before,
            "is_password": self.is_password,
            "sensitive": self.sensitive,
            "ocr_text": self.ocr_text,
            "ocr_bbox": self.ocr_bbox.to_dict(),
            "image_template": self.image_template,
            "image_bbox": self.image_bbox.to_dict(),
            "image_offset": list(self.image_offset),
            "click_rel": list(self.click_rel),
            "window_bbox": self.window_bbox.to_dict(),
            "semantic_target": self.semantic_target,
            "vlm_bbox": self.vlm_bbox.to_dict(),
            "container_name": self.container_name,
            "container_role": self.container_role,
            "container_automation_id": self.container_automation_id,
            "safe_click_rel": list(self.safe_click_rel),
            "heal_count": int(self.heal_count),
            "last_heal_source": self.last_heal_source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> UIAElementAnchor:
        raw = data if isinstance(data, dict) else {}
        raw_offset = raw.get("image_offset")
        image_offset: list[int] = []
        if isinstance(raw_offset, (list, tuple)):
            for value in raw_offset[:2]:
                try:
                    image_offset.append(int(value))
                except (TypeError, ValueError):
                    pass
        return cls(
            name=str(raw.get("name") or ""),
            role=str(raw.get("role") or ""),
            automation_id=str(raw.get("automation_id") or ""),
            runtime_id=str(raw.get("runtime_id") or ""),
            control_type_id=int(raw.get("control_type_id") or 0),
            class_name=str(raw.get("class_name") or ""),
            app_name=str(raw.get("app_name") or ""),
            window_title=str(raw.get("window_title") or ""),
            role_ordinal=int(raw.get("role_ordinal") or 0),
            bbox=BBox.from_dict(raw.get("bbox") if isinstance(raw.get("bbox"), dict) else {}),
            pressed_before=_parse_pressed(raw.get("pressed_before")),
            is_password=bool(raw.get("is_password", False)),
            sensitive=bool(raw.get("sensitive", False)),
            ocr_text=str(raw.get("ocr_text") or "")[:160],
            ocr_bbox=BBox.from_dict(raw.get("ocr_bbox") if isinstance(raw.get("ocr_bbox"), dict) else {}),
            image_template=str(raw.get("image_template") or "")[:20000],
            image_bbox=BBox.from_dict(raw.get("image_bbox") if isinstance(raw.get("image_bbox"), dict) else {}),
            image_offset=image_offset,
            click_rel=_parse_click_rel(raw.get("click_rel")),
            window_bbox=BBox.from_dict(raw.get("window_bbox") if isinstance(raw.get("window_bbox"), dict) else {}),
            semantic_target=str(raw.get("semantic_target") or "")[:240],
            vlm_bbox=BBox.from_dict(raw.get("vlm_bbox") if isinstance(raw.get("vlm_bbox"), dict) else {}),
            container_name=str(raw.get("container_name") or "")[:160],
            container_role=str(raw.get("container_role") or "")[:48],
            container_automation_id=str(raw.get("container_automation_id") or "")[:120],
            safe_click_rel=_parse_click_rel(raw.get("safe_click_rel")),
            heal_count=max(0, _int_field(raw, "heal_count", 0)),
            last_heal_source=str(raw.get("last_heal_source") or "")[:32],
        )


@dataclass
class UIAPostCondition:
    """Expected UI state observed after a recorded action; checked again during replay."""

    expected_toggle_after: str = ""
    expected_focus_automation_id: str = ""
    expected_focus_name: str = ""
    expected_window_title: str = ""
    expected_value: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_toggle_after": self.expected_toggle_after,
            "expected_focus_automation_id": self.expected_focus_automation_id,
            "expected_focus_name": self.expected_focus_name,
            "expected_window_title": self.expected_window_title,
            "expected_value": self.expected_value,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> UIAPostCondition:
        raw = data if isinstance(data, dict) else {}
        return cls(
            expected_toggle_after=_parse_pressed(raw.get("expected_toggle_after")),
            expected_focus_automation_id=str(raw.get("expected_focus_automation_id") or ""),
            expected_focus_name=str(raw.get("expected_focus_name") or ""),
            expected_window_title=str(raw.get("expected_window_title") or ""),
            expected_value=str(raw.get("expected_value") or ""),
            note=str(raw.get("note") or ""),
        )

    def is_empty(self) -> bool:
        return not any(
            (
                self.expected_toggle_after,
                self.expected_focus_automation_id,
                self.expected_focus_name,
                self.expected_window_title,
                self.expected_value,
            )
        )


@dataclass
class MacroStep:
    step_index: int = 1
    action: str = "click"  # click | double_click | right_click | type_text | press_key | hotkey | scroll | if | loop | ...
    x: int = 0
    y: int = 0
    button: str = "left"
    text: str = ""
    key: str = ""
    keys: list[str] = field(default_factory=list)
    scroll_dx: int = 0
    scroll_dy: int = 0
    wait_before_ms: int = 0
    post_delay_ms: int = 120
    anchor: UIAElementAnchor | None = None
    post_condition: UIAPostCondition = field(default_factory=UIAPostCondition)
    sensitive: bool = False
    clear_first: bool = False
    meta: dict[str, Any] = field(default_factory=dict)
    # Schema v2 optional fields (omitted from serialized JSON when empty/default for flat steps)
    target_description: str = ""
    condition: dict[str, Any] = field(default_factory=dict)
    then_steps: list[MacroStep] = field(default_factory=list)
    elif_branches: list[dict[str, Any]] = field(default_factory=list)
    else_steps: list[MacroStep] = field(default_factory=list)
    loop_kind: str = ""  # count | while | until | for_each_row
    loop_count: int = 0
    max_iterations: int = 100
    loop_source: str = ""
    row_var: str = "row"
    body_steps: list[MacroStep] = field(default_factory=list)
    var_name: str = ""
    var_value: str = ""
    table_path: str = ""
    table_sheet: str = ""
    table_has_header: bool = True
    row_values: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "step_index": self.step_index,
            "action": self.action,
            "x": self.x,
            "y": self.y,
            "button": self.button,
            "text": self.text,
            "key": self.key,
            "keys": list(self.keys),
            "scroll_dx": self.scroll_dx,
            "scroll_dy": self.scroll_dy,
            "wait_before_ms": self.wait_before_ms,
            "post_delay_ms": self.post_delay_ms,
            "anchor": self.anchor.to_dict() if self.anchor is not None else None,
            "post_condition": self.post_condition.to_dict(),
            "sensitive": self.sensitive,
            "clear_first": self.clear_first,
            "meta": dict(self.meta),
        }
        if self.target_description:
            payload["target_description"] = self.target_description
        is_flow = (self.action or "").strip().casefold() in CONTROL_FLOW_AND_DATA_ACTIONS
        if is_flow or any(
            (
                self.condition,
                self.then_steps,
                self.elif_branches,
                self.else_steps,
                self.loop_kind,
                self.loop_count,
                self.loop_source,
                self.body_steps,
                self.var_name,
                self.var_value,
                self.table_path,
                self.table_sheet,
                self.row_values,
            )
        ):
            payload.update(
                {
                    "condition": dict(self.condition),
                    "then_steps": [s.to_dict() for s in self.then_steps],
                    "elif_branches": [
                        {
                            "condition": dict(br.get("condition") or {}),
                            "steps": [s.to_dict() for s in (br.get("steps") or [])],
                        }
                        for br in self.elif_branches
                    ],
                    "else_steps": [s.to_dict() for s in self.else_steps],
                    "loop_kind": self.loop_kind,
                    "loop_count": self.loop_count,
                    "max_iterations": self.max_iterations,
                    "loop_source": self.loop_source,
                    "row_var": self.row_var,
                    "body_steps": [s.to_dict() for s in self.body_steps],
                    "var_name": self.var_name,
                    "var_value": self.var_value,
                    "table_path": self.table_path,
                    "table_sheet": self.table_sheet,
                    "table_has_header": self.table_has_header,
                    "row_values": list(self.row_values),
                }
            )
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, default_index: int = 1) -> MacroStep:
        raw = data if isinstance(data, dict) else {}
        anchor_raw = raw.get("anchor")
        then_steps = [
            cls.from_dict(item, default_index=idx)
            for idx, item in enumerate(raw.get("then_steps") or [], start=1)
            if isinstance(item, dict)
        ]
        else_steps = [
            cls.from_dict(item, default_index=idx)
            for idx, item in enumerate(raw.get("else_steps") or [], start=1)
            if isinstance(item, dict)
        ]
        body_steps = [
            cls.from_dict(item, default_index=idx)
            for idx, item in enumerate(raw.get("body_steps") or [], start=1)
            if isinstance(item, dict)
        ]
        elif_branches: list[dict[str, Any]] = []
        for br in raw.get("elif_branches") or []:
            if not isinstance(br, dict):
                continue
            br_cond = dict(br.get("condition") or {}) if isinstance(br.get("condition"), dict) else {}
            br_steps = [
                cls.from_dict(item, default_index=idx)
                for idx, item in enumerate(br.get("steps") or [], start=1)
                if isinstance(item, dict)
            ]
            elif_branches.append({"condition": br_cond, "steps": br_steps})
        raw_rows = raw.get("row_values")
        row_values = [str(v) for v in raw_rows] if isinstance(raw_rows, (list, tuple)) else []
        return cls(
            step_index=_int_field(raw, "step_index", default_index),
            action=str(raw.get("action") or "click"),
            x=_int_field(raw, "x", 0),
            y=_int_field(raw, "y", 0),
            button=str(raw.get("button") or "left"),
            text=str(raw.get("text") or ""),
            key=str(raw.get("key") or ""),
            keys=[str(k) for k in (raw.get("keys") or []) if str(k)],
            scroll_dx=_int_field(raw, "scroll_dx", 0),
            scroll_dy=_int_field(raw, "scroll_dy", 0),
            wait_before_ms=_int_field(raw, "wait_before_ms", 0),
            post_delay_ms=_int_field(raw, "post_delay_ms", 120),
            anchor=UIAElementAnchor.from_dict(anchor_raw) if isinstance(anchor_raw, dict) else None,
            post_condition=UIAPostCondition.from_dict(
                raw.get("post_condition") if isinstance(raw.get("post_condition"), dict) else {}
            ),
            sensitive=bool(raw.get("sensitive", False)),
            clear_first=bool(raw.get("clear_first", False)),
            meta=dict(raw.get("meta") or {}) if isinstance(raw.get("meta"), dict) else {},
            target_description=str(raw.get("target_description") or "")[:240],
            condition=dict(raw.get("condition") or {}) if isinstance(raw.get("condition"), dict) else {},
            then_steps=then_steps,
            elif_branches=elif_branches,
            else_steps=else_steps,
            loop_kind=str(raw.get("loop_kind") or "").strip().casefold(),
            loop_count=_int_field(raw, "loop_count", 0),
            max_iterations=max(1, _int_field(raw, "max_iterations", 100)),
            loop_source=str(raw.get("loop_source") or ""),
            row_var=(str(raw.get("row_var") or "row").strip() or "row"),
            body_steps=body_steps,
            var_name=str(raw.get("var_name") or "").strip(),
            var_value=str(raw.get("var_value") or ""),
            table_path=str(raw.get("table_path") or ""),
            table_sheet=str(raw.get("table_sheet") or ""),
            table_has_header=bool(raw.get("table_has_header", True)),
            row_values=row_values,
        )


@dataclass
class UserMacro:
    macro_id: str = ""
    name: str = ""
    description: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    schema_version: int = CURRENT_SCHEMA_VERSION
    steps: list[MacroStep] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def new(cls, name: str, *, description: str = "", steps: list[MacroStep] | None = None) -> UserMacro:
        now = time.time()
        macro = cls(
            macro_id=uuid.uuid4().hex[:12],
            name=(name or "macro").strip(),
            description=description.strip(),
            created_at=now,
            updated_at=now,
            schema_version=CURRENT_SCHEMA_VERSION,
            steps=list(steps or []),
        )
        macro.reindex()
        return macro

    def reindex(self) -> None:
        for idx, step in enumerate(self.steps, start=1):
            step.step_index = idx
            for sub_idx, child in enumerate(step.then_steps, start=1):
                child.step_index = sub_idx
            for br in step.elif_branches:
                for sub_idx, child in enumerate(br.get("steps") or [], start=1):
                    child.step_index = sub_idx
            for sub_idx, child in enumerate(step.else_steps, start=1):
                child.step_index = sub_idx
            for sub_idx, child in enumerate(step.body_steps, start=1):
                child.step_index = sub_idx

    def summary_dict(self) -> dict[str, Any]:
        apps = sorted({s.anchor.app_name for s in self.steps if s.anchor and s.anchor.app_name})
        actions = sorted({s.action for s in self.steps if s.action})
        return {
            "macro_id": self.macro_id,
            "name": self.name,
            "description": self.description,
            "schema_version": self.schema_version,
            "steps": len(self.steps),
            "actions": actions,
            "apps": apps,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "macro_id": self.macro_id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "steps": [step.to_dict() for step in self.steps],
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> UserMacro:
        raw = migrate_macro_data(data if isinstance(data, dict) else {})
        steps = [
            MacroStep.from_dict(item, default_index=idx)
            for idx, item in enumerate(raw.get("steps") or [], start=1)
            if isinstance(item, dict)
        ]
        macro = cls(
            macro_id=str(raw.get("macro_id") or uuid.uuid4().hex[:12]),
            name=str(raw.get("name") or "macro"),
            description=str(raw.get("description") or ""),
            created_at=float(raw.get("created_at") or time.time()),
            updated_at=float(raw.get("updated_at") or time.time()),
            schema_version=int(raw.get("schema_version") or CURRENT_SCHEMA_VERSION),
            steps=steps,
            meta=dict(raw.get("meta") or {}) if isinstance(raw.get("meta"), dict) else {},
        )
        macro.reindex()
        return macro


@dataclass
class ReplayResult:
    ok: bool = False
    status: str = "failed"  # completed | paused | failed
    macro_id: str = ""
    macro_name: str = ""
    steps_done: int = 0
    total_steps: int = 0
    paused_on_step: int = 0
    reason: str = ""
    dry_run: bool = False
    log: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "macro_id": self.macro_id,
            "macro_name": self.macro_name,
            "steps_done": self.steps_done,
            "total_steps": self.total_steps,
            "paused_on_step": self.paused_on_step,
            "reason": self.reason,
            "dry_run": self.dry_run,
            "log": list(self.log),
        }


def compute_step_fingerprint(step: MacroStep) -> str:
    """Return a deterministic 16-hex SHA-256 fingerprint for a single MacroStep."""
    raw = json.dumps(step.to_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def compute_macro_revision(macro: UserMacro) -> str:
    """Return a deterministic 16-hex SHA-256 revision hash ignoring timestamps."""
    payload = {
        "name": macro.name,
        "description": macro.description,
        "steps": [step.to_dict() for step in macro.steps],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
