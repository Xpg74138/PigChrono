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
from pathlib import Path

PROTOCOL = 5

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
    from gazefollower.misc import DefaultConfig

    weights = Path(gazefollower.__file__).resolve().parent / "res/model_weights"
    for filename in ("face_landmarker.task", "base.mnn"):
        if not (weights / filename).is_file():
            raise RuntimeError(f"眼动模型文件缺失：{filename}；请重新安装完整软件包。")
    # Always pass a local model. Never let the SDK fall back to downloading into
    # a read-only install directory or silently switching landmark algorithms.
    config = DefaultConfig()
    alignment = MediaPipeFaceAlignment(
        model_path=str(weights / "face_landmarker.task"),
        enable_filter=config.enable_face_filter,
        filter_min_cutoff=config.filter_min_cutoff,
        filter_beta=config.filter_beta,
    )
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

    from annot_pipeline.gaze_sdk import ALGORITHM, SDK_REVISION, OfficialCalibration

    alignment, estimator = load_models()
    try:
        package = Path(gazefollower.__file__).resolve().parent
        image = cv2.imread(str(package / "res/image/frame.jpg"))
        if image is None:
            raise RuntimeError("缺少眼动后端检查图片。")
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        gaze = estimator.detect(rgb, alignment.detect(time.time_ns(), rgb))
        if not gaze.status or gaze.features is None:
            raise RuntimeError("眼动模型检查未能完成示例图片推理。")
        calibration = OfficialCalibration()
        try:
            calibration.begin(13, [1920, 1080])
            controller = calibration.controller
            targets = controller.normalized_point[np.array(controller._thirteen_cali_idx[1:]) - 1]
            # Synthetic inputs exercise the bundled SVR/conversion/filter only;
            # they are not evidence of camera calibration accuracy.
            for index, target in enumerate(targets):
                features = np.tile(gaze.features, (45, 1))
                features[:, :2] += target
                controller.feature_vectors[index] = list(features)
                controller.label_vectors[index] = [list(target)] * 45
                controller.feature_ids[index] = [[index]] * 45
            controller.calibrating = False
            if not calibration.fit()["ok"]:
                raise RuntimeError("官方 SVR 校准组件检查失败。")
            if not finite_pair(calibration.predict(gaze)["screen_norm_xy"]):
                raise RuntimeError("官方坐标转换 / 滤波组件检查失败。")
        finally:
            calibration.release()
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
            "calibration_algorithm": ALGORITHM,
            "sdk_revision": SDK_REVISION,
            "gaze_filter": "HeuristicFilter",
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
    def __init__(self, camera_id, emit, resolution="640x480"):
        import cv2

        from annot_pipeline.gaze_sdk import ALGORITHM, SDK_REVISION, OfficialCalibration

        self.cv2, self.emit = cv2, emit
        self.calibration = OfficialCalibration()
        self.alignment, self.estimator = load_models()
        self.camera = cv2.VideoCapture(camera_id)
        if not self.camera.isOpened():
            self.camera.release()
            self.alignment.release()
            self.estimator.release()
            self.calibration.release()
            raise RuntimeError("无法打开摄像头；请检查设备编号、权限和其他占用程序。")
        width, height = map(int, resolution.split("x"))
        self.processing_size = (width, height)
        self.camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.camera.set(cv2.CAP_PROP_FPS, 30)
        self.camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.lock = threading.Lock()
        self.stopped = threading.Event()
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
                "calibration_algorithm": ALGORITHM,
                "sdk_revision": SDK_REVISION,
                "gaze_filter": "HeuristicFilter",
                "calibration_target_png": base64.b64encode(
                    Path(self.calibration.config.cali_target_img).read_bytes()
                ).decode("ascii"),
            }
        )

    def command(self, message):
        command = message.get("command")
        if command == "begin_calibration":
            with self.lock:
                self.calibration.begin(int(message.get("point_count", 13)), message["screen_size"])
                self.calibrating = True
                self.emit(self.calibration.state())
        elif command == "abort_calibration":
            with self.lock:
                self.calibrating = False
                self.calibration.abort()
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
                rgb = self.cv2.resize(rgb, self.processing_size)
                # Match GazeFollower.WebCamCamera -> process_frame: both SDK
                # detectors receive the SAME RGB frame. No extra color/mirror fix.
                face = self.alignment.detect(captured_utc, rgb)
                gaze = self.estimator.detect(rgb, face)
                raw = finite_pair(gaze.raw_gaze_coordinates)
                coordinates = {}
                quality_issues = []
                usable = bool(gaze.status and gaze.features is not None)
                with self.lock:
                    if self.calibrating:
                        self.calibration.add(gaze, face)
                        self.emit(self.calibration.state())
                        if not self.calibration.controller.calibrating:
                            self.calibrating = False
                            self.emit(self.calibration.fit())
                    elif usable and self.calibration.has_calibrated:
                        coordinates = self.calibration.predict(gaze) or {}
                calibrated = finite_pair(coordinates.get("screen_norm_xy"))
                # IO validity is not a new calibration gate. Official sampling
                # (including its eye-openness threshold) is entirely in the SDK.
                if not usable:
                    quality_issues.append("tracking_or_features")
                elif calibrated is None:
                    quality_issues.append("uncalibrated")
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
                        **coordinates,
                        "screen_norm_xy": calibrated,
                        "valid": bool(usable and calibrated is not None),
                        "quality_issues": quality_issues,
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
        "--resolution", choices=("640x480", "1280x720", "1920x1080"), default="640x480"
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
