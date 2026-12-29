"""UIAAnchor — record once, replay reliably with real-time Windows UIA verification."""

from __future__ import annotations

__version__ = "0.9.0"

from uia_anchor.models import (  # noqa: E402
    BBox,
    MacroStep,
    ReplayResult,
    UIAElementAnchor,
    UIAPostCondition,
    UIElement,
    UserMacro,
)
from uia_anchor.recorder import MacroRecorder  # noqa: E402
from uia_anchor.rehearsal import explain_step_target, rehearse_macro  # noqa: E402
from uia_anchor.replayer import MacroReplayer  # noqa: E402
from uia_anchor.storage import MacroStore  # noqa: E402

__all__ = [
    "BBox",
    "MacroRecorder",
    "MacroReplayer",
    "MacroStep",
    "MacroStore",
    "ReplayResult",
    "UIAElementAnchor",
    "UIAPostCondition",
    "UIElement",
    "UserMacro",
    "__version__",
    "explain_step_target",
    "rehearse_macro",
]
