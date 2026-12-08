import json
import sys
import time

import pytest
from PySide6.QtCore import QPoint, QProcess, Qt
from PySide6.QtTest import QTest
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline.gaze_data import digest
from annot_pipeline.gaze_ui import TargetDialog, TraceReplayDialog


@pytest.fixture(autouse=True)
def never_use_a_local_bundled_camera_during_tests(monkeypatch):
    from annot_pipeline import gaze_integration

    monkeypatch.setattr(gaze_integration, "bundled_backend", lambda: None)
    # Windows Python 3.11/3.12 can return one GetTickCount64 tick for several
    # adjacent GUI actions. Keep that legacy clock coarse even on Linux tests.
    monkeypatch.setattr(time, "monotonic_ns", lambda: 1_000_000_000)


def prepare(window):
    gaze = window.gaze
    gaze.open()
    gaze.dialog.consent.setChecked(True)
    gaze.dialog.annotator.setText("A01")
    gaze.monitor = window.screen()
    rect = gaze.monitor.geometry()
    gaze.screen_rect = [rect.x(), rect.y(), rect.width(), rect.height()]
    gaze.screen_signature = gaze.monitor_signature()
    gaze.ready = gaze.calibrated = True
    gaze.validation = {"passed": True}
    gaze.last_sample_ns = time.perf_counter_ns()
    gaze.update_controls()
    return gaze


def test_optional_gaze_is_off_and_creates_no_data(window, app):
    assert window.gaze.process is None and window.gaze.session is None
    assert "gazefollower" not in sys.modules
    QTest.mouseClick(window.gaze_button, Qt.LeftButton)
    app.processEvents()
    assert window.gaze.dialog.isVisible()
    assert not window.gaze.dialog.consent.isChecked()
    window.gaze.connect_camera()
    assert window.gaze.process is None and "同意" in window.gaze.state
    assert not list(window.frame_dir.parent.glob("*__gaze"))
    assert not window.paths()["annotations"].exists()


def test_recording_requires_validation_and_anonymous_participant(window):
    gaze = prepare(window)
    gaze.validation = None
    gaze.start_recording()
    assert gaze.session is None
    gaze.validation = {"passed": True}
    gaze.dialog.annotator.clear()
    gaze.start_recording()
    assert gaze.session is None and "匿名" in gaze.state


def test_recording_aligns_delayed_samples_and_does_not_modify_seg(window, app):
    originals = {p.name: p.read_bytes() for p in window.frame_dir.iterdir()}
    gaze = prepare(window)
    gaze.start_recording()
    window.activateWindow()
    app.processEvents()
    gaze.presented(window.canvas.image_geometry())
    first_view = gaze.history.views[-1]
    timestamp = time.perf_counter_ns()
    origin = window.canvas.mapToGlobal(QPoint())
    g = window.canvas.image_geometry()
    x, y = origin.x() + g.x + g.width / 2, origin.y() + g.y + g.height / 2
    r = gaze.screen_rect
    norm = [(x - r[0]) / r[2], (y - r[1]) / r[3]]
    window.step_frame(1)
    app.processEvents()
    gaze.sample(
        dict(type="sample", sequence=1, capture_ns=timestamp, valid=True, screen_norm_xy=norm)
    )
    session = gaze.session
    gaze.stop_recording()
    gaze.sample(
        dict(
            type="sample",
            sequence=2,
            capture_ns=time.perf_counter_ns(),
            valid=False,
            screen_norm_xy=None,
        )
    )
    assert gaze.session is None
    samples = [
        json.loads(line) for line in (session.path / "samples.jsonl").read_text().splitlines()
    ]
    assert len(samples) == 1 and samples[0]["frame"] == first_view["frame"] == 1
    assert samples[0]["context"]["selected_subject"] == "pig:1"
    assert originals == {p.name: p.read_bytes() for p in window.frame_dir.iterdir()}
    assert not window.paths()["annotations"].exists()
    assert json.loads((session.path / "session.json").read_text())["tail_complete"]


def test_annotation_commit_and_undo_are_linked_to_immutable_revisions(window, app):
    gaze = prepare(window)
    gaze.start_recording()
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(3)
    assert window.mark_end()
    saved_id = window.active_event_id
    assert window.undo_annotation()
    session = gaze.session
    gaze.finish_session("test", tail_complete=True)
    records = [
        json.loads(line) for line in (session.path / "events.jsonl").read_text().splitlines()
    ]
    revisions = [r for r in records if r["type"] == "annotation_revision"]
    assert len(revisions) == 3
    assert all(r["sha256"] == digest(r["document"]) for r in revisions)
    assert any(r["type"] == "interval_saved" and r["event_id"] == saved_id for r in records)
    assert any(r["type"] == "undo" for r in records)
    assert not window.events


