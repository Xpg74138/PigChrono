"""Opt-in setup, independent target validation, and offline gaze replay widgets."""

from __future__ import annotations

import math
import random
import time
import uuid
from bisect import bisect_right

from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline.gaze_data import (
    QUALITY_LABELS,
    VALIDATION_MAX_SAMPLING_MS,
    VALIDATION_MIN_SAMPLES,
    VALIDATION_MIN_SAMPLING_MS,
    VALIDATION_POINTS,
    VALIDATION_SETTLING_MS,
    VALIDATION_TRANSITION_MS,
    digest,
    load_trace,
)


class GazeSetupDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window)
        self.controller = controller
        self.setWindowTitle("眼动采集")
        self.resize(530, 620)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.addRow("眼动后端", QLabel("GazeFollower2 WebSDK 2.4.0"))
        self.project_key = QLineEdit()
        self.project_key.setEchoMode(QLineEdit.Password)
        self.project_key.setPlaceholderText("自己的 Project Key（不保存）")
        self.project_key.setToolTip("项目需允许 127.0.0.1 域名；官方授权可能消耗项目额度。")
        form.addRow("Project Key", self.project_key)
        self.screen = QComboBox()
        for screen in controller.window.screen().virtualSiblings():
            self.screen.addItem(
                f"{screen.name()} · {screen.size().width()}×{screen.size().height()}", screen
            )
        self.screen.setCurrentIndex(self.screen.findData(controller.window.screen()))
        form.addRow("标注显示器", self.screen)
        dimensions = QHBoxLayout()
        self.screen_width_cm = QDoubleSpinBox()
        self.screen_height_cm = QDoubleSpinBox()
        self.eye_distance_cm = QDoubleSpinBox()
        for field in (self.screen_width_cm, self.screen_height_cm, self.eye_distance_cm):
            field.setRange(0, 300)
            field.setDecimals(1)
            field.setSuffix(" cm")
            field.setSpecialValueText("未填写")
            field.setSingleStep(0.5)
        for name, field in (("宽", self.screen_width_cm), ("高", self.screen_height_cm)):
            dimensions.addWidget(QLabel(name))
            dimensions.addWidget(field, 1)
            field.setToolTip("实测屏幕可视区域，不含边框；单位厘米。与像素分辨率不同。")
        form.addRow("屏幕可视尺寸", dimensions)
        self.eye_distance_cm.setToolTip("眼睛到屏幕平面的距离，单位厘米；保持与校准时一致。")
        form.addRow("眼屏距离", self.eye_distance_cm)
        self.screen.currentIndexChanged.connect(self.clear_physical_geometry)
        self.annotator = QLineEdit()
        self.annotator.setPlaceholderText("匿名编号，如 A01")
        form.addRow("标注者", self.annotator)
        self.point_count = QComboBox()
        self.point_count.addItem("5 点（快速）", 5)
        self.point_count.addItem("9 点", 9)
        self.point_count.addItem("13 点（推荐）", 13)
        self.point_count.addItem("28 点（4×7网格）", 28)
        self.point_count.addItem("平滑校准（连续追随）", "lissajous")
        self.point_count.setCurrentIndex(self.point_count.findData(13))
        form.addRow("标定方式", self.point_count)
        self.pursuit_speed = QDoubleSpinBox()
        self.pursuit_speed.setRange(50, 800)
        self.pursuit_speed.setDecimals(0)
        self.pursuit_speed.setSingleStep(25)
        self.pursuit_speed.setValue(250)
        self.pursuit_speed.setSuffix(" px/s")
        self.pursuit_speed.setToolTip(
            "官方连续平滑追随速度，默认250 CSS px/s；只用眼睛追随，保持头部稳定。与一欧元滤波不同。"
        )
        form.addRow("追随速度", self.pursuit_speed)
        self.pursuit_label = form.labelForField(self.pursuit_speed)
        self.order, self.method, self.latency, self.smoothing = (QComboBox() for _ in range(4))
        self.order.addItem("随机顺序", "random")
        self.order.addItem("固定顺序", "sequential")
        self.method.addItem("自动：1.5 秒准备 + 45 帧采样", "auto")
        self.method.addItem("点击：24 帧采样（较快）", "click")
        self.method.setToolTip(
            "官方自动模式需采满 45 个特征帧，低帧率时耗时更久；点击模式由你确认注视位置。"
        )
        self.latency.addItem("78 ms（官方默认）", 78)
        self.latency.addItem("关闭", 0)
        self.smoothing.addItem("开启 · 一欧元滤波", True)
        self.smoothing.addItem("关闭", False)
        self.penalty, self.beta = QDoubleSpinBox(), QDoubleSpinBox()
        self.penalty.setRange(0.0001, 1000)
        self.penalty.setDecimals(4)
        self.penalty.setValue(30)
        self.beta.setRange(0.0001, 1)
        self.beta.setDecimals(4)
        self.beta.setValue(0.005)
        for title, field in (
            ("呈现顺序", self.order),
            ("交互采集方式", self.method),
            ("校准惩罚 λ", self.penalty),
            ("硬件时延补偿", self.latency),
            ("视线平滑", self.smoothing),
            ("滤波 β", self.beta),
        ):
            form.addRow(title, field)
        presets = QHBoxLayout()
        self.official_preset = QPushButton("恢复截图参数")
        self.click_preset = QPushButton("切换点击采样")
        self.official_preset.setToolTip(
            "13点、随机、自动、λ=30、78ms、一欧元β=0.005；不覆盖实测尺寸和密钥。"
        )
        self.click_preset.setToolTip(
            "仅切换官方点击模式：每点24帧，点击前回溯200ms，切点延迟100ms。"
        )
        self.official_preset.clicked.connect(self.restore_official_settings)
        self.click_preset.clicked.connect(
            lambda: self.method.setCurrentIndex(self.method.findData("click"))
        )
        presets.addWidget(self.official_preset)
        presets.addWidget(self.click_preset)
        form.addRow("标定预设", presets)
        self.screen_width_cm.setValue(34.5)
        self.screen_height_cm.setValue(19.4)
        self.eye_distance_cm.setValue(60)
        form.addRow("", QLabel("物理尺寸为示例预设，请改为实际屏幕尺寸和视距。"))
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.5, 10)
        self.threshold.setValue(3)
        self.threshold.setSuffix(" %")
        self.threshold.setToolTip("独立验证中位误差上限，占屏幕对角线的百分比；P95 不超过其两倍。")
        form.addRow("全样本质检门限", self.threshold)
        form.addRow("验证协议", QLabel("13随机点 · 稳定0.5秒 · 采样1.5～4秒，至少8个有效样本"))
        form_widget = QWidget()
        form_widget.setLayout(form)
        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setFrameShape(QFrame.NoFrame)
        settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        settings_scroll.setMinimumHeight(120)
        settings_scroll.setMaximumHeight(340)
        settings_scroll.setWidget(form_widget)
        layout.addWidget(settings_scroll, 2)
        self.consent = QCheckBox("同意摄像头采集与官方联网授权（可能消耗项目额度）")
        layout.addWidget(self.consent)
        notice = QLabel(
            '<a href="https://github.com/GanchengZhu/GazeFollower2">GazeFollower2</a>'
            " · 摄像头在本机处理，不保存人脸视频"
        )
        notice.setOpenExternalLinks(True)
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.quality = QLabel("采样质量 · 未连接")
        self.quality.setWordWrap(True)
        self.quality.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.quality)
        self.camera_metrics = QLabel("GazeFollower2 · 未连接")
        self.camera_metrics.setWordWrap(True)
        self.camera_metrics.setToolTip(
            "相机FPS为轨道配置，不保证实际送帧率；推理Hz为SDK统计。计算耗时不一定包含送帧等待和调度，不能简单取倒数换算。"
        )
        layout.addWidget(self.camera_metrics)
        self.status = QLabel("未连接")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.metrics = QLabel("")
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        buttons = QGridLayout()
        self.connect_button = QPushButton("连接摄像头")
        self.calibrate = QPushButton("开始校准")
        self.validate = QPushButton("独立验证（13点）")
        self.record = QPushButton("开始记录")
        self.pause = QPushButton("暂停记录")
        self.stop = QPushButton("结束记录")
        self.disconnect = QPushButton("断开摄像头")
        self.replay = QPushButton("回放记录")
        self.report = QPushButton("查看验证点位")
        for index, button in enumerate(
            (
                self.connect_button,
                self.calibrate,
                self.validate,
                self.record,
                self.pause,
                self.stop,
                self.disconnect,
                self.replay,
                self.report,
            )
        ):
            buttons.addWidget(button, index // 2, index % 2)
        layout.addLayout(buttons)
        self.record.setProperty("role", "commit")
        self.connect_button.clicked.connect(controller.connect_camera)
        self.calibrate.clicked.connect(lambda: controller.start_targets("calibration"))
        self.validate.clicked.connect(lambda: controller.start_targets("validation"))
        self.record.clicked.connect(controller.start_recording)
        self.pause.clicked.connect(controller.toggle_pause)
        self.stop.clicked.connect(controller.stop_recording)
        self.disconnect.clicked.connect(controller.disconnect_camera)
        self.replay.clicked.connect(controller.replay)
        self.report.clicked.connect(controller.show_validation_report)
        self.point_count.currentIndexChanged.connect(lambda: controller.update_controls())
        self.update_mode_controls()

    def calibration_settings(self):
        smooth = self.point_count.currentData() == "lissajous"
        settings = dict(
            mode="lissajous" if smooth else f"{self.point_count.currentData()}-point",
            order="random" if smooth else self.order.currentData(),
            method="click" if smooth else self.method.currentData(),
            penalty=self.penalty.value(),
            latency=self.latency.currentData(),
            smoothing=self.smoothing.currentData(),
            beta=self.beta.value(),
        )
        if smooth:
            settings["pursuit_speed"] = self.pursuit_speed.value()
        return settings

    def update_mode_controls(self, busy=False):
        smooth = self.point_count.currentData() == "lissajous"
        for field in (self.order, self.method, self.click_preset):
            field.setEnabled(not busy and not smooth)
        self.pursuit_label.setVisible(smooth)
        self.pursuit_speed.setVisible(smooth)
        self.pursuit_speed.setEnabled(not busy and smooth)

    def restore_official_settings(self):
        for field, value in (
            (self.point_count, 13),
            (self.order, "random"),
            (self.method, "auto"),
            (self.latency, 78),
            (self.smoothing, True),
        ):
            field.setCurrentIndex(field.findData(value))
        self.penalty.setValue(30)
        self.beta.setValue(0.005)
        self.pursuit_speed.setValue(250)

    def clear_physical_geometry(self):
        for field in (self.screen_width_cm, self.screen_height_cm, self.eye_distance_cm):
            field.setValue(0)

    def physical_geometry(self):
        values = [
            field.value()
            for field in (self.screen_width_cm, self.screen_height_cm, self.eye_distance_cm)
        ]
        if not any(values):
            return None
        if not all(value > 0 for value in values):
            raise ValueError("请完整填写屏幕宽、高和眼屏距离（cm），或全部留空。")
        return dict(width_cm=values[0], height_cm=values[1], distance_cm=values[2])

    def confirm_unqualified_recording(self, validation):
        box = QMessageBox(self)
        box.setWindowTitle("验证未达标")
        box.setIcon(QMessageBox.Warning)
        box.setText("本次眼动验证未达标，仍要开始记录吗？")
        reasons = validation.get("failure_reasons") or ["请查看验证点位报告。"]
        box.setInformativeText("\n".join(reasons) + "\n\n未达标结果和本次确认将保存在会话中。")
        proceed = box.addButton("仍然记录", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is proceed

    def done(self, result):
        self.controller.disconnect_camera()
        super().done(result)


class TargetDialog(QDialog):
    pointPresented = Signal(dict)
    pointClosed = Signal(dict)
    completed = Signal()

    def __init__(self, screen, mode, parent=None, *, points=None):
        super().__init__(parent, Qt.Window)
        if mode != "validation":
            raise ValueError("校准必须使用官方 SDK 点位与采样状态。")
        self.mode = mode
        self.points = points if points is not None else VALIDATION_POINTS
        self.screen_geometry = screen.geometry()
        self.order = list(range(len(self.points)))
        random.SystemRandom().shuffle(self.order)
        self.index = 0
        self.presented = False
        self.finished_normally = False
        self.setWindowModality(Qt.ApplicationModal)
        self.setWindowTitle("独立验证")
        self.setGeometry(screen.geometry())
        self.winId()
        self.windowHandle().setScreen(screen)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        self.stage = "settling"
        self.painted_ns = 0
        self.current_target = None
        self.accepted = 0
        self.minimum_duration_ns = VALIDATION_MIN_SAMPLING_MS * 1_000_000
        self.maximum_duration_ns = VALIDATION_MAX_SAMPLING_MS * 1_000_000
        self.settling_duration_ns = VALIDATION_SETTLING_MS * 1_000_000
        self.transition_until_ns = 0
        self.quality_hint = ""

    def center(self):
        x, y = self.points[self.order[self.index]]
        return QPointF(x * self.width(), y * self.height())

    def sample_progress(self, target_id, accepted):
        if self.current_target and self.current_target["target_id"] == target_id:
            self.accepted = accepted
            self.update()

    def sample_quality(self, issues):
        hint = "；".join(QUALITY_LABELS.get(issue, issue) for issue in issues[:2])
        if self.quality_hint != hint:
            self.quality_hint = hint
            self.update()

    def begin_sampling(self):
        if self.stage != "ready":
            return
        self.stage = "sampling"
        now = time.perf_counter_ns()
        # Coordinates describe the painted point in the monitor's Qt logical
        # geometry, not an assumed fullscreen widget size or physical DPR.
        position = self.mapToGlobal(self.center().toPoint())
        screen = self.screen_geometry
        self.current_target = dict(
            index=self.order[self.index],
            target_id=uuid.uuid4().hex,
            xy=[
                (position.x() - screen.x()) / screen.width(),
                (position.y() - screen.y()) / screen.height(),
            ],
            from_ns=now,
            until_ns=now + self.maximum_duration_ns,
        )
        self.accepted = 0
        self.pointPresented.emit(dict(self.current_target))
        self.update()

    def close_point(self):
        if self.current_target:
            self.pointClosed.emit(
                dict(target_id=self.current_target["target_id"], until_ns=time.perf_counter_ns())
            )
            self.current_target = None

    def tick(self):
        if not self.presented:
            return
        now = time.perf_counter_ns()
        if self.stage == "settling" and now - self.painted_ns >= self.settling_duration_ns:
            self.stage = "ready"
            self.begin_sampling()
        elif self.stage == "sampling":
            minimum_elapsed = now - self.current_target["from_ns"] >= self.minimum_duration_ns
            enough_samples = self.accepted >= VALIDATION_MIN_SAMPLES
            if now >= self.current_target["until_ns"] or (minimum_elapsed and enough_samples):
                self.close_point()
                self.stage = "transition"
                self.transition_until_ns = now + VALIDATION_TRANSITION_MS * 1_000_000
        elif self.stage == "transition" and now >= self.transition_until_ns:
            self.next_point()
        self.update()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.begin_sampling()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if (
            event.button() == Qt.LeftButton
            and math.hypot(
                event.position().x() - self.center().x(), event.position().y() - self.center().y()
            )
            <= 50
        ):
            self.begin_sampling()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#f4f6f8"))
        painter.setPen(QColor("#25334a"))
        hint = {
            "settling": "先稳定注视圆点",
            "ready": "自动采样",
            "sampling": (
                f"有效样本 {self.accepted}/{VALIDATION_MIN_SAMPLES} · "
                f"最长{VALIDATION_MAX_SAMPLING_MS / 1000:g}秒 · 保持头部不动"
            ),
            "transition": f"已采集 {self.accepted} 个有效样本 · 即将换点",
        }[self.stage]
        painter.drawText(
            self.rect().adjusted(20, 15, -20, -15),
            Qt.AlignTop | Qt.AlignHCenter,
            f"验证 {self.index + 1}/{len(self.points)} · {hint} · Esc 取消",
        )
        if self.quality_hint:
            painter.setPen(QColor("#9a3412"))
            painter.drawText(
                self.rect().adjusted(20, 45, -20, -15),
                Qt.AlignTop | Qt.AlignHCenter,
                "⚠ " + self.quality_hint,
            )
        painter.setPen(QPen(QColor("#1d4ed8"), 3))
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(self.center(), 16, 16)
        painter.setBrush(QColor("#111827"))
        painter.drawEllipse(self.center(), 3, 3)
        painter.end()
        if not self.presented:
            self.presented = True
            self.painted_ns = time.perf_counter_ns()
            self.timer.start()

    def next_point(self):
        if self.index + 1 == len(self.points):
            self.finished_normally = True
            self.completed.emit()
            self.accept()
            return
        self.index += 1
        self.quality_hint = ""
        self.presented, self.stage, self.accepted = False, "settling", 0
        self.update()

    def done(self, result):
        self.timer.stop()
        self.close_point()
        super().done(result)


class ValidationMap(QWidget):
    def __init__(self, result, screen_size):
        super().__init__()
        self.result, self.screen_size = result, screen_size
        self.setMinimumSize(500, 270)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(30, 20, -30, -20)
        ratio = min(bounds.width() / self.screen_size[0], bounds.height() / self.screen_size[1])
        rect = QRectF(0, 0, self.screen_size[0] * ratio, self.screen_size[1] * ratio)
        rect.moveCenter(bounds.center())
        painter.fillRect(rect, QColor("#f1f5f9"))
        painter.setPen(QPen(QColor("#94a3b8"), 1))
        painter.drawRect(rect)
        for point in self.result["points"]:

            def position(value):
                return QPointF(
                    rect.x() + value[0] * rect.width(), rect.y() + value[1] * rect.height()
                )

            target = position(point["target"])
            if point["predicted"] is not None:
                predicted = position(point["predicted"])
                painter.setPen(QPen(QColor("#ea580c"), 2))
                painter.drawLine(target, predicted)
                painter.setBrush(QColor("#ea580c"))
                painter.drawEllipse(predicted, 5, 5)
            painter.setPen(QPen(QColor("#1d4ed8"), 2))
            painter.drawLine(target + QPointF(-6, 0), target + QPointF(6, 0))
            painter.drawLine(target + QPointF(0, -6), target + QPointF(0, 6))
            painter.drawText(target + QPointF(9, -7), str(point["index"] + 1))
        painter.end()


class ValidationReportDialog(QDialog):
    def __init__(self, result, screen_size, parent=None):
        super().__init__(parent)
        self.setWindowTitle("独立验证 · 点位与偏差")
        physical = result.get("physical_geometry")
        self.resize(900 if physical else 700, 580)
        layout = QVBoxLayout(self)
        if physical:
            layout.addWidget(
                QLabel(
                    f"可视区域 {physical['width_cm']:g} × {physical['height_cm']:g} cm · "
                    f"眼屏距离 {physical['distance_cm']:g} cm · 视角为近似换算"
                )
            )
        layout.addWidget(QLabel("蓝色十字：目标 · 橙色圆点：预测中位位置 · 连线：偏移"))
        if result.get("calibration", {}).get("algorithm") == "GazeFollower2-MultivariateRidge":
            method = QLabel("GazeFollower2 官方校准 · 本表为独立验证")
            method.setWordWrap(True)
            layout.addWidget(method)
        summary = result.get("d3_summary")
        if summary:
            label = QLabel(
                f"D3 平均 ACC {summary['mean_accuracy_degrees']:.2f}° · "
                f"RMS {summary['mean_rms_degrees']:.2f}° · {summary['grade']}（仅 SDK 有效样本）"
            )
            label.setWordWrap(True)
            layout.addWidget(label)
        if result.get("failure_reasons"):
            label = QLabel("全样本质检未通过：" + "；".join(result["failure_reasons"]))
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addWidget(ValidationMap(result, screen_size), 1)
        headers = ["点位", "有效 / 总样本", "中位 %", "P95 %"]
        if physical:
            headers += ["中位 °", "P95 °", "中位 mm"]
        has_d3 = any(point.get("d3") for point in result["points"])
        if has_d3:
            headers += ["D3 ACC °", "D3 RMS °", "窗口样本"]
        headers.append("全样本质检")
        table = QTableWidget(len(result["points"]), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.verticalHeader().hide()
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        for row, point in enumerate(result["points"]):
            values = [
                str(point["index"] + 1),
                f"{point['valid_count']} / {point['total_count']}",
                *[
                    (f"{point[key]:.2f}%" if point[key] is not None else "—")
                    for key in ("median_error_percent", "p95_error_percent")
                ],
            ]
            if physical:
                values += [
                    (f"{point[key]:.2f}" if point.get(key) is not None else "—")
                    for key in ("median_error_degrees", "p95_error_degrees", "median_error_mm")
                ]
            if has_d3:
                d3 = point.get("d3") or {}
                values += [
                    f"{d3[key]:.2f}" if key in d3 else "—"
                    for key in ("accuracy_degrees", "rms_degrees")
                ]
                values.append(str(d3["window_samples"]) if "window_samples" in d3 else "—")
            values.append("✓ 达标" if point["passed"] else "! 未达标")
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
        table.setMinimumHeight(150)
        table.setMaximumHeight(330)
        layout.addWidget(table)
        rejected = result.get("quality_rejected_counts", {})
        if rejected:
            summary = QLabel(
                "质量拒绝（可多项）· "
                + "；".join(
                    f"{QUALITY_LABELS.get(key, key)} {count}"
                    for key, count in sorted(rejected.items(), key=lambda item: -item[1])[:4]
                )
            )
            summary.setWordWrap(True)
            layout.addWidget(summary)
        note = QLabel(
            "中位/P95 使用全部有效样本；D3 选最佳25样本窗口，不足25时用现有样本，不参与质检门限。"
            "验证点不训练模型。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)


class TraceSignals(QObject):
    finished = Signal(object, str)


class TraceLoader(QRunnable):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.signals = TraceSignals()

    def run(self):
        try:
            self.signals.finished.emit(load_trace(self.path), "")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.signals.finished.emit(None, str(exc))


class TraceCanvas(QWidget):
    def __init__(self, frames):
        super().__init__()
        self.frames = frames
        self.points = []
        self.frame = None
        self.pixmap = QPixmap()
        self.setMinimumSize(500, 300)

    def set_points(self, frame, points):
        if frame != self.frame:
            self.frame = frame
            self.pixmap = QPixmap(str(self.frames[frame - 1]))
        self.points = points
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#dde2e8"))
        if self.pixmap.isNull():
            return
        scale = min(self.width() / self.pixmap.width(), self.height() / self.pixmap.height())
        width, height = self.pixmap.width() * scale, self.pixmap.height() * scale
        x, y = (self.width() - width) / 2, (self.height() - height) / 2
        painter.drawPixmap(QRectF(x, y, width, height), self.pixmap, QRectF(self.pixmap.rect()))
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#f97316"), 2))
        for index, point in enumerate(self.points):
            p = QPointF(x + point[0] * scale, y + point[1] * scale)
            if index:
                previous = self.points[index - 1]
                painter.drawLine(QPointF(x + previous[0] * scale, y + previous[1] * scale), p)
            painter.setBrush(QColor("#ffffff" if index + 1 < len(self.points) else "#f97316"))
            painter.drawEllipse(
                p,
                4 if index + 1 < len(self.points) else 8,
                4 if index + 1 < len(self.points) else 8,
            )


class TraceReplayDialog(QDialog):
    def __init__(self, window, path):
        super().__init__(window)
        self.setWindowTitle("眼动轨迹回放")
        self.resize(950, 650)
        self.frames = list(window.frames)
        self.directory = window.frame_dir.name
        self.label_name = window.label_name
        self.points = []
        self.times = []
        self.anchor = None
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.tick)
        layout = QVBoxLayout(self)
        self.status = QLabel("正在载入记录…")
        layout.addWidget(self.status)
        self.canvas = TraceCanvas(self.frames)
        layout.addWidget(self.canvas, 1)
        controls = QHBoxLayout()
        self.play = QPushButton("播放轨迹")
        self.play.setEnabled(False)
        self.play.clicked.connect(self.toggle_play)
        controls.addWidget(self.play)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self.seek)
        self.slider.sliderPressed.connect(self.timer.stop)
        controls.addWidget(self.slider, 1)
        layout.addLayout(controls)
        self.loader = TraceLoader(path)
        self.loader.signals.finished.connect(self.loaded)
        QThreadPool.globalInstance().start(self.loader)

    def loaded(self, result, error):
        if error:
            self.status.setText("载入失败：" + error)
            return
        metadata, points, truncated = result
        if metadata.get("frames_directory") != self.directory or metadata.get(
            "frame_names_sha256"
        ) != digest([p.name for p in self.frames]):
            self.status.setText("记录不属于当前帧目录，请先打开对应片段。")
            return
        self.points = [p for p in points if 1 <= p[1] <= len(self.frames)]
        if not self.points:
            self.status.setText("记录中没有可投影到图像的有效样本。")
            return
        self.times = [p[0] for p in self.points]
        self.slider.setRange(0, len(self.points) - 1)
        self.play.setEnabled(True)
        self.summary = f"{len(self.points)} 个图像内样本" + (
            " · 仅预览前 50 万点" if truncated else ""
        )
        self.seek(0)

    def seek(self, index):
        if not self.points:
            return
        timestamp, frame, _, context = self.points[index]
        first = max(0, bisect_right(self.times, timestamp - 1_000_000_000))
        trail = [p[2] for p in self.points[first : index + 1] if p[1] == frame]
        self.canvas.set_points(frame, trail)
        elapsed = (timestamp - self.times[0]) / 1e9
        subject = (context.get("selected_subject") or "未选择主体").replace("pig:", "猪 ")
        label = self.label_name(context.get("posture") or context.get("predicate") or "")
        self.status.setText(f"{self.summary} · #{frame} · {elapsed:.2f}s · {subject} · {label}")
        if not self.timer.isActive():
            self.play.setText("播放轨迹")

    def toggle_play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("播放轨迹")
            return
        if self.slider.value() == len(self.points) - 1:
            self.slider.setValue(0)
        self.anchor = (time.perf_counter_ns(), self.times[self.slider.value()])
        self.timer.start()
        self.play.setText("暂停")

    def tick(self):
        timestamp = self.anchor[1] + time.perf_counter_ns() - self.anchor[0]
        index = min(len(self.points) - 1, max(0, bisect_right(self.times, timestamp) - 1))
        self.slider.setValue(index)
        if index == len(self.points) - 1:
            self.timer.stop()
            self.play.setText("播放轨迹")

    def done(self, result):
        self.timer.stop()
        super().done(result)
