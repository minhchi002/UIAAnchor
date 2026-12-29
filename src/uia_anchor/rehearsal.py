"""Read-only pre-flight rehearsal and target explanation helpers for UIAAnchor.

Never instantiates an InputDriver, never clicks or types, never mutates macro steps,
and never clears or modifies persisted pause checkpoints. Never imports tkinter.
"""

from __future__ import annotations

import math
from typing import Any

from uia_anchor.models import (
    CONTROL_FLOW_AND_DATA_ACTIONS,
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIElement,
    UserMacro,
    compute_macro_revision,
    is_web_root_document,
    normalize_text,
)
from uia_anchor.pre_click import verify_and_adjust_click_point
from uia_anchor.uia_backend import (
    UIABackend,
    element_pressed_state,
    is_ambiguous_resolution,
    resolve_anchor_live,
    safe_click_point,
    score_candidates_with_ordinals,
)
from uia_anchor.validation import validate_macro
from uia_anchor.variables import render_step_for_execution

_CLICK_ACTIONS = frozenset({"click", "double_click", "right_click"})


def _live_window_context(backend: UIABackend) -> tuple[str, str]:
    getter = getattr(backend, "foreground_window_context", None)
    if not callable(getter):
        return "", ""
    try:
        raw = getter()
        if isinstance(raw, (tuple, list)) and len(raw) >= 2:
            return str(raw[0] or ""), str(raw[1] or "")
    except Exception:
        pass
    return "", ""


def _live_window_bbox(backend: UIABackend) -> BBox:
    getter = getattr(backend, "foreground_window_bbox", None)
    if not callable(getter):
        return BBox()
    try:
        raw = getter()
        return BBox.from_dict(raw.to_dict()) if isinstance(raw, BBox) else BBox()
    except Exception:
        return BBox()


def _anchor_ref_point(anchor: UIAElementAnchor, step: MacroStep) -> tuple[int, int]:
    if anchor.image_template and anchor.image_bbox.area > 0:
        if len(anchor.image_offset) >= 2:
            return (
                int(anchor.image_bbox.x + anchor.image_offset[0]),
                int(anchor.image_bbox.y + anchor.image_offset[1]),
            )
        return anchor.image_bbox.center
    if anchor.ocr_text and anchor.ocr_bbox.area > 0:
        return anchor.ocr_bbox.center
    if anchor.bbox.area > 0:
        return anchor.bbox.center
    return int(step.x), int(step.y)


def _translated_ref(backend: UIABackend, anchor: UIAElementAnchor, step: MacroStep) -> tuple[int, int]:
    bx, by = _anchor_ref_point(anchor, step)
    rec_win = anchor.window_bbox
    if rec_win.width <= 0 or rec_win.height <= 0:
        return bx, by
    live_win = _live_window_bbox(backend)
    if live_win.width <= 0 or live_win.height <= 0:
        return bx, by
    if anchor.app_name:
        live_app, _ = _live_window_context(backend)
        if live_app and normalize_text(live_app) != normalize_text(anchor.app_name):
            return bx, by
    rel_x = (bx - rec_win.x) / float(rec_win.width)
    rel_y = (by - rec_win.y) / float(rec_win.height)
    return (
        int(round(live_win.x + rel_x * live_win.width)),
        int(round(live_win.y + rel_y * live_win.height)),
    )


def _probe_ocr(ocr_backend: Any, anchor: UIAElementAnchor, prefer_point: tuple[int, int]) -> UIElement | None:
    if ocr_backend is None or not (anchor.ocr_text or "").strip():
        return None
    try:
        match = ocr_backend.find_text(anchor.ocr_text, prefer_point=prefer_point)
    except Exception:
        return None
    if match is None:
        return None
    bbox = getattr(match, "bbox", None)
    if bbox is None:
        return None
    try:
        bbox_obj = BBox.from_dict(bbox.to_dict() if hasattr(bbox, "to_dict") else dict(bbox))
    except Exception:
        return None
    if bbox_obj.area <= 0:
        return None
    return UIElement(
        role="ocr",
        name=str(getattr(match, "text", "") or anchor.ocr_text)[:160],
        value=str(round(float(getattr(match, "score", 85.0) or 85.0), 1)),
        bbox=bbox_obj,
        enabled=True,
        source="ocr",
    )


