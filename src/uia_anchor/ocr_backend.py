"""Optional OCR/image fallback for targets without a usable Windows UIA tree.

The fallback is completely offline: it uses Pillow ImageGrab for a screenshot crop and the
built-in Windows OCR engine via the optional ``winocr`` package. No network calls, no AI API
keys, and no external service is used.
"""

from __future__ import annotations

import ctypes
import difflib
import importlib.util
import sys
from dataclasses import dataclass, field
from typing import Any, Protocol

from uia_anchor.models import BBox, normalize_text, tokenize


class OCRUnavailable(RuntimeError):
    pass


@dataclass
class OCRMatch:
    text: str = ""
    bbox: BBox = field(default_factory=BBox)
    score: float = 0.0
    kind: str = "line"

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "bbox": self.bbox.to_dict(), "score": round(self.score, 1), "kind": self.kind}


class OCRBackend(Protocol):
    def find_text_near(
        self,
        x: int,
        y: int,
        *,
        radius_x: int = 160,
        radius_y: int = 45,
    ) -> OCRMatch | None: ...

    def find_text(
        self,
        text: str,
        *,
        region: BBox | None = None,
        min_score: float = 62.0,
        prefer_point: tuple[int, int] | None = None,
    ) -> OCRMatch | None: ...


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def ocr_info() -> dict[str, Any]:
    """Return availability metadata for the optional offline OCR backend."""
    has_pillow = _module_available("PIL")
    has_winocr = _module_available("winocr")
    is_windows = sys.platform == "win32"
    available = bool(is_windows and has_pillow and has_winocr)
    if not is_windows:
        reason = "OCR fallback is Windows-only"
    elif not has_pillow:
        reason = "Pillow is not installed (install extra: pip install -e '.[ocr]')"
    elif not has_winocr:
        reason = "winocr is not installed (install extra: pip install -e '.[ocr]')"
    else:
        reason = "ready"
    return {
        "available": available,
        "reason": reason,
        "dependencies": {"PIL": has_pillow, "winocr": has_winocr},
        "backend": "winocr" if available else "",
    }


def ocr_available() -> bool:
    return bool(ocr_info().get("available"))


def _virtual_screen_bbox() -> BBox | None:
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        left = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        top = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        width = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        height = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if width > 0 and height > 0:
            return BBox(left, top, width, height)
    except Exception:
        pass
    return None


def _distance_to_bbox(px: int, py: int, bbox: BBox) -> float:
    if bbox.contains(px, py):
        return 0.0
    dx = max(bbox.x - px, 0, px - (bbox.x + bbox.width))
    dy = max(bbox.y - py, 0, py - (bbox.y + bbox.height))
    return float((dx * dx + dy * dy) ** 0.5)


def score_ocr_text(query: str, candidate: str) -> float:
    """Score OCR candidate text against the query (accent-insensitive, tolerant of OCR typos)."""
    q = normalize_text(query)
    c = normalize_text(candidate)
    if not q or not c:
        return 0.0
    q_compact = q.replace(" ", "")
    c_compact = c.replace(" ", "")
    if q == c or q_compact == c_compact:
        return 100.0
    if q in c or c in q:
        shorter = min(len(q_compact), len(c_compact))
        longer = max(len(q_compact), len(c_compact)) or 1
        return 72.0 + 18.0 * (shorter / longer)
    q_tokens = tokenize(q)
    c_tokens = tokenize(c)
    overlap = 0.0
    if q_tokens and c_tokens:
        overlap = len(q_tokens & c_tokens) / max(1, len(q_tokens))
    ratio = difflib.SequenceMatcher(None, q_compact, c_compact).ratio()
    return 55.0 * ratio + 25.0 * overlap


