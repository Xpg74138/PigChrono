import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from annot_pipeline.gaze_worker import Backend, clock_fields, finite_pair


@pytest.fixture(autouse=True)
def backend_must_not_use_legacy_windows_clock(monkeypatch):
    monkeypatch.setattr(time, "monotonic_ns", lambda: 1_000_000_000)


def test_backend_reports_high_resolution_alignment_clock():
    fields = clock_fields()
    assert fields["clock"] == "perf_counter_ns"
    assert fields["clock_implementation"]
    assert fields["clock_resolution_ns"] > 0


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
    backend.sequence = 0
    backend.preview = False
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
    sample = records[0]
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


def test_fit_rejects_under_sampled_calibration():
    backend, records = fake_backend()
    backend.command({"command": "fit"})
    assert records == [{"type": "calibrated", "ok": False, "point_counts": [0] * 9}]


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
        "    def __init__(self, camera, emit):\n"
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
