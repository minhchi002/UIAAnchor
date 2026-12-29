"""Safe declarative condition evaluator for If/Else and Loop blocks (no eval)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from uia_anchor.models import UIAElementAnchor, normalize_text
from uia_anchor.uia_backend import UIABackend, resolve_anchor_live
from uia_anchor.variables import render_template

SUPPORTED_CONDITION_TYPES = frozenset(
    {
        "all",
        "any",
        "not",
        "uia_exists",
        "uia_not_exists",
        "element_exists",
        "element_not_exists",
        "ocr_exists",
        "ocr_not_exists",
        "image_exists",
        "image_not_exists",
        "var_equals",
        "var_not_equals",
        "var_contains",
        "var_startswith",
        "var_regex",
        "window_title",
        "app_name",
        "file_exists",
        "file_not_exists",
    }
)


def _fg_context(backend: UIABackend | None) -> tuple[str, str]:
    if backend is None:
        return "", ""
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


def _resolve_var_text(spec: Mapping[str, Any], variables: Mapping[str, Any]) -> str:
    if "var" in spec or "var_name" in spec:
        key = str(spec.get("var") or spec.get("var_name") or "").strip()
        if key in variables:
            val = variables[key]
            return "" if val is None else str(val)
        return render_template("${" + key + "}", variables)
    if "left" in spec:
        return render_template(str(spec.get("left") or ""), variables)
    return ""


def evaluate_condition(
    spec: Mapping[str, Any] | None,
    *,
    backend: UIABackend | None = None,
    variables: Mapping[str, Any] | None = None,
    ocr_backend: Any = None,
    image_backend: Any = None,
) -> tuple[bool, str]:
    """Evaluate a declarative condition dictionary safely without ``eval``."""
    if not spec:
        return False, "empty_condition"
    env = variables or {}
    ctype = str(spec.get("type") or "").strip().casefold()
    if not ctype:
        if "all" in spec:
            ctype = "all"
        elif "any" in spec:
            ctype = "any"
        elif "not" in spec:
            ctype = "not"
    if ctype not in SUPPORTED_CONDITION_TYPES:
        return False, f"unsupported_condition:{ctype}"

    if ctype == "all":
        items = spec.get("conditions") if "conditions" in spec else spec.get("all")
        if not isinstance(items, list) or not items:
            return False, "all_empty"
        for item in items:
            ok, reason = evaluate_condition(
                item if isinstance(item, Mapping) else {},
                backend=backend,
                variables=env,
                ocr_backend=ocr_backend,
                image_backend=image_backend,
            )
            if not ok:
                return False, f"all_false:{reason}"
        return True, "all_true"

    if ctype == "any":
        items = spec.get("conditions") if "conditions" in spec else spec.get("any")
        if not isinstance(items, list) or not items:
            return False, "any_empty"
        for item in items:
            ok, reason = evaluate_condition(
                item if isinstance(item, Mapping) else {},
                backend=backend,
                variables=env,
                ocr_backend=ocr_backend,
                image_backend=image_backend,
            )
            if ok:
                return True, f"any_true:{reason}"
        return False, "any_false"

    if ctype == "not":
        inner = spec.get("condition") if "condition" in spec else spec.get("not")
        ok, reason = evaluate_condition(
            inner if isinstance(inner, Mapping) else {},
            backend=backend,
            variables=env,
            ocr_backend=ocr_backend,
            image_backend=image_backend,
        )
        return (not ok), f"not:{reason}"

    if ctype in ("uia_exists", "uia_not_exists", "element_exists", "element_not_exists"):
        exists = False
        if backend is not None:
            raw_anchor = spec.get("anchor")
            if isinstance(raw_anchor, Mapping):
                anchor = UIAElementAnchor.from_dict(dict(raw_anchor))
            else:
                anchor = UIAElementAnchor(
                    name=render_template(str(spec.get("name") or ""), env),
                    role=str(spec.get("role") or ""),
                    automation_id=render_template(str(spec.get("automation_id") or ""), env),
                    runtime_id=str(spec.get("runtime_id") or ""),
                    container_name=render_template(str(spec.get("container_name") or ""), env),
                    container_automation_id=render_template(str(spec.get("container_automation_id") or ""), env),
                )
            min_score = float(spec.get("min_score", 28.0) or 28.0)
            try:
                found, _, _ = resolve_anchor_live(backend, anchor, min_score=min_score)
                exists = found is not None
            except Exception:
                exists = False
        want = ctype in ("uia_exists", "element_exists")
        return (exists if want else not exists), ("uia_found" if exists else "uia_missing")

    if ctype in ("ocr_exists", "ocr_not_exists"):
        text = render_template(str(spec.get("text") or ""), env).strip()
        exists = False
        if ocr_backend is not None and text:
            try:
                min_sc = float(spec.get("min_score", 62.0) or 62.0)
                exists = ocr_backend.find_text(text, min_score=min_sc) is not None
            except Exception:
                exists = False
        want = ctype == "ocr_exists"
        return (exists if want else not exists), ("ocr_found" if exists else "ocr_missing")

    if ctype in ("image_exists", "image_not_exists"):
        tpl = str(spec.get("image_template") or "").strip()
        exists = False
        if image_backend is not None and tpl:
            try:
                min_sc = float(spec.get("min_score", 0.82) or 0.82)
                exists = image_backend.find_template(tpl, min_score=min_sc) is not None
            except Exception:
                exists = False
        want = ctype == "image_exists"
        return (exists if want else not exists), ("image_found" if exists else "image_missing")

    if ctype in ("var_equals", "var_not_equals", "var_contains", "var_startswith", "var_regex"):
        left = _resolve_var_text(spec, env)
        right = render_template(str(spec.get("value") if "value" in spec else spec.get("right", "")), env)
        case_sensitive = bool(spec.get("case_sensitive", False))
        if ctype == "var_equals":
            matched = (left == right) if case_sensitive else (normalize_text(left) == normalize_text(right))
        elif ctype == "var_not_equals":
            matched = (left != right) if case_sensitive else (normalize_text(left) != normalize_text(right))
        elif ctype == "var_contains":
            matched = (right in left) if case_sensitive else (normalize_text(right) in normalize_text(left))
        elif ctype == "var_startswith":
            matched = (
                left.startswith(right)
                if case_sensitive
                else normalize_text(left).startswith(normalize_text(right))
            )
        else:
            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                matched = re.search(right, left, flags) is not None
            except re.error:
                return False, "invalid_regex"
        return matched, ctype

    if ctype in ("window_title", "app_name"):
        fg_app, fg_title = _fg_context(backend)
        needle = render_template(str(spec.get("value") or spec.get("text") or ""), env)
        hay = fg_title if ctype == "window_title" else fg_app
        matched = bool(needle and normalize_text(needle) in normalize_text(hay))
        return matched, f"{ctype}_{'matched' if matched else 'mismatch'}"

    if ctype in ("file_exists", "file_not_exists"):
        path_raw = render_template(str(spec.get("path") or ""), env).strip()
        exists = bool(path_raw) and Path(path_raw).expanduser().exists()
        want = ctype == "file_exists"
        return (exists if want else not exists), ("file_found" if exists else "file_missing")

    return False, f"unsupported_condition:{ctype}"


def validate_condition_spec(spec: Any, *, prefix: str = "") -> list[str]:
    """Validate a declarative condition dict statically."""
    issues: list[str] = []
    if not isinstance(spec, Mapping) or not spec:
        issues.append(f"{prefix}condition must be a non-empty mapping")
        return issues
    ctype = str(spec.get("type") or "").strip().casefold()
    if not ctype:
        if "all" in spec:
            ctype = "all"
        elif "any" in spec:
            ctype = "any"
        elif "not" in spec:
            ctype = "not"
    if ctype not in SUPPORTED_CONDITION_TYPES:
        issues.append(f"{prefix}unsupported condition type {ctype!r}")
        return issues
    if ctype in ("all", "any"):
        items = spec.get("conditions") if "conditions" in spec else spec.get(ctype)
        if not isinstance(items, list) or not items:
            issues.append(f"{prefix}{ctype} condition requires a non-empty list")
        else:
            for idx, item in enumerate(items, start=1):
                issues.extend(validate_condition_spec(item, prefix=f"{prefix}{ctype}[{idx}]: "))
    elif ctype == "not":
        inner = spec.get("condition") if "condition" in spec else spec.get("not")
        issues.extend(validate_condition_spec(inner, prefix=f"{prefix}not: "))
    elif ctype == "var_regex":
        pattern = str(spec.get("value") if "value" in spec else spec.get("right", ""))
        try:
            re.compile(pattern)
        except re.error as exc:
            issues.append(f"{prefix}invalid regex pattern: {exc}")
    elif ctype in ("file_exists", "file_not_exists"):
        if not str(spec.get("path") or "").strip():
            issues.append(f"{prefix}{ctype} requires a non-empty path")
    elif ctype in ("ocr_exists", "ocr_not_exists"):
        if not str(spec.get("text") or "").strip():
            issues.append(f"{prefix}{ctype} requires a non-empty text")
    elif ctype in ("image_exists", "image_not_exists"):
        if not str(spec.get("image_template") or "").strip():
            issues.append(f"{prefix}{ctype} requires a non-empty image_template")
    elif ctype in ("window_title", "app_name"):
        if not str(spec.get("value") or spec.get("text") or "").strip():
            issues.append(f"{prefix}{ctype} requires a non-empty value")
    elif ctype in ("uia_exists", "uia_not_exists", "element_exists", "element_not_exists"):
        has_anchor = isinstance(spec.get("anchor"), Mapping) and bool(spec.get("anchor"))
        has_field = any(
            str(spec.get(k) or "").strip()
            for k in ("name", "automation_id", "role", "runtime_id", "container_name", "container_automation_id")
        )
        if not has_anchor and not has_field:
            issues.append(f"{prefix}{ctype} requires anchor or at least one locator field")
    return issues
