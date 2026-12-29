"""Self-healing UIA locator logic invoked after a successful fallback match."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from uia_anchor.models import (
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIElement,
    has_opposite_polarity,
    normalize_text,
    tokenize,
)
from uia_anchor.uia_backend import UIABackend, normalize_role
from uia_anchor.verify import compute_role_ordinal, is_sensitive_context

_ROLE_FAMILIES: tuple[frozenset[str], ...] = (
    frozenset({"button", "splitbutton", "menuitem", "hyperlink", "tabitem"}),
    frozenset({"edit", "textfield", "axtextfield", "axtextarea", "combobox", "searchbox", "document"}),
    frozenset({"checkbox", "radiobutton", "togglebutton"}),
    frozenset({"listitem", "treeitem", "dataitem"}),
)
_GENERIC_ROLES = frozenset({"", "unknown", "ocr", "image", "group", "custom", "text", "pane"})
_ROOT_CONTAINER_ROLES = frozenset({"window", "desktop", "pane"})


@dataclass
class SelfHealOutcome:
    """Summary of one self-healing attempt."""

    healed: bool = False
    reason: str = ""
    fallback_source: str = ""
    fallback_confidence: float = 0.0
    uia_score: float = 0.0
    changed_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "healed": self.healed,
            "reason": self.reason,
            "fallback_source": self.fallback_source,
            "fallback_confidence": round(float(self.fallback_confidence), 4),
            "uia_score": round(float(self.uia_score), 1),
            "changed_fields": list(self.changed_fields),
        }


def normalize_fallback_confidence(source: str, raw_score: float) -> float:
    """Normalize OCR (0..100), image (0..1), and VLM (0..1) scores onto ``[0.0, 1.0]``."""
    val = float(raw_score or 0.0)
    if (source or "").casefold() == "ocr" and val > 1.0:
        val = val / 100.0
    return max(0.0, min(1.0, val))


def min_confidence_for_source(source: str, *, vlm_min_confidence: float = 0.55) -> float:
    src = (source or "").casefold()
    if src == "ocr":
        return 0.72
    if src == "image_template":
        return 0.85
    if src == "vlm":
        return max(0.65, float(vlm_min_confidence))
    return 1.0


def roles_compatible_for_heal(old_role: str, new_role: str) -> bool:
    old_n = normalize_role(old_role)
    new_n = normalize_role(new_role)
    if not old_n or old_n in _GENERIC_ROLES or new_n in _GENERIC_ROLES:
        return True
    if old_n == new_n:
        return True
    for family in _ROLE_FAMILIES:
        if old_n in family and new_n in family:
            return True
    return False


def _score_heal_candidate(anchor: UIAElementAnchor, candidate: UIElement, point: tuple[int, int]) -> float:
    score = 0.0
    if candidate.automation_id:
        score += 22.0
    if candidate.name:
        score += 18.0
    if candidate.runtime_id:
        score += 12.0
    if candidate.class_name:
        score += 6.0
    if anchor.role and candidate.role:
        if normalize_role(anchor.role) == normalize_role(candidate.role):
            score += 16.0
        elif roles_compatible_for_heal(anchor.role, candidate.role):
            score += 8.0
    a_name = normalize_text(anchor.name)
    c_name = normalize_text(candidate.name)
    if a_name and c_name:
        if a_name == c_name:
            score += 24.0
        elif a_name in c_name or c_name in a_name:
            score += 14.0
        else:
            at = tokenize(anchor.name)
            ct = tokenize(candidate.name)
            if at and ct:
                overlap = len(at & ct) / max(1, len(at | ct))
                score += 18.0 * overlap
    if candidate.bbox.contains(int(point[0]), int(point[1]), pad=4):
        score += 10.0
    return score


def _probe_candidate(backend: UIABackend, point: tuple[int, int]) -> UIElement | None:
    px, py = int(point[0]), int(point[1])
    try:
        hit = backend.probe_element_at_point(px, py)
    except Exception:
        hit = None
    if hit is not None:
        return hit
    try:
        elements = backend.all_elements()
    except Exception:
        return None
    containing = [el for el in elements if el.enabled and el.bbox.area > 0 and el.bbox.contains(px, py, pad=4)]
    if not containing:
        return None
    return min(containing, key=lambda el: el.bbox.area)


def _live_window_bbox(backend: UIABackend) -> BBox:
    getter = getattr(backend, "foreground_window_bbox", None)
    if not callable(getter):
        return BBox()
    try:
        raw = getter()
        return BBox.from_dict(raw.to_dict()) if isinstance(raw, BBox) else BBox()
    except Exception:
        return BBox()


def attempt_self_heal(
    backend: UIABackend,
    step: MacroStep,
    resolved: UIElement,
    point: tuple[int, int],
    *,
    fallback_confidence: float,
    min_uia_score: float = 30.0,
    vlm_min_confidence: float = 0.55,
) -> SelfHealOutcome:
    """Re-probe UIA at a fallback-matched point and safely heal the stored anchor in place."""
    source = (resolved.source or "").casefold()
    norm_conf = normalize_fallback_confidence(source, fallback_confidence)
    outcome = SelfHealOutcome(
        healed=False,
        fallback_source=source,
        fallback_confidence=norm_conf,
    )
    anchor = step.anchor
    if anchor is None:
        outcome.reason = "no_anchor"
        return outcome
    if source not in ("ocr", "image_template", "vlm"):
        outcome.reason = "not_fallback_source"
        return outcome
    if step.sensitive or anchor.sensitive or anchor.is_password:
        outcome.reason = "sensitive_step"
        return outcome
    min_conf = min_confidence_for_source(source, vlm_min_confidence=vlm_min_confidence)
    if norm_conf < min_conf:
        outcome.reason = "low_fallback_confidence"
        return outcome

    candidate = _probe_candidate(backend, point)
    if candidate is None:
        outcome.reason = "no_uia_control_at_point"
        return outcome
    if not candidate.enabled:
        outcome.reason = "candidate_disabled"
        return outcome
    if is_sensitive_context(candidate, window_title=candidate.window_title, app_name=candidate.app_name):
        outcome.reason = "sensitive_candidate"
        return outcome

    cand_role = normalize_role(candidate.role)
    if cand_role in _ROOT_CONTAINER_ROLES:
        outcome.reason = "oversized_container"
        return outcome
    if cand_role in ("group", "custom", "document") and candidate.bbox.area > 160_000:
        outcome.reason = "oversized_container"
        return outcome
    win_bbox = _live_window_bbox(backend)
    if win_bbox.area > 0 and candidate.bbox.area > win_bbox.area * 0.45:
        outcome.reason = "oversized_container"
        return outcome

    if anchor.name and candidate.name and has_opposite_polarity(anchor.name, candidate.name):
        outcome.reason = "opposite_polarity"
        return outcome
    if not roles_compatible_for_heal(anchor.role, candidate.role):
        outcome.reason = "incompatible_role"
        return outcome
    if not any((candidate.automation_id, candidate.name, candidate.runtime_id)):
        outcome.reason = "missing_uia_identity"
        return outcome

    uia_score = _score_heal_candidate(anchor, candidate, point)
    outcome.uia_score = uia_score
    if uia_score < float(min_uia_score):
        outcome.reason = "low_uia_candidate_score"
        return outcome

    changed: list[str] = []
    old_w = int(anchor.bbox.width) if isinstance(anchor.bbox, BBox) else 0
    old_h = int(anchor.bbox.height) if isinstance(anchor.bbox, BBox) else 0
    if candidate.bbox.area > 0 and candidate.bbox != anchor.bbox:
        anchor.bbox = BBox.from_dict(candidate.bbox.to_dict())
        changed.append("bbox")
        if (
            anchor.safe_click_rel
            and old_w > 0
            and old_h > 0
            and (
                abs(candidate.bbox.width - old_w) > old_w * 0.4
                or abs(candidate.bbox.height - old_h) > old_h * 0.4
            )
        ):
            anchor.safe_click_rel = []
            changed.append("safe_click_rel")
    for field_name in (
        "runtime_id",
        "automation_id",
        "name",
        "role",
        "control_type_id",
        "class_name",
        "container_name",
        "container_role",
        "container_automation_id",
    ):
        new_val = getattr(candidate, field_name)
        if new_val and getattr(anchor, field_name) != new_val:
            setattr(anchor, field_name, new_val)
            changed.append(field_name)
    if win_bbox.area > 0 and win_bbox != anchor.window_bbox:
        anchor.window_bbox = win_bbox
        changed.append("window_bbox")
    if anchor.role_ordinal > 0:
        try:
            new_ord = compute_role_ordinal(backend.all_elements(), candidate)
            if new_ord > 0 and new_ord != anchor.role_ordinal:
                anchor.role_ordinal = new_ord
                changed.append("role_ordinal")
        except Exception:
            pass

    if source == "ocr" and resolved.bbox.area > 0 and resolved.bbox != anchor.ocr_bbox:
        anchor.ocr_bbox = BBox.from_dict(resolved.bbox.to_dict())
        changed.append("ocr_bbox")
    elif source == "image_template" and anchor.image_bbox.area > 0:
        if len(anchor.image_offset) >= 2:
            off_x, off_y = int(anchor.image_offset[0]), int(anchor.image_offset[1])
        else:
            off_x, off_y = anchor.image_bbox.width // 2, anchor.image_bbox.height // 2
        new_img_bbox = BBox(
            int(point[0]) - off_x,
            int(point[1]) - off_y,
            anchor.image_bbox.width,
            anchor.image_bbox.height,
        )
        if new_img_bbox != anchor.image_bbox:
            anchor.image_bbox = new_img_bbox
            changed.append("image_bbox")
    elif source == "vlm" and resolved.bbox.area > 0 and resolved.bbox != anchor.vlm_bbox:
        anchor.vlm_bbox = BBox.from_dict(resolved.bbox.to_dict())
        changed.append("vlm_bbox")

    if changed:
        anchor.heal_count = int(getattr(anchor, "heal_count", 0) or 0) + 1
        anchor.last_heal_source = source
    outcome.healed = bool(changed)
    outcome.changed_fields = changed
    outcome.reason = "healed" if changed else "unchanged"
    return outcome
