"""Unified vision engine for image-driven macro actions."""

from __future__ import annotations

import logging
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from core.image_matcher import (
    CV2_AVAILABLE,
    PIL_AVAILABLE,
    ImageMatcher,
    TEMPLATES_DIR,
    canonicalize_template_path,
    resolve_template_path,
)

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover - guarded by CV2_AVAILABLE
    cv2 = None
    np = None

logger = logging.getLogger(__name__)

VISION_AVAILABLE = CV2_AVAILABLE and PIL_AVAILABLE
# With several sizes to try, a match this good ends the search early (the size
# that matched last time is tried first, so a target that keeps its size is
# found in one pass instead of one per size).
CLEAR_MATCH = 0.95
VISION_METHODS = {"template"}


@dataclass
class VisionTarget:
    """Serializable target definition used by the vision engine."""

    template_path: str = ""
    template_image: Any = None
    method: str = "template"
    confidence: float = 0.88
    search_region: Optional[Tuple[int, int, int, int]] = None
    scale_range: Tuple[float, float] = (1.0, 1.0)
    scale_steps: int = 1
    use_edges: bool = False
    name: str = ""


@dataclass
class VisionResult:
    """Result of one target detection attempt."""

    found: bool
    x: Optional[int] = None
    y: Optional[int] = None
    confidence: float = 0.0
    method: str = ""
    scale: float = 1.0
    search_region: Optional[Tuple[int, int, int, int]] = None
    template_size: Tuple[int, int] = (0, 0)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_legacy_tuple(self) -> Optional[Tuple[int, int, float]]:
        if not self.found or self.x is None or self.y is None:
            return None
        return (int(self.x), int(self.y), float(self.confidence))


def _coerce_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_region(value: Any) -> Optional[Tuple[int, int, int, int]]:
    if value in (None, ""):
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        left, top, right, bottom = (int(v) for v in value)
    except (TypeError, ValueError):
        return None
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def _normalize_scale_range(value: Any) -> Tuple[float, float]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        low = max(0.2, min(3.0, _coerce_float(value[0], 1.0)))
        high = max(0.2, min(3.0, _coerce_float(value[1], 1.0)))
        return (min(low, high), max(low, high))
    return (1.0, 1.0)