def test_pause_excludes_gap_samples_but_keeps_late_pre_pause_samples(window):
    gaze = prepare(window)
    gaze.start_recording()
    gaze.presented(window.canvas.image_geometry())
    timestamp = time.perf_counter_ns()
    gaze.toggle_pause()
    gaze.sample(dict(sequence=1, capture_ns=timestamp, valid=False, screen_norm_xy=None))
    gaze.sample(
        dict(sequence=2, capture_ns=time.perf_counter_ns(), valid=False, screen_norm_xy=None)
    )
    gaze.toggle_pause()
    gaze.sample(
        dict(sequence=3, capture_ns=time.perf_counter_ns(), valid=False, screen_norm_xy=None)
    )
    session = gaze.session
    gaze.finish_session("test", tail_complete=True)
    assert session.samples == 2


def test_geometry_change_invalidates_old_mapping_until_next_paint(window, app):
    gaze = prepare(window)
    gaze.start_recording()
    app.processEvents()
    gaze.presented(window.canvas.image_geometry())
    gaze.context_changed(invalidate_geometry=True)
    assert not gaze.history.views[-1]["visible"]
    gaze.context_changed()
    assert not gaze.history.views[-1]["visible"]
    window.activateWindow()
    app.processEvents()
    gaze.presented(window.canvas.image_geometry())
    assert gaze.history.views[-1]["canvas_rect"][:2] == [
        window.canvas.mapToGlobal(QPoint()).x(),
        window.canvas.mapToGlobal(QPoint()).y(),
    ]


def test_calibration_escape_cancels_without_annotation_shortcuts(window, app):
    gaze = prepare(window)
    gaze.start_targets("calibration")
    app.processEvents()
    dialog = gaze.target_dialog
    assert isinstance(dialog, TargetDialog) and dialog.timer.isActive()
    QTest.keyClick(dialog, Qt.Key_Space)
    assert not window.play_timer.isActive()
    QTest.keyClick(dialog, Qt.Key_Escape)
    app.processEvents()
    assert gaze.phase is None and not dialog.timer.isActive()
    assert not window.paths()["annotations"].exists()


def test_camera_permission_revocation_stops_session(window):
    gaze = prepare(window)
    gaze.start_recording()
    session = gaze.session
    gaze.dialog.consent.setChecked(False)
    assert gaze.session is None and gaze.process is None
    assert json.loads((session.path / "session.json").read_text())["state"] == "complete"


def test_escaping_setup_disconnects_camera_instead_of_hiding_it(window, app):
    gaze = prepare(window)
    assert gaze.ready
    QTest.keyClick(gaze.dialog, Qt.Key_Escape)
    app.processEvents()
    assert not gaze.ready and gaze.process is None and not gaze.dialog.isVisible()


def test_trace_replay_uses_separate_canvas_and_checks_clip_identity(window, app):
    gaze = prepare(window)
    gaze.start_recording()
    session = gaze.session
    for i in range(3):
        session.append(
            "samples",
            dict(
                capture_ns=i * 1000000000 + 1,
                frame=i + 1,
                valid=True,
                image_xy=[100, 100],
                region="image",
            ),
        )
    gaze.finish_session("test", tail_complete=True)
    before = window.frame_index
    replay = TraceReplayDialog(window, session.path / "session.json")
    replay.show()
    for _ in range(100):
        app.processEvents()
        if replay.points:
            break
        QTest.qWait(5)
    assert len(replay.points) == 3
    replay.slider.setValue(2)
    assert replay.canvas.frame == 3 and window.frame_index == before
    replay.close()


def test_process_protocol_error_does_not_break_manual_annotation(window):
    gaze = prepare(window)
    gaze.start_recording()
    gaze.fail("模拟摄像头断开")
    assert gaze.session is None and "模拟" in gaze.state
    window.assign_label("standing")
    assert window.mark_start() and window.mark_end()
    assert len(window.events) == 1


@pytest.mark.parametrize("protocol,clock", [(1, "monotonic_ns"), (2, "monotonic_ns"), (2, None)])
def test_main_rejects_old_or_mismatched_clock_domain(window, protocol, clock):
    with pytest.raises(ValueError, match="计时时钟"):
        window.gaze.message({"type": "ready", "protocol": protocol, "clock": clock})
    assert not window.gaze.ready and window.gaze.session is None


