import json
import sys
import time

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QScrollArea
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline.gaze_data import VALIDATION_POINTS, digest, validation_result
from annot_pipeline.gaze_ui import (
    TargetDialog,
    TraceReplayDialog,
    ValidationReportDialog,
)


class FakeWebBackend:
    def __init__(self, controller, key, settings):
        self.controller, self.key, self.settings = controller, key, settings
        self.commands, self.closed, self.shown = [], False, 0

    def send(self, command, **fields):
        self.commands.append((command, fields))

    def show(self):
        self.shown += 1

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def never_open_real_camera_or_network(monkeypatch):
    from annot_pipeline import gaze_integration

    monkeypatch.setattr(gaze_integration, "WebBackend", FakeWebBackend)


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


def unqualified_validation(gaze):
    gaze.validation = validation_result(
        [
            dict(point=index, valid=True, screen_norm_xy=point)
            for index, point in enumerate(VALIDATION_POINTS)
            for _ in range(7)
        ],
        gaze.screen_rect[2:],
    )
    gaze.validation["failure_reasons"] = ["点位有效样本少于8"]
    gaze.update_controls()
    return gaze.validation


@pytest.mark.parametrize("approve", [False, True])
def test_unqualified_recording_requires_confirmation_and_preserves_failed_report(
    window, monkeypatch, approve
):
    originals = {path.name: path.read_bytes() for path in window.frame_dir.iterdir()}
    gaze = prepare(window)
    report = unqualified_validation(gaze)
    before = json.dumps(report, sort_keys=True)
    prompts = []

    def confirm(validation):
        prompts.append(validation)
        return approve

    monkeypatch.setattr(gaze.dialog, "confirm_unqualified_recording", confirm)
    assert gaze.dialog.record.isEnabled()
    assert "未达标" in gaze.dialog.record.text()
    gaze.start_recording()
    assert prompts == [report]
    assert json.dumps(report, sort_keys=True) == before
    if approve:
        session = gaze.session
        assert session is not None and "验证未达标" in gaze.state
        gaze.toggle_pause()
        assert "验证未达标" in gaze.state
        gaze.toggle_pause()
        gaze.poll()
        assert "验证未达标" in gaze.state
        gaze.finish_session("test", tail_complete=True)
        metadata = json.loads((session.path / "session.json").read_text())
        assert metadata["validation"] == report and not metadata["validation"]["passed"]
        override = metadata["validation_override"]
        assert override["confirmed"] is True and override["confirmed_ns"] > 0
        assert override["failure_reasons"] == report["failure_reasons"]
        events = [
            json.loads(line) for line in (session.path / "events.jsonl").read_text().splitlines()
        ]
        assert sum(event["type"] == "validation_override_confirmed" for event in events) == 1
    else:
        assert gaze.session is None and "已取消" in gaze.state
        assert not list(window.frame_dir.parent.glob("*__gaze"))
    assert originals == {path.name: path.read_bytes() for path in window.frame_dir.iterdir()}
    assert not window.paths()["annotations"].exists()


@pytest.mark.parametrize("approve", [False, True])
def test_unqualified_confirmation_has_explicit_choice_and_cancel_default(window, app, approve):
    gaze = prepare(window)
    report = unqualified_validation(gaze)
    observed = {}

    def choose():
        box = app.activeModalWidget()
        observed["warning"] = box.icon() == QMessageBox.Warning
        observed["default_cancel"] = box.buttonRole(box.defaultButton()) == QMessageBox.RejectRole
        observed["reason"] = report["failure_reasons"][0] in box.informativeText()
        role = QMessageBox.AcceptRole if approve else QMessageBox.RejectRole
        button = next((b for b in box.buttons() if box.buttonRole(b) == role), None)
        if button:
            button.click()
        else:
            box.reject()

    QTimer.singleShot(0, choose)
    assert gaze.dialog.confirm_unqualified_recording(report) is approve
    assert observed == dict(warning=True, default_cancel=True, reason=True)
    assert not report["passed"]


