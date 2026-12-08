"""Opt-in setup, independent target validation, and offline gaze replay widgets."""

from __future__ import annotations

import sys
import time
from bisect import bisect_right

from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline.gaze_data import CALIBRATION_POINTS, VALIDATION_POINTS, digest, load_trace


class GazeSetupDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window)
        self.controller = controller
        self.setWindowTitle("眼动采集")
        self.resize(530, 620)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.python = QLineEdit(controller.default_python(), self)
        builtin = controller.bundled_program()
        frozen = getattr(sys, "frozen", False)
        self.runtime = QLabel(
            "内置眼动后端" if builtin else ("内置组件缺失" if frozen else "源码开发环境")
        )
        form.addRow("运行环境", self.runtime)
        # Installed users never need to choose Python or manage dependencies.
        if not builtin and not frozen:
            path_row = QHBoxLayout()
            path_row.addWidget(self.python)
            browse = QPushButton("选择")
            browse.clicked.connect(self.choose_python)
            path_row.addWidget(browse)
            form.addRow("开发环境 Python", path_row)
        else:
            self.python.hide()
        self.camera = QSpinBox()
        self.camera.setRange(0, 20)
        form.addRow("摄像头编号", self.camera)
        self.screen = QComboBox()
        for screen in controller.window.screen().virtualSiblings():
            self.screen.addItem(
                f"{screen.name()} · {screen.size().width()}×{screen.size().height()}", screen
            )
        self.screen.setCurrentIndex(self.screen.findData(controller.window.screen()))
        form.addRow("标注显示器", self.screen)
        self.annotator = QLineEdit()
        self.annotator.setPlaceholderText("匿名编号，如 A01")
        form.addRow("标注者", self.annotator)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.5, 10)
        self.threshold.setValue(3)
        self.threshold.setSuffix(" %")
        self.threshold.setToolTip("独立验证中位误差上限，占屏幕对角线的百分比；P95 不超过其两倍。")
        form.addRow("验证误差门限", self.threshold)
        layout.addLayout(form)
        self.consent = QCheckBox("同意本机眼动采集；不保存人脸视频")
        layout.addWidget(self.consent)
        notice = QLabel(
            '<a href="https://github.com/GanchengZhu/GazeFollower">GazeFollower</a>'
            " · CC BY-NC-SA 4.0 · 非商业用途，保留第三方授权。"
        )
        notice.setWordWrap(True)
        notice.setOpenExternalLinks(True)
        layout.addWidget(notice)
        self.preview = QLabel("摄像头未启用")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(160)
        layout.addWidget(self.preview, 1)
        self.status = QLabel("未连接")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.metrics = QLabel("")
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        buttons = QGridLayout()
        self.connect_button = QPushButton("连接摄像头")
        self.calibrate = QPushButton("九点校准")
        self.validate = QPushButton("独立五点验证")
        self.record = QPushButton("开始记录")
        self.pause = QPushButton("暂停记录")
        self.stop = QPushButton("结束记录")
        self.disconnect = QPushButton("断开摄像头")
        self.replay = QPushButton("回放记录")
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

    def choose_python(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择安装了 GazeFollower 的 Python")
        if path:
            self.python.setText(path)

    def done(self, result):
        self.controller.disconnect_camera()
        super().done(result)


class TargetDialog(QDialog):
    pointPresented = Signal(dict)
    completed = Signal()

    def __init__(self, screen, mode, parent=None):
        super().__init__(parent, Qt.Window)
        self.mode = mode
        self.points = CALIBRATION_POINTS if mode == "calibration" else VALIDATION_POINTS
        self.index = 0
        self.presented = False
        self.finished_normally = False
        self.setWindowModality(Qt.ApplicationModal)
        self.setWindowTitle("眼动校准" if mode == "calibration" else "独立验证")
        self.setGeometry(screen.geometry())
        self.winId()
        self.windowHandle().setScreen(screen)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.next_point)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#f4f6f8"))
        painter.setPen(QColor("#25334a"))
        painter.drawText(
            self.rect().adjusted(20, 15, -20, -15),
            Qt.AlignTop | Qt.AlignHCenter,
            f"{'校准' if self.mode == 'calibration' else '验证'} "
            f"{self.index + 1}/{len(self.points)}"
            " · 注视圆点 · Esc 取消",
        )
        x, y = self.points[self.index]
        painter.setPen(QPen(QColor("#1d4ed8"), 3))
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QPointF(x * self.width(), y * self.height()), 13, 13)
        painter.setBrush(QColor("#111827"))
        painter.drawEllipse(QPointF(x * self.width(), y * self.height()), 3, 3)
        painter.end()
        if not self.presented:
            self.presented = True
            now = time.perf_counter_ns()
            self.pointPresented.emit(
                {
                    "index": self.index,
                    "xy": [x, y],
                    "from_ns": now + 800_000_000,
                    "until_ns": now + 2_300_000_000,
                }
            )
            self.timer.start(2300)

    def next_point(self):
        if self.index + 1 == len(self.points):
            self.finished_normally = True
            self.completed.emit()
            self.accept()
            return
        self.index += 1
        self.presented = False
        self.update()

    def done(self, result):
        self.timer.stop()
        super().done(result)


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