def _probe_image(image_backend: Any, anchor: UIAElementAnchor, prefer_point: tuple[int, int]) -> UIElement | None:
    if image_backend is None or not (anchor.image_template or "").strip():
        return None
    try:
        match = image_backend.find_template(anchor.image_template, prefer_point=prefer_point)
    except Exception:
        return None
    if match is None:
        return None
    bbox = getattr(match, "bbox", None)
    if bbox is None:
        return None
    try:
        bbox_obj = BBox.from_dict(bbox.to_dict() if hasattr(bbox, "to_dict") else dict(bbox))
    except Exception:
        return None
    if bbox_obj.area <= 0:
        return None
    img_scale = float(getattr(match, "scale", 1.0) or 1.0)
    if len(anchor.image_offset) >= 2:
        ox = int(round(int(anchor.image_offset[0]) * img_scale))
        oy = int(round(int(anchor.image_offset[1]) * img_scale))
    else:
        ox, oy = bbox_obj.width // 2, bbox_obj.height // 2
    cx, cy = bbox_obj.x + ox, bbox_obj.y + oy
    return UIElement(
        role="image",
        name="image_template",
        value=str(round(float(getattr(match, "score", 0.0) or 0.0), 4)),
        bbox=BBox(cx - 2, cy - 2, 4, 4),
        enabled=True,
        source="image_template",
    )


def _probe_vlm(
    vlm_backend: Any,
    anchor: UIAElementAnchor,
    step: MacroStep,
    prefer_point: tuple[int, int],
    *,
    enabled: bool,
    min_confidence: float,
) -> UIElement | None:
    if not enabled or vlm_backend is None:
        return None
    desc = (step.target_description or anchor.semantic_target or "").strip()
    if not desc:
        return None
    try:
        match = vlm_backend.locate(desc, prefer_point=prefer_point, min_confidence=min_confidence)
    except Exception:
        return None
    if match is None:
        return None
    conf = float(getattr(match, "confidence", 0.0) or 0.0)
    if conf < float(min_confidence):
        return None
    bbox = getattr(match, "bbox", None)
    if bbox is None:
        return None
    try:
        bbox_obj = BBox.from_dict(bbox.to_dict() if hasattr(bbox, "to_dict") else dict(bbox))
    except Exception:
        return None
    if bbox_obj.area <= 0:
        return None
    return UIElement(
        role=str(getattr(match, "role", "") or "vlm"),
        name=str(getattr(match, "label", "") or "")[:160],
        value=str(round(conf, 4)),
        bbox=bbox_obj,
        enabled=True,
        source="vlm",
    )


def _format_explanation(report: dict[str, Any]) -> str:
    status = report.get("status", "unknown")
    target = report.get("target") or report.get("action") or "step"
    source = report.get("source") or "none"
    role = report.get("role") or ""
    container = report.get("container") or ""
    reason = report.get("reason") or ""
    pt = report.get("planned_point")
    bits = [f"[{status}] {report.get('action', '')} -> {target}"]
    if role:
        bits.append(f"({role})")
    if container:
        bits.append(f"in [{container}]")
    if source and source != "none":
        bits.append(f"via {source}")
    if pt:
        bits.append(f"at ({pt[0]}, {pt[1]})")
    if report.get("score"):
        bits.append(f"score={report['score']}")
    if report.get("runner_up_margin") is not None:
        bits.append(f"margin={report['runner_up_margin']}")
    if reason:
        bits.append(f"reason={reason}")
    return " ".join(bits)


