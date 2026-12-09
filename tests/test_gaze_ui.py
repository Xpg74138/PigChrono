import json
import sys
import time

import pytest
from PySide6.QtCore import QPoint, QProcess, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline.gaze_data import VALIDATION_POINTS, digest, validation_result
from annot_pipeline.gaze_ui import (
    OfficialCalibrationDialog,
    TargetDialog,
    TraceReplayDialog,
    ValidationReportDialog,
)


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
    assert isinstance(dialog, OfficialCalibrationDialog) and not dialog.running
    QTest.keyClick(dialog, Qt.Key_Space)
    assert not window.play_timer.isActive()
    QTest.keyClick(dialog, Qt.Key_Escape)
    app.processEvents()
    assert gaze.phase is None and not dialog.isVisible()
    assert not window.paths()["annotations"].exists()


def test_calibration_ui_only_displays_sdk_states_and_space_starts_once(window, app):
    gaze = prepare(window)
    commands = []
    gaze.send = lambda command, **fields: commands.append((command, fields))
    gaze.start_targets("calibration")
    app.processEvents()
    dialog = gaze.target_dialog
    assert not dialog.running
    assert not any(command == "begin_calibration" for command, _ in commands)
    QTest.keyClick(dialog, Qt.Key_Space)
    QTest.keyClick(dialog, Qt.Key_Space)
    assert [command for command, _ in commands].count("begin_calibration") == 1
    state = dict(
        type="calibration_state",
        xy=[0.2, 0.8],
        index=2,
        point_count=13,
        accepted=20,
        required=45,
        progress=44,
        collecting=True,
    )
    gaze.message(state)
    app.processEvents()
    assert dialog.sdk_state == state
    assert not dialog.findChildren(QTimer)
    QTest.keyClick(dialog, Qt.Key_Space)
    assert dialog.sdk_state == state  # GUI cannot advance the SDK's points.
    gaze.message(dict(type="calibrated", ok=True, training_error_normalized=0.02))
    assert gaze.calibrated and gaze.phase is None and not dialog.isVisible()
    assert "官方 SVR" in gaze.dialog.metrics.text()
    assert not any(command in ("target", "target_end", "fit") for command, _ in commands)


def test_tracking_warnings_visible_without_custom_sampling_rules(window, app):
    gaze = prepare(window)
    assert gaze.dialog.resolution.currentData() == "640x480"
    assert not hasattr(gaze.dialog, "confirmation")
    gaze.start_targets("calibration")
    app.processEvents()
    gaze.sample(
        dict(
            sequence=1,
            capture_ns=time.perf_counter_ns(),
            valid=False,
            screen_norm_xy=None,
            quality_issues=["tracking_or_features"],
        )
    )
    assert "追踪失败" in gaze.dialog.quality.text()
    assert "追踪失败" in gaze.target_dialog.quality_hint
    gaze.target_dialog.reject()


def test_resolution_is_locked_while_camera_process_is_connected(window):
    gaze = prepare(window)
    gaze.process = object()
    gaze.update_controls()
    assert not gaze.dialog.resolution.isEnabled()
    gaze.process = None
    gaze.update_controls()
    assert gaze.dialog.resolution.isEnabled()


def test_camera_diagnostics_show_distinct_rates_and_do_not_claim_hardware_latency(window):
    gaze = prepare(window)
    gaze.message(
        dict(
            type="diagnostics",
            camera_read_hz=30.0,
            inference_hz=20.0,
            sample_age_ms=55.0,
            queue_ms=5.0,
            processing_ms=50.0,
            preview_hz_limit=10,
        )
    )
    assert "读帧 30.0" in gaze.dialog.camera_metrics.text()
    assert "推理 20.0" in gaze.dialog.camera_metrics.text()
    assert "55 ms" in gaze.dialog.camera_metrics.text()
    assert "不含" in gaze.dialog.camera_metrics.toolTip()


def test_small_setup_keeps_action_buttons_visible_and_settings_scrollable(window, app):
    gaze = prepare(window)
    gaze.dialog.resize(530, 620)
    app.processEvents()
    scroll = gaze.dialog.findChild(QScrollArea)
    assert scroll is not None and scroll.verticalScrollBar().maximum() > 0
    for button in (gaze.dialog.connect_button, gaze.dialog.calibrate, gaze.dialog.report):
        bottom = button.mapTo(gaze.dialog, QPoint(0, button.height())).y()
        assert bottom <= gaze.dialog.height()
    scroll.ensureWidgetVisible(gaze.dialog.threshold)
    assert scroll.verticalScrollBar().value() > 0