def test_external_process_handshake_and_shutdown_without_camera(window, app, tmp_path):
    worker = tmp_path / "fake_worker.py"
    worker.write_text(
        "import json,sys\n"
        "print(json.dumps({'type':'ready','protocol':2,'clock':'perf_counter_ns',"
        "'backend':'test'}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    command=json.loads(line)['command']\n"
        "    if command == 'stop': break\n"
        "    if command == 'fit': print(json.dumps({'type':'calibrated','ok':True}), flush=True)\n",
        encoding="utf-8",
    )
    gaze = window.gaze
    gaze.open()
    gaze.dialog.python.setText(sys.executable)
    gaze.worker_path = worker
    gaze.dialog.consent.setChecked(True)
    gaze.connect_camera()
    for _ in range(300):
        QTest.qWait(10)
        if gaze.ready:
            break
    assert gaze.ready and gaze.process is not None
    gaze.send("fit")
    for _ in range(100):
        QTest.qWait(10)
        if gaze.calibrated:
            break
    assert gaze.calibrated
    process = gaze.process
    gaze.disconnect_camera()
    assert gaze.process is None and process.state() == QProcess.NotRunning


def test_failed_python_launch_does_not_leave_camera_controls_locked(window, app, tmp_path):
    gaze = window.gaze
    gaze.open()
    path = tmp_path / "not_executable.txt"
    path.write_text("not an executable")
    gaze.dialog.python.setText(str(path))
    gaze.dialog.consent.setChecked(True)
    gaze.connect_camera()
    for _ in range(100):
        QTest.qWait(10)
        if gaze.process is None:
            break
    assert gaze.process is None and gaze.dialog.connect_button.isEnabled()


def test_bundled_runtime_hides_python_and_ignores_stale_settings(window, monkeypatch, tmp_path):
    program = tmp_path / "PigChronoGaze"
    monkeypatch.setattr(window.gaze, "bundled_program", lambda: program)
    gaze = window.gaze
    gaze.open()
    assert gaze.dialog.python.isHidden()
    assert gaze.dialog.runtime.text() == "内置眼动后端"
    gaze.dialog.python.setText("/stale/developer/python")
    gaze.dialog.consent.setChecked(True)
    launches = []
    monkeypatch.setattr(QProcess, "start", lambda self, *args: launches.append(args))
    program.write_text("placeholder")
    gaze.connect_camera()
    assert launches == [(str(program), ["--camera", "0"])]
    environment = gaze.process.processEnvironment()
    assert environment.value("PYINSTALLER_RESET_ENVIRONMENT") == "1"
    assert not environment.contains("PYTHONHOME") and not environment.contains("PYTHONPATH")
    gaze.disconnect_camera()


def test_installed_app_does_not_fall_back_to_external_python(window, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(window.gaze, "bundled_program", lambda: None)
    gaze = window.gaze
    gaze.open()
    gaze.dialog.python.setText(sys.executable)
    gaze.dialog.consent.setChecked(True)
    gaze.connect_camera()
    assert gaze.process is None and "组件缺失" in gaze.state
    assert gaze.dialog.python.isHidden()


def test_installation_probe_uses_same_private_process_environment(window, monkeypatch, tmp_path):
    from annot_pipeline import gaze_integration

    result = {
        "ok": True,
        "frozen": True,
        "camera_opened": False,
        "protocol": 2,
        "clock": "perf_counter_ns",
    }
    calls = []

    class Probe(QProcess):
        def start(self, program, args):
            calls.append((program, args, self.processEnvironment()))

        def waitForStarted(self, *_):
            return True

        def waitForFinished(self, *_):
            return True

        def exitStatus(self):
            return QProcess.NormalExit

        def exitCode(self):
            return 0

        def readAllStandardOutput(self):
            return json.dumps(result).encode()

        def readAllStandardError(self):
            return b""

    monkeypatch.setattr(gaze_integration, "QProcess", Probe)
    program = tmp_path / "PigChronoGaze"
    monkeypatch.setattr(window.gaze, "bundled_program", lambda: program)
    assert window.gaze.check_bundled_installation() == result
    assert calls[0][:2] == (str(program), ["--self-test"])
    assert calls[0][2].value("PYINSTALLER_RESET_ENVIRONMENT") == "1"
    result["camera_opened"] = True
    with pytest.raises(RuntimeError, match="无效"):
        window.gaze.check_bundled_installation()
    assert window.gaze.process is None
