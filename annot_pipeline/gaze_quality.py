"""Image/landmark quality gates; never use target proximity to accept a sample."""

from __future__ import annotations

import math
from collections import deque

import numpy as np


class GazeQuality:
    """Relative head geometry is a proxy, not a calibrated 3-D head pose."""

    def __init__(self):
        self.history = deque()
        self.reference = None

    def reset_reference(self):
        self.history.clear()
        self.reference = None

    @staticmethod
    def eye_metrics(patch):
        # Bilinear resampling makes the diagnostic comparable across camera
        # resolutions. No extra GUI/runtime dependency is needed for testing.
        gray = np.asarray(patch, float) @ np.asarray([0.114, 0.587, 0.299])
        ys, xs = np.linspace(0, gray.shape[0] - 1, 48), np.linspace(0, gray.shape[1] - 1, 96)
        yi, xi = ys.astype(int), xs.astype(int)
        yy, xx = np.minimum(yi + 1, gray.shape[0] - 1), np.minimum(xi + 1, gray.shape[1] - 1)
        horizontal = gray[:, xi] * (1 - (xs - xi)) + gray[:, xx] * (xs - xi)
        fixed = horizontal[yi] * (1 - (ys - yi))[:, None] + horizontal[yy] * (ys - yi)[:, None]
        laplacian = (
            fixed[:-2, 1:-1]
            + fixed[2:, 1:-1]
            + fixed[1:-1, :-2]
            + fixed[1:-1, 2:]
            - 4 * fixed[1:-1, 1:-1]
        )
        return float(laplacian.var()), float(fixed.mean())

    def evaluate(self, image, face, timestamp, *, establish_reference=False):
        issues, metrics = [], {}
        if not getattr(face, "status", False):
            self.history.clear()
            return dict(issues=["face_missing"], metrics=metrics, calibration_usable=False)
        height, width = image.shape[:2]
        rect = np.asarray(face.face_rect, float)
        landmarks = np.asarray(face.face_landmarks, float)
        if (
            rect.shape != (4,)
            or not np.isfinite(rect).all()
            or min(rect[2:]) <= 0
            or landmarks.ndim != 2
            or landmarks.shape[0] < 478
            or landmarks.shape[1] < 2
            or not np.isfinite(landmarks).all()
        ):
            self.history.clear()
            return dict(issues=["landmarks_missing"], metrics=metrics, calibration_usable=False)
        x, y, fw, fh = rect
        fraction = fh / height
        metrics["face_height_ratio"] = float(fraction)
        if fraction < 0.20:
            issues.append("face_too_small")
        elif fraction > 0.65:
            issues.append("face_too_large")
        eye_direction = landmarks[263, :2] - landmarks[33, :2]
        span = float(np.linalg.norm(eye_direction))
        if span < 20:
            self.history.clear()
            return dict(
                issues=issues + ["eyes_too_small"], metrics=metrics, calibration_usable=False
            )
        direction = eye_direction / span
        normal = np.asarray([-direction[1], direction[0]])
        nose = landmarks[1, :2] - (landmarks[263, :2] + landmarks[33, :2]) / 2
        roll = math.atan2(direction[1], direction[0])
        signature = np.asarray(
            [
                (x + fw / 2) / width,
                (y + fh / 2) / height,
                math.log(fraction),
                roll,
                nose @ direction / span,
                nose @ normal / span,
            ]
        )
        metrics["roll_degrees"] = math.degrees(roll)
        if abs(roll) > math.radians(25):
            issues.append("head_tilted")
        iris = []
        sharpness, brightness = [], []
        for name, corner, center in (("left", 33, 468), ("right", 362, 473)):
            ex, ey, ew, eh = map(int, getattr(face, name + "_rect"))
            if ew < 20 or eh < 10:
                issues.append("eyes_too_small")
            if ex < 0 or ey < 0 or ex + ew > width or ey + eh > height:
                issues.append("eye_out_of_frame")
                continue
            patch = image[ey : ey + eh, ex : ex + ew]
            if patch.size == 0:
                issues.append("eye_out_of_frame")
                continue
            detail, light = self.eye_metrics(patch)
            sharpness.append(detail)
            brightness.append(light)
            iris.extend((landmarks[center, :2] - landmarks[corner, :2]) / max(ew, 1))
        if sharpness:
            metrics["eye_sharpness"] = min(sharpness)
            metrics["eye_brightness"] = min(brightness)
            if min(sharpness) < 12:
                issues.append("image_blurred")
            if min(brightness) < 30:
                issues.append("image_dark")
            if max(brightness) > 235:
                issues.append("image_overexposed")
        if issues or len(iris) != 4:
            self.history.clear()
            return dict(
                issues=list(dict.fromkeys(issues)), metrics=metrics, calibration_usable=False
            )
        if self.history and timestamp <= self.history[-1][0]:
            self.history.clear()
        self.history.append((timestamp, signature, np.asarray(iris)))
        while self.history and timestamp - self.history[0][0] > 600_000_000:
            self.history.popleft()
        warm = len(self.history) >= 3 and timestamp - self.history[0][0] >= 300_000_000
        head_stable, fixation_stable = False, False
        if warm:
            heads = np.asarray([item[1] for item in self.history])
            head_stable = bool(np.all(np.ptp(heads, axis=0) < [0.02, 0.02, 0.08, 0.10, 0.08, 0.08]))
            eyes = np.asarray([item[2] for item in self.history])
            fixation_stable = bool(np.max(np.ptp(eyes, axis=0)) < 0.10)
            if head_stable and establish_reference and self.reference is None:
                self.reference = np.median(heads, axis=0)
        if not warm:
            issues.append("stabilizing")
        elif not head_stable:
            issues.append("head_moving")
        if self.reference is not None:
            delta = np.abs(signature - self.reference)
            metrics["head_reference_delta"] = delta.tolist()
            if np.any(delta > [0.06, 0.06, 0.18, 0.18, 0.14, 0.14]):
                issues.append("head_changed")
        metrics["fixation_stable"] = fixation_stable
        return dict(
            issues=issues,
            metrics=metrics,
            calibration_usable=not issues and fixation_stable,
        )
