"""Standalone backend, frozen into the installer or run from a source environment.

Only this process imports camera/model dependencies. Stdout is a JSONL protocol;
camera previews are transient in-memory JPEGs, never written to disk.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.metadata
import json
import math
import os
import sys
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

PROTOCOL = 4

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def clock_fields():
    # Python 3.11/3.12 on Windows use coarse GetTickCount64 for monotonic_ns.
    # perf_counter_ns uses system-wide QPC (Python >=3.10), shared by both
    # processes. UTC remains a separate diagnostic clock, never an alignment key.
    clock = time.get_clock_info("perf_counter")
    return dict(
        clock="perf_counter_ns",
        clock_implementation=clock.implementation,
        clock_resolution_ns=clock.resolution * 1_000_000_000,
    )


def check_native_libraries():
    if not sys.platform.startswith("linux"):
        return
    import ctypes

    # MediaPipe's CPU backend still links EGL/GLES. The SDK catches its loader
    # errors, so check these first to report the missing OS package explicitly.
    for library, package in (("libEGL.so.1", "libegl1"), ("libGLESv2.so.2", "libgles2")):
        try:
            ctypes.CDLL(library)
        except OSError as error:
            raise RuntimeError(
                f"眼动后端无法加载 {library}；请安装 {package}（sudo apt install {package}）。"
                f"详细错误：{error}"
            ) from error


def load_models():
    check_native_libraries()
    import gazefollower
    from gazefollower.face_alignment import MediaPipeFaceAlignment
    from gazefollower.gaze_estimator import MGazeNetGazeEstimator

    weights = Path(gazefollower.__file__).resolve().parent / "res/model_weights"
    for filename in ("face_landmarker.task", "base.mnn"):
        if not (weights / filename).is_file():
            raise RuntimeError(f"眼动模型文件缺失：{filename}；请重新安装完整软件包。")
    # Always pass a local model. Never let the SDK fall back to downloading into
    # a read-only install directory or silently switching landmark algorithms.
    alignment = MediaPipeFaceAlignment(model_path=str(weights / "face_landmarker.task"))
    try:
        if not alignment.use_tasks_api:
            raise RuntimeError("内置人脸模型无法加载。")
        return alignment, MGazeNetGazeEstimator(model_path=str(weights / "base.mnn"))
    except Exception:
        alignment.release()
        raise


def self_test():
    """Check native libraries and real model inference, never a physical camera."""
    import cv2
    import gazefollower
    import numpy as np

    from annot_pipeline.gaze_calibration import RidgeCalibration
    from annot_pipeline.gaze_quality import GazeQuality

    alignment, estimator = load_models()
    try:
        package = Path(gazefollower.__file__).resolve().parent
        image = cv2.imread(str(package / "res/image/frame.jpg"))
        if image is None:
            raise RuntimeError("缺少眼动后端检查图片。")
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        gaze = estimator.detect(rgb, alignment.detect(time.time_ns(), image))
        if not gaze.status or gaze.features is None:
            raise RuntimeError("眼动模型检查未能完成示例图片推理。")
        quality = GazeQuality()
        demo_face = alignment.detect(time.time_ns(), image)
        for index in range(7):
            demo_quality = quality.evaluate(
                image, demo_face, index * 100_000_000, establish_reference=True
            )
        calibration = RidgeCalibration()
        labels = np.repeat(
            np.asarray([(x, y) for y in (0.1, 0.5, 0.9) for x in (0.1, 0.5, 0.9)]), 24, axis=0
        )
        features = np.tile(gaze.features, (len(labels), 1))
        features[:, :2] += labels
        ok, _, _ = calibration.calibrate(features, labels, np.repeat(np.arange(9), 24))
        calibration.release()
        if not ok:
            raise RuntimeError("眼动校准组件检查失败。")
        with open(estimator.model_path, "rb") as stream:
            model_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        return {
            "type": "self_test",
            "ok": True,
            "camera_opened": False,
            "protocol": PROTOCOL,
            **clock_fields(),
            "backend": "GazeFollower",
            "version": importlib.metadata.version("gazefollower"),
            "model_sha256": model_hash,
            "frozen": bool(getattr(sys, "frozen", False)),
            "calibration_algorithm": "frame-validated-point-balanced-ridge",
            "quality_control": "image-landmark-relative-head-v1",
            "demo_quality": demo_quality,
        }
    finally:
        alignment.release()
        estimator.release()


def finite_pair(value):
    try:
        values = [float(value[0]), float(value[1])]
        return values if all(math.isfinite(v) for v in values) else None
    except (TypeError, ValueError, IndexError):
        return None


def finite_number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


class LatestCameraFrame:
    """Drain the camera independently of inference; keep only the newest frame."""

    def __init__(self, camera, stopped):
        self.camera, self.stopped = camera, stopped
        self.condition = threading.Condition()
        self.latest = None
        self.sequence = self.consumed = 0
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        failures = 0
        try:
            while not self.stopped.is_set():
                ok, frame = self.camera.read()
                timestamp, utc = time.perf_counter_ns(), time.time_ns()
                if not ok or frame is None:
                    failures += 1
                    if failures >= 10:
                        raise RuntimeError("摄像头连续读取失败。")
                    self.stopped.wait(0.1)
                    continue
                failures = 0
                with self.condition:
                    self.sequence += 1
                    self.latest = (frame, timestamp, utc, self.sequence)
                    self.condition.notify_all()
        except Exception as error:
            with self.condition:
                self.error = error
                self.condition.notify_all()

    def read(self):
        with self.condition:
            while not self.stopped.is_set():
                if self.error is not None:
                    raise self.error
                if self.latest is not None and self.sequence > self.consumed:
                    self.consumed = self.sequence
                    return self.latest
                self.condition.wait(0.2)
        return None


class CaptureDiagnostics:
    """Read/inference rates and software timing, not sensor-to-screen latency."""

    def __init__(self):
        self.start = None
        self.count = 0
        self.camera_sequence = 0

    def observe(self, captured, started, completed, camera_sequence):
        if self.start is None:
            self.start, self.camera_sequence = completed, camera_sequence
            return None
        self.count += 1
        elapsed = (completed - self.start) / 1_000_000_000
        if elapsed < 1:
            return None
        result = dict(
            camera_read_hz=(camera_sequence - self.camera_sequence) / elapsed,
            inference_hz=self.count / elapsed,
            queue_ms=max(0, started - captured) / 1_000_000,
            processing_ms=max(0, completed - started) / 1_000_000,
            sample_age_ms=max(0, completed - captured) / 1_000_000,
            preview_hz_limit=10,
        )
        self.start, self.count, self.camera_sequence = completed, 0, camera_sequence
        return result


class Backend:
    def __init__(self, camera_id, emit, resolution="1280x720"):
        import cv2
        import numpy as np

        from annot_pipeline.gaze_calibration import RidgeCalibration
        from annot_pipeline.gaze_quality import GazeQuality

        self.cv2, self.np, self.emit = cv2, np, emit
        self.calibration = RidgeCalibration()
        self.quality = GazeQuality()
        self.quality_rejected = Counter()
        self.screen_size = (1, 1)
        self.alignment, self.estimator = load_models()
        self.camera = cv2.VideoCapture(camera_id)
        if not self.camera.isOpened():
            self.camera.release()
            self.alignment.release()
            self.estimator.release()
            raise RuntimeError("无法打开摄像头；请检查设备编号、权限和其他占用程序。")
        width, height = map(int, resolution.split("x"))
        self.camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.camera.set(cv2.CAP_PROP_FPS, 30)
        self.camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.targets = []
        self.point_count = 13
        self.features = []
        self.labels = []
        self.point_ids = []
        self.calibrating = False
        self.sequence = 0
        self.preview = True
        self.frames = LatestCameraFrame(self.camera, self.stopped)
        self.thread = threading.Thread(target=self.capture, daemon=True)
        self.thread.start()
        model_path = getattr(self.estimator, "model_path", None)
        model_hash = None
        if model_path:
            with open(model_path, "rb") as stream:
                model_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        self.emit(
            {
                "type": "ready",
                "protocol": PROTOCOL,
                **clock_fields(),
                "backend": "GazeFollower",
                "version": importlib.metadata.version("gazefollower"),
                "model_sha256": model_hash,
                "camera_id": camera_id,
                "camera_width": self.camera.get(cv2.CAP_PROP_FRAME_WIDTH),
                "camera_height": self.camera.get(cv2.CAP_PROP_FRAME_HEIGHT),
                "camera_fps_requested": 30,
                "camera_resolution_requested": [width, height],
                "calibration_algorithm": "frame-validated-point-balanced-ridge",
                "quality_control": "image-landmark-relative-head-v1",
            }
        )

    def command(self, message):
        command = message.get("command")
        if command == "begin_calibration":
            with self.lock:
                self.point_count = int(message.get("point_count", 13))
                if self.point_count not in (9, 13):
                    raise ValueError("不支持的校准点数。")
                self.calibration.has_calibrated = False
                self.quality.reset_reference()
                self.quality_rejected.clear()
                self.screen_size = message.get("screen_size", (1, 1))
                self.targets, self.features, self.labels, self.point_ids = [], [], [], []
                self.calibrating = True
        elif command == "target":
            with self.lock:
                # A retry replaces this point's old samples, never duplicates them.
                index = message["index"]
                keep = [i for i, point in enumerate(self.point_ids) if point != index]
                self.features = [self.features[i] for i in keep]
                self.labels = [self.labels[i] for i in keep]
                self.point_ids = [self.point_ids[i] for i in keep]
                self.targets = [target for target in self.targets if target["index"] != index]
                self.targets.append(message)
        elif command == "target_end":
            with self.lock:
                for target in self.targets:
                    if target.get("target_id") == message.get("target_id"):
                        target["until_ns"] = min(target["until_ns"], message["until_ns"])
        elif command == "abort_calibration":
            with self.lock:
                self.calibrating = False
                self.calibration.has_calibrated = False
        elif command == "fit":
            with self.lock:
                self.calibrating = False
                counts = [self.point_ids.count(i) for i in range(self.point_count)]
                if min(counts) < 36:
                    self.emit({"type": "calibrated", "ok": False, "point_counts": counts})
                    return
                ok, error, _ = self.calibration.calibrate(
                    self.np.asarray(self.features),
                    self.np.asarray(self.labels),
                    self.np.asarray(self.point_ids),
                    screen_size=self.screen_size,
                )
                self.emit(
                    {
                        "type": "calibrated",
                        "ok": bool(ok),
                        "point_counts": counts,
                        "fit_error_normalized": float(error) if math.isfinite(error) else None,
                        "details": self.calibration.details,
                        "quality_rejected_counts": dict(self.quality_rejected),
                        "targets": [{"index": t["index"], "xy": t["xy"]} for t in self.targets],
                    }
                )
        elif command == "preview":
            self.preview = bool(message.get("enabled"))
        elif command == "stop":
            self.stopped.set()

    def capture(self):
        last_preview = 0
        performance = CaptureDiagnostics()
        try:
            while not self.stopped.is_set():
                latest = self.frames.read()
                if latest is None:
                    break
                bgr, captured, captured_utc, camera_sequence = latest
                inference_started = time.perf_counter_ns()
                rgb = self.cv2.cvtColor(bgr, self.cv2.COLOR_BGR2RGB)
                # Alignment converts BGR to RGB internally; gaze inference wants RGB.
                face = self.alignment.detect(captured_utc, bgr)
                gaze = self.estimator.detect(rgb, face)
                quality_issues = []
                features = gaze.features
                usable = bool(
                    gaze.status
                    and features is not None
                    and len(features) > 0
                    and all(math.isfinite(float(v)) for v in features)
                )
                if not usable:
                    quality_issues.append("tracking_or_features")
                for eye in ("left", "right"):
                    rect = getattr(face, eye + "_rect", None)
                    area = float(getattr(gaze, eye + "_openness", 0))
                    if (
                        not math.isfinite(area)
                        or area <= 0
                        or (rect is not None and area / max(1, rect[2] * rect[3]) < 0.015)
                    ):
                        quality_issues.append("blink_or_closed_eye")
                        usable = False
                        break
                raw = finite_pair(gaze.raw_gaze_coordinates)
                calibrated = None
                with self.lock:
                    assessment = self.quality.evaluate(
                        bgr, face, captured, establish_reference=self.calibrating and usable
                    )
                    if not usable:
                        self.quality.history.clear()
                    quality_issues.extend(assessment["issues"])
                    if self.calibrating and not assessment["calibration_usable"]:
                        if not assessment["issues"] and usable:
                            quality_issues.append("fixation_unstable")
                    usable = usable and not quality_issues
                    if self.calibrating:
                        self.quality_rejected.update(quality_issues)
                    if usable:
                        if self.calibrating:
                            target = next(
                                (
                                    t
                                    for t in reversed(self.targets)
                                    if t["from_ns"] <= captured < t["until_ns"]
                                ),
                                None,
                            )
                            if target:
                                self.features.append(gaze.features.copy())
                                self.labels.append(target["xy"])
                                self.point_ids.append(target["index"])
                                self.emit(
                                    dict(
                                        type="calibration_progress",
                                        index=target["index"],
                                        target_id=target.get("target_id"),
                                        accepted=self.point_ids.count(target["index"]),
                                    )
                                )
                        if self.calibration.has_calibrated:
                            ok, coordinates = self.calibration.predict(gaze.features, raw)
                            calibrated = finite_pair(coordinates) if ok else None
                self.sequence += 1
                processed = time.perf_counter_ns()
                self.emit(
                    {
                        "type": "sample",
                        "sequence": self.sequence,
                        "camera_sequence": camera_sequence,
                        "capture_ns": captured,
                        "capture_utc_ns": captured_utc,
                        "inference_started_ns": inference_started,
                        "processed_ns": processed,
                        "raw_model_xy": raw,
                        "screen_norm_xy": calibrated,
                        "valid": bool(usable and calibrated is not None),
                        "quality_issues": quality_issues,
                        "quality_metrics": assessment["metrics"],
                        "tracking_state": gaze.tracking_state.name,
                        "left_openness": finite_number(gaze.left_openness),
                        "right_openness": finite_number(gaze.right_openness),
                    }
                )
                diagnostic = performance.observe(
                    captured, inference_started, processed, camera_sequence
                )
                if diagnostic:
                    self.emit(dict(type="diagnostics", **diagnostic))
                if self.preview and captured - last_preview >= 100_000_000:
                    last_preview = captured
                    if getattr(face, "status", False):
                        for key in ("face_rect", "left_rect", "right_rect"):
                            rect = getattr(face, key, None)
                            if rect is not None:
                                x, y, width, height = map(int, rect)
                                self.cv2.rectangle(
                                    bgr, (x, y), (x + width, y + height), (0, 200, 0), 2
                                )
                    _, encoded = self.cv2.imencode(".jpg", self.cv2.resize(bgr, (320, 240)))
                    self.emit(
                        {"type": "preview", "jpeg": base64.b64encode(encoded).decode("ascii")}
                    )
        except Exception as exc:
            self.emit({"type": "error", "message": str(exc)})
            self.stopped.set()

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=2)
        self.camera.release()
        self.frames.thread.join(timeout=1)
        if not self.thread.is_alive():
            self.alignment.release()
            self.estimator.release()
            self.calibration.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument(
        "--resolution", choices=("640x480", "1280x720", "1920x1080"), default="1280x720"
    )
    parser.add_argument("--self-test", action="store_true", help="Check models without a camera")
    args = parser.parse_args()
    # MNN/native printf bypasses sys.stdout. Preserve the protocol pipe, then
    # redirect fd 1 as well as Python stdout before importing third-party code.
    protocol_stream = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1, encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    output_lock = threading.Lock()

    def emit(message):
        with output_lock:
            protocol_stream.write(json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n")
            protocol_stream.flush()

    backend = None
    try:
        if sys.version_info < (3, 11):  # noqa: UP036 -- standalone external interpreter
            raise RuntimeError("眼动环境需要 Python 3.11 或更高版本。")
        if args.self_test:
            emit(self_test())
            return 0
        backend = Backend(args.camera, emit, resolution=args.resolution)
        for line in sys.stdin:
            message = json.loads(line)
            backend.command(message)
            if message.get("command") == "stop":
                break
    except Exception as exc:
        emit({"type": "error", "message": str(exc)})
        traceback.print_exc(file=sys.stderr)
        return 1
    finally:
        if backend is not None:
            backend.close()
        protocol_stream.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