class WindowsOCRBackend:
    """Offline Windows OCR fallback using Pillow ImageGrab + Windows.Media.Ocr via winocr."""

    def __init__(self, *, lang: str = "en") -> None:
        info = ocr_info()
        if not info.get("available"):
            raise OCRUnavailable(str(info.get("reason") or "OCR backend unavailable"))
        self.lang = (lang or "en").strip() or "en"

    # ------------------------------------------------------------------ capture / recognize
    def _grab(self, region: BBox) -> tuple[Any, tuple[int, int]]:
        from PIL import ImageGrab  # type: ignore

        left, top = int(region.x), int(region.y)
        right, bottom = left + int(region.width), top + int(region.height)
        if right <= left or bottom <= top:
            raise ValueError("Invalid OCR capture region")
        bbox = (left, top, right, bottom)
        try:
            image = ImageGrab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            image = ImageGrab.grab(bbox=bbox)
        return image, (left, top)

    def _full_region(self) -> BBox:
        virtual = _virtual_screen_bbox()
        if virtual is not None:
            return virtual
        try:
            from PIL import ImageGrab  # type: ignore

            image = ImageGrab.grab()
            return BBox(0, 0, int(image.width), int(image.height))
        except Exception as exc:
            raise OCRUnavailable(f"Cannot determine screen bounds: {exc}") from exc

    def recognize(self, region: BBox) -> list[OCRMatch]:
        try:
            import winocr  # type: ignore
        except Exception as exc:
            raise OCRUnavailable(f"winocr is unavailable: {exc}") from exc
        image, (off_x, off_y) = self._grab(region)
        try:
            raw = winocr.recognize_pil_sync(image, lang=self.lang)
        except Exception as exc:
            raise OCRUnavailable(f"Windows OCR failed: {exc}") from exc
        if not isinstance(raw, dict):
            return []
        matches: list[OCRMatch] = []
        for line in raw.get("lines") or []:
            if not isinstance(line, dict):
                continue
            line_text = str(line.get("text") or "").strip()
            words = [word for word in (line.get("words") or []) if isinstance(word, dict)]
            line_rects: list[BBox] = []
            for word in words:
                rect = word.get("bounding_rect") if isinstance(word.get("bounding_rect"), dict) else None
                if not rect:
                    continue
                try:
                    wb = BBox(
                        int(round(float(rect.get("x") or 0) + off_x)),
                        int(round(float(rect.get("y") or 0) + off_y)),
                        int(round(float(rect.get("width") or 0))),
                        int(round(float(rect.get("height") or 0))),
                    )
                except Exception:
                    continue
                if wb.width <= 0 or wb.height <= 0:
                    continue
                line_rects.append(wb)
                word_text = str(word.get("text") or "").strip()
                if word_text:
                    matches.append(OCRMatch(text=word_text[:160], bbox=wb, kind="word"))
            if line_text and line_rects:
                min_x = min(b.x for b in line_rects)
                min_y = min(b.y for b in line_rects)
                max_x = max(b.x + b.width for b in line_rects)
                max_y = max(b.y + b.height for b in line_rects)
                matches.append(
                    OCRMatch(
                        text=line_text[:160],
                        bbox=BBox(min_x, min_y, max(1, max_x - min_x), max(1, max_y - min_y)),
                        kind="line",
                    )
                )
        return matches

    # ------------------------------------------------------------------ lookup API
    def find_text_near(
        self,
        x: int,
        y: int,
        *,
        radius_x: int = 160,
        radius_y: int = 45,
    ) -> OCRMatch | None:
        try:
            virtual = _virtual_screen_bbox()
            rx, ry = max(20, int(radius_x)), max(16, int(radius_y))
            if virtual is not None:
                left = max(virtual.x, int(x) - rx)
                top = max(virtual.y, int(y) - ry)
                right = min(virtual.x + virtual.width, int(x) + rx)
                bottom = min(virtual.y + virtual.height, int(y) + ry)
                region = BBox(left, top, max(1, right - left), max(1, bottom - top))
            else:
                region = BBox(max(0, int(x) - rx), max(0, int(y) - ry), rx * 2, ry * 2)
            candidates = self.recognize(region)
        except Exception:
            return None
        lines = [match for match in candidates if match.kind == "line" and match.text]
        pool = lines or [match for match in candidates if match.text]
        if not pool:
            return None
        ranked = sorted(
            pool,
            key=lambda match: (
                _distance_to_bbox(int(x), int(y), match.bbox),
                match.bbox.area,
                match.bbox.y,
                match.bbox.x,
            ),
        )
        best = ranked[0]
        distance = _distance_to_bbox(int(x), int(y), best.bbox)
        if distance > 64.0:
            return None
        best.score = max(0.0, 100.0 - distance)
        return best

    def find_text(
        self,
        text: str,
        *,
        region: BBox | None = None,
        min_score: float = 62.0,
        prefer_point: tuple[int, int] | None = None,
    ) -> OCRMatch | None:
        query = (text or "").strip()
        if not query:
            return None
        capture_region = region if region is not None and region.area > 0 else self._full_region()
        try:
            candidates = self.recognize(capture_region)
        except Exception:
            return None
        ranked: list[OCRMatch] = []
        for match in candidates:
            if not match.text:
                continue
            score = score_ocr_text(query, match.text)
            if score < float(min_score):
                continue
            if prefer_point is not None:
                dist = _distance_to_bbox(int(prefer_point[0]), int(prefer_point[1]), match.bbox)
                score -= min(15.0, dist / 120.0)
            match.score = score
            ranked.append(match)
        if not ranked:
            return None
        # Prefer line-level matches when scores are close (richer context than a single word).
        ranked.sort(
            key=lambda match: (
                -round(match.score, 1),
                0 if match.kind == "line" else 1,
                match.bbox.y,
                match.bbox.x,
            )
        )
        return ranked[0]


def get_default_ocr_backend(*, lang: str = "en") -> WindowsOCRBackend | None:
    """Return a WindowsOCRBackend when optional OCR dependencies are available, else None."""
    if not ocr_available():
        return None
    try:
        return WindowsOCRBackend(lang=lang)
    except Exception:
        return None
