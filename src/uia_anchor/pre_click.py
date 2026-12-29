"""Real-time pre-click verifier across UIA, OCR, image-template, VLM, and coordinate lanes.

Protects against:
- Unintended clicks on overlapping child buttons/icons covering a larger control.
- Accidentally dodging an intentional click on a child icon such as Close/More/Emoji.
- Unexpectedly clicking into password or sensitive fields during fallback/coordinate replay.
- Clicking disabled controls or foreign top-level covering windows.
- Repeating clicks forever against a failing target inside loops (ClickCircuitBreaker).

Preserves negative multi-monitor coordinates natively and never imports tkinter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from uia_anchor.models import MacroStep, UIElement, normalize_text
from uia_anchor.uia_backend import (
    _INTERACTIVE_BLOCKER_ROLES,
    UIABackend,
    anchor_matches_element,
    normalize_role,
    safe_click_point,
)
from uia_anchor.verify import is_sensitive_context

_CHILD_INTENT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"x", "close", "dong", "clear", "xoa", "dismiss"}),
    frozenset({"more", "menu", "options", "them", "tuy chon", "overflow"}),
    frozenset({"emoji", "sticker", "gif", "bieu tuong cam xuc"}),
    frozenset({"send", "gui", "submit"}),
)
_CLOSE_GLYPHS = ("×", "✕", "✖")
_MORE_GLYPHS = ("⋮", "⋯", "...")
_NON_INTERACTIVE_ROLES = frozenset({"", "unknown", "window", "pane", "group", "custom", "text"})


@dataclass
class PreClickDecision:
    """Outcome of verifying and optionally adjusting a planned click point."""

    ok: bool = True
    point: tuple[int, int] = (0, 0)
    raw_point: tuple[int, int] = (0, 0)
    adjusted: bool = False
    reason: str = ""
    event: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    learned_safe_rel: list[float] = field(default_factory=list)


def _intent_buckets(text: str) -> set[int]:
    raw = (text or "").strip()
    if not raw:
        return set()
    buckets: set[int] = set()
    if any(g in raw for g in _CLOSE_GLYPHS):
        buckets.add(0)
    if any(g in raw for g in _MORE_GLYPHS):
        buckets.add(1)
    norm = normalize_text(raw)
    words = set(norm.split())
    for idx, group in enumerate(_CHILD_INTENT_GROUPS):
        if norm in group or any(token in group for token in words):
            buckets.add(idx)
        elif any(" " in phrase and phrase in norm for phrase in group):
            buckets.add(idx)
    return buckets


def is_intentional_child_target(
    step: MacroStep,
    hit: UIElement,
    resolved: UIElement | None = None,
) -> bool:
    """Return True when the step explicitly targets this child control (so never dodge it)."""
    _ = resolved
    anchor = step.anchor
    if anchor is not None:
        if anchor_matches_element(anchor, hit):
            return True
        anchor_label = (anchor.name or step.target_description or "").strip()
        hit_label = (hit.name or hit.automation_id or "").strip()
        if anchor_label and hit_label:
            a_buckets = _intent_buckets(anchor_label)
            h_buckets = _intent_buckets(hit_label)
            if a_buckets and h_buckets and (a_buckets & h_buckets):
                if anchor.bbox.area <= 0 or anchor.bbox.area <= max(3600, int(hit.bbox.area * 2.5)):
                    return True
    has_uia_anchor = anchor is not None and any((anchor.name, anchor.automation_id, anchor.runtime_id))
    if not has_uia_anchor and step.target_description and hit.name:
        if normalize_text(hit.name) in normalize_text(step.target_description):
            return True
    return False


def verify_and_adjust_click_point(
    backend: UIABackend | None,
    step: MacroStep,
    resolved: UIElement | None,
    *,
    candidates: list[UIElement] | None = None,
    check_obstruction: bool = False,
) -> PreClickDecision:
    """Verify a planned click point live across UIA, OCR, image, VLM, and coordinate lanes."""
    anchor = step.anchor
    eff_rel: list[float] | None = None
    if anchor is not None:
        if len(anchor.safe_click_rel) == 2:
            eff_rel = list(anchor.safe_click_rel)
        elif anchor.click_rel:
            eff_rel = list(anchor.click_rel)

    pool = list(candidates or [])
    if resolved is not None and resolved.bbox.area > 0:
        src = (resolved.source or "uia").casefold()
        if src == "uia":
            raw_pt = safe_click_point(resolved, siblings=[], click_rel=anchor.click_rel if anchor is not None else None)
            safe_pt = safe_click_point(resolved, siblings=pool, click_rel=eff_rel)
        else:
            raw_pt = resolved.bbox.center
            if eff_rel and (resolved.bbox.width >= 48 or resolved.bbox.height >= 28):
                safe_pt = safe_click_point(resolved, siblings=[], click_rel=eff_rel)
            else:
                safe_pt = resolved.bbox.center
    else:
        raw_pt = (int(step.x), int(step.y))
        safe_pt = (int(step.x), int(step.y))

    blocker_hit: UIElement | None = None
    if backend is not None:
        step_allows_sensitive = bool(
            step.sensitive or (anchor is not None and (anchor.sensitive or anchor.is_password))
        )
        src = (resolved.source or "uia").casefold() if resolved is not None else ""
        check_child_blocker = bool(
            resolved is not None
            and resolved.bbox.area > 0
            and (src != "vlm" or resolved.bbox.area >= 400)
        )
        for _ in range(3):
            try:
                hit = backend.probe_element_at_point(int(safe_pt[0]), int(safe_pt[1]))
            except Exception:
                hit = None
            if hit is None:
                break
            if not step_allows_sensitive and is_sensitive_context(
                hit, window_title=hit.window_title, app_name=hit.app_name
            ):
                return PreClickDecision(
                    ok=False,
                    point=(int(safe_pt[0]), int(safe_pt[1])),
                    raw_point=(int(raw_pt[0]), int(raw_pt[1])),
                    reason="unexpected_sensitive_target",
                    event="unexpected_sensitive_target",
                    detail={
                        "point": [int(safe_pt[0]), int(safe_pt[1])],
                        "hit_role": hit.role,
                        "hit_is_password": bool(hit.is_password),
                    },
                )
            if (
                (resolved is None or src != "uia")
                and not hit.enabled
                and normalize_role(hit.role) not in _NON_INTERACTIVE_ROLES
            ):
                return PreClickDecision(
                    ok=False,
                    point=(int(safe_pt[0]), int(safe_pt[1])),
                    raw_point=(int(raw_pt[0]), int(raw_pt[1])),
                    reason="target_disabled",
                    event="target_disabled",
                    detail={"point": [int(safe_pt[0]), int(safe_pt[1])], "hit_role": hit.role},
                )
            if (
                check_child_blocker
                and resolved is not None
                and hit.enabled
                and normalize_role(hit.role) in _INTERACTIVE_BLOCKER_ROLES
                and 0 < hit.bbox.area < resolved.bbox.area * 0.95
                and (
                    (hit.runtime_id and resolved.runtime_id and hit.runtime_id != resolved.runtime_id)
                    or hit.bbox != resolved.bbox
                )
                and not is_intentional_child_target(step, hit, resolved)
            ):
                if blocker_hit is None:
                    blocker_hit = hit
                pool.append(hit)
                next_pt = safe_click_point(resolved, siblings=pool, click_rel=eff_rel)
                if next_pt == safe_pt or hit.bbox.contains(next_pt[0], next_pt[1], pad=2):
                    return PreClickDecision(
                        ok=False,
                        point=(int(safe_pt[0]), int(safe_pt[1])),
                        raw_point=(int(raw_pt[0]), int(raw_pt[1])),
                        reason="blocked_by_child_control",
                        event="blocked_by_child_control",
                        detail={
                            "original": [int(raw_pt[0]), int(raw_pt[1])],
                            "safe": None,
                            "blocker_role": hit.role,
                            "blocker_name": hit.name[:80],
                        },
                    )
                safe_pt = next_pt
                continue
            break

        if blocker_hit is None and safe_pt != raw_pt and resolved is not None:
            for sib in pool:
                if (
                    sib.enabled
                    and normalize_role(sib.role) in _INTERACTIVE_BLOCKER_ROLES
                    and 0 < sib.bbox.area < resolved.bbox.area * 0.95
                    and sib.bbox.contains(raw_pt[0], raw_pt[1], pad=2)
                    and not is_intentional_child_target(step, sib, resolved)
                ):
                    blocker_hit = sib
                    break

        if check_obstruction:
            obs_fn = getattr(backend, "check_point_obstruction", None)
            if callable(obs_fn):
                try:
                    obs = obs_fn(int(safe_pt[0]), int(safe_pt[1]))
                except Exception:
                    obs = None
                if isinstance(obs, dict) and obs.get("obstructed"):
                    return PreClickDecision(
                        ok=False,
                        point=(int(safe_pt[0]), int(safe_pt[1])),
                        raw_point=(int(raw_pt[0]), int(raw_pt[1])),
                        reason="window_obstructed",
                        event="window_obstructed",
                        detail={
                            "covering_title": str(obs.get("covering_title") or "")[:80],
                            "point": [int(safe_pt[0]), int(safe_pt[1])],
                        },
                    )

    learned_safe_rel: list[float] = []
    if blocker_hit is not None and resolved is not None and resolved.bbox.width > 0 and resolved.bbox.height > 0:
        rx = round(max(0.0, min(1.0, (safe_pt[0] - resolved.bbox.x) / float(resolved.bbox.width))), 4)
        ry = round(max(0.0, min(1.0, (safe_pt[1] - resolved.bbox.y) / float(resolved.bbox.height))), 4)
        learned_safe_rel = [rx, ry]

    detail: dict[str, Any] = {}
    if blocker_hit is not None:
        detail = {
            "original": [int(raw_pt[0]), int(raw_pt[1])],
            "safe": [int(safe_pt[0]), int(safe_pt[1])],
            "blocker_role": blocker_hit.role,
            "blocker_name": blocker_hit.name[:80],
        }
    return PreClickDecision(
        ok=True,
        point=(int(safe_pt[0]), int(safe_pt[1])),
        raw_point=(int(raw_pt[0]), int(raw_pt[1])),
        adjusted=blocker_hit is not None,
        event="cross_role_blocker_guarded" if blocker_hit is not None else "",
        detail=detail,
        learned_safe_rel=learned_safe_rel,
    )


@dataclass
class ClickCircuitBreaker:
    """Trips after consecutive failures on the same target signature inside a run or loop."""

    max_failures: int = 3
    _counts: dict[str, int] = field(default_factory=dict)
    _last_reasons: dict[str, str] = field(default_factory=dict)

    def record_success(self, sig: str) -> None:
        if sig:
            self._counts.pop(sig, None)
            self._last_reasons.pop(sig, None)

    def record_failure(self, sig: str, reason: str = "") -> bool:
        key = sig or "__default__"
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        if reason:
            self._last_reasons[key] = reason
        return count >= max(1, int(self.max_failures))

    def failure_count(self, sig: str) -> int:
        return self._counts.get(sig or "__default__", 0)

    def reset(self) -> None:
        self._counts.clear()
        self._last_reasons.clear()
