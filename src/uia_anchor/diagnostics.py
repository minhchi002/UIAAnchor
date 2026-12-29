"""Read-only diagnostics helpers (doctor / inspect) for UIAAnchor."""

from __future__ import annotations

import ctypes
import importlib.util
import platform
import sys
from typing import Any

from uia_anchor import __version__
from uia_anchor.data_table import excel_available
from uia_anchor.models import UIElement, compute_macro_revision
from uia_anchor.ocr_backend import ocr_info
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import UIABackend, WindowsUIABackend
from uia_anchor.vision_backend import image_info
from uia_anchor.vlm_backend import vlm_info


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _dpi_awareness() -> str:
    if sys.platform != "win32":
        return "n/a"
    try:
        value = ctypes.c_int()
        ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(value))
        return {0: "unaware", 1: "system_aware", 2: "per_monitor_aware"}.get(int(value.value), str(int(value.value)))
    except Exception:
        return "unknown"


def _element_summary(element: UIElement | None) -> dict[str, Any] | None:
    if element is None:
        return None
    return {
        "role": element.role,
        "name": element.name,
        "automation_id": element.automation_id,
        "runtime_id": element.runtime_id,
        "control_type_id": element.control_type_id,
        "class_name": element.class_name,
        "bbox": element.bbox.to_dict(),
        "enabled": element.enabled,
        "focused": element.focused,
        "is_password": element.is_password,
        "value": "pressed=on" if element.value == "pressed=on" else ("pressed=off" if element.value == "pressed=off" else ""),
        "app_name": element.app_name,
        "window_title": element.window_title,
        "container_name": element.container_name,
        "container_role": element.container_role,
        "container_automation_id": element.container_automation_id,
    }


def inspect_point(backend: UIABackend, x: int, y: int) -> UIElement | None:
    """Read-only probe of the live UIA control at screen point (x, y)."""
    return backend.probe_element_at_point(int(x), int(y))


def inspect_focused(backend: UIABackend) -> UIElement | None:
    return backend.focused_element()


def inspect_query(
    backend: UIABackend,
    query: str,
    *,
    role: str = "",
    limit: int = 15,
) -> list[UIElement]:
    return backend.search_elements(query, role=role, max_results=max(1, min(100, int(limit))))


def doctor(store: MacroStore, *, backend: UIABackend | None = None) -> dict[str, Any]:
    """Collect environment, dependency, store and live-UIA health information (read-only)."""
    deps = {
        "uiautomation": _module_available("uiautomation"),
        "pynput": _module_available("pynput"),
    }
    store_info: dict[str, Any] = {
        "path": str(store.path),
        "exists": store.path.exists(),
        "macros": 0,
    }
    store_error = ""
    try:
        store_info["macros"] = len(store.list(limit=1000))
    except Exception as exc:
        store_error = str(exc)
        store_info["error"] = store_error
    store_info["versions_exists"] = store.versions_path().exists()
    paused = store.load_paused_state()
    store_info["paused_replay"] = paused is not None
    if paused is not None:
        paused_id = str(paused.get("macro_id") or "")
        paused_rev = str(paused.get("macro_revision") or "")
        modified_since_pause = False
        if paused_rev and paused_id:
            try:
                cur_macro = store.get(paused_id)
                if cur_macro is not None:
                    modified_since_pause = compute_macro_revision(cur_macro) != paused_rev
            except Exception:
                modified_since_pause = False
        store_info["paused"] = {
            "macro_id": paused_id,
            "macro_name": str(paused.get("macro_name") or ""),
            "paused_on_step": int(paused.get("paused_on_step") or 0),
            "phase": str(paused.get("phase") or ""),
            "reason": str(paused.get("reason") or ""),
            "macro_modified_since_pause": modified_since_pause,
        }

    foreground: dict[str, Any] = {}
    live_uia_ok = False
    live_uia_error = ""
    if sys.platform != "win32":
        live_uia_error = "not running on Windows"
    else:
        try:
            live_backend = backend or WindowsUIABackend()
            context_getter = getattr(live_backend, "foreground_window_context", None)
            if callable(context_getter):
                app_name, window_title = context_getter()
                foreground["app"] = str(app_name or "")
                foreground["window_title"] = str(window_title or "")
            focused = live_backend.focused_element()
            foreground["focused"] = _element_summary(focused)
            live_uia_ok = True
        except Exception as exc:
            live_uia_error = str(exc)

    ok = bool(deps["uiautomation"] and live_uia_ok and not store_error)
    return {
        "ok": ok,
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "is_windows": sys.platform == "win32",
        "is_admin": _is_admin(),
        "dpi_awareness": _dpi_awareness(),
        "dependencies": deps,
        "ocr": ocr_info(),
        "image": image_info(),
        "vlm": vlm_info(),
        "excel": {"available": excel_available()},
        "store": store_info,
        "foreground": foreground,
        "live_uia": {"ok": live_uia_ok, "error": live_uia_error},
    }
