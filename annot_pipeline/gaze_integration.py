"""Optional process/controller adapter; annotation persistence remains authoritative."""

from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QProcess, QProcessEnvironment, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog

from annot_pipeline import __version__
from annot_pipeline.gaze_data import (
    QUALITY_LABELS,
    DisplayHistory,
    GazeSession,
    digest,
    project_sample,
    validation_result,
)
from annot_pipeline.gaze_runtime import bundled_backend, source_python
from annot_pipeline.gaze_ui import (
    GazeSetupDialog,
    TargetDialog,
    TraceReplayDialog,
    ValidationReportDialog,
)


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
        self.worker_path = Path(__file__).with_name("gaze_worker.py")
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

    def default_python(self):
        settings = self.window._ui_settings
        return str(settings.value("gaze_python", source_python())) if settings else source_python()

    def bundled_program(self):
        return bundled_backend()

    def open(self):
        if self.dialog is None:
            self.dialog = GazeSetupDialog(self)
            self.dialog.consent.toggled.connect(self.consent_changed)
            self.dialog.threshold.valueChanged.connect(self.invalidate_validation)
            self.dialog.annotator.textEdited.connect(self.invalidate_calibration)
            self.dialog.point_count.currentIndexChanged.connect(self.invalidate_calibration)
            self.dialog.confirmation.currentIndexChanged.connect(self.invalidate_calibration)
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
        for field in (ui.python, ui.camera, ui.resolution, ui.screen):
            field.setEnabled(self.process is None)
        ui.annotator.setEnabled(not busy)
        ui.threshold.setEnabled(not busy)
        ui.point_count.setEnabled(not busy)
        ui.confirmation.setEnabled(not busy)
        for field in (ui.screen_width_cm, ui.screen_height_cm, ui.eye_distance_cm):
            field.setEnabled(not busy)
        ui.report.setEnabled(bool(self.validation and self.validation.get("points")) and not busy)
        ui.connect_button.setEnabled(self.process is None)
        ui.calibrate.setEnabled(self.ready and not busy)
        ui.validate.setEnabled(self.calibrated and not busy)
        ui.record.setEnabled(
            bool(
                self.ready
                and self.validation
                and self.validation["passed"]
                and not busy
                and self.window.frames
            )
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
            self.set_state("请先同意本机眼动采集。")
            return
        bundled = self.bundled_program()
        if getattr(sys, "frozen", False) and bundled is None:
            self.set_state("内置眼动组件缺失，请重新安装完整软件包。")
            return
        program = bundled or Path(ui.python.text().strip()).expanduser()
        if not program.is_file():
            self.set_state("请选择安装了 GazeFollower 的 Python 可执行文件。")
            return
        if program.stem.lower() == "pythonw":
            self.set_state("请选择 python.exe，而不是 pythonw.exe。")
            return
        self.monitor = ui.screen.currentData()
        geometry = self.monitor.geometry()
        self.screen_rect = [geometry.x(), geometry.y(), geometry.width(), geometry.height()]
        self.screen_signature = self.monitor_signature()
        self.buffer = self.diagnostics = b""
        self.last_sequence = self.last_sample_ns = None
        self.process = QProcess(self)
        self.process.setProcessEnvironment(self.process_environment(bool(bundled)))
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.readyReadStandardError.connect(self.read_diagnostics)
        self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(self.process_error)
        self.process.start(
            str(program),
            ([] if bundled else ["-u", str(self.worker_path)])
            + ["--camera", str(ui.camera.value()), "--resolution", ui.resolution.currentData()],
        )
        self.set_state("正在连接摄像头…")
        self.timeout.start()
        self.timer.start()
        if self.window._ui_settings and not bundled:
            self.window._ui_settings.setValue("gaze_python", str(program))

    def process_environment(self, bundled):
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("PYTHONUNBUFFERED", "1")
        environment.insert("PYTHONUTF8", "1")
        environment.insert("PYTHONDONTWRITEBYTECODE", "1")
        environment.insert("PYTHONNOUSERSITE", "1")
        environment.insert("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        environment.insert("SDL_VIDEODRIVER", "dummy")
        environment.insert("SDL_AUDIODRIVER", "dummy")
        environment.insert("MPLBACKEND", "Agg")
        environment.remove("PYTHONHOME")
        environment.remove("PYTHONPATH")
        if getattr(sys, "frozen", False):
            environment.remove("QT_QPA_PLATFORM_PLUGIN_PATH")
            if environment.contains("LD_LIBRARY_PATH_ORIG"):
                environment.insert("LD_LIBRARY_PATH", environment.value("LD_LIBRARY_PATH_ORIG"))
            else:
                environment.remove("LD_LIBRARY_PATH")
        if bundled:
            # Independent PyInstaller program: never reuse the parent bundle's
            # internal loader state or its Python/Qt native-library directory.
            environment.insert("PYINSTALLER_RESET_ENVIRONMENT", "1")
        return environment

    def check_bundled_installation(self):
        """Installer smoke check from the actual frozen parent; never opens camera."""
        program = self.bundled_program()
        if program is None:
            raise RuntimeError("内置眼动后端缺失。")
        process = QProcess(self)
        process.setProcessEnvironment(self.process_environment(True))
        process.start(str(program), ["--self-test"])
        if not process.waitForStarted(5000) or not process.waitForFinished(120000):
            process.kill()
            process.waitForFinished(3000)
            raise RuntimeError("内置眼动后端检查启动失败或超时。")
        output = bytes(process.readAllStandardOutput()).decode("utf-8")
        diagnostics = bytes(process.readAllStandardError()).decode("utf-8", errors="replace")
        if process.exitStatus() != QProcess.NormalExit or process.exitCode() != 0:
            raise RuntimeError("内置眼动后端检查失败：" + diagnostics[-1000:] + output[-1000:])
        result = json.loads(output)
        if (
            not result.get("ok")
            or not result.get("frozen")
            or result.get("camera_opened") is not False
            or result.get("protocol") != 4
            or result.get("clock") != "perf_counter_ns"
        ):
            raise RuntimeError("内置眼动后端检查结果无效。")
        return result

    def read_diagnostics(self):
        if self.process:
            self.diagnostics = (self.diagnostics + bytes(self.process.readAllStandardError()))[
                -16000:
            ]

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.fail("无法启动眼动后端；请检查软件包完整性和执行权限。")

    def process_finished(self, *_):
        if self.process is not None:
            self.fail(
                "眼动进程已退出。" + self.diagnostics.decode("utf-8", errors="replace")[-500:]
            )

    def send(self, command, **fields):
        if self.process and self.process.state() == QProcess.Running:
            self.process.write((json.dumps(dict(command=command, **fields)) + "\n").encode("utf-8"))

    def read_output(self):
        if not self.process:
            return
        self.buffer += bytes(self.process.readAllStandardOutput())
        if len(self.buffer) > 2 * 1024 * 1024:
            self.fail("眼动通信缓冲区异常。")
            return
        while b"\n" in self.buffer and self.process is not None:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                self.message(json.loads(line))
            except (ValueError, TypeError, KeyError, OSError) as exc:
                self.fail("眼动记录失败：" + str(exc))
                return

    def message(self, message):
        kind = message["type"]
        if kind == "ready":
            if message.get("protocol") != 4 or message.get("clock") != "perf_counter_ns":
                raise ValueError("眼动协议或计时时钟不一致，请重新构建或安装完整眼动组件。")
            self.backend = message
            self.ready = True
            self.timeout.stop()
            if self.dialog:
                self.dialog.quality.setText(
                    f"实际画面 · {message.get('camera_width', '?'):g}×"
                    f"{message.get('camera_height', '?'):g} · 请保持正面光照和头部稳定"
                    if isinstance(message.get("camera_width"), (int, float))
                    else "采样质量 · 等待摄像头画面"
                )
            self.set_state("已连接 · 请开始校准")
        elif kind == "error":
            self.fail(message["message"])
        elif kind == "preview" and self.dialog and self.dialog.isVisible():
            pixmap = QPixmap()
            pixmap.loadFromData(base64.b64decode(message["jpeg"]))
            self.dialog.preview.setPixmap(pixmap)
        elif kind == "calibrated":
            self.phase = None
            self.send("preview", enabled=True)
            self.calibrated = bool(message["ok"])
            self.backend["calibration"] = message
            details = message.get("details", {})
            if self.dialog and details.get("mapping"):
                name = "原始坐标仿射" if details["mapping"] == "raw-affine" else "高维特征岭回归"
                self.dialog.metrics.setText(
                    f"校准选择 · {name} · 校准点留一误差 "
                    f"{details['cv_error_normalized'] * 100:.2f}%（非独立验证）"
                )
            self.set_state(
                "校准拟合完成 · 请进行独立验证"
                if self.calibrated
                else "校准拟合失败：请重采缺失点，保持头部稳定并注视不同目标。"
            )
        elif kind == "calibration_progress" and self.phase == "calibration" and self.target_dialog:
            self.target_dialog.sample_progress(message.get("target_id"), message["accepted"])
        elif kind == "sample":
            self.sample(message)
        elif kind == "diagnostics":
            values = {key: value for key, value in message.items() if key != "type"}
            self.backend["diagnostics"] = values
            if self.dialog:
                self.dialog.camera_metrics.setText(
                    f"读帧 {values['camera_read_hz']:.1f} Hz · "
                    f"推理 {values['inference_hz']:.1f} Hz · "
                    f"读取后耗时 {values['sample_age_ms']:.0f} ms"
                )
            self.log_event("camera_diagnostics", **values)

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
        self.send("preview", enabled=False)
        if mode == "calibration":
            self.calibrated = False
            self.send(
                "begin_calibration",
                point_count=self.dialog.point_count.currentData(),
                screen_size=self.screen_rect[2:],
            )
        elif not self.calibrated:
            self.phase = None
            return
        self.validation_samples, self.validation_windows = [], []
        self.target_dialog = TargetDialog(
            self.monitor,
            mode,
            self.window,
            manual=self.dialog.confirmation.currentData(),
            point_count=self.dialog.point_count.currentData(),
        )
        self.target_dialog.pointPresented.connect(self.target_presented)
        self.target_dialog.pointClosed.connect(self.target_closed)
        self.target_dialog.completed.connect(self.targets_completed)
        self.target_dialog.rejected.connect(self.targets_cancelled)
        self.target_dialog.showFullScreen()
        self.set_state(
            f"正在 {self.dialog.point_count.currentData()} 点校准…"
            if mode == "calibration"
            else "正在独立五点验证…"
        )

    def target_presented(self, target):
        if self.phase == "calibration":
            self.send("target", **target)
        else:
            self.validation_windows = [
                t for t in self.validation_windows if t["index"] != target["index"]
            ]
            self.validation_samples = [
                s for s in self.validation_samples if s["point"] != target["index"]
            ]
            self.validation_windows.append(target)

    def target_closed(self, closing):
        if self.phase == "calibration":
            self.send("target_end", **closing)
        else:
            for target in self.validation_windows:
                if target.get("target_id") == closing["target_id"]:
                    target["until_ns"] = min(target["until_ns"], closing["until_ns"])

    def targets_completed(self):
        if self.phase == "calibration":
            self.set_state("正在拟合校准模型…")
            self.send("fit")
        else:
            self.validation_ending = max(t["until_ns"] for t in self.validation_windows)
            self.validation_deadline = time.perf_counter_ns() + 2_000_000_000
            self.set_state("正在接收验证尾部样本…")

    def targets_cancelled(self):
        if self.phase == "calibration":
            self.send("abort_calibration")
        self.phase = None
        self.validation_ending = self.validation_deadline = None
        self.send("preview", enabled=True)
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
        self.validation["camera_resolution"] = [
            self.backend.get("camera_width"),
            self.backend.get("camera_height"),
        ]
        self.phase = None
        self.validation_ending = self.validation_deadline = None
        self.send("preview", enabled=True)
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
        self.set_state(
            "验证通过 · 可以记录"
            if result["passed"]
            else (
                f"验证未通过 · 中位需 ≤{result['max_error_percent']:.1f}%、"
                f"P95 ≤{2 * result['max_error_percent']:.1f}% · 查看验证点位"
            )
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
                        s["point"] == target["index"] and bool(s.get("valid"))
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

    def start_recording(self):
        if self.session or not self.ready or not self.validation or not self.validation["passed"]:
            return
        if not self.dialog or not self.dialog.consent.isChecked():
            self.set_state("请先同意本机眼动采集。")
            return
        w = self.window
        if (
            not w.frames
            or w.screen() != self.monitor
            or self.monitor_signature() != self.screen_signature
        ):
            self.set_state("请在已校准的显示器打开片段；显示设置变化后须重新连接并校准。")
            return
        if not self.dialog.annotator.text().strip():
            self.set_state("请填写匿名标注者编号。")
            return
        if not self.last_sample_ns or time.perf_counter_ns() - self.last_sample_ns > 3_000_000_000:
            self.set_state("摄像头没有实时样本，请重新连接。")
            return
        now = time.perf_counter_ns()
        metadata = dict(
            app_version=__version__,
            frames_directory=w.frame_dir.name,
            frame_names_sha256=digest([p.name for p in w.frames]),
            frame_count=len(w.frames),
            fps=w.fps(),
            annotator=self.dialog.annotator.text().strip(),
            backend=self.backend,
            screen=self.screen_signature,
            physical_geometry=self.dialog.physical_geometry(),
            screen_rect_logical=self.screen_rect,
            validation=self.validation,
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
        self.dialog.preview.setText("记录中 · 预览关闭")
        self.send("preview", enabled=False)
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
        self.send("preview", enabled=True)

    def poll(self):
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
            process.blockSignals(True)
            if process.state() != QProcess.NotRunning:
                process.write(b'{"command":"stop"}\n')
                process.closeWriteChannel()
                if not process.waitForFinished(1000):
                    process.kill()
                    process.waitForFinished(1000)
            process.deleteLater()
        if self.target_dialog is not None:
            self.target_dialog.reject()
            self.target_dialog = None
        self.ready = self.calibrated = False
        self.validation = self.phase = None
        self.validation_ending = self.validation_deadline = None
        if self.dialog:
            self.dialog.preview.setText("摄像头未启用")
            self.dialog.quality.setText("采样质量 · 未连接")
            self.dialog.camera_metrics.setText("读帧 / 推理速率 · 未连接")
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