@pytest.mark.parametrize(
    "missing", ["calibration", "ready", "validation", "consent", "samples", "stale", "busy"]
)
def test_unqualified_override_never_bypasses_recording_prerequisites(window, monkeypatch, missing):
    gaze = prepare(window)
    unqualified_validation(gaze)

    def unexpected_prompt(report):
        pytest.fail("Missing recording prerequisites must be checked before offering an override")

    monkeypatch.setattr(gaze.dialog, "confirm_unqualified_recording", unexpected_prompt)
    if missing == "calibration":
        gaze.calibrated = False
    elif missing == "ready":
        gaze.ready = False
    elif missing == "validation":
        gaze.validation = None
    elif missing == "consent":
        gaze.dialog.consent.blockSignals(True)
        gaze.dialog.consent.setChecked(False)
        gaze.dialog.consent.blockSignals(False)
    elif missing == "samples":
        gaze.last_sample_ns = None
    elif missing == "stale":
        gaze.last_sample_ns = time.perf_counter_ns() - 4_000_000_000
    else:
        gaze.phase = "validation"
    gaze.update_controls()
    assert not gaze.dialog.record.isEnabled()
    gaze.start_recording()
    assert gaze.session is None and not list(window.frame_dir.parent.glob("*__gaze"))


@pytest.mark.parametrize("change", ["stale", "consent", "validation", "display"])
def test_recording_rechecks_prerequisites_after_modal_confirmation(window, monkeypatch, change):
    gaze = prepare(window)
    unqualified_validation(gaze)

    def confirm(report):
        if change == "stale":
            gaze.last_sample_ns = time.perf_counter_ns() - 4_000_000_000
        elif change == "consent":
            gaze.dialog.consent.setChecked(False)
        elif change == "validation":
            gaze.validation = dict(report)
        else:
            monkeypatch.setattr(gaze, "monitor_signature", lambda: ["changed"])
        return True

    monkeypatch.setattr(gaze.dialog, "confirm_unqualified_recording", confirm)
    gaze.start_recording()
    assert gaze.session is None and not list(window.frame_dir.parent.glob("*__gaze"))


def test_recording_button_tracks_live_samples_without_locking_manual_annotation(
    window, monkeypatch
):
    gaze = prepare(window)
    unqualified_validation(gaze)
    monkeypatch.setattr(gaze.dialog, "confirm_unqualified_recording", lambda report: False)
    gaze.start_recording()
    assert gaze.session is None
    gaze.last_sample_ns = time.perf_counter_ns() - 4_000_000_000
    gaze.poll()
    assert not gaze.dialog.record.isEnabled()
    gaze.last_sample_ns = time.perf_counter_ns()
    gaze.poll()
    assert gaze.dialog.record.isEnabled()
    window.assign_label("standing")
    assert window.mark_start() and window.mark_end()
    assert len(window.events) == 1


def test_qualified_recording_needs_no_override_confirmation(window, monkeypatch):
    gaze = prepare(window)

    def unexpected_prompt(report):
        pytest.fail("A passed report must not require a quality override")

    monkeypatch.setattr(gaze.dialog, "confirm_unqualified_recording", unexpected_prompt)
    gaze.start_recording()
    session = gaze.session
    assert session is not None and session.metadata["validation_override"] is None
    gaze.finish_session("test", tail_complete=True)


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


def test_websdk_requires_personal_key_before_initializing_any_browser(window):
    gaze = window.gaze
    gaze.open()
    gaze.dialog.consent.setChecked(True)
    gaze.dialog.annotator.setText("A01")
    gaze.connect_camera()
    assert gaze.process is None and "Project Key" in gaze.state
    assert gaze.dialog.project_key.echoMode() == gaze.dialog.project_key.EchoMode.Password


