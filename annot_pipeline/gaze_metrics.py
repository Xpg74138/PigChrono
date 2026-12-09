"""Independent D3-style reporting, not a calibration or regression algorithm.

Metric definitions follow GazeFollower2's public demonstration: minimum of
sqrt(angular accuracy^2 + successive-sample angular RMS^2) over 25-sample windows.
All original samples and the separate all-sample quality gate are retained.
"""

from __future__ import annotations

import math

from annot_pipeline.gaze_data import xy


def d3_summary(points):
    """Official demo's mean-ACC rating, separate from the recording quality gate."""
    metrics = [point["d3"] for point in points if point.get("d3")]
    if not metrics:
        return None
    accuracy = sum(point["accuracy_degrees"] for point in metrics) / len(metrics)
    precision = sum(point["rms_degrees"] for point in metrics) / len(metrics)
    complete = len(metrics) == len(points)
    grade = (
        "点位不完整"
        if not complete
        else "优秀"
        if accuracy < 1.3
        else "良好"
        if accuracy < 2.0
        else "一般"
        if accuracy < 3.0
        else "建议重校准"
    )
    return dict(
        mean_accuracy_degrees=accuracy,
        mean_rms_degrees=precision,
        grade=grade,
        complete=complete,
        point_count=len(points),
        measured_points=len(metrics),
        sample_filter="sdk-valid",
    )


def d3_metrics(samples, target, geometry, screen_size, window_size=25):
    points = [p for s in samples if s.get("valid") and (p := xy(s.get("screen_norm_xy")))]
    if not points:
        return None

    def distance(dx, dy):
        pixels = math.hypot(dx * screen_size[0], dy * screen_size[1])
        cm = math.hypot(dx * geometry["width_cm"], dy * geometry["height_cm"])
        angle = math.degrees(2 * math.atan2(cm, 2 * geometry["distance_cm"]))
        return pixels, cm, angle

    size = min(window_size, len(points))
    best = None
    for start in range(len(points) - size + 1):
        group = points[start : start + size]
        mean = [sum(p[axis] for p in group) / size for axis in (0, 1)]
        accuracy = distance(mean[0] - target[0], mean[1] - target[1])
        differences = [
            distance(b[0] - a[0], b[1] - a[1]) for a, b in zip(group, group[1:], strict=False)
        ]
        rms = [
            math.sqrt(sum(d[axis] ** 2 for d in differences) / len(differences))
            if differences
            else 0
            for axis in range(3)
        ]
        score = math.hypot(accuracy[2], rms[2])
        if best is None or score < best["d3_degrees"]:
            best = dict(
                predicted=mean,
                accuracy_px=accuracy[0],
                accuracy_mm=accuracy[1] * 10,
                accuracy_degrees=accuracy[2],
                rms_degrees=rms[2],
                rms_mm=rms[1] * 10,
                d3_degrees=score,
                window_start=start,
                window_samples=size,
                total_valid_samples=len(points),
                selection="best-25-sample-d3-window",
            )
    return best
