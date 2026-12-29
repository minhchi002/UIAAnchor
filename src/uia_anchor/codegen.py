"""Export a UIAAnchor macro as a standalone Python replay script."""

from __future__ import annotations

import json

from uia_anchor.models import UserMacro


def macro_to_python_script(
    macro: UserMacro,
    *,
    on_ui_change: str = "relocate",
    adapt: bool = False,
    paste_text: bool = False,
    strict_window: bool = False,
    self_heal: bool = True,
    vlm_fallback: bool = False,
    idempotent_toggles: bool = False,
    idempotent_typing: bool = False,
    strict_ambiguity: bool = False,
    check_obstruction: bool = False,
) -> str:
    """Generate a self-contained Python script that replays the macro via UIAAnchor."""
    if on_ui_change not in ("relocate", "pause", "fail"):
        raise ValueError("on_ui_change must be one of: 'relocate', 'pause', 'fail'")
    payload = json.dumps(macro.to_dict(), ensure_ascii=False)
    extra_args = ""
    if paste_text:
        extra_args += "\n        paste_text=True,"
    if strict_window:
        extra_args += "\n        strict_window=True,"
    if not self_heal:
        extra_args += "\n        self_heal=False,"
    if vlm_fallback:
        extra_args += "\n        vlm_fallback=True,"
    if idempotent_toggles:
        extra_args += "\n        idempotent_toggles=True,"
    if idempotent_typing:
        extra_args += "\n        idempotent_typing=True,"
    if strict_ambiguity:
        extra_args += "\n        strict_ambiguity=True,"
    if check_obstruction:
        extra_args += "\n        check_obstruction=True,"
    return f'''#!/usr/bin/env python3
"""Standalone UIAAnchor replay script generated from macro {macro.name!r}."""

from __future__ import annotations

import json

from uia_anchor import MacroReplayer, MacroStore, UserMacro

MACRO_JSON = {payload!r}


def main() -> int:
    macro = UserMacro.from_dict(json.loads(MACRO_JSON))
    replayer = MacroReplayer(store=MacroStore())
    result = replayer.replay(
        macro,
        on_ui_change={on_ui_change!r},
        adapt={bool(adapt)!r},{extra_args}
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.ok else (2 if result.status == "paused" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
'''
