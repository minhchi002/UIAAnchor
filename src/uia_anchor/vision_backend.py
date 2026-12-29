"""Optional offline image/template matching fallback.

Uses Pillow for local screen crops and numpy FFT normalized cross-correlation to find a
recorded visual template on screen. No network calls, no AI service, and no API keys.
"""

from __future__ import annotations

import base64
import ctypes
import importlib.util
import io
import sys
from dataclasses import dataclass, field
from typing import Any, Protocol

from uia_anchor.models import BBox


class ImageUnavailable(RuntimeError):
    pass


@dataclass
class TemplateCapture:
    template_b64: str = ""
    bbox: BBox = field(default_factory=BBox)


@dataclass
class ImageMatch:
    bbox: BBox = field(default_factory=BBox)
    score: float = 0.0
    scale: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {"bbox": self.bbox.to_dict(), "score": round(self.score, 4), "scale": round(float(self.scale), 3)}


class VisualBackend(Protocol):
    def capture_template(
        self,
        x: int,
        y: int,
        *,
        width: int = 64,
        height: int = 40,
    ) -> TemplateCapture | None: ...

    def find_template(
        self,
        template_b64: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        search_radius: int = 600,
        min_score: float = 0.82,
        multiscale: bool = True,
    ) -> ImageMatch | None: ...


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def image_info() -> dict[str, Any]:
    """Return availability metadata for the optional offline image-template backend."""
    has_pillow = _module_available("PIL")
    has_numpy = _module_available("numpy")
    available = bool(has_pillow and has_numpy)
    if not has_pillow:
        reason = "Pillow is not installed (install extra: pip install -e '.[image]')"
    elif not has_numpy:
        reason = "numpy is not installed (install extra: pip install -e '.[image]')"
    else:
        reason = "ready"
    return {
        "available": available,
        "reason": reason,
        "dependencies": {"PIL": has_pillow, "numpy": has_numpy},
        "backend": "numpy_fft" if available else "",
    }


def image_available() -> bool:
    return bool(image_info().get("available"))


def _virtual_screen_bbox() -> BBox | None:
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        left = int(user32.GetSystemMetrics(76))
        top = int(user32.GetSystemMetrics(77))
        width = int(user32.GetSystemMetrics(78))
        height = int(user32.GetSystemMetrics(79))
        if width > 0 and height > 0:
            return BBox(left, top, width, height)
    except Exception:
        pass
    return None


def has_2d_structure(arr: Any, *, min_axis_std: float = 1.5) -> bool:
    """Reject flat or pure 1D stripe templates that suffer from the aperture problem."""
    import numpy as np  # type: ignore

    data = np.asarray(arr, dtype=np.float32)
    if data.ndim != 2 or data.shape[0] < 3 or data.shape[1] < 3:
        return False
    row_std = float(np.mean(np.std(data, axis=1)))
    col_std = float(np.mean(np.std(data, axis=0)))
    return row_std >= min_axis_std and col_std >= min_axis_std


def match_arrays(
    image_gray: Any,
    template_gray: Any,
    *,
    min_score: float = 0.82,
) -> tuple[int, int, float] | None:
    """Find a small grayscale template inside a larger grayscale image using FFT NCC.

    Returns ``(x, y, score)`` for the best match at or above ``min_score``.
    """
    try:
        import numpy as np  # type: ignore
    except Exception as exc:
        raise ImageUnavailable("numpy is not installed") from exc

    image = np.asarray(image_gray, dtype=np.float32)
    template = np.asarray(template_gray, dtype=np.float32)
    if image.ndim != 2 or template.ndim != 2:
        return None
    h, w = image.shape
    th, tw = template.shape
    if th < 3 or tw < 3 or th > h or tw > w:
        return None
    if not has_2d_structure(template, min_axis_std=1.5):
        return None
    zero_mean = template - float(template.mean())
    tss = float(np.sum(zero_mean * zero_mean))
    if tss < 1e-3:
        return None
    tnorm = float(np.sqrt(tss))

    fft_h = h + th - 1
    fft_w = w + tw - 1
    image_fft = np.fft.rfft2(image, s=(fft_h, fft_w))
    template_fft = np.fft.rfft2(zero_mean[::-1, ::-1], s=(fft_h, fft_w))
    corr_full = np.fft.irfft2(image_fft * template_fft, s=(fft_h, fft_w))
    corr = corr_full[th - 1 : h, tw - 1 : w]

    ii = np.pad(image, ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)
    ii2 = np.pad(image * image, ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)

    def _window_sum(integral: Any) -> Any:
        return integral[th:, tw:] - integral[:-th, tw:] - integral[th:, :-tw] + integral[:-th, :-tw]

    local_sum = _window_sum(ii)
    local_sq = _window_sum(ii2)
    count = float(th * tw)
    local_var = local_sq - (local_sum * local_sum) / count
    denom = np.sqrt(np.maximum(local_var, 0.0)) * tnorm
    safe = denom > 1e-3
    ncc = np.zeros_like(corr, dtype=np.float32)
    ncc[safe] = (corr[safe] / denom[safe]).astype(np.float32)

    flat_idx = int(np.argmax(ncc))
    y_idx, x_idx = divmod(flat_idx, ncc.shape[1])
    best = float(ncc[y_idx, x_idx])
    if not np.isfinite(best) or best < float(min_score):
        return None
    return int(x_idx), int(y_idx), min(1.0, max(-1.0, best))


