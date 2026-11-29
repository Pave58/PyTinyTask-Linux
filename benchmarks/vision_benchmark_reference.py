"""Reference implementation for the pre-optimization template detector."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class MatchResult:
    found: bool
    x: int | None
    y: int | None
    confidence: float


class OriginalTemplateMatcher:
    """Full-resolution grayscale CCOEFF matcher from the original engine."""

    @staticmethod
    def _gray(image):
        rgb = np.asarray(image.convert("RGB"))
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    def detect(self, screen, template, threshold: float) -> MatchResult:
        screen_gray = self._gray(screen)
        template_gray = self._gray(template)
        th, tw = template_gray.shape[:2]
        sh, sw = screen_gray.shape[:2]
        if tw > sw or th > sh:
            return MatchResult(False, None, None, 0.0)
        if float(np.std(template_gray)) < 1.0:
            scores = cv2.matchTemplate(screen_gray, template_gray, cv2.TM_SQDIFF_NORMED)
            value, _, location, _ = cv2.minMaxLoc(scores)
            confidence = 1.0 - float(value)
        else:
            scores = cv2.matchTemplate(screen_gray, template_gray, cv2.TM_CCOEFF_NORMED)
            _, value, _, location = cv2.minMaxLoc(scores)
            confidence = float(value)
        x, y = location[0] + tw // 2, location[1] + th // 2
        return MatchResult(confidence >= threshold, x, y, confidence)
