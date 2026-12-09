"""Optional process/controller adapter; annotation persistence remains authoritative."""

from __future__ import annotations

import random
import time
import uuid

from PySide6.QtCore import QEvent, QObject, QPoint, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog

from annot_pipeline import __version__
from annot_pipeline.gaze_data import (
    QUALITY_LABELS,
    VALIDATION_MAX_SAMPLING_MS,
    VALIDATION_MIN_SAMPLES,
    VALIDATION_MIN_SAMPLING_MS,
    VALIDATION_SETTLING_MS,
    VALIDATION_TRANSITION_MS,
    DisplayHistory,
    GazeSession,
    digest,
    project_sample,
    validation_result,
    xy,
)
from annot_pipeline.gaze_metrics import d3_metrics, d3_summary
from annot_pipeline.gaze_ui import (
    GazeSetupDialog,
    TargetDialog,
    TraceReplayDialog,
    ValidationReportDialog,
)
from annot_pipeline.gaze_web import WebBackend, installation_check


class GazeController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.dialog = None
        self.process = None
        self.session = None
        self.ready = self.calibrated = self.paused = False
        self.validation = None
        self.backend = {}
        self.history = DisplayHistory()
        self.geometry_pending = False
        self.monitor = None
        self.screen_rect = None
        self.screen_signature = None
        self.phase = None
        self.target_dialog = None
        self.validation_windows = []
        self.validation_samples = []
        self.validation_ending = self.validation_deadline = None
        self.last_capture_ns = None
        self.record_windows = []
        self.closing_ns = None
        self.attempt = None
        self.buffer = b""
        self.diagnostics = b""
        self.last_sequence = None
        self.last_sample_ns = None
        self.last_tracking_valid = False
        self.last_quality_ui_ns = 0
        self.last_quality_issues = []
        self.last_revision = None
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(45000)
        self.timeout.timeout.connect(lambda: self.fail("眼动进程启动超时，请检查环境和摄像头。"))
        self.state = "未连接"
        self.update_controls()

    def open(self):
        if self.dialog is None:
            self.dialog = GazeSetupDialog(self)
            self.dialog.consent.toggled.connect(self.consent_changed)
            self.dialog.threshold.valueChanged.connect(self.invalidate_validation)
            self.dialog.annotator.textEdited.connect(self.invalidate_calibration)
            self.dialog.point_count.currentIndexChanged.connect(self.invalidate_calibration)
            for field in (
                self.dialog.order,
                self.dialog.method,
                self.dialog.latency,
                self.dialog.smoothing,
            ):
                field.currentIndexChanged.connect(self.invalidate_calibration)
            self.dialog.penalty.valueChanged.connect(self.invalidate_calibration)
            self.dialog.beta.valueChanged.connect(self.invalidate_calibration)
            self.dialog.pursuit_speed.valueChanged.connect(self.invalidate_calibration)
            self.dialog.project_key.textEdited.connect(self.invalidate_calibration)
            self.dialog.screen_width_cm.valueChanged.connect(self.invalidate_validation)
            self.dialog.screen_height_cm.valueChanged.connect(self.invalidate_validation)
            self.dialog.eye_distance_cm.valueChanged.connect(self.invalidate_calibration)
        self.update_controls()
        self.dialog.show()
        self.dialog.raise_()

    def consent_changed(self, checked):
        if not checked:
            self.disconnect_camera()

    def invalidate_validation(self):
        self.validation = None
        if self.dialog:
            self.dialog.metrics.clear()
        self.update_controls()

    def invalidate_calibration(self):
        self.calibrated = False
        self.invalidate_validation()

    def set_state(self, text):
        if self.session and self.session.metadata.get("validation_override"):
            text += " · 验证未达标"
        self.state = text
        self.update_controls()

    def update_controls(self):
        recording = self.session is not None
        self.window.gaze_button.setText("● 眼动" if recording else "眼动")
        self.window.gaze_button.setToolTip(self.state + " · Ctrl+Shift+G")
        self.window.gaze_status.setText("眼动 · " + self.state)
        if self.dialog is None:
            return
        ui = self.dialog
        ui.status.setText(self.state)
        busy = bool(self.phase or recording)
        for field in (ui.project_key, ui.screen):
            field.setEnabled(self.process is None)
        ui.annotator.setEnabled(not busy)
        ui.threshold.setEnabled(not busy)
        for field in (
            ui.point_count,
            ui.order,
            ui.method,
            ui.latency,
            ui.smoothing,
            ui.penalty,
            ui.beta,
            ui.official_preset,
            ui.click_preset,
        ):
            field.setEnabled(not busy)
        for field in (ui.screen_width_cm, ui.screen_height_cm, ui.eye_distance_cm):
            field.setEnabled(not busy)
        ui.update_mode_controls(busy)
        ui.report.setEnabled(bool(self.validation and self.validation.get("points")) and not busy)
        ui.connect_button.setEnabled(self.process is None)
        ui.calibrate.setEnabled(self.ready and not busy)
        ui.validate.setEnabled(self.calibrated and not busy)
        unqualified = bool(self.validation and not self.validation["passed"])
        ui.record.setText("仍然记录（未达标）" if unqualified else "开始记录")
        blocker = self.recording_blocker()
        ui.record.setEnabled(blocker is None)
        ui.record.setToolTip(
            blocker
            or ("确认后记录；保留未达标结果。" if unqualified else "开始记录眼动与标注上下文。")
        )
        ui.pause.setEnabled(recording and self.closing_ns is None)
        ui.pause.setText("继续记录" if self.paused else "暂停记录")
        ui.stop.setEnabled(recording and self.closing_ns is None)
        ui.disconnect.setEnabled(self.process is not None)
        ui.replay.setEnabled(not recording and not self.phase and bool(self.window.frames))

    def connect_camera(self):
        ui = self.dialog
        if self.process is not None:
            return
        if not ui.consent.isChecked():
            self.set_state("请先同意摄像头采集与官方 SDK 联网授权。")
            return
        key = ui.project_key.text().strip()
        if not key:
            self.set_state("请填写自己的 GazeFollower2 Project Key（允许 127.0.0.1 域名）。")
            return
        if not ui.annotator.text().strip():
            self.set_state("请填写匿名标注者编号。")
            return
        self.monitor = ui.screen.currentData()
        geometry = self.monitor.geometry()
        self.screen_rect = [geometry.x(), geometry.y(), geometry.width(), geometry.height()]
        self.screen_signature = self.monitor_signature()
        self.last_sequence = self.last_sample_ns = None
        try:
            self.process = WebBackend(self, key, {"participant": ui.annotator.text().strip()})
        except (ImportError, OSError, RuntimeError) as error:
            self.fail("无法启动 GazeFollower2：" + str(error))
            return
        self.set_state("正在加载 GazeFollower2 并连接摄像头…")
        self.timeout.setInterval(120000)
        self.timeout.start()
        self.timer.start()

    def check_bundled_installation(self):
        return installation_check(probe_browser=True)

    def send(self, command, **fields):
        if self.process is not None:
            self.process.send(command, **fields)

    def message(self, message):
        kind = message["type"]
        if kind == "ready":
            if message.get("backend") != "GazeFollower2":
                raise ValueError("不支持的眼动后端；本版本只使用 GazeFollower2。")
            self.backend = message
            self.ready = True
            self.timeout.stop()
            self.set_state("GazeFollower2 已连接 · 请开始校准")
        elif kind == "error":
            self.fail(message["message"])
        elif kind == "cancelled":
            self.disconnect_camera()
        elif kind == "calibrated" and self.phase == "calibration":
            self.phase = None
            if self.target_dialog:
                self.target_dialog.accept()
            self.target_dialog = None
            self.calibrated = bool(message["ok"])
            self.backend["calibration"] = message
            if self.dialog:
                self.dialog.metrics.setText(
                    f"GazeFollower2 · λ={message.get('penalty_applied', '?')} · 请进行独立验证"
                )
            self.set_state(
                "官方校准完成 · 请进行独立验证"
                if self.calibrated
                else "官方校准失败 · 请重新开始校准"
            )
        elif kind == "sample":
            self.sample(message)
        elif kind == "calibration_progress" and self.phase == "calibration":
            index, count = message.get("point_index", 0), message.get("point_count", 13)
            progress = message.get("progress_percent", 0)
            self.set_state(
                f"SDK 平滑追随 · {progress:.0f}%"
                if message.get("mode") == "lissajous"
                else f"SDK 校准 {index + 1}/{count} · 本点 {progress:.0f}%"
            )
        elif kind == "diagnostics":
            self.backend["diagnostics"] = {k: v for k, v in message.items() if k != "type"}
            for key in ("camera_width", "camera_height", "camera_fps"):
                if isinstance(message.get(key), (int, float)) and message[key] > 0:
                    self.backend[key] = message[key]
            self.log_event("tracking_diagnostics", **self.backend["diagnostics"])
            if not message.get("face_detected"):
                self.last_tracking_valid = False
            if self.dialog:
                details = ["✓ 检测到人脸" if message.get("face_detected") else "未检测到人脸"]
                camera_fps = self.backend.get("camera_fps")
                if camera_fps:
                    details.append(f"相机设定 {camera_fps:g} FPS")
                fps, latency = message.get("inference_fps"), message.get("inference_ms")
                if isinstance(fps, (int, float)):
                    details.append(f"推理 {fps:.1f} Hz")
                if isinstance(latency, (int, float)):
                    details.append(f"计算 {latency:.0f} ms")
                provider = message.get("execution_provider", "unknown")
                if provider.startswith("webgpu"):
                    details.append("WebGPU")
                elif provider.startswith("wasm"):
                    details.append(
                        "CPU · 3线程"
                        if "3threads" in provider
                        else "CPU · 1线程"
                        if "1thread" in provider
                        else "CPU"
                    )
                if fps is not None and 0 < fps < 10:
                    details.append(
                        "⚠ 动态追随精度需验证"
                        if self.dialog.point_count.currentData() == "lissajous"
                        else "⚠ 自动校准较慢，可切换点击采样"
                    )
                self.dialog.camera_metrics.setText(" · ".join(details))

    def monitor_signature(self):
        if self.monitor is None:
            return None
        try:
            r = self.monitor.geometry()
        except RuntimeError:
            return None
        return [
            self.monitor.name(),
            r.x(),
            r.y(),
            r.width(),
            r.height(),
            self.monitor.devicePixelRatio(),
        ]

    def start_targets(self, mode):
        if not self.ready or self.session or self.phase:
            return
        try:
            self.dialog.physical_geometry()
        except ValueError as error:
            self.set_state(str(error))
            return
        if self.window.screen() != self.monitor:
            self.set_state("请将标注窗口移到所选显示器后重试。")
            return
        self.window.pause_playback_for_edit()
        self.validation = None
        self.dialog.metrics.clear()
        self.phase = mode
        self.validation_ending = self.validation_deadline = None
        self.validation_samples, self.validation_windows = [], []
        if mode == "calibration":
            self.calibrated = False
            if self.process is None:
                self.phase = None
                self.set_state("请先连接 GazeFollower2。")
                return
            self.process.show()
            self.send("begin_calibration", settings=self.dialog.calibration_settings())
            self.set_state("GazeFollower2 官方校准进行中…")
            return
        elif not self.calibrated:
            self.phase = None
            return
        self.target_dialog = TargetDialog(
            self.monitor,
            "validation",
            self.window,
            points=[
                (
                    0.12 + 0.76 * random.SystemRandom().random(),
                    0.12 + 0.76 * random.SystemRandom().random(),
                )
                for _ in range(13)
            ],
        )
        self.target_dialog.pointPresented.connect(self.target_presented)
        self.target_dialog.pointClosed.connect(self.target_closed)
        self.target_dialog.completed.connect(self.targets_completed)
        self.target_dialog.rejected.connect(self.targets_cancelled)
        self.target_dialog.showFullScreen()
        self.set_state(
            f"正在 {self.dialog.point_count.currentData()} 点校准…"
            if mode == "calibration"
            else "正在独立 13 点验证…"
        )

    def target_presented(self, target):
        self.validation_windows = [
            t for t in self.validation_windows if t["index"] != target["index"]
        ]
        self.validation_samples = [
            s for s in self.validation_samples if s["point"] != target["index"]
        ]
        self.validation_windows.append(target)

    def target_closed(self, closing):
        for target in self.validation_windows:
            if target.get("target_id") == closing["target_id"]:
                target["until_ns"] = min(target["until_ns"], closing["until_ns"])

    def targets_completed(self):
        self.validation_ending = max(t["until_ns"] for t in self.validation_windows)
        self.validation_deadline = time.perf_counter_ns() + 2_000_000_000
        self.set_state("正在接收验证尾部样本…")

    def targets_cancelled(self):
        if self.phase == "calibration":
            self.disconnect_camera()
            return
        self.phase = None
        self.validation_ending = self.validation_deadline = None
        self.set_state("已取消；需完成校准和验证后记录。")

    def finish_validation(self):
        if self.phase != "validation":
            return
        self.validation = validation_result(
            self.validation_samples,
            self.screen_rect[2:],
            self.dialog.threshold.value(),
            targets={t["index"]: t["xy"] for t in self.validation_windows},
            physical_geometry=self.dialog.physical_geometry(),
        )
        self.validation["tail_complete"] = bool(
            self.last_capture_ns
            and self.validation_ending
            and self.last_capture_ns >= self.validation_ending
        )
        self.validation["calibration"] = self.backend.get("calibration", {})
        physical = self.validation["physical_geometry"]
        windows = {target["index"]: target for target in self.validation_windows}
        for point in self.validation["points"]:
            target = windows[point["index"]]
            point["sampling_ms"] = (target["until_ns"] - target["from_ns"]) / 1_000_000
            if physical:
                point["d3"] = d3_metrics(
                    [s for s in self.validation_samples if s["point"] == point["index"]],
                    point["target"],
                    physical,
                    self.screen_rect[2:],
                )
        self.validation["d3_summary"] = d3_summary(self.validation["points"])
        self.validation["protocol"] = dict(
            target_count=len(self.validation_windows),
            settling_ms=VALIDATION_SETTLING_MS,
            sampling_min_ms=VALIDATION_MIN_SAMPLING_MS,
            sampling_max_ms=VALIDATION_MAX_SAMPLING_MS,
            minimum_valid_samples=VALIDATION_MIN_SAMPLES,
            transition_ms=VALIDATION_TRANSITION_MS,
            timing="bounded-duration-valid-sample-count",
        )
        self.validation["camera_resolution"] = [
            self.backend.get("camera_width"),
            self.backend.get("camera_height"),
        ]
        self.phase = None
        self.validation_ending = self.validation_deadline = None
        result = self.validation
        med, p95 = result["median_error_percent"], result["p95_error_percent"]
        self.dialog.metrics.setText(
            f"独立验证 · 有效率 {result['valid_ratio']:.0%} · "
            + (
                f"中位误差 {med:.2f}% · P95 {p95:.2f}%（屏幕对角线）"
                if med is not None
                else "无有效样本"
            )
        )
        if result["median_error_degrees"] is not None:
            self.dialog.metrics.setText(
                self.dialog.metrics.text()
                + f"\n视角（近似）· 中位 {result['median_error_degrees']:.2f}° · "
                f"P95 {result['p95_error_degrees']:.2f}° · 中位 {result['median_error_mm']:.1f} mm"
            )
        d3 = result["d3_summary"]
        if d3:
            self.dialog.metrics.setText(
                f"D3 · ACC {d3['mean_accuracy_degrees']:.2f}° · "
                f"RMS {d3['mean_rms_degrees']:.2f}° · {d3['grade']}\n" + self.dialog.metrics.text()
            )
        reasons = []
        missing = [
            str(point["index"] + 1)
            for point in result["points"]
            if point["valid_count"] < VALIDATION_MIN_SAMPLES
        ]
        if missing:
            reasons.append("点位 " + ",".join(missing) + f" 有效样本少于{VALIDATION_MIN_SAMPLES}")
        if result["valid_ratio"] < 0.7:
            reasons.append(f"有效率 {result['valid_ratio']:.0%} <70%")
        if med is not None and med > result["max_error_percent"]:
            reasons.append(f"中位 {med:.2f}% >{result['max_error_percent']:.1f}%")
        if p95 is not None and p95 > 2 * result["max_error_percent"]:
            reasons.append(f"P95 {p95:.2f}% >{2 * result['max_error_percent']:.1f}%")
        result["failure_reasons"] = reasons
        self.set_state(
            "SDK 校准已完成 · 全样本质检通过 · 可以记录"
            if result["passed"]
            else "SDK 校准已完成 · 验证未达标，可确认后记录 · " + "；".join(reasons)
        )

    def show_validation_report(self):
        if self.validation and self.validation.get("points"):
            self.validation_report = ValidationReportDialog(
                self.validation, self.screen_rect[2:], self.dialog
            )
            self.validation_report.show()

    def sample(self, sample):
        timestamp, sequence = sample["capture_ns"], sample["sequence"]
        if not isinstance(timestamp, int) or timestamp <= 0 or not isinstance(sequence, int):
            raise ValueError("无效的眼动采样时间或序号。")
        if self.last_sequence is not None and sequence <= self.last_sequence:
            raise ValueError("眼动样本重复或乱序。")
        if self.session and self.last_sequence is not None and sequence != self.last_sequence + 1:
            self.log_event("sample_gap", previous=self.last_sequence, current=sequence)
        self.last_sequence, self.last_sample_ns = sequence, time.perf_counter_ns()
        self.last_capture_ns = timestamp
        self.last_tracking_valid = bool(sample.get("valid"))
        issues = sample.get("quality_issues", [])
        self.last_quality_issues = issues
        if self.target_dialog and self.phase:
            self.target_dialog.sample_quality(issues)
        now = time.perf_counter_ns()
        if self.dialog and now - self.last_quality_ui_ns >= 200_000_000:
            self.last_quality_ui_ns = now
            summary = "；".join(QUALITY_LABELS.get(issue, issue) for issue in issues[:2])
            width, height = self.backend.get("camera_width"), self.backend.get("camera_height")
            resolution = f"{width:g}×{height:g} · " if width and height else ""
            self.dialog.quality.setText(
                resolution + ("⚠ " + summary if summary else "✓ 采样质量正常")
            )
        if self.phase == "validation":
            target = next(
                (
                    t
                    for t in reversed(self.validation_windows)
                    if t["from_ns"] <= timestamp < t["until_ns"]
                ),
                None,
            )
            if target:
                self.validation_samples.append(dict(sample, point=target["index"]))
                if self.target_dialog:
                    accepted = sum(
                        s["point"] == target["index"]
                        and bool(s.get("valid"))
                        and xy(s.get("screen_norm_xy")) is not None
                        for s in self.validation_samples
                    )
                    self.target_dialog.sample_progress(target.get("target_id"), accepted)
            if self.validation_ending and timestamp >= self.validation_ending:
                self.finish_validation()
        if self.session:
            if any(
                start <= timestamp and (end is None or timestamp < end)
                for start, end in self.record_windows
            ):
                record = project_sample(sample, self.history.at(timestamp), self.screen_rect)
                self.session.append("samples", record)
            if self.closing_ns and timestamp >= self.closing_ns:
                self.finish_session("stopped", tail_complete=True)

    def context(self):
        w = self.window
        fields = (
            w.pending_start.get("_completion", {}) if w.pending_start else w.inline_editor.fields()
        )
        return dict(
            fields,
            selected_subject=f"pig:{w.selected_track_id}" if w.selected_track_id else None,
            active_event_id=w.active_event_id or None,
            attempt_id=self.attempt,
            playing=w.play_timer.isActive(),
            playback_speed=w.playback_speed,
        )

    def presented(self, geometry):
        if not self.session or geometry is None:
            return
        self.geometry_pending = False
        w = self.window
        origin = w.canvas.mapToGlobal(QPoint())
        size = w.frame_image_size(w.frame_index)
        view = {
            "frame": w.frame_index + 1,
            "frame_name": w.frames[w.frame_index].name,
            "canvas_rect": [origin.x(), origin.y(), w.canvas.width(), w.canvas.height()],
            "image_rect": [geometry.x, geometry.y, geometry.width, geometry.height],
            "image_size": [size.width(), size.height()],
            "visible": self.canvas_visible(),
            "context": self.context(),
        }
        try:
            self.add_view(view)
        except (OSError, ValueError) as exc:
            self.fail(str(exc))

    def add_view(self, view):
        record = self.history.add(view)
        if record:
            self.session.append("events", dict(record, type="display"))

    def context_changed(self, *, invalidate_geometry=False):
        if invalidate_geometry:
            self.geometry_pending = True
        if self.session and self.history.views:
            view = {k: v for k, v in self.history.views[-1].items() if k not in {"view_id", "t_ns"}}
            view.update(
                context=self.context(),
                visible=self.canvas_visible(),
            )
            try:
                self.add_view(view)
            except (OSError, ValueError) as exc:
                self.fail(str(exc))
        if invalidate_geometry:
            self.window.canvas.update()

    def canvas_visible(self):
        return bool(
            not self.geometry_pending
            and self.window.isActiveWindow()
            and not self.window.isMinimized()
            and self.window.canvas.isVisible()
            and QApplication.activeModalWidget() is None
            and QApplication.activePopupWidget() is None
            and not (self.dialog and self.dialog.isVisible())
        )

    def log_event(self, kind, **fields):
        if self.session:
            try:
                self.session.append(
                    "events",
                    dict(type=kind, t_ns=time.perf_counter_ns(), context=self.context(), **fields),
                )
            except (OSError, ValueError) as exc:
                self.fail(str(exc))

    def revision(self):
        if self.session:
            document = self.window.annotation_document
            signature = digest(document)
            if signature != self.last_revision:
                self.log_event(
                    "annotation_revision",
                    sha256=signature,
                    previous_sha256=self.last_revision,
                    document=document,
                )
                self.last_revision = signature

    def recording_blocker(self):
        if self.session or self.phase:
            return "请先完成当前校准、验证或记录。"
        if not self.ready or not self.calibrated:
            return "请先连接摄像头并完成 SDK 校准。"
        if not self.validation:
            return "请先完成独立验证。"
        if not self.dialog or not self.dialog.consent.isChecked():
            return "请先同意本机眼动采集。"
        w = self.window
        if (
            not w.frames
            or w.screen() != self.monitor
            or self.monitor_signature() != self.screen_signature
        ):
            return "请在已校准的显示器打开片段；显示设置变化后须重新连接并校准。"
        if not self.dialog.annotator.text().strip():
            return "请填写匿名标注者编号。"
        if not self.last_sample_ns or time.perf_counter_ns() - self.last_sample_ns > 3_000_000_000:
            return "摄像头没有实时样本，请重新连接。"
        return None

    def start_recording(self):
        blocker = self.recording_blocker()
        if blocker:
            self.set_state(blocker)
            return
        validation = self.validation
        unqualified = not validation["passed"]
        if unqualified:
            if not self.dialog.confirm_unqualified_recording(validation):
                self.set_state("已取消记录 · 可重新验证或确认后记录。")
                return
            # A modal confirmation runs the Qt event loop. Recheck consent,
            # calibration, display geometry and live samples after it closes.
            blocker = self.recording_blocker()
            if blocker:
                self.set_state(blocker)
                return
            if self.validation is not validation:
                self.set_state("验证结果已变化，请重新确认后记录。")
                return
        w = self.window
        now = time.perf_counter_ns()
        override = (
            dict(
                confirmed=True,
                confirmed_ns=now,
                failure_reasons=list(validation.get("failure_reasons", [])),
            )
            if unqualified
            else None
        )
        metadata = dict(
            app_version=__version__,
            frames_directory=w.frame_dir.name,
            frame_names_sha256=digest([p.name for p in w.frames]),
            frame_count=len(w.frames),
            fps=w.fps(),
            timestamp_source=self.backend.get(
                "timestamp_source", "sdk_inference_started_perf_clock"
            ),
            annotator=self.dialog.annotator.text().strip(),
            backend=self.backend,
            screen=self.screen_signature,
            physical_geometry=self.dialog.physical_geometry(),
            screen_rect_logical=self.screen_rect,
            validation=validation,
            validation_override=override,
            start_ns=now,
            annotation_file=w.paths()["annotations"].name,
        )
        try:
            self.session = GazeSession(w.frame_dir, metadata)
        except OSError as exc:
            self.set_state("无法创建记录：" + str(exc))
            return
        self.history = DisplayHistory()
        self.paused, self.closing_ns, self.last_revision = False, None, None
        self.record_windows = [[now, None]]
        self.dialog.hide()
        if override:
            self.log_event("validation_override_confirmed", **override)
        self.log_event("record_start")
        self.revision()
        if self.session is None:
            return
        self.set_state("记录中")
        w.activateWindow()
        w.canvas.setFocus()
        w.canvas.update()

    def toggle_pause(self):
        if not self.session or self.closing_ns:
            return
        self.paused = not self.paused
        if self.paused:
            self.record_windows[-1][1] = time.perf_counter_ns()
        else:
            self.record_windows.append([time.perf_counter_ns(), None])
        self.log_event("record_pause" if self.paused else "record_resume")
        self.set_state("已暂停记录" if self.paused else "记录中")

    def stop_recording(self, *, reason="stopped"):
        if not self.session or self.closing_ns:
            return
        self.closing_ns = time.perf_counter_ns()
        if self.record_windows[-1][1] is None:
            self.record_windows[-1][1] = self.closing_ns
        self.log_event("record_stop", reason=reason)
        self.set_state("正在结束记录…")
        session_id, closing_ns = self.session.session_id, self.closing_ns
        QTimer.singleShot(3000, lambda: self.finish_stop_timeout(session_id, closing_ns))

    def finish_stop_timeout(self, session_id, closing_ns):
        if self.session and self.session.session_id == session_id and self.closing_ns == closing_ns:
            self.finish_session("tail_timeout", tail_complete=False)

    def finish_session(self, reason, *, tail_complete=False):
        session, self.session = self.session, None
        if session is None:
            return
        if self.record_windows[-1][1] is None:
            self.record_windows[-1][1] = time.perf_counter_ns()
        session.metadata.update(record_windows=self.record_windows, tail_complete=tail_complete)
        try:
            session.finish(reason)
            if session.error:
                raise OSError(session.error)
            self.set_state("记录已保存" + (" · 尾部同步未确认" if not tail_complete else ""))
            if self.dialog:
                self.dialog.metrics.setText(f"{session.samples} 个样本 · {session.path}")
        except OSError as exc:
            self.set_state("保存失败，请保留记录目录：" + str(exc))
        self.closing_ns = None

    def poll(self):
        if self.dialog and not self.session:
            self.dialog.record.setEnabled(self.recording_blocker() is None)
        if (
            self.phase == "validation"
            and self.validation_deadline
            and time.perf_counter_ns() >= self.validation_deadline
        ):
            self.finish_validation()
        if self.monitor and self.monitor_signature() != self.screen_signature:
            self.fail("显示器分辨率或缩放已变化，请重新连接并校准。")
            return
        if self.session and self.window.screen() != self.monitor:
            self.fail("标注窗口已移到其他显示器，请重新选择显示器并校准。")
            return
        if self.session:
            if self.session.error:
                self.fail(self.session.error)
                return
            self.context_changed()
            if self.session is None:
                return
            if not self.closing_ns:
                missing = (
                    self.last_sample_ns is None
                    or time.perf_counter_ns() - self.last_sample_ns > 3_000_000_000
                )
                self.set_state(
                    "追踪中断 · 无新样本"
                    if missing
                    else "已暂停记录"
                    if self.paused
                    else "记录中"
                    if self.last_tracking_valid
                    else "记录中 · "
                    + (
                        QUALITY_LABELS.get(self.last_quality_issues[0], "追踪丢失")
                        if self.last_quality_issues
                        else "追踪丢失"
                    )
                )

    def disconnect_camera(self):
        self.timeout.stop()
        self.timer.stop()
        self.finish_session("camera_disconnected")
        process, self.process = self.process, None
        if process is not None:
            process.close()
        if self.target_dialog is not None:
            self.target_dialog.reject()
            self.target_dialog = None
        self.ready = self.calibrated = False
        self.validation = self.phase = None
        self.validation_ending = self.validation_deadline = None
        if self.dialog:
            self.dialog.quality.setText("采样质量 · 未连接")
            self.dialog.camera_metrics.setText("GazeFollower2 · 未连接")
        self.last_quality_issues = []
        self.set_state("未连接")

    def fail(self, message):
        self.disconnect_camera()
        self.set_state("! " + message)
        self.window.set_status("眼动：" + message)

    def replay(self):
        if self.session or self.phase or not self.window.frames:
            return
        directory = self.window.frame_dir.with_name(self.window.frame_dir.name + "__gaze")
        path, _ = QFileDialog.getOpenFileName(
            self.dialog, "打开眼动会话 session.json", str(directory), "JSON (*.json)"
        )
        if path:
            self.replay_dialog = TraceReplayDialog(self.window, path)
            self.replay_dialog.show()