def _resize_gray_array(arr: Any, new_w: int, new_h: int) -> Any:
    import numpy as np  # type: ignore

    data = np.asarray(arr, dtype=np.float32)
    try:
        from PIL import Image  # type: ignore

        resample = getattr(Image, "Resampling", Image).BILINEAR
        resized = Image.fromarray(np.clip(data, 0.0, 255.0).astype(np.uint8), mode="L").resize(
            (int(new_w), int(new_h)),
            resample=resample,
        )
        return np.asarray(resized, dtype=np.float32)
    except Exception:
        old_h, old_w = data.shape
        ys = np.linspace(0, max(0, old_h - 1), int(new_h))
        xs = np.linspace(0, max(0, old_w - 1), int(new_w))
        y0 = np.floor(ys).astype(int)
        x0 = np.floor(xs).astype(int)
        y1 = np.minimum(y0 + 1, old_h - 1)
        x1 = np.minimum(x0 + 1, old_w - 1)
        wy = (ys - y0)[:, None]
        wx = (xs - x0)[None, :]
        top = data[y0[:, None], x0[None, :]] * (1.0 - wx) + data[y0[:, None], x1[None, :]] * wx
        bot = data[y1[:, None], x0[None, :]] * (1.0 - wx) + data[y1[:, None], x1[None, :]] * wx
        return (top * (1.0 - wy) + bot * wy).astype(np.float32)


def match_arrays_multiscale(
    image_gray: Any,
    template_gray: Any,
    *,
    min_score: float = 0.82,
    scales: tuple[float, ...] = (1.0, 0.8, 1.25, 0.67, 1.5),
) -> tuple[int, int, float, int, int, float] | None:
    """Fast-path 1.0x FFT match, falling back across DPI-change scales only on miss."""
    try:
        import numpy as np  # type: ignore
    except Exception as exc:
        raise ImageUnavailable("numpy is not installed") from exc

    image = np.asarray(image_gray, dtype=np.float32)
    template = np.asarray(template_gray, dtype=np.float32)
    if image.ndim != 2 or template.ndim != 2:
        return None
    h, w = image.shape
    th, tw = template.shape
    if 1.0 in scales:
        direct = match_arrays(image, template, min_score=min_score)
        if direct is not None:
            return direct[0], direct[1], direct[2], int(tw), int(th), 1.0
    best: tuple[int, int, float, int, int, float] | None = None
    for sc in scales:
        scale = float(sc)
        if abs(scale - 1.0) < 1e-3 or scale <= 0.0:
            continue
        sw = int(round(tw * scale))
        sh = int(round(th * scale))
        if sw < 6 or sh < 6 or sw > w or sh > h:
            continue
        resized = _resize_gray_array(template, sw, sh)
        found = match_arrays(image, resized, min_score=min_score)
        if found is None:
            continue
        if best is None or found[2] > best[2]:
            best = (found[0], found[1], found[2], sw, sh, scale)
    return best


