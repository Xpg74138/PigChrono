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
import tempfile
import threading
import time
import traceback
from pathlib import Path

PROTOCOL = 2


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
    from gazefollower.calibration import SVRCalibration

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
        with tempfile.TemporaryDirectory(prefix="pigchrono-gaze-check-") as temporary:
            calibration = SVRCalibration(model_save_path=temporary)
            features = np.asarray([gaze.features + i * 0.001 for i in range(18)])
            labels = np.asarray([[i % 3 / 2, i % 2] for i in range(18)], dtype=np.float32)
            ok, _, _ = calibration.calibrate(features, labels, np.arange(18))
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


class Backend:
    def __init__(self, camera_id, emit):
        import cv2
        import numpy as np
        from gazefollower.calibration import SVRCalibration

        self.cv2, self.np, self.emit = cv2, np, emit
        self.temporary = tempfile.TemporaryDirectory(prefix="pigchrono-gaze-")
        self.calibration = SVRCalibration(model_save_path=self.temporary.name)
        self.alignment, self.estimator = load_models()
        self.camera = cv2.VideoCapture(camera_id)
        if not self.camera.isOpened():
            self.camera.release()
            self.alignment.release()
            self.estimator.release()
            self.temporary.cleanup()
            raise RuntimeError("无法打开摄像头；请检查设备编号、权限和其他占用程序。")
        self.camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        self.camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.camera.set(cv2.CAP_PROP_FPS, 30)
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.targets = []
        self.features = []
        self.labels = []
        self.point_ids = []
        self.calibrating = False
        self.sequence = 0
        self.preview = True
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
            }
        )

    def command(self, message):
        command = message.get("command")
        if command == "begin_calibration":
            with self.lock:
                self.calibration.has_calibrated = False
                self.targets, self.features, self.labels, self.point_ids = [], [], [], []
                self.calibrating = True
        elif command == "target":
            with self.lock:
                self.targets.append(message)
        elif command == "abort_calibration":
            with self.lock:
                self.calibrating = False
                self.calibration.has_calibrated = False
        elif command == "fit":
            with self.lock:
                self.calibrating = False
                counts = [self.point_ids.count(i) for i in range(9)]
                if min(counts) < 8:
                    self.emit({"type": "calibrated", "ok": False, "point_counts": counts})
                    return
                ok, error, _ = self.calibration.calibrate(
                    self.np.asarray(self.features),
                    self.np.asarray(self.labels),
                    self.np.asarray(self.point_ids),
                )
                self.emit(
                    {
                        "type": "calibrated",
                        "ok": bool(ok),
                        "point_counts": counts,
                        "fit_error_normalized": float(error) if math.isfinite(error) else None,
                    }
                )
        elif command == "preview":
            self.preview = bool(message.get("enabled"))
        elif command == "stop":
            self.stopped.set()

    def capture(self):
        last_preview = 0
        failures = 0
        try:
            while not self.stopped.is_set():
                grabbed, bgr = self.camera.read()
                captured, captured_utc = time.perf_counter_ns(), time.time_ns()
                if not grabbed or bgr is None:
                    failures += 1
                    if failures >= 10:
                        raise RuntimeError("摄像头连续读取失败。")
                    self.stopped.wait(0.1)
                    continue
                failures = 0
                rgb = self.cv2.cvtColor(bgr, self.cv2.COLOR_BGR2RGB)
                face = self.alignment.detect(captured_utc, rgb)
                gaze = self.estimator.detect(rgb, face)
                raw = finite_pair(gaze.raw_gaze_coordinates)
                calibrated = None
                with self.lock:
                    if gaze.status and gaze.features is not None:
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
                        if self.calibration.has_calibrated:
                            ok, coordinates = self.calibration.predict(gaze.features, raw)
                            calibrated = finite_pair(coordinates) if ok else None
                self.sequence += 1
                self.emit(
                    {
                        "type": "sample",
                        "sequence": self.sequence,
                        "capture_ns": captured,
                        "capture_utc_ns": captured_utc,
                        "processed_ns": time.perf_counter_ns(),
                        "raw_model_xy": raw,
                        "screen_norm_xy": calibrated,
                        "valid": bool(gaze.status and calibrated is not None),
                        "tracking_state": gaze.tracking_state.name,
                        "left_openness": float(gaze.left_openness),
                        "right_openness": float(gaze.right_openness),
                    }
                )
                if self.preview and captured - last_preview >= 200_000_000:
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
        if not self.thread.is_alive():
            self.alignment.release()
            self.estimator.release()
            self.calibration.release()
            self.temporary.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, default=0)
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
        backend = Backend(args.camera, emit)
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