def test_official_target_matches_sdk_monitor_coordinates_despite_window_offsets(window, app):
    dialog = OfficialCalibrationDialog(window.screen(), window)
    rect = window.screen().geometry()
    dialog.setGeometry(rect.x() + 50, rect.y() + 50, rect.width() // 2, rect.height() // 2)
    dialog.show()
    dialog.show_state(dict(xy=[0.7, 0.3]))
    app.processEvents()
    actual = dialog.mapToGlobal(dialog.center().toPoint())
    assert actual.x() == rect.x() + round(0.7 * rect.width())
    assert actual.y() == rect.y() + round(0.3 * rect.height())
    dialog.reject()


def test_late_calibration_result_after_cancel_is_ignored(window, app):
    gaze = prepare(window)
    gaze.start_targets("calibration")
    gaze.target_dialog.reject()
    gaze.message(dict(type="calibrated", ok=True))
    assert gaze.phase is None and not gaze.calibrated


def test_target_uses_actual_global_logical_geometry_not_assumed_fullscreen(window, app):
    dialog = TargetDialog(window.screen(), "validation", window)
    rect = window.screen().geometry()
    dialog.setGeometry(rect.x() + 50, rect.y() + 50, rect.width() // 2, rect.height() // 2)
    dialog.show()
    app.processEvents()
    dialog.stage = "ready"
    dialog.begin_sampling()
    expected = dialog.mapToGlobal(dialog.center().toPoint())
    assert dialog.current_target["xy"] == [
        (expected.x() - rect.x()) / rect.width(),
        (expected.y() - rect.y()) / rect.height(),
    ]
    assert dialog.current_target["xy"] != list(dialog.points[dialog.order[0]])
    dialog.reject()


def test_validation_waits_for_capture_watermark_and_keeps_tail_samples(window):
    gaze = prepare(window)
    gaze.phase = "validation"
    gaze.validation = None
    now = time.perf_counter_ns()
    gaze.validation_windows = [
        dict(index=index, xy=list(point), from_ns=now - 100, until_ns=now)
        for index, point in enumerate(VALIDATION_POINTS)
    ]
    # Supply disjoint windows so late samples can be attributed unambiguously.
    for index, target in enumerate(gaze.validation_windows):
        target.update(from_ns=now + index * 1000, until_ns=now + (index + 1) * 1000)
    gaze.targets_completed()
    assert gaze.phase == "validation" and gaze.validation is None
    for index, point in enumerate(VALIDATION_POINTS):
        for offset in range(10):
            gaze.sample(
                dict(
                    sequence=index * 10 + offset + 1,
                    capture_ns=now + index * 1000 + offset,
                    valid=True,
                    screen_norm_xy=point,
                )
            )
    assert gaze.phase == "validation"
    gaze.sample(dict(sequence=51, capture_ns=now + 5000, valid=False, screen_norm_xy=None))
    assert gaze.phase is None and gaze.validation["passed"]
    assert gaze.validation["tail_complete"]
    assert gaze.validation["point_valid_counts"] == [10] * 5


def test_validation_report_shows_all_points_without_changing_gate_or_annotations(window, app):
    gaze = prepare(window)
    samples = [
        dict(point=index, screen_norm_xy=[point[0] + 0.1, point[1]], valid=True)
        for index, point in enumerate(VALIDATION_POINTS)
        for _ in range(10)
    ]
    gaze.validation = validation_result(samples, gaze.screen_rect[2:])
    before = window.paths()["annotations"].exists()
    gaze.show_validation_report()
    app.processEvents()
    assert isinstance(gaze.validation_report, ValidationReportDialog)
    assert gaze.validation_report.isVisible()
    assert not gaze.validation["passed"] and gaze.dialog.threshold.value() == 3
    assert window.paths()["annotations"].exists() == before
    gaze.validation_report.close()


def test_physical_inputs_are_optional_and_partial_values_stop_calibration(window):
    gaze = prepare(window)
    assert gaze.dialog.physical_geometry() is None
    gaze.dialog.screen_width_cm.setValue(48)
    gaze.start_targets("calibration")
    assert gaze.phase is None and "完整填写" in gaze.state
    gaze.dialog.screen_height_cm.setValue(30)
    gaze.dialog.eye_distance_cm.setValue(60)
    assert gaze.dialog.physical_geometry() == dict(width_cm=48, height_cm=30, distance_cm=60)
    assert not gaze.calibrated and gaze.validation is None
    gaze.dialog.screen.addItem("另一个显示器", window.screen())
    gaze.dialog.screen.setCurrentIndex(1)
    assert gaze.dialog.physical_geometry() is None


def test_physical_geometry_is_saved_with_gaze_session_metadata(window):
    gaze = prepare(window)
    for field, value in (
        (gaze.dialog.screen_width_cm, 48),
        (gaze.dialog.screen_height_cm, 30),
        (gaze.dialog.eye_distance_cm, 60),
    ):
        field.setValue(value)
    gaze.calibrated, gaze.validation = True, {"passed": True}
    gaze.start_recording()
    session = gaze.session
    gaze.finish_session("test", tail_complete=True)
    metadata = json.loads((session.path / "session.json").read_text())
    assert metadata["physical_geometry"] == dict(width_cm=48, height_cm=30, distance_cm=60)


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


@pytest.mark.parametrize(
    "protocol,clock",
    [
        (1, "monotonic_ns"),
        (2, "perf_counter_ns"),
        (3, "perf_counter_ns"),
        (4, "perf_counter_ns"),
        (5, None),
    ],
)
def test_main_rejects_old_or_mismatched_clock_domain(window, protocol, clock):
    with pytest.raises(ValueError, match="计时时钟"):
        window.gaze.message({"type": "ready", "protocol": protocol, "clock": clock})
    assert not window.gaze.ready and window.gaze.session is None


def test_external_process_handshake_and_shutdown_without_camera(window, app, tmp_path):
    worker = tmp_path / "fake_worker.py"
    worker.write_text(
        "import json,sys\n"
        "print(json.dumps({'type':'ready','protocol':5,'clock':'perf_counter_ns',"
        "'backend':'test'}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    command=json.loads(line)['command']\n"
        "    if command == 'stop': break\n"
        "    if command == 'begin_calibration':\n"
        "        print(json.dumps({'type':'calibrated','ok':True}), flush=True)\n",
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
    gaze.phase = "calibration"
    gaze.send("begin_calibration")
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
    assert launches == [(str(program), ["--camera", "0", "--resolution", "640x480"])]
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
        "protocol": 5,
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
