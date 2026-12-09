"""Local gaze records and coordinate/time alignment; no camera dependencies."""

from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import threading
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

SCHEMA = "pig-gaze/1.0"
VALIDATION_POINTS = [(0.2, 0.3), (0.7, 0.2), (0.8, 0.7), (0.3, 0.8), (0.55, 0.6)]
VALIDATION_MIN_SAMPLES = 8
VALIDATION_MIN_SAMPLING_MS = 1500
VALIDATION_MAX_SAMPLING_MS = 4000
VALIDATION_SETTLING_MS = 500
VALIDATION_TRANSITION_MS = 150
QUALITY_LABELS = {
    "uncalibrated": "尚未完成校准",
    # Keep legacy issue names readable in existing recordings; the official SDK
    # adapter does not run the old image/head/iris acceptance rules.
    "face_missing": "未检测到人脸",
    "landmarks_missing": "面部关键点异常",
    "tracking_or_features": "追踪失败",
    "blink_or_closed_eye": "眨眼 / 闭眼",
    "face_too_small": "脸部过小，请靠近一些",
    "face_too_large": "脸部过大，请后移一些",
    "eyes_too_small": "眼部像素不足",
    "eye_out_of_frame": "眼部超出画面",
    "image_blurred": "眼部画面模糊",
    "image_dark": "光线过暗",
    "image_overexposed": "眼部过曝",
    "head_tilted": "头部倾斜过大",
    "stabilizing": "等待头部稳定",
    "head_moving": "头部正在移动",
    "head_changed": "头位偏离校准位置，请恢复或重新校准",
    "fixation_unstable": "视线尚未稳定，请继续注视圆点",
}


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    ).hexdigest()