def explain_step_target(
    backend: UIABackend,
    step: MacroStep,
    *,
    min_score: float = 28.0,
    drift_pause_threshold_px: float = 48.0,
    strict_window: bool = False,
    idempotent_toggles: bool = False,
    idempotent_typing: bool = False,
    check_obstruction: bool = True,
    ocr_backend: Any = None,
    image_backend: Any = None,
    vlm_backend: Any = None,
    vlm_enabled: bool = False,
    vlm_min_confidence: float = 0.55,
    variables: dict[str, Any] | None = None,
    step_path: str = "",
) -> dict[str, Any]:
    """Perform a 100% read-only resolution, scoring, and safety explanation for one step."""
    if variables:
        step = render_step_for_execution(step, variables)
    action = (step.action or "click").strip().casefold()
    label = step_path or str(step.step_index)
    anchor = step.anchor
    target_label = (
        anchor.display_name
        if anchor is not None
        else (step.target_description[:60] if step.target_description else "")
    )
    report: dict[str, Any] = {
        "step": step.step_index,
        "path": label,
        "action": action,
        "target": target_label,
        "status": "ready",
        "reason": "",
        "source": "none",
        "role": anchor.role if anchor is not None else "",
        "container": anchor.container_name if anchor is not None else "",
        "score": 0.0,
        "runner_up_margin": None,
        "ambiguous": False,
        "drift_px": 0.0,
        "planned_point": [int(step.x), int(step.y)],
        "adjusted": False,
        "top_candidates": [],
        "breakdown": {},
        "explanation": "",
    }

    if action in CONTROL_FLOW_AND_DATA_ACTIONS:
        report["status"] = "control_flow"
        report["source"] = "engine"
        report["explanation"] = _format_explanation(report)
        return report

    if step.sensitive or (anchor is not None and (anchor.sensitive or anchor.is_password)):
        report["status"] = "sensitive_blocked"
        report["reason"] = "sensitive_step_not_replayable"
        report["explanation"] = _format_explanation(report)
        return report

    if strict_window and anchor is not None and anchor.app_name:
        live_app, _ = _live_window_context(backend)
        if live_app and normalize_text(live_app) != normalize_text(anchor.app_name):
            report["status"] = "blocked"
            report["reason"] = "window_context_mismatch"
            report["expected_app"] = anchor.app_name
            report["actual_app"] = live_app
            report["explanation"] = _format_explanation(report)
            return report

    eff_anchor = anchor if anchor is not None else UIAElementAnchor(semantic_target=step.target_description)
    expected_pt: tuple[int, int] | None = None
    if eff_anchor.window_bbox.area > 0:
        expected_pt = _translated_ref(backend, eff_anchor, step)
    has_uia_identity = any((eff_anchor.name, eff_anchor.automation_id, eff_anchor.runtime_id))
    has_any_identity = (
        has_uia_identity
        or bool((eff_anchor.ocr_text or "").strip())
        or bool((eff_anchor.image_template or "").strip())
        or bool((eff_anchor.semantic_target or "").strip())
        or bool((step.target_description or "").strip())
    )

    resolved: UIElement | None = None
    score = 0.0
    candidates: list[UIElement] = []
    scored_pairs: list[tuple[float, UIElement, dict[str, float]]] = []
    if has_uia_identity:
        resolved, score, candidates = resolve_anchor_live(
            backend,
            eff_anchor,
            click_x=step.x,
            click_y=step.y,
            min_score=min_score,
            expected_point=expected_pt,
        )
        scored_pairs = score_candidates_with_ordinals(
            backend,
            eff_anchor,
            candidates,
            click_x=step.x,
            click_y=step.y,
            expected_point=expected_pt,
        )
        report["top_candidates"] = [
            {
                "name": el.name[:80],
                "role": el.role,
                "container": el.container_name[:80],
                "score": round(sc, 1),
                "bbox": el.bbox.to_dict(),
            }
            for sc, el, _bd in scored_pairs[:3]
        ]
        if scored_pairs:
            report["breakdown"] = {k: round(v, 1) for k, v in scored_pairs[0][2].items()}
        if len(scored_pairs) >= 2:
            report["runner_up_margin"] = round(scored_pairs[0][0] - scored_pairs[1][0], 1)

    prefer_fallback = expected_pt if expected_pt is not None else _anchor_ref_point(eff_anchor, step)
    if resolved is None and has_any_identity:
        resolved = _probe_ocr(ocr_backend, eff_anchor, prefer_fallback)
        if resolved is not None:
            score = float(resolved.value or 85.0)
    if resolved is None and has_any_identity:
        resolved = _probe_image(image_backend, eff_anchor, prefer_fallback)
        if resolved is not None:
            score = float(resolved.value or 0.9)
    if resolved is None and has_any_identity:
        resolved = _probe_vlm(
            vlm_backend,
            eff_anchor,
            step,
            prefer_fallback,
            enabled=vlm_enabled,
            min_confidence=vlm_min_confidence,
        )
        if resolved is not None:
            score = float(resolved.value or 0.0)

    if has_any_identity and resolved is None:
        report["status"] = "missing"
        report["reason"] = "anchor_missing"
        report["explanation"] = _format_explanation(report)
        return report

    if resolved is not None:
        report["source"] = (resolved.source or "uia").casefold()
        report["role"] = resolved.role or report["role"]
        report["container"] = resolved.container_name or report["container"]
        report["score"] = round(float(score), 1)
        if not resolved.enabled:
            report["status"] = "blocked"
            report["reason"] = "target_disabled"
            report["explanation"] = _format_explanation(report)
            return report

        if (
            idempotent_toggles
            and action == "click"
            and step.post_condition.expected_toggle_after
            and element_pressed_state(resolved) == step.post_condition.expected_toggle_after
        ):
            report["status"] = "already_satisfied"
            report["reason"] = "toggle_already_satisfied"
            report["planned_point"] = list(resolved.bbox.center)
            report["explanation"] = _format_explanation(report)
            return report

        if (
            idempotent_typing
            and action == "type_text"
            and not step.clear_first
            and not resolved.is_password
            and not is_web_root_document(resolved)
            and step.text.strip()
            and (resolved.value or "").strip() == step.text.strip()
        ):
            report["status"] = "already_satisfied"
            report["reason"] = "typing_already_satisfied"
            report["planned_point"] = list(resolved.bbox.center)
            report["explanation"] = _format_explanation(report)
            return report

        if anchor is not None and anchor.pressed_before:
            pressed_now = element_pressed_state(resolved)
            if pressed_now and pressed_now != anchor.pressed_before:
                report["status"] = "blocked"
                report["reason"] = "pre_state_mismatch"
                report["explanation"] = _format_explanation(report)
                return report

    if action in _CLICK_ACTIONS or action == "type_text":
        decision = verify_and_adjust_click_point(
            backend,
            step,
            resolved,
            candidates=candidates,
            check_obstruction=check_obstruction,
        )
        report["planned_point"] = [int(decision.point[0]), int(decision.point[1])]
        report["adjusted"] = bool(decision.adjusted)
        if decision.event:
            report["guard_event"] = decision.event
            report["guard_detail"] = decision.detail
        if not decision.ok:
            report["status"] = "blocked"
            report["reason"] = decision.reason
            report["explanation"] = _format_explanation(report)
            return report
    elif resolved is not None and resolved.bbox.area > 0:
        report["planned_point"] = list(resolved.bbox.center)

    drift = 0.0
    if resolved is not None and anchor is not None:
        pt = (int(report["planned_point"][0]), int(report["planned_point"][1]))
        if (resolved.source or "uia").casefold() == "uia" and anchor.bbox.area > 0:
            old_pt = safe_click_point(UIElement(bbox=anchor.bbox), click_rel=anchor.click_rel)
            point_drift = math.hypot(pt[0] - old_pt[0], pt[1] - old_pt[1])
            center_drift = math.hypot(
                resolved.bbox.center[0] - anchor.bbox.center[0],
                resolved.bbox.center[1] - anchor.bbox.center[1],
            )
            drift = min(point_drift, center_drift)
        else:
            old_pt = _anchor_ref_point(anchor, step)
            drift = math.hypot(pt[0] - old_pt[0], pt[1] - old_pt[1])
        report["drift_px"] = round(drift, 1)

    if (
        resolved is not None
        and (resolved.source or "uia").casefold() == "uia"
        and scored_pairs
        and is_ambiguous_resolution(
            eff_anchor,
            [(sc, el) for sc, el, _bd in scored_pairs],
            min_score=min_score,
        )
    ):
        report["ambiguous"] = True
        report["status"] = "ambiguous"
        report["reason"] = "ambiguous_target"
        report["explanation"] = _format_explanation(report)
        return report

    if drift > float(drift_pause_threshold_px):
        report["status"] = "drifted"
        report["reason"] = "layout_drift"
        report["explanation"] = _format_explanation(report)
        return report

    if resolved is not None and (resolved.source or "uia").casefold() in ("ocr", "image_template", "vlm"):
        report["status"] = "fallback_ready"
        report["explanation"] = _format_explanation(report)
        return report

    report["status"] = "ready"
    if resolved is None:
        report["source"] = "coordinates"
    report["explanation"] = _format_explanation(report)
    return report