def test_websdk_connects_only_after_consent_and_forwards_private_key_in_memory(window):
    gaze = prepare(window)
    gaze.dialog.project_key.setText("test-key-not-a-real-credential")
    gaze.connect_camera()
    process = gaze.process
    assert isinstance(process, FakeWebBackend)
    gaze.message(dict(type="ready", backend="GazeFollower2"))
    assert gaze.ready
    gaze.start_targets("calibration")
    assert process.shown == 1
    settings = process.commands[-1][1]["settings"]
    assert settings == dict(
        mode="13-point",
        order="random",
        method="auto",
        penalty=30,
        latency=78,
        smoothing=True,
        beta=0.005,
    )
    gaze.message(dict(type="calibrated", ok=True, penalty_applied=30))
    assert gaze.calibrated and gaze.phase is None
    assert "λ=30" in gaze.dialog.metrics.text()
    gaze.disconnect_camera()
    assert process.closed and gaze.process is None


def test_websdk_parameters_invalidate_previous_validation(window):
    gaze = prepare(window)
    gaze.dialog.penalty.setValue(15)
    assert not gaze.calibrated and gaze.validation is None
    assert not hasattr(gaze.dialog, "python") and not hasattr(gaze.dialog, "resolution")


@pytest.mark.parametrize("count", [5, 9, 13, 28])
def test_all_discrete_calibration_options_forward_real_sdk_mode(window, count):
    gaze = prepare(window)
    ui = gaze.dialog
    ui.point_count.setCurrentIndex(ui.point_count.findData(count))
    assert ui.calibration_settings()["mode"] == f"{count}-point"
    assert "pursuit_speed" not in ui.calibration_settings()
    assert ui.order.isEnabled() and ui.method.isEnabled()
    assert ui.pursuit_speed.isHidden()


def test_smooth_pursuit_uses_official_mode_speed_and_distinct_controls(window):
    gaze = prepare(window)
    ui = gaze.dialog
    ui.point_count.setCurrentIndex(ui.point_count.findData("lissajous"))
    assert not gaze.calibrated and gaze.validation is None
    assert not ui.order.isEnabled() and not ui.method.isEnabled()
    assert not ui.click_preset.isEnabled()
    assert ui.pursuit_speed.isVisible() and ui.pursuit_speed.isEnabled()
    assert ui.calibration_settings() == dict(
        mode="lissajous",
        method="click",
        order="random",
        pursuit_speed=250,
        penalty=30,
        latency=78,
        smoothing=True,
        beta=0.005,
    )
    ui.pursuit_speed.setValue(150)
    assert ui.calibration_settings()["pursuit_speed"] == 150
    gaze.phase = "calibration"
    gaze.update_controls()
    assert not ui.pursuit_speed.isEnabled()
    gaze.message(
        dict(
            type="calibration_progress",
            mode="lissajous",
            point_index=0,
            point_count=1,
            progress_percent=40,
        )
    )
    assert "平滑追随" in gaze.state and "40%" in gaze.state and "1/1" not in gaze.state
    gaze.phase = None
    ui.restore_official_settings()
    assert ui.calibration_settings()["mode"] == "13-point"
    assert ui.pursuit_speed.isHidden() and ui.order.isEnabled() and ui.method.isEnabled()


def test_camera_configuration_fps_and_processing_rate_are_reported_separately(window):
    gaze = prepare(window)
    gaze.message(
        dict(
            type="diagnostics",
            face_detected=True,
            camera_fps=30,
            camera_width=1280,
            camera_height=720,
            inference_fps=6.2,
            inference_ms=54,
            execution_provider="wasm-cpu-3threads-worker",
        )
    )
    text = gaze.dialog.camera_metrics.text()
    assert "相机设定 30 FPS" in text and "推理 6.2 Hz" in text
    assert "计算 54 ms" in text and "3线程" in text
    assert gaze.backend["camera_width"] == 1280