def xy(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
        return None
    return list(value) if all(math.isfinite(v) for v in value) else None


def percentile(values, fraction):
    values = sorted(values)
    position = (len(values) - 1) * fraction
    first = math.floor(position)
    return values[first] + (values[math.ceil(position)] - values[first]) * (position - first)


def validation_result(
    samples, screen_size, max_error_percent=3.0, *, targets=None, physical_geometry=None
):
    """Independent held-out targets; errors are fractions of the screen diagonal."""
    diagonal = math.hypot(*screen_size)
    if physical_geometry is not None:
        if not isinstance(physical_geometry, dict):
            raise ValueError("屏幕物理参数须包含宽、高和眼屏距离（cm）。")
        keys = ("width_cm", "height_cm", "distance_cm")
        if any(
            isinstance(physical_geometry.get(key), bool)
            or not isinstance(physical_geometry.get(key), (int, float))
            or not math.isfinite(physical_geometry[key])
            or physical_geometry[key] <= 0
            for key in keys
        ):
            raise ValueError("屏幕宽、高和眼屏距离须为正数（cm）。")
        physical_geometry = {key: float(physical_geometry[key]) for key in keys}
    physical_errors, angle_errors = [], []
    errors, counts, total, points = [], [], 0, []
    point_targets = sorted(targets.items()) if targets is not None else enumerate(VALIDATION_POINTS)
    for index, target in point_targets:
        group = [s for s in samples if s.get("point") == index]
        total += len(group)
        valid = [p for s in group if (p := xy(s.get("screen_norm_xy"))) and s.get("valid")]
        counts.append(len(valid))
        point_errors = [
            math.hypot((p[0] - target[0]) * screen_size[0], (p[1] - target[1]) * screen_size[1])
            / diagonal
            * 100
            for p in valid
        ]
        errors.extend(point_errors)
        predicted = [median(p[axis] for p in valid) for axis in (0, 1)] if valid else None
        point_median = median(point_errors) if point_errors else None
        point_p95 = percentile(point_errors, 0.95) if point_errors else None
        points.append(
            dict(
                index=index,
                target=list(target),
                predicted=predicted,
                valid_count=len(valid),
                total_count=len(group),
                median_error_percent=point_median,
                p95_error_percent=point_p95,
                passed=bool(
                    len(valid) >= VALIDATION_MIN_SAMPLES
                    and point_p95 is not None
                    and point_p95 <= 2 * max_error_percent
                    and point_median <= max_error_percent
                ),
            )
        )
        millimeters, degrees = [], []
        if physical_geometry:
            for point in valid:
                error_cm = math.hypot(
                    (point[0] - target[0]) * physical_geometry["width_cm"],
                    (point[1] - target[1]) * physical_geometry["height_cm"],
                )
                millimeters.append(error_cm * 10)
                degrees.append(
                    math.degrees(2 * math.atan2(error_cm, 2 * physical_geometry["distance_cm"]))
                )
        physical_errors.extend(millimeters)
        angle_errors.extend(degrees)
        points[-1].update(
            median_error_mm=median(millimeters) if millimeters else None,
            median_error_degrees=median(degrees) if degrees else None,
            p95_error_degrees=percentile(degrees, 0.95) if degrees else None,
        )
    result = {
        "point_valid_counts": counts,
        "valid_ratio": len(errors) / total if total else 0,
        "median_error_percent": median(errors) if errors else None,
        "p95_error_percent": percentile(errors, 0.95) if errors else None,
        "max_error_percent": max_error_percent,
        "passed": False,
        "points": points,
        "metric": "all-valid-samples-screen-diagonal-percent",
        "physical_geometry": physical_geometry,
        "median_error_mm": median(physical_errors) if physical_errors else None,
        "p95_error_mm": percentile(physical_errors, 0.95) if physical_errors else None,
        "median_error_degrees": median(angle_errors) if angle_errors else None,
        "p95_error_degrees": percentile(angle_errors, 0.95) if angle_errors else None,
        "angle_model": "2*atan(planar_error_cm/(2*distance_cm))" if physical_geometry else None,
        "quality_rejected_counts": {
            issue: sum(issue in sample.get("quality_issues", []) for sample in samples)
            for issue in QUALITY_LABELS
            if any(issue in sample.get("quality_issues", []) for sample in samples)
        },
    }
    result["passed"] = bool(
        errors
        and min(counts) >= VALIDATION_MIN_SAMPLES
        and result["valid_ratio"] >= 0.7
        and result["median_error_percent"] <= max_error_percent
        and result["p95_error_percent"] <= 2 * max_error_percent
    )
    return result


class DisplayHistory:
    def __init__(self, limit=6000):
        self.views = deque(maxlen=limit)
        self.signature = None
        self.sequence = 0

    def add(self, view, timestamp=None):
        signature = digest(view)
        if signature == self.signature:
            return None
        self.signature = signature
        self.sequence += 1
        record = dict(view, view_id=self.sequence, t_ns=timestamp or time.perf_counter_ns())
        self.views.append(record)
        return record

    def at(self, timestamp):
        return next((v for v in reversed(self.views) if v["t_ns"] <= timestamp), None)


def project_sample(sample, view, screen_rect):
    """Use the view at capture time, never the frame current at result delivery."""
    result = dict(sample, received_ns=time.perf_counter_ns(), image_xy=None, region="invalid")
    if view:
        result.update(view_id=view["view_id"], frame=view.get("frame"), context=view.get("context"))
    point = xy(sample.get("screen_norm_xy"))
    if not sample.get("valid") or point is None:
        return result
    if not view:
        result["region"] = "unsynchronized"
        return result
    x = screen_rect[0] + point[0] * screen_rect[2]
    y = screen_rect[1] + point[1] * screen_rect[3]
    result["screen_logical_xy"] = [x, y]
    if not 0 <= point[0] < 1 or not 0 <= point[1] < 1:
        result["region"] = "off_screen"
        return result
    if not view.get("visible"):
        result["region"] = "occluded_or_inactive"
        return result
    canvas_x, canvas_y, canvas_w, canvas_h = view["canvas_rect"]
    if not canvas_x <= x < canvas_x + canvas_w or not canvas_y <= y < canvas_y + canvas_h:
        result["region"] = "interface"
        return result
    gx, gy, width, height = view["image_rect"]
    x, y = x - canvas_x - gx, y - canvas_y - gy
    if not 0 <= x < width or not 0 <= y < height:
        result["region"] = "canvas_margin"
        return result
    source_w, source_h = view["image_size"]
    result.update(region="image", image_xy=[x / width * source_w, y / height * source_h])
    return result


class GazeSession:
    """Bounded asynchronous writer. Overflow or disk failure is never silent."""

    def __init__(self, frame_dir, metadata, capacity=4096):
        self.session_id = uuid.uuid4().hex
        self.path = Path(frame_dir).with_name(Path(frame_dir).name + "__gaze") / self.session_id
        self.path.mkdir(parents=True, exist_ok=False)
        self.metadata = dict(
            metadata,
            schema_version=SCHEMA,
            session_id=self.session_id,
            created_utc=datetime.now(UTC).isoformat(),
            state="recording",
            face_video_saved=False,
            timestamp_source=metadata.get("timestamp_source", "software_capture_perf_counter_ns"),
            timestamp_clock={
                "api": "perf_counter_ns",
                "implementation": time.get_clock_info("perf_counter").implementation,
                "resolution_ns": time.get_clock_info("perf_counter").resolution * 1_000_000_000,
            },
        )
        self.error = None
        self.closed = False
        self.queue = queue.Queue(maxsize=capacity)
        self.samples = self.valid_samples = 0
        self._write_metadata()
        self.thread = threading.Thread(target=self._write, daemon=True, name="gaze-record-writer")
        self.thread.start()

    def _write_metadata(self):
        temporary = self.path / "session.json.tmp"
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(self.metadata, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.path / "session.json")

    def append(self, kind, record):
        if self.error:
            raise OSError(self.error)
        if self.closed:
            raise OSError("眼动记录已经结束。")
        line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
        try:
            self.queue.put_nowait((kind, line))
        except queue.Full as exc:
            self.error = "眼动写入队列已满，记录已停止；请检查磁盘。"
            raise OSError(self.error) from exc
        if kind == "samples":
            self.samples += 1
            self.valid_samples += bool(record.get("valid"))

    def _write(self):
        try:
            with (
                (self.path / "samples.jsonl").open("x", encoding="utf-8") as samples,
                (self.path / "events.jsonl").open("x", encoding="utf-8") as events,
            ):
                streams = {"samples": samples, "events": events}
                flushed = time.monotonic()
                while not self.closed or not self.queue.empty():
                    try:
                        kind, line = self.queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    streams[kind].write(line)
                    if time.monotonic() - flushed >= 0.5:
                        for stream in streams.values():
                            stream.flush()
                        flushed = time.monotonic()
                for stream in streams.values():
                    stream.flush()
                    os.fsync(stream.fileno())
        except (OSError, ValueError) as exc:
            self.error = str(exc)

    def finish(self, reason="stopped"):
        self.closed = True
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            self.error = self.error or "眼动写入未完成，请勿移动记录目录。"
        self.metadata.update(
            state="error" if self.error else "complete",
            reason=reason,
            error=self.error,
            samples=self.samples,
            valid_samples=self.valid_samples,
            ended_utc=datetime.now(UTC).isoformat(),
        )
        self._write_metadata()


def load_trace(path):
    """Load a bounded preview, never modify or downsample the original record."""
    path = Path(path)
    metadata = json.loads(path.read_text(encoding="utf-8"))
    if metadata.get("schema_version") != SCHEMA:
        raise ValueError("不支持的眼动记录格式。")
    points, truncated = [], False
    with (path.parent / "samples.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # A crashed recording can have an incomplete final line.
            if row.get("region") == "image" and xy(row.get("image_xy")):
                points.append(
                    (row["capture_ns"], row["frame"], row["image_xy"], row.get("context") or {})
                )
                if len(points) >= 500000:
                    truncated = True
                    break
    return metadata, points, truncated