def rehearse_macro(
    macro: UserMacro,
    *,
    backend: UIABackend,
    min_score: float = 28.0,
    drift_pause_threshold_px: float = 48.0,
    strict_window: bool = False,
    idempotent_toggles: bool = False,
    idempotent_typing: bool = False,
    check_obstruction: bool = True,
    ocr_backend: Any = None,
    image_backend: Any = None,
    vlm_backend: Any = None,
    vlm_enabled: bool = False,
    vlm_min_confidence: float = 0.55,
    variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Walk every step (including nested If/Loop blocks) read-only against live UIA."""
    validation_issues = validate_macro(macro)
    preview_env: dict[str, Any] = dict(variables or {})
    if "rows" in preview_env and isinstance(preview_env["rows"], list) and preview_env["rows"] and "row" not in preview_env:
        preview_env["row"] = preview_env["rows"][0]
    steps_report: list[dict[str, Any]] = []
    counts = {
        "ready": 0,
        "fallback_ready": 0,
        "already_satisfied": 0,
        "control_flow": 0,
        "drifted": 0,
        "ambiguous": 0,
        "blocked": 0,
        "missing": 0,
        "sensitive_blocked": 0,
    }

    def _walk(steps: list[MacroStep], prefix: str) -> None:
        for idx, step in enumerate(steps, start=1):
            path_label = f"{prefix}{idx}" if not prefix else f"{prefix}[{idx}]"
            act = (step.action or "").strip().casefold()
            entry = explain_step_target(
                backend,
                step,
                min_score=min_score,
                drift_pause_threshold_px=drift_pause_threshold_px,
                strict_window=strict_window,
                idempotent_toggles=idempotent_toggles,
                idempotent_typing=idempotent_typing,
                check_obstruction=check_obstruction,
                ocr_backend=ocr_backend,
                image_backend=image_backend,
                vlm_backend=vlm_backend,
                vlm_enabled=vlm_enabled,
                vlm_min_confidence=vlm_min_confidence,
                variables=preview_env or None,
                step_path=path_label,
            )
            steps_report.append(entry)
            status = str(entry.get("status") or "ready")
            if status in counts:
                counts[status] += 1
            if act == "if":
                _walk(step.then_steps, f"{path_label}.then")
                for br_i, br in enumerate(step.elif_branches, start=1):
                    _walk(list(br.get("steps") or []), f"{path_label}.elif[{br_i}]")
                _walk(step.else_steps, f"{path_label}.else")
            elif act == "loop":
                _walk(step.body_steps, f"{path_label}.body")

    _walk(macro.steps, "")
    ok = (
        not validation_issues
        and counts["missing"] == 0
        and counts["blocked"] == 0
        and counts["sensitive_blocked"] == 0
    )
    return {
        "ok": ok,
        "read_only": True,
        "macro_id": macro.macro_id,
        "macro_name": macro.name,
        "macro_revision": compute_macro_revision(macro),
        "validation_issues": validation_issues,
        "counts": counts,
        "steps": steps_report,
    }