def test_screenshot_preset_restores_parameters_without_overwriting_screen_or_key(window):
    gaze = prepare(window)
    ui = gaze.dialog
    ui.project_key.setText("test-private-key")
    ui.screen_width_cm.setValue(48)
    ui.screen_height_cm.setValue(27)
    ui.eye_distance_cm.setValue(55)
    ui.point_count.setCurrentIndex(ui.point_count.findData(9))
    ui.method.setCurrentIndex(ui.method.findData("click"))
    ui.penalty.setValue(15)
    ui.beta.setValue(0.01)
    ui.restore_official_settings()
    assert ui.calibration_settings() == dict(
        mode="13-point",
        order="random",
        method="auto",
        penalty=30,
        latency=78,
        smoothing=True,
        beta=0.005,
    )
    assert ui.project_key.text() == "test-private-key"
    assert ui.physical_geometry() == dict(width_cm=48, height_cm=27, distance_cm=55)
    assert not gaze.calibrated and gaze.validation is None
    gaze.phase = "calibration"
    gaze.update_controls()
    assert not ui.official_preset.isEnabled() and not ui.click_preset.isEnabled()


@pytest.mark.parametrize("accepted", [0, 7])
def test_validation_extends_low_sample_points_but_always_stops_at_four_seconds(
    window, monkeypatch, accepted
):
    dialog = TargetDialog(window.screen(), "validation", window, points=[(0.2, 0.2), (0.8, 0.8)])
    now = 10_000_000_000
    monkeypatch.setattr(time, "perf_counter_ns", lambda: now)
    dialog.presented, dialog.painted_ns = True, now
    now += 499_000_000
    dialog.tick()
    assert dialog.stage == "settling"
    now += 1_000_000
    dialog.tick()
    assert dialog.stage == "sampling"
    assert dialog.current_target["from_ns"] == now
    assert dialog.current_target["until_ns"] == now + 4_000_000_000
    dialog.sample_progress(dialog.current_target["target_id"], accepted)
    now += 1_500_000_000
    dialog.tick()
    assert dialog.stage == "sampling"
    now += 2_499_000_000
    dialog.tick()
    assert dialog.stage == "sampling"
    now += 1_000_000
    dialog.tick()
    assert dialog.stage == "transition" and dialog.accepted == accepted
    now += 150_000_000
    dialog.tick()
    assert dialog.index == 1 and dialog.stage == "settling"
    dialog.reject()


def test_validation_with_enough_samples_still_collects_at_least_one_and_a_half_seconds(
    window, monkeypatch
):
    dialog = TargetDialog(window.screen(), "validation", window, points=[(0.5, 0.5)])
    now = 10_000_000_000
    monkeypatch.setattr(time, "perf_counter_ns", lambda: now)
    dialog.presented, dialog.stage = True, "ready"
    dialog.begin_sampling()
    closed = []
    dialog.pointClosed.connect(closed.append)
    dialog.sample_progress(dialog.current_target["target_id"], 12)
    now += 1_499_000_000
    dialog.tick()
    assert dialog.stage == "sampling"
    now += 1_000_000
    dialog.tick()
    assert dialog.stage == "transition" and closed[0]["until_ns"] == now
    dialog.reject()


