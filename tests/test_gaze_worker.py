import ctypes
import json
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from annot_pipeline import gaze_worker
from annot_pipeline.gaze_worker import Backend, check_native_libraries, clock_fields, finite_pair


@pytest.fixture(autouse=True)
def backend_must_not_use_legacy_windows_clock(monkeypatch):
    monkeypatch.setattr(time, "monotonic_ns", lambda: 1_000_000_000)


def test_backend_reports_high_resolution_alignment_clock():
    fields = clock_fields()
    assert fields["clock"] == "perf_counter_ns"
    assert fields["clock_implementation"]
    assert fields["clock_resolution_ns"] > 0


def test_linux_checks_media_pipe_libraries_before_loading_models(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    loaded = []
    monkeypatch.setattr(ctypes, "CDLL", loaded.append)
    check_native_libraries()
    assert loaded == ["libEGL.so.1", "libGLESv2.so.2"]


@pytest.mark.parametrize(
    "library,package", [("libEGL.so.1", "libegl1"), ("libGLESv2.so.2", "libgles2")]
)
def test_missing_linux_library_reports_package_and_keeps_loader_error(
    monkeypatch, library, package
):
    monkeypatch.setattr(sys, "platform", "linux")
    error = OSError(f"{library}: cannot open shared object file: No such file or directory")

    def load(name):
        if name == library:
            raise error

    monkeypatch.setattr(ctypes, "CDLL", load)
    with pytest.raises(RuntimeError, match=f"sudo apt install {package}") as result:
        check_native_libraries()
    assert library in str(result.value) and result.value.__cause__ is error


def test_windows_does_not_require_linux_graphics_libraries(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "CDLL", lambda *_: pytest.fail("Linux-only dependency probe"))
    check_native_libraries()


def test_alignment_counter_is_in_the_same_domain_across_processes():
    before = time.perf_counter_ns()
    child = subprocess.run(
        [sys.executable, "-B", "-c", "import time; print(time.perf_counter_ns())"],
        capture_output=True,
        text=True,
        check=True,
    )
    after = time.perf_counter_ns()
    assert before <= int(child.stdout) <= after


@pytest.mark.parametrize("value", [None, [], [float("inf"), 0], [float("nan"), 0]])
def test_invalid_model_outputs_remain_missing(value):
    assert finite_pair(value) is None


def test_help_does_not_import_backend_or_open_camera():
    worker = Path(__file__).resolve().parents[1] / "annot_pipeline/gaze_worker.py"
    result = subprocess.run(
        [sys.executable, "-B", str(worker), "--help"], capture_output=True, text=True
    )
    assert result.returncode == 0 and "--camera" in result.stdout


def fake_backend(calibrated=False):
    backend = Backend.__new__(Backend)
    backend.lock = threading.Lock()
    backend.stopped = threading.Event()
    backend.targets, backend.features, backend.labels, backend.point_ids = [], [], [], []
    backend.point_count = 13
    backend.sequence = 0
    backend.preview = False
    backend.quality = SimpleNamespace(
        evaluate=lambda *_args, **_kwargs: dict(issues=[], metrics={}, calibration_usable=True),
        history=[],
        reset_reference=lambda: None,
    )
    backend.quality_rejected = Counter()
    backend.calibrating = True
    backend.calibration = SimpleNamespace(
        has_calibrated=calibrated, predict=lambda *_: (False, [0, 0])
    )
    backend.alignment = SimpleNamespace(detect=lambda *_: None)
    backend.estimator = SimpleNamespace(
        detect=lambda *_: SimpleNamespace(
            raw_gaze_coordinates=[0.2, 0.3],
            features=[1, 2, 3],
            status=True,
            tracking_state=SimpleNamespace(name="SUCCESS"),
            left_openness=0.4,
            right_openness=0.5,
        )
    )
    backend.cv2 = SimpleNamespace(COLOR_BGR2RGB=1, cvtColor=lambda *_: None)

    def read():
        backend.stopped.set()
        return True, object()

    backend.camera = SimpleNamespace(read=read)

    def latest():
        ok, frame = backend.camera.read()
        return (frame, time.perf_counter_ns(), time.time_ns(), 1) if ok else None

    backend.frames = SimpleNamespace(read=latest)
    records = []
    backend.emit = records.append
    return backend, records


def test_backend_uses_capture_time_and_never_falls_back_to_uncalibrated_gaze():
    backend, records = fake_backend(calibrated=True)
    now = time.perf_counter_ns()
    backend.targets = [
        dict(from_ns=now - 1000000000, until_ns=now + 1000000000, xy=[0.1, 0.1], index=0)
    ]
    backend.capture()
    assert backend.point_ids == [0] and backend.labels == [[0.1, 0.1]]
    sample = next(record for record in records if record["type"] == "sample")
    assert sample["capture_ns"] <= sample["processed_ns"]
    assert sample["screen_norm_xy"] is None and not sample["valid"]


def test_calibration_does_not_collect_during_settling():
    backend, _ = fake_backend()
    now = time.perf_counter_ns()
    backend.targets = [
        dict(from_ns=now + 1000000000, until_ns=now + 2000000000, xy=[0.1, 0.1], index=0)
    ]
    backend.capture()
    assert not backend.features


def test_face_alignment_receives_bgr_and_gaze_model_receives_rgb():
    backend, _ = fake_backend()
    bgr, rgb = object(), object()

    def read():
        backend.stopped.set()
        return True, bgr

    backend.camera.read = read
    backend.cv2.cvtColor = lambda image, _: rgb if image is bgr else pytest.fail("Wrong source")
    backend.alignment.detect = lambda _, image: (
        None if image is bgr else pytest.fail("Double RGB conversion")
    )
    original = backend.estimator.detect
    backend.estimator.detect = lambda image, face: (
        original(image, face) if image is rgb else pytest.fail("Gaze model requires RGB")
    )
    backend.capture()


def test_retry_removes_old_point_samples_and_windows_but_keeps_other_points():
    backend, _ = fake_backend()
    backend.features, backend.labels, backend.point_ids = [[1], [2]], [[0, 0], [1, 1]], [0, 1]
    backend.targets = [dict(index=0, target_id="old"), dict(index=1, target_id="keep")]
    backend.command(dict(command="target", index=0, target_id="new", from_ns=10, until_ns=20))
    assert backend.features == [[2]] and backend.point_ids == [1]
    assert [target["target_id"] for target in backend.targets] == ["keep", "new"]


@pytest.mark.parametrize("closed", [True, False])
def test_closed_eyes_and_nonfinite_features_are_not_calibration_samples(closed):
    backend, records = fake_backend()
    gaze = backend.estimator.detect(None, None)
    if closed:
        gaze.left_openness = 0
    else:
        gaze.features = [float("nan"), 1]
    backend.estimator.detect = lambda *_: gaze
    now = time.perf_counter_ns()
    backend.targets = [
        dict(from_ns=now - 1000000000, until_ns=now + 1000000000, xy=[0.1, 0.1], index=0)
    ]
    backend.capture()
    assert not backend.features
    sample = next(record for record in records if record["type"] == "sample")
    assert not sample["valid"] and sample["quality_issues"]


def test_fit_rejects_under_sampled_calibration():
    backend, records = fake_backend()
    backend.command({"command": "fit"})
    assert records == [{"type": "calibrated", "ok": False, "point_counts": [0] * 13}]


def test_quality_rejections_are_explained_and_never_enter_calibration():
    backend, records = fake_backend()
    backend.quality.evaluate = lambda *_args, **_kwargs: dict(
        issues=["head_changed"], metrics={"eye_sharpness": 25}, calibration_usable=False
    )
    now = time.perf_counter_ns()
    backend.targets = [dict(from_ns=now - 10**9, until_ns=now + 10**9, xy=[0.2, 0.3], index=0)]
    backend.capture()
    sample = next(record for record in records if record["type"] == "sample")
    assert not backend.features and not sample["valid"]
    assert sample["quality_issues"] == ["head_changed"]
    assert sample["quality_metrics"]["eye_sharpness"] == 25
    assert backend.quality_rejected == {"head_changed": 1}


def test_camera_reports_actual_resolution_instead_of_assuming_requested_size(monkeypatch):
    settings = {}
    camera = SimpleNamespace(
        isOpened=lambda: True,
        set=lambda key, value: settings.update({key: value}),
        get=lambda key: {1: 640, 2: 480}.get(key, 0),
    )
    monkeypatch.setitem(
        sys.modules,
        "cv2",
        SimpleNamespace(
            VideoCapture=lambda _: camera,
            CAP_PROP_FRAME_WIDTH=1,
            CAP_PROP_FRAME_HEIGHT=2,
            CAP_PROP_FPS=3,
            CAP_PROP_BUFFERSIZE=4,
        ),
    )
    monkeypatch.setattr(gaze_worker, "load_models", lambda: (object(), object()))
    monkeypatch.setattr(gaze_worker.importlib.metadata, "version", lambda _: "test")
    monkeypatch.setattr(
        gaze_worker.threading, "Thread", lambda **_: SimpleNamespace(start=lambda: None)
    )
    records = []
    Backend(0, records.append, resolution="1920x1080")
    ready = records[-1]
    assert [settings[1], settings[2]] == [1920, 1080]
    assert ready["camera_resolution_requested"] == [1920, 1080]
    assert [ready["camera_width"], ready["camera_height"]] == [640, 480]
    assert ready["protocol"] == 4


def test_latest_frame_discards_backlog_and_keeps_original_capture_timestamp():
    # No physical device: prefill the buffer as if inference missed two frames.
    frames = gaze_worker.LatestCameraFrame.__new__(gaze_worker.LatestCameraFrame)
    frames.condition = threading.Condition()
    frames.stopped = threading.Event()
    frames.error = None
    frames.consumed, frames.sequence = 1, 3
    frames.latest = ("newest frame", 123456789, 987654321, 3)
    assert frames.read() == ("newest frame", 123456789, 987654321, 3)
    assert frames.consumed == 3
    frames.stopped.set()
    assert frames.read() is None


def test_camera_reader_failure_is_reported_to_inference_not_silently_reused():
    frames = gaze_worker.LatestCameraFrame.__new__(gaze_worker.LatestCameraFrame)
    frames.condition = threading.Condition()
    frames.stopped = threading.Event()
    frames.error = RuntimeError("camera disconnected")
    with pytest.raises(RuntimeError, match="disconnected"):
        frames.read()


def test_capture_producer_keeps_latest_frame_without_unbounded_queue():
    frames = gaze_worker.LatestCameraFrame.__new__(gaze_worker.LatestCameraFrame)
    frames.condition = threading.Condition()
    frames.stopped = threading.Event()
    frames.latest, frames.error = None, None
    frames.sequence = frames.consumed = 0
    produced = []

    def read():
        produced.append(len(produced) + 1)
        if len(produced) == 3:
            frames.stopped.set()
        return True, produced[-1]

    frames.camera = SimpleNamespace(read=read)
    before = time.perf_counter_ns()
    frames.run()
    after = time.perf_counter_ns()
    assert frames.sequence == 3 and frames.latest[0] == 3
    assert before <= frames.latest[1] <= after


def test_capture_rates_distinguish_reading_inference_and_preview_with_software_timing():
    performance = gaze_worker.CaptureDiagnostics()
    result = None
    for index in range(11):
        captured = index * 100_000_000
        result = performance.observe(
            captured, captured + 5_000_000, captured + 55_000_000, 1 + 3 * index
        )
    assert result["camera_read_hz"] == 30
    assert result["inference_hz"] == 10
    assert result["queue_ms"] == 5 and result["processing_ms"] == 50
    assert result["sample_age_ms"] == 55 and result["preview_hz_limit"] == 10


def test_worker_protocol_emits_json_without_third_party_imports(tmp_path):
    # Importing the standalone adapter itself must not initialize models or cameras.
    worker = Path(__file__).resolve().parents[1] / "annot_pipeline/gaze_worker.py"
    code = (
        "import importlib.util,json,sys; "
        f"spec=importlib.util.spec_from_file_location('worker', {str(worker)!r}); "
        "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        "print(json.dumps({'camera_imported': 'cv2' in sys.modules, "
        "'model_imported': 'gazefollower' in sys.modules}))"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd=tmp_path, check=True
    )
    assert json.loads(result.stdout) == {"camera_imported": False, "model_imported": False}


def test_native_and_python_debug_output_cannot_corrupt_protocol(tmp_path):
    worker = Path(__file__).resolve().parents[1] / "annot_pipeline/gaze_worker.py"
    script = tmp_path / "native_protocol.py"
    script.write_text(
        "import importlib.util,os,sys\n"
        f"spec=importlib.util.spec_from_file_location('worker', {str(worker)!r})\n"
        "module=importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "class Dummy:\n"
        "    def __init__(self, camera, emit, **kwargs):\n"
        "        os.write(1,b'native debug\\n')\n"
        "        print('python debug')\n"
        "        emit({'type':'ready','protocol':1})\n"
        "    def command(self, message): pass\n"
        "    def close(self): os.write(1,b'native shutdown\\n')\n"
        "module.Backend=Dummy\n"
        "sys.argv=['worker']\n"
        "raise SystemExit(module.main())\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-B", str(script)],
        input='{"command":"stop"}\n',
        capture_output=True,
        text=True,
        check=True,
    )
    assert [json.loads(line) for line in result.stdout.splitlines()] == [
        {"type": "ready", "protocol": 1}
    ]
    assert (
        "native debug" in result.stderr
        and "native shutdown" in result.stderr
        and "python debug" in result.stderr
    )