class NumpyTemplateBackend:
    """Offline template capture/matching using Pillow ImageGrab and numpy FFT NCC."""

    def __init__(self, *, default_template_width: int = 64, default_template_height: int = 40) -> None:
        info = image_info()
        if not info.get("available"):
            raise ImageUnavailable(str(info.get("reason") or "Image backend unavailable"))
        self.default_template_width = max(16, int(default_template_width))
        self.default_template_height = max(12, int(default_template_height))

    def _grab(self, region: BBox) -> Any:
        from PIL import ImageGrab  # type: ignore

        left, top = int(region.x), int(region.y)
        right, bottom = left + int(region.width), top + int(region.height)
        if right <= left or bottom <= top:
            raise ValueError("Invalid image capture region")
        bbox = (left, top, right, bottom)
        try:
            return ImageGrab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            return ImageGrab.grab(bbox=bbox)

    def _full_region(self) -> BBox:
        virtual = _virtual_screen_bbox()
        if virtual is not None:
            return virtual
        try:
            from PIL import ImageGrab  # type: ignore

            image = ImageGrab.grab()
            return BBox(0, 0, int(image.width), int(image.height))
        except Exception as exc:
            raise ImageUnavailable(f"Cannot determine screen bounds: {exc}") from exc

    def capture_template(
        self,
        x: int,
        y: int,
        *,
        width: int | None = None,
        height: int | None = None,
    ) -> TemplateCapture | None:

        tw = max(16, int(width or self.default_template_width))
        th = max(12, int(height or self.default_template_height))
        virtual = _virtual_screen_bbox()
        if virtual is not None:
            left = max(virtual.x, int(x) - tw // 2)
            top = max(virtual.y, int(y) - th // 2)
            right = min(virtual.x + virtual.width, left + tw)
            bottom = min(virtual.y + virtual.height, top + th)
            left = max(virtual.x, right - tw)
            top = max(virtual.y, bottom - th)
            region = BBox(left, top, max(1, right - left), max(1, bottom - top))
        else:
            region = BBox(max(0, int(x) - tw // 2), max(0, int(y) - th // 2), tw, th)
        if region.width < 8 or region.height < 8:
            return None
        try:
            import numpy as np  # type: ignore

            image = self._grab(region).convert("L")
            if not has_2d_structure(np.asarray(image, dtype=np.float32), min_axis_std=2.0):
                return None
            buffer = io.BytesIO()
            image.save(buffer, format="PNG", optimize=True)
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        except Exception:
            return None
        if not encoded or len(encoded) > 20000:
            return None
        return TemplateCapture(template_b64=encoded, bbox=region)

    @staticmethod
    def _decode_template(template_b64: str) -> Any:
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore

        raw = base64.b64decode((template_b64 or "").encode("ascii"))
        image = Image.open(io.BytesIO(raw)).convert("L")
        return np.asarray(image, dtype=np.float32)

    def find_template(
        self,
        template_b64: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        search_radius: int = 600,
        min_score: float = 0.82,
        multiscale: bool = True,
    ) -> ImageMatch | None:
        if not (template_b64 or "").strip():
            return None
        try:
            import numpy as np  # type: ignore
        except Exception:
            return None
        try:
            template = self._decode_template(template_b64)
        except Exception:
            return None
        th, tw = template.shape
        if region is not None and region.area > 0:
            capture_region = region
        elif prefer_point is not None:
            virtual = _virtual_screen_bbox()
            radius = max(80, int(search_radius))
            if virtual is not None:
                left = max(virtual.x, int(prefer_point[0]) - radius)
                top = max(virtual.y, int(prefer_point[1]) - radius)
                right = min(virtual.x + virtual.width, int(prefer_point[0]) + radius)
                bottom = min(virtual.y + virtual.height, int(prefer_point[1]) + radius)
                capture_region = BBox(left, top, max(tw, right - left), max(th, bottom - top))
            else:
                capture_region = BBox(
                    max(0, int(prefer_point[0]) - radius),
                    max(0, int(prefer_point[1]) - radius),
                    radius * 2,
                    radius * 2,
                )
        else:
            capture_region = self._full_region()
        try:
            screen_image = self._grab(capture_region).convert("L")
            screen = np.asarray(screen_image, dtype=np.float32)
        except Exception:
            return None
        if multiscale:
            found_ms = match_arrays_multiscale(screen, template, min_score=min_score)
            if found_ms is None:
                return None
            x_idx, y_idx, score, mw, mh, best_scale = found_ms
            return ImageMatch(
                bbox=BBox(capture_region.x + x_idx, capture_region.y + y_idx, mw, mh),
                score=score,
                scale=best_scale,
            )
        found = match_arrays(screen, template, min_score=min_score)
        if found is None:
            return None
        x_idx, y_idx, score = found
        return ImageMatch(
            bbox=BBox(capture_region.x + x_idx, capture_region.y + y_idx, tw, th),
            score=score,
            scale=1.0,
        )


def get_default_visual_backend() -> NumpyTemplateBackend | None:
    """Return a NumpyTemplateBackend when optional image dependencies are available, else None."""
    if not image_available():
        return None
    try:
        return NumpyTemplateBackend()
    except Exception:
        return None