def test_low_fps_validation_keeps_extended_samples_and_records_actual_window(window, monkeypatch):
    gaze = prepare(window)
    gaze.phase, gaze.validation = "validation", None
    dialog = TargetDialog(window.screen(), "validation", window, points=[(0.5, 0.5)])
    gaze.target_dialog = dialog
    dialog.pointPresented.connect(gaze.target_presented)
    dialog.pointClosed.connect(gaze.target_closed)
    now = 10_000_000_000
    monkeypatch.setattr(time, "perf_counter_ns", lambda: now)
    dialog.presented, dialog.stage = True, "ready"
    dialog.begin_sampling()
    point = dialog.current_target["xy"]
    for sequence in range(1, 8):
        now += 200_000_000
        gaze.sample(dict(sequence=sequence, capture_ns=now, valid=True, screen_norm_xy=point))
    now += 100_000_000
    # A sample with invalid coordinates must not count toward the target.
    gaze.sample(dict(sequence=8, capture_ns=now, valid=True, screen_norm_xy=None))
    dialog.tick()
    assert dialog.stage == "sampling" and dialog.accepted == 7
    now += 100_000_000
    gaze.sample(dict(sequence=9, capture_ns=now, valid=True, screen_norm_xy=point))
    dialog.tick()
    assert dialog.stage == "transition" and dialog.accepted == 8
    assert gaze.validation_windows[0]["until_ns"] == now
    gaze.targets_completed()
    now += 100_000_000
    gaze.sample(dict(sequence=10, capture_ns=now, valid=False, screen_norm_xy=None))
    assert gaze.validation["passed"] and gaze.validation["point_valid_counts"] == [8]
    assert gaze.validation["points"][0]["sampling_ms"] == 1600
    assert gaze.validation["points"][0]["total_count"] == 9
    protocol = gaze.validation["protocol"]
    assert protocol["sampling_min_ms"] == 1500 and protocol["sampling_max_ms"] == 4000
    assert protocol["minimum_valid_samples"] == 8
    assert protocol["timing"] == "bounded-duration-valid-sample-count"
    dialog.reject()


def test_setup_shows_inference_backend_and_calibration_progress(window):
    gaze = prepare(window)
    gaze.message(
        dict(
            type="diagnostics",
            face_detected=True,
            inference_fps=5.5,
            inference_ms=180,
            execution_provider="wasm-cpu-3threads-worker",
        )
    )
    text = gaze.dialog.camera_metrics.text()
    assert "5.5 Hz" in text and "3线程" in text and "点击采样" in text
    gaze.phase = "calibration"
    gaze.message(
        dict(type="calibration_progress", point_index=2, point_count=13, progress_percent=45)
    )
    assert "3/13" in gaze.state and "45%" in gaze.state


def test_tracking_warnings_visible_in_setup(window):
    gaze = prepare(window)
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


def test_validation_uses_13_random_targets_inside_official_margins(window, app):
    gaze = prepare(window)
    gaze.start_targets("validation")
    assert len(gaze.target_dialog.points) == 13
    assert all(0.12 <= axis <= 0.88 for point in gaze.target_dialog.points for axis in point)
    gaze.target_dialog.reject()


def test_late_calibration_result_after_cancel_is_ignored(window, app):
    gaze = prepare(window)
    gaze.dialog.project_key.setText("test-key")
    gaze.connect_camera()
    gaze.start_targets("calibration")
    gaze.disconnect_camera()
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
    assert gaze.dialog.physical_geometry() == dict(width_cm=34.5, height_cm=19.4, distance_cm=60)
    gaze.dialog.clear_physical_geometry()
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


def test_python_gazefollower_handshake_is_rejected(window):
    with pytest.raises(ValueError, match="只使用 GazeFollower2"):
        window.gaze.message(dict(type="ready", backend="GazeFollower", protocol=5))


def test_web_initialization_failure_leaves_manual_annotation_available(window, monkeypatch):
    from annot_pipeline import gaze_integration

    gaze = prepare(window)
    gaze.dialog.project_key.setText("test-key")

    def fail(*args):
        raise RuntimeError("fake QtWebEngine failure")

    monkeypatch.setattr(gaze_integration, "WebBackend", fail)
    gaze.connect_camera()
    assert gaze.process is None and not gaze.ready
    assert "fake QtWebEngine failure" in gaze.state
    window.assign_label("standing")
    assert window.mark_start() and window.mark_end()


def test_project_key_is_never_written_into_recording_metadata(window):
    gaze = prepare(window)
    secret = "test-private-key"
    gaze.dialog.project_key.setText(secret)
    gaze.start_recording()
    session = gaze.session
    gaze.finish_session("test", tail_complete=True)
    assert secret not in (session.path / "session.json").read_text()
    assert secret not in (session.path / "events.jsonl").read_text()