class VisionEngine:
    """Central image detection engine with legacy ImageMatcher compatibility."""

    def __init__(self, templates_dir: str = None, capture_provider=None):
        self.templates_dir = templates_dir or TEMPLATES_DIR
        self.capture_provider = capture_provider
        self._matcher = ImageMatcher(self.templates_dir)
        self._prepared_templates = OrderedDict()
        self._prepared_color_templates = OrderedDict()
        self._good_sizes: Dict[Any, float] = {}  # template -> scale that matched last

    @staticmethod
    def is_available() -> bool:
        return VISION_AVAILABLE

    def clear_template_cache(self):
        self._matcher.clear_template_cache()
        self._prepared_templates.clear()
        self._prepared_color_templates.clear()
        self._good_sizes.clear()

    def _template_cache_key(self, target, use_edges):
        # An explicit in-memory image must never be cached under the path key:
        # two different images sharing a path would return stale pixels.
        if target.template_image is not None:
            return None
        if not target.template_path:
            return None
        path = resolve_template_path(target.template_path, self.templates_dir)
        if not path:
            return None
        try:
            stat = os.stat(path)
            return (os.path.realpath(path), stat.st_mtime_ns, stat.st_size, bool(use_edges))
        except OSError:
            return None

    def _prepared_template(self, template, target, *, use_edges):
        key = self._template_cache_key(target, use_edges)
        if key is not None and key in self._prepared_templates:
            prepared = self._prepared_templates.pop(key)
            self._prepared_templates[key] = prepared
            return prepared
        if template is None and target.template_path:
            template = self.load_template(target.template_path)
        gray = self._pil_to_gray(template)
        if gray is None:
            return None
        prepared = cv2.Canny(gray, 50, 150) if use_edges else gray
        if key is not None:
            self._prepared_templates[key] = prepared
            while len(self._prepared_templates) > 32:
                self._prepared_templates.popitem(last=False)
        return prepared

    def _prepared_color_template(self, template, target):
        key = self._template_cache_key(target, False)
        if key is not None and key in self._prepared_color_templates:
            prepared = self._prepared_color_templates.pop(key)
            self._prepared_color_templates[key] = prepared
            return prepared
        if template is None and target.template_path:
            template = self.load_template(target.template_path)
        if template is None:
            return None
        try:
            prepared = self._pil_to_rgb(template)
        except Exception:
            return None
        if key is not None:
            self._prepared_color_templates[key] = prepared
            while len(self._prepared_color_templates) > 32:
                self._prepared_color_templates.popitem(last=False)
        return prepared

    def capture_screen(self, region: Optional[Tuple[int, int, int, int]] = None):
        if callable(self.capture_provider):
            return self.capture_provider(region)
        return self._matcher.capture_screen(region)

    def capture_template(self, region: Tuple[int, int, int, int]):
        return self.capture_screen(region)

    def save_template(self, image, path: str = None) -> str:
        return self._matcher.save_template(image, path)

    def load_template(self, path: str):
        return self._matcher.load_template(path)

    def find_template_path(
        self,
        template_path: str,
        search_region: Optional[Tuple[int, int, int, int]] = None,
        confidence: float = 0.88,
        method: str = "template",
    ) -> Optional[Tuple[int, int, float]]:
        target = VisionTarget(
            template_path=template_path,
            search_region=_normalize_region(search_region),
            confidence=max(0.0, min(1.0, _coerce_float(confidence, 0.88))),
            method=method,
        )
        return self.detect(target).as_legacy_tuple()

    def find_template(
        self,
        template,
        search_region: Optional[Tuple[int, int, int, int]] = None,
        confidence: float = 0.88,
        method: str = "template",
    ) -> Optional[Tuple[int, int, float]]:
        target = VisionTarget(
            template_image=template,
            search_region=_normalize_region(search_region),
            confidence=max(0.0, min(1.0, _coerce_float(confidence, 0.88))),
            method=method,
        )
        return self.detect(target).as_legacy_tuple()

    def target_from_data(self, data: Dict[str, Any]) -> VisionTarget:
        payload = dict(data or {})
        target_data = payload.get("target")
        if not isinstance(target_data, dict):
            target_data = {}

        template_path = target_data.get("template_path", payload.get("template_path", ""))
        confidence = target_data.get("confidence", payload.get("confidence", payload.get("threshold", 0.88)))
        search_region = target_data.get("search_region", payload.get("search_region"))
        method = str(target_data.get("method", payload.get("method", "template")) or "template").lower()

        return VisionTarget(
            template_path=canonicalize_template_path(template_path),
            method=method if method in VISION_METHODS else "template",
            confidence=max(0.0, min(1.0, _coerce_float(confidence, 0.88))),
            search_region=_normalize_region(search_region),
            scale_range=_normalize_scale_range(target_data.get("scale_range", payload.get("scale_range"))),
            scale_steps=max(1, min(9, _coerce_int(target_data.get("scale_steps", payload.get("scale_steps", 1)), 1))),
            use_edges=bool(target_data.get("use_edges", payload.get("use_edges", False))),
            name=str(target_data.get("name", payload.get("target_name", "")) or ""),
        )

    def detect_data(self, data: Dict[str, Any]) -> VisionResult:
        return self.detect(self.target_from_data(data))

    def detect_many_data(self, payloads):
        """Detect multiple templates from one captured desktop frame."""
        targets = [self.target_from_data(payload) for payload in payloads]
        if not targets:
            return []
        if not self.is_available():
            return [VisionResult(False, method="template", search_region=t.search_region) for t in targets]
        screen = self.capture_screen(None)
        if screen is None:
            return [VisionResult(False, method="template", search_region=t.search_region) for t in targets]
        # Shared groups use one desktop frame; decode its channels only once.
        full_gray = self._pil_to_gray(screen)
        full_rgb = self._pil_to_rgb(screen)
        full_half = (
            cv2.resize(full_gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
            if full_gray is not None and min(full_gray.shape[:2]) >= 16
            else None
        )
        results = []
        origin_x = origin_y = None
        for target in targets:
            target_screen = screen
            target_gray = full_gray
            target_rgb = full_rgb
            target_half = full_half
            if target.search_region:
                left, top, right, bottom = target.search_region
                if origin_x is None:
                    try:
                        from linuxio.screen import get_virtual_screen_rect
                        origin_x, origin_y, _right, _bottom = get_virtual_screen_rect()
                    except Exception:
                        origin_x = origin_y = 0
                rx0, ry0 = max(0, left - origin_x), max(0, top - origin_y)
                rx1, ry1 = max(rx0, right - origin_x), max(ry0, bottom - origin_y)
                if full_gray is not None:
                    target_gray = full_gray[ry0:ry1, rx0:rx1]
                    target_rgb = full_rgb[ry0:ry1, rx0:rx1] if full_rgb is not None else None
                    target_half = None
                else:
                    target_screen = screen.crop((rx0, ry0, rx1, ry1))
                    target_gray = target_rgb = target_half = None
            results.append(self._detect_on_screen(
                target_screen, target, screen_gray=target_gray, screen_rgb=target_rgb,
                half_screen=target_half,
                origin=(origin_x + rx0, origin_y + ry0) if target.search_region else None,
            ))
        return results

    def detect(self, target: VisionTarget) -> VisionResult:
        if not self.is_available():
            logger.warning("VisionEngine unavailable: OpenCV/Pillow missing")
            return VisionResult(False, method=target.method, search_region=target.search_region)

        template = target.template_image
        if template is None and not target.template_path:
            return VisionResult(False, method=target.method, search_region=target.search_region)

        screen = self.capture_screen(target.search_region)
        if screen is None:
            return VisionResult(False, method=target.method, search_region=target.search_region)

        return self._detect_on_screen(screen, target)

    def _detect_on_screen(self, screen, target: VisionTarget, *, screen_gray=None, screen_rgb=None, half_screen=None, origin=None) -> VisionResult:
        return self._detect_template(
            screen, target.template_image, target,
            screen_gray=screen_gray, screen_rgb=screen_rgb, half_screen=half_screen,
            origin=origin,
        )

    def _pil_to_gray(self, image):
        if not CV2_AVAILABLE or image is None:
            return None
        try:
            if isinstance(image, np.ndarray):
                if image.ndim == 2:
                    return image
                return cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
            # Pillow's native L conversion avoids allocating an intermediate RGB
            # array and is substantially faster for full-screen frames.
            return np.asarray(image.convert("L"))
        except Exception as exc:
            logger.debug("Failed to convert image to grayscale: %s", exc)
            return None

    def _pil_to_rgb(self, image):
        if not CV2_AVAILABLE or image is None:
            return None
        try:
            if isinstance(image, np.ndarray):
                if image.ndim == 3 and image.shape[2] == 3:
                    return image
                if image.ndim == 2:
                    return cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)
                return cv2.cvtColor(image, cv2.COLOR_RGBA2RGB)
            rgb = image if image.mode == "RGB" else image.convert("RGB")
            return np.asarray(rgb)
        except Exception as exc:
            logger.debug("Failed to convert image to RGB: %s", exc)
            return None

    def _preprocess_for_template(self, image, use_edges=False, *, gray=None):
        gray = gray if gray is not None else self._pil_to_gray(image)
        if gray is None:
            return None
        if use_edges:
            return cv2.Canny(gray, 50, 150)
        return gray

    def _detect_template(self, screen, template, target: VisionTarget, *, screen_gray=None, screen_rgb=None, half_screen=None, origin=None) -> VisionResult:
        template_cv = self._prepared_template(template, target, use_edges=target.use_edges)
        if template_cv is None:
            return VisionResult(False, method="template", search_region=target.search_region)

        screen_cv = self._preprocess_for_template(screen, target.use_edges, gray=screen_gray)
        if screen_cv is None:
            return VisionResult(False, method="template", search_region=target.search_region)

        sh, sw = screen_cv.shape[:2]
        base_th, base_tw = template_cv.shape[:2]
        if base_tw <= 0 or base_th <= 0:
            return VisionResult(False, method="template", search_region=target.search_region)

        low, high = target.scale_range
        if target.scale_steps <= 1 or abs(high - low) < 1e-6:
            scales = [low]
        else:
            scales = [float(v) for v in np.linspace(low, high, target.scale_steps)]
        size_key = target.template_path or None
        remembered = size_key in self._good_sizes
        if len(scales) > 1:
            first = self._good_sizes.get(size_key, 1.0)
            scales.sort(key=lambda scale: abs(scale - first))

        best = VisionResult(
            False,
            confidence=-1.0,
            method="template",
            search_region=target.search_region,
            template_size=(base_tw, base_th),
        )
        screen_rgb = None if target.use_edges else (screen_rgb if screen_rgb is not None else self._pil_to_rgb(screen))
        template_rgb = None if target.use_edges else self._prepared_color_template(template, target)

        for scale in scales:
            tw = max(1, int(round(base_tw * scale)))
            th = max(1, int(round(base_th * scale)))
            if tw > sw or th > sh:
                continue

            if tw == base_tw and th == base_th:
                scaled_template = template_cv
            else:
                interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
                scaled_template = cv2.resize(template_cv, (tw, th), interpolation=interpolation)

            # Constant templates need normalized difference because correlation
            # is undefined for them.
            if float(np.std(scaled_template)) < 1.0:
                if not np.any(scaled_template):
                    # TM_SQDIFF_NORMED is undefined for a zero-energy (all
                    # black) template and reports a difference of 1 everywhere.
                    # Use the unnormalized metric and scale the worst-case
                    # error back into a 0..1 confidence.
                    result = cv2.matchTemplate(screen_cv, scaled_template, cv2.TM_SQDIFF)
                    min_val, _, min_loc, _ = cv2.minMaxLoc(result)
                    max_error = float(tw * th) * 255.0 * 255.0
                    max_val = 1.0 - float(min_val) / max_error if max_error else 0.0
                    max_loc = min_loc
                else:
                    result = cv2.matchTemplate(screen_cv, scaled_template, cv2.TM_SQDIFF_NORMED)
                    min_val, _, min_loc, _ = cv2.minMaxLoc(result)
                    max_val, max_loc = 1.0 - float(min_val), min_loc
            else:
                if screen_rgb is not None and template_rgb is not None:
                    if tw == base_tw and th == base_th:
                        scaled_rgb = template_rgb
                    else:
                        interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
                        scaled_rgb = cv2.resize(template_rgb, (tw, th), interpolation=interpolation)
                else:
                    scaled_rgb = None
                max_val, max_loc = self._fast_verified_match(
                    screen_cv, scaled_template,
                    screen_rgb=screen_rgb, template_rgb=scaled_rgb,
                    half_screen=half_screen,
                )
            if max_val > best.confidence:
                if origin is not None:
                    # The caller cropped the frame itself (possibly clamping
                    # the ROI), so use the crop's real origin, not the
                    # requested search_region.
                    offset_x, offset_y = origin
                elif target.search_region:
                    offset_x, offset_y = target.search_region[0], target.search_region[1]
                else:
                    offset_x = offset_y = 0
                best = VisionResult(
                    found=max_val >= target.confidence,
                    x=offset_x + max_loc[0] + tw // 2,
                    y=offset_y + max_loc[1] + th // 2,
                    confidence=float(max_val),
                    method="template",
                    scale=scale,
                    search_region=target.search_region,
                    template_size=(tw, th),
                )
            if len(scales) > 1 and (max_val >= max(target.confidence, CLEAR_MATCH)
                                    or (remembered and scale == scales[0]
                                        and max_val >= target.confidence)):
                break  # a clear match, or the size that matched last time still matches
        if best.found and size_key is not None:
            self._good_sizes[size_key] = best.scale

        if best.confidence < 0:
            return VisionResult(False, method="template", search_region=target.search_region, template_size=(base_tw, base_th))
        return best

    @staticmethod
    def _fast_verified_match(screen_cv, template_cv, *, screen_rgb=None, template_rgb=None, half_screen=None):
        """Rank likely locations on a smaller frame, then verify at full size.

        CCOEFF keeps the candidate ranking robust to brightness changes. Final
        color CCOEFF verification distinguishes similar grayscale patterns.
        """
        th, tw = template_cv.shape[:2]
        # Half-resolution candidate ranking cuts the dominant full-screen work
        # roughly fourfold for ordinary UI targets. Tiny templates stay at full
        # resolution so a single-pixel detail is never discarded up front.
        min_dimension = min(th, tw)
        factor = 0.5 if min_dimension >= 8 else 1.0
        if factor < 1.0:
            search_image = (
                half_screen
                if half_screen is not None
                else cv2.resize(screen_cv, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
            )
            search_template = cv2.resize(template_cv, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
        else:
            search_image, search_template = screen_cv, template_cv
        search_th, search_tw = search_template.shape[:2]
        scores = cv2.matchTemplate(search_image, search_template, cv2.TM_CCOEFF_NORMED)
        height, width = scores.shape[:2]
        best_score, best_loc = -1.0, (0, 0)
        # Distinct candidates matter when a repeated UI pattern outranks the
        # exact match under uncentered correlation. Verification runs only in
        # template-sized neighborhoods, so a broader candidate set is cheap
        # on ordinary positive frames (which stop at a perfect match).
        for _ in range(64):
            _min, rank_score, _min_loc, (x, y) = cv2.minMaxLoc(scores)
            if rank_score <= -1.0:
                break
            x, y = int(round(x / factor)), int(round(y / factor))
            radius = max(2, int(np.ceil(2.0 / factor)))
            x0, y0 = max(0, x - radius), max(0, y - radius)
            x1, y1 = min(screen_cv.shape[1], x + radius + tw), min(screen_cv.shape[0], y + radius + th)
            if screen_rgb is not None and template_rgb is not None:
                local = cv2.matchTemplate(
                    screen_rgb[y0:y1, x0:x1], template_rgb, cv2.TM_CCOEFF_NORMED
                )
            else:
                local = cv2.matchTemplate(
                    screen_cv[y0:y1, x0:x1], template_cv, cv2.TM_CCOEFF_NORMED
                )
            _lo, score, _lp, loc = cv2.minMaxLoc(local)
            candidate = (x0 + loc[0], y0 + loc[1])
            if score > best_score:
                best_score, best_loc = float(score), candidate
            # Only a mathematically perfect match ends the search early. A
            # merely accepted decoy must not mask a stronger candidate later.
            if best_score >= 0.999999:
                return best_score, best_loc
            # Suppress this candidate and overlapping positions before finding
            # the next independent location.
            coarse_x, coarse_y = int(round(x * factor)), int(round(y * factor))
            scores[max(0, coarse_y - search_th):min(height, coarse_y + search_th + 1),
                   max(0, coarse_x - search_tw):min(width, coarse_x + search_tw + 1)] = -1
        return best_score, best_loc


