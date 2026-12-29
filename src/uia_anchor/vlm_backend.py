"""Optional fully offline Local Vision-Language Model (VLM) fallback.

Supports local model files only (no cloud endpoints, no credentials, no telemetry,
and no network downloads). Optional runtimes are imported lazily so core UIAAnchor
stays lightweight:

  - ``omniparser``: local OmniParser ONNX detector or local JSON box parser
  - ``florence2``: local Florence-2 directory via ``transformers`` (``local_files_only=True``)
  - ``qwen_vl`` / ``llama_cpp``: local quantized GGUF (+ mmproj) via ``llama_cpp``
  - ``onnx``: local ONNX grounding/detector model via ``onnxruntime``
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import importlib.util
import json
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from uia_anchor.models import BBox, normalize_text, tokenize

VALID_VLM_BACKENDS = frozenset({"auto", "omniparser", "florence2", "qwen_vl", "llama_cpp", "onnx"})
VALID_VLM_DEVICES = frozenset({"auto", "cpu", "cuda", "dml"})
_FORBIDDEN_SCHEME_RE = re.compile(r"^(?:https?|ftp|ws|wss|file)://", re.IGNORECASE)
_COLOR_CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("orange", ("orange", "cam", "mau cam")),
    ("red", ("red", "do", "mau do")),
    ("green", ("green", "xanh la", "mau xanh la")),
    ("blue", ("blue", "xanh duong", "mau xanh duong", "xanh")),
    ("yellow", ("yellow", "vang", "mau vang")),
)


class VLMUnavailable(RuntimeError):
    """Raised when an offline VLM backend or local model file cannot be used."""


@dataclass
class VLMConfig:
    """Configuration for the opt-in offline VLM fallback (no credentials accepted)."""

    enabled: bool = False
    backend: str = "auto"
    model_path: str = ""
    model_sha256: str = ""
    device: str = "auto"
    max_image_side: int = 1024
    timeout_ms: int = 8000
    min_confidence: float = 0.55

    def __post_init__(self) -> None:
        self.backend = (self.backend or "auto").strip().casefold()
        if self.backend not in VALID_VLM_BACKENDS:
            raise ValueError(f"Unsupported vlm_backend {self.backend!r}")
        self.device = (self.device or "auto").strip().casefold()
        if self.device not in VALID_VLM_DEVICES:
            raise ValueError(f"Unsupported vlm_device {self.device!r}")
        if self.model_path:
            validate_local_model_path(self.model_path)
        self.max_image_side = max(128, min(4096, int(self.max_image_side or 1024)))
        self.timeout_ms = max(250, min(120000, int(self.timeout_ms or 8000)))
        self.min_confidence = max(0.0, min(1.0, float(self.min_confidence)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "backend": self.backend,
            "model_path": self.model_path,
            "model_sha256": self.model_sha256,
            "device": self.device,
            "max_image_side": self.max_image_side,
            "timeout_ms": self.timeout_ms,
            "min_confidence": round(self.min_confidence, 4),
        }

    @classmethod
    def from_env(
        cls,
        config_file: str | os.PathLike[str] | None = None,
        **overrides: Any,
    ) -> VLMConfig:
        """Load offline VLM settings from an optional local JSON file, env vars, and overrides."""
        data: dict[str, Any] = {}
        cfg_path_raw = str(config_file or os.environ.get("UIA_ANCHOR_VLM_CONFIG", "") or "").strip()
        if cfg_path_raw:
            cfg_path = Path(cfg_path_raw).expanduser()
        else:
            cfg_path = Path.home() / ".uia_anchor" / "vlm_config.json"
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
            except Exception:
                pass

        env_map = {
            "UIA_ANCHOR_VLM": "enabled",
            "UIA_ANCHOR_VLM_BACKEND": "backend",
            "UIA_ANCHOR_VLM_MODEL_PATH": "model_path",
            "UIA_ANCHOR_VLM_MODEL_SHA256": "model_sha256",
            "UIA_ANCHOR_VLM_DEVICE": "device",
            "UIA_ANCHOR_VLM_MAX_IMAGE_SIDE": "max_image_side",
            "UIA_ANCHOR_VLM_TIMEOUT_MS": "timeout_ms",
            "UIA_ANCHOR_VLM_MIN_CONFIDENCE": "min_confidence",
        }
        for env_key, field_name in env_map.items():
            raw = os.environ.get(env_key)
            if raw is None or raw.strip() == "":
                continue
            val = raw.strip()
            if field_name == "enabled":
                data[field_name] = val.casefold() in ("1", "true", "yes", "on")
            elif field_name in ("max_image_side", "timeout_ms"):
                try:
                    data[field_name] = int(val)
                except ValueError:
                    pass
            elif field_name == "min_confidence":
                try:
                    data[field_name] = float(val)
                except ValueError:
                    pass
            else:
                data[field_name] = val

        for key, value in overrides.items():
            if value is not None:
                data[key] = value

        # Never accept or persist credential fields.
        allowed = {
            "enabled",
            "backend",
            "model_path",
            "model_sha256",
            "device",
            "max_image_side",
            "timeout_ms",
            "min_confidence",
        }
        filtered = {k: v for k, v in data.items() if k in allowed}
        return cls(**filtered)


@dataclass
class VLMMatch:
    """Normalized localization result returned by a local VLM backend."""

    bbox: BBox = field(default_factory=BBox)
    confidence: float = 0.0
    label: str = ""
    role: str = ""
    explanation: str = ""
    backend: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "bbox": self.bbox.to_dict(),
            "confidence": round(float(self.confidence), 4),
            "label": self.label[:160],
            "role": self.role[:48],
            "explanation": self.explanation[:200],
            "backend": self.backend[:48],
        }


class LocalVLMBackend(Protocol):
    """Protocol implemented by offline VLM backends and unit-test fakes."""

    def locate(
        self,
        description: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        min_confidence: float | None = None,
        mask_regions: list[BBox] | None = None,
    ) -> VLMMatch | None: ...

    def release(self) -> None: ...


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def validate_local_model_path(model_path: str) -> Path:
    """Ensure ``model_path`` points to a local filesystem location (never a remote URL)."""
    raw = (model_path or "").strip()
    if not raw:
        raise ValueError("vlm_model_path is empty")
    if _FORBIDDEN_SCHEME_RE.match(raw) or "://" in raw:
        raise ValueError("vlm_model_path must be a local filesystem path, not a URL")
    return Path(raw).expanduser()


def verify_model_checksum(model_path: str | os.PathLike[str], expected_sha256: str) -> bool:
    """Verify SHA-256 checksum of a local model file when an expected digest is configured."""
    expected = (expected_sha256 or "").strip().casefold()
    if not expected:
        return True
    path = Path(model_path).expanduser()
    if not path.is_file():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest().casefold()
    if actual != expected:
        raise VLMUnavailable(f"Model checksum mismatch for {path.name}: expected {expected[:12]}..., got {actual[:12]}...")
    return True


def _virtual_screen_bbox() -> BBox:
    if sys.platform != "win32":
        return BBox(0, 0, 1920, 1080)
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
    return BBox(0, 0, 1920, 1080)


def mask_sensitive_regions(
    image: Any,
    capture_origin: tuple[int, int],
    sensitive_regions: list[BBox] | None,
) -> Any:
    """Paint opaque black rectangles over sensitive/password UI regions before local inference."""
    if not sensitive_regions:
        return image
    try:
        from PIL import ImageDraw  # type: ignore

        masked = image.copy()
        draw = ImageDraw.Draw(masked)
        ox, oy = int(capture_origin[0]), int(capture_origin[1])
        width, height = int(masked.width), int(masked.height)
        for region in sensitive_regions:
            if region.area <= 0:
                continue
            x0 = max(0, int(region.x - ox))
            y0 = max(0, int(region.y - oy))
            x1 = min(width, int(region.x + region.width - ox))
            y1 = min(height, int(region.y + region.height - oy))
            if x1 > x0 and y1 > y0:
                draw.rectangle((x0, y0, x1, y1), fill=(0, 0, 0))
        return masked
    except Exception:
        return image


def _resize_for_vlm(image: Any, max_side: int) -> tuple[Any, float, float]:
    width, height = int(image.width), int(image.height)
    limit = max(128, int(max_side))
    longest = max(width, height)
    if longest <= limit or width <= 0 or height <= 0:
        return image, 1.0, 1.0
    scale = limit / float(longest)
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    resized = image.resize((new_w, new_h))
    return resized, width / float(new_w), height / float(new_h)


def _capture_screen_region(
    region: BBox | None,
    *,
    sensitive_regions: list[BBox] | None = None,
    max_image_side: int = 1024,
) -> tuple[Any, tuple[int, int], float, float, BBox]:
    from PIL import ImageGrab  # type: ignore

    cap_region = region if (region is not None and region.area > 0) else _virtual_screen_bbox()
    left, top = int(cap_region.x), int(cap_region.y)
    right, bottom = left + int(cap_region.width), top + int(cap_region.height)
    bbox = (left, top, right, bottom)
    try:
        image = ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")
    except TypeError:
        image = ImageGrab.grab(bbox=bbox).convert("RGB")
    image = mask_sensitive_regions(image, (left, top), sensitive_regions)
    resized, sx, sy = _resize_for_vlm(image, max_image_side)
    return resized, (left, top), sx, sy, cap_region


def _color_match_score(description_norm: str, rgb_crop: Any) -> float:
    wanted_color = ""
    for color_name, aliases in _COLOR_CUES:
        if any(f" {alias} " in f" {description_norm} " for alias in aliases):
            wanted_color = color_name
            break
    if not wanted_color or rgb_crop is None:
        return 0.0
    try:
        import numpy as np  # type: ignore

        arr = np.asarray(rgb_crop, dtype=np.float32)
        if arr.ndim != 3 or arr.shape[2] < 3 or arr.size == 0:
            return 0.0
        r = float(arr[..., 0].mean())
        g = float(arr[..., 1].mean())
        b = float(arr[..., 2].mean())
        if wanted_color == "orange":
            return 0.25 if (r > 150 and 70 <= g <= 195 and b < 130 and r > g) else 0.0
        if wanted_color == "red":
            return 0.25 if (r > 140 and r > g * 1.35 and r > b * 1.35) else 0.0
        if wanted_color == "green":
            return 0.25 if (g > 110 and g > r * 1.15 and g > b * 1.15) else 0.0
        if wanted_color == "blue":
            return 0.25 if (b > 120 and b > r * 1.2 and b >= g) else 0.0
        if wanted_color == "yellow":
            return 0.25 if (r > 165 and g > 155 and b < 120) else 0.0
    except Exception:
        return 0.0
    return 0.0


def _spatial_match_score(description_norm: str, box: BBox, screen_bbox: BBox) -> float:
    if screen_bbox.width <= 0 or screen_bbox.height <= 0:
        return 0.0
    cx, cy = box.center
    nx = (cx - screen_bbox.x) / float(screen_bbox.width)
    ny = (cy - screen_bbox.y) / float(screen_bbox.height)
    bonus = 0.0
    padded = f" {description_norm} "
    if any(k in padded for k in (" top ", " goc tren ", " phia tren ", " tren ")):
        bonus += 0.15 if ny <= 0.4 else -0.05
    if any(k in padded for k in (" bottom ", " goc duoi ", " phia duoi ", " duoi ")):
        bonus += 0.15 if ny >= 0.6 else -0.05
    if any(k in padded for k in (" left ", " ben trai ", " goc trai ", " trai ")):
        bonus += 0.15 if nx <= 0.4 else -0.05
    if any(k in padded for k in (" right ", " ben phai ", " goc phai ", " phai ")):
        bonus += 0.15 if nx >= 0.6 else -0.05
    if any(k in padded for k in (" center ", " middle ", " giua ")):
        bonus += 0.12 if (0.3 <= nx <= 0.7 and 0.3 <= ny <= 0.7) else -0.05
    return bonus


def score_box_against_description(
    description: str,
    label: str,
    box: BBox,
    screen_bbox: BBox,
    *,
    rgb_crop: Any = None,
    base_confidence: float = 0.5,
) -> float:
    """Combine lexical overlap, bilingual spatial hints, and dominant RGB color cues."""
    desc_norm = normalize_text(description)
    label_norm = normalize_text(label)
    score = float(base_confidence) * 0.55
    if desc_norm and label_norm:
        if label_norm in desc_norm or desc_norm in label_norm:
            score += 0.35
        else:
            dt = tokenize(description)
            lt = tokenize(label)
            if dt and lt:
                score += 0.30 * (len(dt & lt) / max(1, len(lt)))
    score += _spatial_match_score(desc_norm, box, screen_bbox)
    score += _color_match_score(desc_norm, rgb_crop)
    return max(0.0, min(1.0, score))


def _extract_json_bbox(raw_text: str, image_size: tuple[int, int]) -> tuple[BBox | None, float, str, str]:
    """Parse ``{"bbox": [x1, y1, x2, y2], ...}`` from local VLM output text."""
    text = (raw_text or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None, 0.0, "", ""
    try:
        data = json.loads(match.group(0))
    except Exception:
        return None, 0.0, "", ""
    if not isinstance(data, dict):
        return None, 0.0, "", ""
    coords = data.get("bbox") or data.get("box")
    if not isinstance(coords, (list, tuple)) or len(coords) < 4:
        return None, 0.0, "", ""
    try:
        x1, y1, x2, y2 = (float(coords[0]), float(coords[1]), float(coords[2]), float(coords[3]))
    except (TypeError, ValueError):
        return None, 0.0, "", ""
    img_w, img_h = max(1, int(image_size[0])), max(1, int(image_size[1]))
    if max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.01:
        x1, x2 = x1 * img_w, x2 * img_w
        y1, y2 = y1 * img_h, y2 * img_h
    elif max(x2, y2) <= 1000 and (img_w > 1000 or img_h > 1000 or data.get("normalized")):
        x1, x2 = (x1 / 1000.0) * img_w, (x2 / 1000.0) * img_w
        y1, y2 = (y1 / 1000.0) * img_h, (y2 / 1000.0) * img_h
    bx = int(round(min(x1, x2)))
    by = int(round(min(y1, y2)))
    bw = max(1, int(round(abs(x2 - x1))))
    bh = max(1, int(round(abs(y2 - y1))))
    conf = 0.72
    try:
        if "confidence" in data:
            conf = float(data["confidence"])
    except (TypeError, ValueError):
        conf = 0.72
    conf = max(0.0, min(1.0, conf))
    return BBox(bx, by, bw, bh), conf, str(data.get("label") or ""), str(data.get("role") or "")


def _ort_providers(device: str) -> list[str]:
    if device == "cuda":
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    if device == "dml":
        return ["DmlExecutionProvider", "CPUExecutionProvider"]
    if device == "cpu":
        return ["CPUExecutionProvider"]
    return ["DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]


class OmniParserLocalAdapter:
    """Offline OmniParser-style adapter reading a local JSON box dump or local ONNX detector."""

    name = "omniparser"

    def __init__(self, config: VLMConfig) -> None:
        self.config = config
        self._session: Any = None
        self._cached_boxes: list[dict[str, Any]] | None = None

    def _load(self) -> None:
        model_path = validate_local_model_path(self.config.model_path)
        if not model_path.exists():
            raise VLMUnavailable(f"OmniParser model path not found: {model_path}")
        if model_path.is_file() and model_path.suffix.casefold() == ".json":
            loaded = json.loads(model_path.read_text(encoding="utf-8"))
            self._cached_boxes = list(loaded) if isinstance(loaded, list) else list(loaded.get("boxes") or [])
            return
        if model_path.is_file():
            verify_model_checksum(model_path, self.config.model_sha256)
            if not _module_available("onnxruntime"):
                raise VLMUnavailable("onnxruntime is not installed (install extra: pip install -e '.[vlm-onnx]')")
            import onnxruntime as ort  # type: ignore

            self._session = ort.InferenceSession(str(model_path), providers=_ort_providers(self.config.device))
            return
        boxes_json = model_path / "boxes.json"
        if boxes_json.is_file():
            loaded = json.loads(boxes_json.read_text(encoding="utf-8"))
            self._cached_boxes = list(loaded) if isinstance(loaded, list) else list(loaded.get("boxes") or [])
            return
        raise VLMUnavailable(f"No supported OmniParser artifact found in {model_path}")

    def locate(
        self,
        description: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        min_confidence: float | None = None,
        mask_regions: list[BBox] | None = None,
    ) -> VLMMatch | None:
        if self._session is None and self._cached_boxes is None:
            self._load()
        threshold = float(self.config.min_confidence if min_confidence is None else min_confidence)
        screen_bbox = region if (region is not None and region.area > 0) else _virtual_screen_bbox()
        image = None
        origin = (screen_bbox.x, screen_bbox.y)
        sx = sy = 1.0
        if _module_available("PIL"):
            try:
                image, origin, sx, sy, screen_bbox = _capture_screen_region(
                    region,
                    sensitive_regions=mask_regions,
                    max_image_side=self.config.max_image_side,
                )
            except Exception:
                image = None
        boxes = self._cached_boxes
        if boxes is None and self._session is not None and image is not None:
            import numpy as np  # type: ignore

            inp_name = self._session.get_inputs()[0].name
            arr = np.asarray(image, dtype=np.float32) / 255.0
            arr = np.transpose(arr, (2, 0, 1))[None, ...]
            outputs = self._session.run(None, {inp_name: arr})
            boxes = []
            if outputs and len(outputs[0]) > 0:
                for row in outputs[0]:
                    if len(row) >= 5:
                        x1, y1, x2, y2, conf = (float(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]))
                        boxes.append(
                            {
                                "bbox": {
                                    "x": int(round(origin[0] + x1 * sx)),
                                    "y": int(round(origin[1] + y1 * sy)),
                                    "width": max(1, int(round((x2 - x1) * sx))),
                                    "height": max(1, int(round((y2 - y1) * sy))),
                                },
                                "confidence": conf,
                                "label": "",
                                "role": "button",
                            }
                        )
        if not boxes:
            return None
        best: VLMMatch | None = None
        for entry in boxes:
            if not isinstance(entry, dict):
                continue
            raw_bbox = entry.get("bbox")
            if isinstance(raw_bbox, dict):
                box = BBox.from_dict(raw_bbox)
            elif isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) >= 4:
                box = BBox(
                    int(raw_bbox[0]),
                    int(raw_bbox[1]),
                    max(1, int(raw_bbox[2] - raw_bbox[0])),
                    max(1, int(raw_bbox[3] - raw_bbox[1])),
                )
            else:
                continue
            if box.area <= 0:
                continue
            crop = None
            if image is not None:
                try:
                    cx0 = max(0, int((box.x - origin[0]) / sx))
                    cy0 = max(0, int((box.y - origin[1]) / sy))
                    cx1 = min(image.width, int((box.x + box.width - origin[0]) / sx))
                    cy1 = min(image.height, int((box.y + box.height - origin[1]) / sy))
                    if cx1 > cx0 and cy1 > cy0:
                        crop = image.crop((cx0, cy0, cx1, cy1))
                except Exception:
                    crop = None
            label = str(entry.get("label") or "")
            base_conf = float(entry.get("confidence", 0.7) or 0.7)
            score = score_box_against_description(
                description,
                label,
                box,
                screen_bbox,
                rgb_crop=crop,
                base_confidence=base_conf,
            )
            if score >= threshold and (best is None or score > best.confidence):
                best = VLMMatch(
                    bbox=box,
                    confidence=score,
                    label=label,
                    role=str(entry.get("role") or ""),
                    explanation=f"matched {description[:60]}",
                    backend=self.name,
                )
        return best

    def release(self) -> None:
        self._session = None
        self._cached_boxes = None


class Florence2LocalAdapter:
    """Offline Florence-2 adapter using local ``transformers`` weights only."""

    name = "florence2"

    def __init__(self, config: VLMConfig) -> None:
        self.config = config
        self._model: Any = None
        self._processor: Any = None

    def _load(self) -> None:
        if not _module_available("transformers") or not _module_available("torch"):
            raise VLMUnavailable(
                "transformers and torch are not installed (install extra: pip install -e '.[vlm-transformers]')"
            )
        model_path = validate_local_model_path(self.config.model_path)
        if not model_path.is_dir():
            raise VLMUnavailable(f"Florence-2 local model directory not found: {model_path}")
        from transformers import AutoModelForCausalLM, AutoProcessor  # type: ignore

        self._processor = AutoProcessor.from_pretrained(str(model_path), local_files_only=True)
        self._model = AutoModelForCausalLM.from_pretrained(str(model_path), local_files_only=True)

    def locate(
        self,
        description: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        min_confidence: float | None = None,
        mask_regions: list[BBox] | None = None,
    ) -> VLMMatch | None:
        if self._model is None or self._processor is None:
            self._load()
        image, origin, sx, sy, screen_bbox = _capture_screen_region(
            region,
            sensitive_regions=mask_regions,
            max_image_side=self.config.max_image_side,
        )
        prompt = f"<CAPTION_TO_PHRASE_GROUNDING>{description}"
        inputs = self._processor(text=prompt, images=image, return_tensors="pt")
        generated_ids = self._model.generate(**inputs, max_new_tokens=128)
        decoded = self._processor.batch_decode(generated_ids, skip_special_tokens=False)[0]
        parsed = self._processor.post_process_generation(
            decoded,
            task="<CAPTION_TO_PHRASE_GROUNDING>",
            image_size=(image.width, image.height),
        )
        grounding = parsed.get("<CAPTION_TO_PHRASE_GROUNDING>") if isinstance(parsed, dict) else None
        if not isinstance(grounding, dict):
            return None
        bboxes = grounding.get("bboxes") or []
        labels = grounding.get("labels") or []
        threshold = float(self.config.min_confidence if min_confidence is None else min_confidence)
        best: VLMMatch | None = None
        for idx, raw_box in enumerate(bboxes):
            if not isinstance(raw_box, (list, tuple)) or len(raw_box) < 4:
                continue
            box = BBox(
                int(round(origin[0] + float(raw_box[0]) * sx)),
                int(round(origin[1] + float(raw_box[1]) * sy)),
                max(1, int(round((float(raw_box[2]) - float(raw_box[0])) * sx))),
                max(1, int(round((float(raw_box[3]) - float(raw_box[1])) * sy))),
            )
            label = str(labels[idx]) if idx < len(labels) else ""
            score = score_box_against_description(description, label, box, screen_bbox, base_confidence=0.75)
            if score >= threshold and (best is None or score > best.confidence):
                best = VLMMatch(
                    bbox=box,
                    confidence=score,
                    label=label,
                    explanation="florence2 local phrase grounding",
                    backend=self.name,
                )
        return best

    def release(self) -> None:
        self._model = None
        self._processor = None


class QwenVLGGUFAdapter:
    """Offline Qwen2.5-VL / Qwen3-VL adapter via local ``llama_cpp`` GGUF model."""

    name = "qwen_vl"

    def __init__(self, config: VLMConfig) -> None:
        self.config = config
        self._llm: Any = None

    def _load(self) -> None:
        if not _module_available("llama_cpp"):
            raise VLMUnavailable("llama-cpp-python is not installed (install extra: pip install -e '.[vlm-gguf]')")
        model_path = validate_local_model_path(self.config.model_path)
        if not model_path.is_file():
            raise VLMUnavailable(f"GGUF model file not found: {model_path}")
        verify_model_checksum(model_path, self.config.model_sha256)
        from llama_cpp import Llama  # type: ignore

        n_gpu_layers = -1 if self.config.device in ("cuda", "dml") else 0
        self._llm = Llama(model_path=str(model_path), n_ctx=2048, n_gpu_layers=n_gpu_layers, verbose=False)

    def locate(
        self,
        description: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        min_confidence: float | None = None,
        mask_regions: list[BBox] | None = None,
    ) -> VLMMatch | None:
        if self._llm is None:
            self._load()
        image, origin, sx, sy, _screen_bbox = _capture_screen_region(
            region,
            sensitive_regions=mask_regions,
            max_image_side=self.config.max_image_side,
        )
        prompt = (
            "Locate the UI element matching the description below. "
            "Respond only with JSON: "
            '{"bbox": [x1, y1, x2, y2], "confidence": 0.0, "label": "", "role": ""}.\n'
            f"Target: {description}"
        )
        import base64
        import io

        buf = io.BytesIO()
        image.save(buf, format="PNG")
        data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        resp = self._llm.create_chat_completion(
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_uri}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
            max_tokens=160,
            temperature=0.0,
        )
        text = ""
        if isinstance(resp, dict):
            choices = resp.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                text = str(msg.get("content") or "")
        box, conf, label, role = _extract_json_bbox(text, (image.width, image.height))
        threshold = float(self.config.min_confidence if min_confidence is None else min_confidence)
        if box is None or conf < threshold:
            return None
        mapped = BBox(
            int(round(origin[0] + box.x * sx)),
            int(round(origin[1] + box.y * sy)),
            max(1, int(round(box.width * sx))),
            max(1, int(round(box.height * sy))),
        )
        return VLMMatch(
            bbox=mapped,
            confidence=conf,
            label=label,
            role=role,
            explanation="local gguf grounding",
            backend=self.name,
        )

    def release(self) -> None:
        self._llm = None


class ONNXGroundingAdapter(OmniParserLocalAdapter):
    """Generic local ONNX UI detector/grounding adapter via ``onnxruntime``."""

    name = "onnx"


class OfflineVLMRouter:
    """Lifecycle-managed offline VLM wrapper enforcing timeout, confidence threshold, and cleanup."""

    def __init__(self, config: VLMConfig, *, adapter: LocalVLMBackend | None = None) -> None:
        self.config = config
        self._adapter: LocalVLMBackend | None = adapter
        self._lock = threading.Lock()

    def _build_adapter(self) -> LocalVLMBackend:
        backend = self.config.backend
        model_path = self.config.model_path
        if backend == "auto":
            suffix = Path(model_path).suffix.casefold() if model_path else ""
            if suffix == ".gguf":
                backend = "qwen_vl"
            elif suffix == ".json":
                backend = "omniparser"
            elif suffix == ".onnx":
                backend = "onnx"
            elif model_path and Path(model_path).is_dir():
                backend = "florence2"
            else:
                raise VLMUnavailable("Cannot auto-detect VLM backend without a valid local vlm_model_path")
        if backend == "omniparser":
            return OmniParserLocalAdapter(self.config)
        if backend == "florence2":
            return Florence2LocalAdapter(self.config)
        if backend in ("qwen_vl", "llama_cpp"):
            return QwenVLGGUFAdapter(self.config)
        if backend == "onnx":
            return ONNXGroundingAdapter(self.config)
        raise VLMUnavailable(f"Unsupported VLM backend: {backend!r}")

    def locate(
        self,
        description: str,
        *,
        region: BBox | None = None,
        prefer_point: tuple[int, int] | None = None,
        min_confidence: float | None = None,
        mask_regions: list[BBox] | None = None,
    ) -> VLMMatch | None:
        query = (description or "").strip()
        if not self.config.enabled or not query:
            return None
        threshold = float(self.config.min_confidence if min_confidence is None else min_confidence)
        if self._adapter is None:
            with self._lock:
                if self._adapter is None:
                    self._adapter = self._build_adapter()
        adapter = self._adapter
        result_box: dict[str, Any] = {}

        def _worker() -> None:
            try:
                result_box["match"] = adapter.locate(
                    query,
                    region=region,
                    prefer_point=prefer_point,
                    min_confidence=threshold,
                    mask_regions=mask_regions,
                )
            except Exception as exc:
                result_box["error"] = exc

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        thread.join(timeout=max(0.05, self.config.timeout_ms / 1000.0))
        if thread.is_alive():
            self.release()
            raise TimeoutError(f"Local VLM inference timed out after {self.config.timeout_ms}ms")
        if "error" in result_box:
            raise result_box["error"]
        match = result_box.get("match")
        if match is None or float(getattr(match, "confidence", 0.0) or 0.0) < threshold:
            return None
        return match

    def release(self) -> None:
        with self._lock:
            adapter = self._adapter
            self._adapter = None
        if adapter is not None:
            try:
                adapter.release()
            except Exception:
                pass
        gc.collect()


def vlm_info(config: VLMConfig | None = None) -> dict[str, Any]:
    """Return read-only availability metadata for optional offline VLM backends."""
    cfg = config if config is not None else VLMConfig.from_env()
    deps = {
        "PIL": _module_available("PIL"),
        "numpy": _module_available("numpy"),
        "onnxruntime": _module_available("onnxruntime"),
        "llama_cpp": _module_available("llama_cpp"),
        "transformers": _module_available("transformers"),
        "torch": _module_available("torch"),
    }
    has_runtime = bool(deps["onnxruntime"] or deps["llama_cpp"] or (deps["transformers"] and deps["torch"]))
    model_exists = False
    if cfg.model_path:
        try:
            model_exists = validate_local_model_path(cfg.model_path).exists()
        except ValueError:
            model_exists = False
    available = bool(cfg.enabled and model_exists and (has_runtime or cfg.model_path.casefold().endswith(".json")))
    if not cfg.enabled:
        reason = "disabled (opt-in via --vlm or UIA_ANCHOR_VLM=1)"
    elif not cfg.model_path:
        reason = "no local vlm_model_path configured"
    elif not model_exists:
        reason = f"local model path not found: {cfg.model_path}"
    elif not has_runtime and not cfg.model_path.casefold().endswith(".json"):
        reason = "no optional VLM runtime installed (install extra: vlm-onnx, vlm-gguf, or vlm-transformers)"
    else:
        reason = "ready"
    return {
        "available": available,
        "enabled": bool(cfg.enabled),
        "backend": cfg.backend,
        "device": cfg.device,
        "model_path_configured": bool(cfg.model_path),
        "model_exists": model_exists,
        "reason": reason,
        "dependencies": deps,
        "offline_only": True,
    }


def get_default_vlm_backend(config: VLMConfig | None = None) -> OfflineVLMRouter | None:
    """Return an ``OfflineVLMRouter`` only when explicitly enabled and configured with a local model."""
    cfg = config if config is not None else VLMConfig.from_env()
    if not cfg.enabled or not cfg.model_path:
        return None
    try:
        model_path = validate_local_model_path(cfg.model_path)
    except ValueError:
        return None
    if not model_path.exists():
        return None
    return OfflineVLMRouter(cfg)