class GazeWorkbenchMixin:
    """Small hooks around successful operations, not a second annotation workflow."""

    def __init__(self, *args, **kwargs):
        self.gaze = None
        super().__init__(*args, **kwargs)
        self.gaze = GazeController(self)
        self.gaze_button.clicked.connect(self.open_gaze)

    def open_gaze(self):
        self.gaze.open()

    def update_annotation_context(self):
        super().update_annotation_context()
        if self.gaze:
            self.gaze.context_changed()

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.gaze:
            self.gaze.context_changed(invalidate_geometry=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.gaze:
            self.gaze.context_changed(invalidate_geometry=True)

    def changeEvent(self, event):
        super().changeEvent(event)
        if self.gaze and event.type() in (QEvent.ActivationChange, QEvent.WindowStateChange):
            self.gaze.context_changed()

    def gaze_event(self, name, **fields):
        if self.gaze:
            self.gaze.log_event(name, **fields)

    def write_all_events(self, events):
        super().write_all_events(events)
        if self.gaze:
            self.gaze.revision()

    def mark_start(self):
        result = super().mark_start()
        if result and self.gaze:
            self.gaze.attempt = uuid.uuid4().hex
            self.gaze_event("interval_start", frame=self.frame_index + 1)
        return result

    def mark_end(self):
        result = super().mark_end()
        if result and self.gaze:
            self.gaze_event("interval_saved", event_id=self.active_event_id)
            self.gaze.attempt = None
        return result

    def clear_pending(self):
        super().clear_pending()
        if self.gaze:
            self.gaze_event("interval_cancel")
            self.gaze.attempt = None

    def undo_annotation(self, redo=False):
        result = super().undo_annotation(redo)
        if result and self.gaze:
            self.gaze.revision()
            self.gaze_event("redo" if redo else "undo")
        return result

    def seek_seconds(self, seconds):
        super().seek_seconds(seconds)
        self.gaze_event("seek", requested_seconds=seconds)

    def toggle_playback(self):
        super().toggle_playback()
        self.gaze_event("playback", playing=self.play_timer.isActive())

    def set_playback_speed(self, rate):
        super().set_playback_speed(rate)
        self.gaze_event("playback_speed", rate=rate)

    def load_selected_dir(self):
        if self.gaze and self.gaze.session:
            self.gaze.stop_recording(reason="clip_change")
            self.set_status("正在结束眼动记录；完成后可切换片段。")
            return
        super().load_selected_dir()
        if self.gaze:
            self.gaze.update_controls()

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted() and self.gaze:
            self.gaze.disconnect_camera()
            if self.gaze.dialog:
                self.gaze.dialog.hide()
