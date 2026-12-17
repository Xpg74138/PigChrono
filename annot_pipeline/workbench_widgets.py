"""Canvas-first Qt widgets. All coordinates remain in source-image pixels."""

from __future__ import annotations

import math
from html import escape

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QPointF,
    QRectF,
    QSignalBlocker,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline import annotations as data
from annot_pipeline import desktop
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline import relation_visualization as visual
from annot_pipeline.legacy_completion_ui import LegacyCompletionDialog
from annot_pipeline.timeline_model import build_subject_timeline, current_subject_summary
from annot_pipeline.workbench_theme import CATEGORY_COLORS, CATEGORY_TEXT, THEMES, annotation_style

LABEL_KEYS = [
    "lateral_lying",
    "sternal_lying",
    "dog_sitting",
    "standing",
    "drinking_from",
    "feeding_from",
    "attacking",
    "unknown",
    "sleeping",
]
DIMENSION_LABELS = {"posture": "姿态", "relation": "行为"}


class AnnotationModeSwitch(QFrame):
    requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("annotationModeSwitch")
        self.setFixedHeight(32)
        self.buttons = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        for dimension, name in DIMENSION_LABELS.items():
            button = QToolButton()
            button.setText(name)
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setFixedHeight(30)
            button.setToolTip(f"切换到{name}标注 · Ctrl+{('3' if dimension == 'posture' else '4')}")
            button.clicked.connect(lambda _checked=False, d=dimension: self.requested.emit(d))
            layout.addWidget(button)
            self.buttons[dimension] = button

    def set_dimension(self, dimension):
        for key, button in self.buttons.items():
            with QSignalBlocker(button):
                button.setChecked(key == dimension)
                button.setText(("✓ " if key == dimension else "") + DIMENSION_LABELS[key])


class FrameListModel(QAbstractListModel):
    def __init__(self, window):
        super().__init__(window)
        self.window = window

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.window.frames)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.window.frames):
            return None
        path = self.window.frames[index.row()]
        if role == Qt.DisplayRole:
            return f"{index.row() + 1:06d}  {path.stem[-24:]}"
        if role == Qt.ToolTipRole:
            return str(path)
        return None

    def reset(self):
        self.beginResetModel()
        self.endResetModel()


class SubjectThumbnail(QWidget):
    """A SEG-clipped reference crop, never a new bounding-box annotation."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(56, 56)
        self.pixmap = None
        self.instance_id = None
        self.parts = []
        self.source_size = None

    def set_subject(self, pixmap, obj, source_size=None):
        self.pixmap = pixmap
        self.source_size = source_size
        self.instance_id = obj.get("instance_id") if obj else None
        self.parts = (
            obj.get("polygons") or ([obj["polygon"]] if obj.get("polygon") else []) if obj else []
        )
        self.parts = [part for part in self.parts if len(part) >= 3]
        if source_size and pixmap is not None and (not pixmap.isNull()):
            self.parts = [
                [
                    [
                        p[0] * pixmap.width() / source_size.width(),
                        p[1] * pixmap.height() / source_size.height(),
                    ]
                    for p in part
                ]
                for part in self.parts
            ]
        self.setToolTip("当前主体的 SEG 缩略图" if self.parts else "本帧没有该主体的 SEG")
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        if self.parts and self.pixmap is not None and (not self.pixmap.isNull()):
            bounds = QPolygonF([QPointF(*p) for part in self.parts for p in part]).boundingRect()
            scale = min(48 / max(1, bounds.width()), 48 / max(1, bounds.height()))
            x = (56 - bounds.width() * scale) / 2 - bounds.x() * scale
            y = (56 - bounds.height() * scale) / 2 - bounds.y() * scale
            path = QPainterPath()
            path.setFillRule(Qt.WindingFill)
            for part in self.parts:
                path.addPolygon(
                    QPolygonF([QPointF(x + p[0] * scale, y + p[1] * scale) for p in part])
                )
                path.closeSubpath()
            painter.save()
            painter.setClipPath(path)
            painter.drawPixmap(
                QRectF(x, y, self.pixmap.width() * scale, self.pixmap.height() * scale),
                self.pixmap,
                QRectF(self.pixmap.rect()),
            )
            painter.restore()
            painter.setPen(QPen(QColor("#475569"), 1))
            painter.drawPath(path)
        else:
            painter.setPen(QColor("#536172"))
            painter.drawText(self.rect(), Qt.AlignCenter, "SEG\n不可见")
        painter.setPen(QPen(QColor("#6b7788"), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


class SubjectHeader(QFrame):
    """Persistent identity plus one non-blocking emphasis per real subject change."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("subjectContext")
        self.setFixedHeight(104)
        self.context_key = None
        self.track_id = ""
        self.normal_caption = "当前标注主体"
        self.emphasis_count = 0
        self.emphasis_timer = QTimer(self)
        self.emphasis_timer.setSingleShot(True)
        self.emphasis_timer.setInterval(900)
        self.emphasis_timer.timeout.connect(self.clear_emphasis)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 6, 6)
        layout.setSpacing(3)
        self.heading = QHBoxLayout()
        self.caption = QLabel(self.normal_caption)
        self.heading.addWidget(self.caption, 1)
        layout.addLayout(self.heading)
        identity = QHBoxLayout()
        identity.setSpacing(7)
        self.thumbnail = SubjectThumbnail()
        identity.addWidget(self.thumbnail)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.name = QLabel("未选主体")
        self.name.setObjectName("subjectIdentity")
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.detail = QLabel("点击画布中的猪只")
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        text.addWidget(self.name)
        text.addWidget(self.detail)
        identity.addLayout(text, 1)
        layout.addLayout(identity)

    def set_context(self, key, track_id, frame, visible, caption):
        changed = key != self.context_key
        self.context_key, self.track_id = (key, track_id)
        self.normal_caption = caption
        name = f"猪 {track_id}" if track_id else "未选主体"
        self.name.setText(
            self.name.fontMetrics().elidedText(name, Qt.ElideRight, self.name.width())
        )
        self.name.setToolTip(name)
        self.detail.setText(f"#{frame} · " + ("✓ 可见" if visible else "— 不可见"))
        if not track_id:
            self.detail.setText("点击画布中的猪只")
        self.setAccessibleName(f"{caption}：{name}，第 {frame} 帧")
        if not track_id:
            self.emphasis_timer.stop()
            self.clear_emphasis()
        if changed and track_id:
            self.emphasis_count += 1
            self.setProperty("recent", True)
            self.emphasis_timer.start()
            self.refresh_style()
        if self.emphasis_timer.isActive() and caption == "当前标注主体":
            self.caption.setText("✓ 已切换主体")
        else:
            self.caption.setText(caption)

    def clear_emphasis(self):
        self.setProperty("recent", False)
        self.caption.setText(self.normal_caption)
        self.refresh_style()

    def refresh_style(self):
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


class ContentHeightScrollArea(QScrollArea):
    """Use the editor's natural height and give surplus space to the row list."""

    def sizeHint(self):
        hint = super().sizeHint()
        content = self.widget()
        if content is not None:
            layout = content.layout()
            height = (
                layout.totalHeightForWidth(max(1, self.viewport().width()))
                if layout is not None and layout.hasHeightForWidth()
                else content.sizeHint().height()
            )
            hint.setHeight(max(self.minimumSizeHint().height(), height + 2 * self.frameWidth()))
        return hint

    def eventFilter(self, obj, event):
        if obj is self.widget() and event.type() in (QEvent.LayoutRequest, QEvent.FontChange):
            self.updateGeometry()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()


class InlineEditor(LegacyCompletionDialog):
    """Reuse the nullable editor's vocabulary; never show it as a modal dialog."""

    saveRequested = Signal()
    changed = Signal()
    resetRequested = Signal()
    dimensionRequested = Signal(str)
    scopeChanged = Signal()

    def __init__(self, parent, catalog_owner=None):
        self.catalog_owner = catalog_owner
        self.loading = True
        row = dict(behavior_type="", start_frame="1", end_frame="1", fps="25", _completion={})
        super().__init__(parent, row, [], 1)
        self.setWindowFlags(Qt.Widget)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        self.layout().setContentsMargins(8, 4, 8, 4)
        self.layout().setSpacing(6)
        self.hint = self.layout().itemAt(0).widget()
        self.hint.setObjectName("annotationEditingHint")
        self.hint.setText("点击猪只或标注开始")
        form = self.layout().itemAt(1).layout()
        self.compact_form = form
        self.mode_switch = AnnotationModeSwitch(self)
        self.mode_switch.requested.connect(self.dimensionRequested.emit)
        self.layout().insertWidget(0, self.mode_switch)
        self.mode_summary = QLabel()
        self.mode_summary.setObjectName("annotationModeSummary")
        self.mode_summary.setWordWrap(True)
        self.layout().insertWidget(1, self.mode_summary)
        for field, text in (
            (self.subject, "主体"),
            (self.dimension, "类型"),
            (self.label, "标签"),
            (self.target, "目标"),
            (self.state, "判断"),
            (self.scope, "范围"),
        ):
            form.labelForField(field).setText(text)
            field.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            field.setMinimumContentsLength(4)
            field.setMinimumWidth(0)
            field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            if field is not self.scope:
                field.currentIndexChanged.connect(self._changed)
        self.dimension.setItemText(1, "姿态")
        self.dimension.setItemText(2, "关系")
        self.label.setObjectName("activeAnnotationLabel")
        form.setRowVisible(self.dimension, False)
        self.start_frame = QSpinBox()
        self.end_frame = QSpinBox()
        self.range_fields = QWidget()
        range_layout = QHBoxLayout(self.range_fields)
        range_layout.setContentsMargins(0, 0, 0, 0)
        range_layout.setSpacing(3)
        for spin, kind in ((self.start_frame, "start"), (self.end_frame, "end")):
            spin.setRange(1, 1)
            spin.setMinimumWidth(0)
            spin.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            spin.setKeyboardTracking(False)
            spin.setAccessibleName("起始帧" if kind == "start" else "终止帧")
            spin.setToolTip(("起始帧" if kind == "start" else "终止帧") + "（含该帧）")
            if kind == "end":
                range_layout.addWidget(QLabel("–"))
            range_layout.addWidget(spin)
            spin.valueChanged.connect(lambda _value, k=kind: self.boundary_changed(k))
        form.addRow("起止帧", self.range_fields)
        self.range_summary = QLabel()
        self.range_summary.setWordWrap(True)
        self.layout().insertWidget(4, self.range_summary)
        self.scope.currentIndexChanged.connect(self.refresh_bounds)
        self.scope.currentIndexChanged.connect(
            lambda: self.scopeChanged.emit() if not self.loading else None
        )
        self.notes.setMaximumHeight(42)
        self.notes.setPlaceholderText("备注（可选）")
        self.notes.textChanged.connect(self._changed)
        self.error.setTextFormat(Qt.RichText)
        self.error.hide()
        self.error.linkActivated.connect(lambda _link: self.saveRequested.emit())
        buttons = self.findChild(QDialogButtonBox)
        for button in buttons.buttons():
            buttons.removeButton(button)
            button.deleteLater()
        self.loading = False

    def refresh_labels(self):
        previous = self.label.currentData()
        super().refresh_labels()
        definitions = list(getattr(self.catalog_owner, "custom_label_definitions", []))
        snapshot = self.saved_definition()
        if snapshot:
            definitions = [d for d in definitions if d["key"] != snapshot["key"]]
            definitions.append(snapshot)
        for item in definitions:
            if item["dimension"] == self.dimension.currentData():
                self.label.addItem(item["name_zh"] + " / " + item["name_en"], item["key"])
                self.label.setItemData(self.label.count() - 1, item["definition"], Qt.ToolTipRole)
        if previous and self.label.findData(previous) >= 0:
            self.label.setCurrentIndex(self.label.findData(previous))
        self.refresh_targets()
        if hasattr(self, "compact_form"):
            for field in (self.target, self.state):
                show = self.dimension.currentData() == "relation"
                if field is self.target:
                    spec = self.custom_definition()
                    target = (
                        spec["target_class"]
                        if spec
                        else data.BEHAVIOR_TARGET_CLASSES.get(self.label.currentData())
                    )
                    show = show and target != "none"
                self.compact_form.labelForField(field).setVisible(show)
                field.setVisible(show)

    def saved_definition(self):
        if self.row.get("event_id"):
            return self.row.get("_completion", {}).get("label_definition")
        return None

    def custom_definition(self):
        saved = self.saved_definition()
        if saved and saved["key"] == self.label.currentData():
            return saved
        return next(
            (
                d
                for d in getattr(self.catalog_owner, "custom_label_definitions", [])
                if d["key"] == self.label.currentData()
            ),
            None,
        )

    def refresh_targets(self):
        custom = self.custom_definition()
        if not custom:
            super().refresh_targets()
            relation = (
                self.dimension.currentData() == "relation"
                and data.BEHAVIOR_TARGET_CLASSES.get(self.label.currentData()) != "none"
            )
            self.target.setEnabled(relation)
            if hasattr(self, "compact_form"):
                self.compact_form.setRowVisible(self.target, relation)
            return
        previous = self.target.currentData()
        self.target.clear()
        self.target.addItem("无需客体" if custom["target_class"] == "none" else "未填写目标", None)
        for obj in self.objects:
            if (
                obj["label"] == custom["target_class"]
                and obj["instance_id"] != self.subject.currentData()
            ):
                self.target.addItem(visual.object_name(obj), obj["instance_id"])
        self.target.setCurrentIndex(max(0, self.target.findData(previous)))
        self.target.setEnabled(
            custom["dimension"] == "relation" and custom["target_class"] != "none"
        )
        if hasattr(self, "compact_form"):
            show = custom["dimension"] == "relation" and custom["target_class"] != "none"
            self.compact_form.setRowVisible(self.target, show)

    def fields(self):
        result = super().fields()
        custom = self.custom_definition()
        if custom:
            result["label_definition"] = dict(custom)
        return result

    def _changed(self, *_):
        if not self.loading:
            self.changed.emit()

    def reject(self):
        self.resetRequested.emit()

    def finish(self):
        self.saveRequested.emit()

    def set_error(self, message):
        text = escape(message)
        if message and self.row.get("event_id"):
            text += ' · <a href="retry">重试保存</a>'
        self.error.setText(text)
        self.error.setVisible(bool(message))

    def bounds(self):
        if self.scope.currentData() == "frame":
            return (self.frame, self.frame)
        return (self.start_frame.value(), self.end_frame.value())

    def boundary_changed(self, kind):
        if self.loading:
            return
        if self.start_frame.value() > self.end_frame.value():
            other = self.end_frame if kind == "start" else self.start_frame
            with QSignalBlocker(other):
                other.setValue(
                    self.start_frame.value() if kind == "start" else self.end_frame.value()
                )
        self.refresh_bounds()
        self._changed()

    def refresh_bounds(self, *_):
        if not hasattr(self, "start_frame"):
            return
        segment = self.scope.currentData() == "segment"
        self.compact_form.setRowVisible(self.range_fields, segment)
        first, last = self.bounds()
        fps = float(self.row.get("fps") or 25)
        self.range_summary.setText(f"{last - first + 1}帧 · {(last - first + 1) / fps:.3f}s")
        self.range_summary.setToolTip(
            f"{(first - 1) / fps:.3f}–{(last - 1) / fps:.3f}s，首尾帧均包含"
        )

    def load(self, row, objects, frame, total_frames=None, *, preserve_notes=False):
        self.loading = True
        self.row, self.objects, self.frame = (row, objects, frame)
        fields = row["_completion"]
        self.subject.clear()
        self.subject.addItem("未填写", None)
        for obj in objects:
            if obj["label"] == "pig":
                self.subject.addItem(visual.object_name(obj), obj["instance_id"])
        subject = fields.get("subject_id")
        if subject and self.subject.findData(subject) < 0:
            self.subject.addItem(subject + "（未定位）", subject)
        self.subject.setCurrentIndex(max(0, self.subject.findData(subject)))
        self.dimension.setCurrentIndex(max(0, self.dimension.findData(fields.get("dimension"))))
        self.refresh_labels()
        value = (
            fields.get("posture")
            if fields.get("dimension") == "posture"
            else fields.get("predicate")
        )
        self.label.setCurrentIndex(max(0, self.label.findData(value)))
        self.refresh_targets()
        target = fields.get("object_id")
        if target and self.target.findData(target) < 0:
            self.target.addItem(target + "（未定位）", target)
        self.target.setCurrentIndex(max(0, self.target.findData(target)))
        state = fields.get("state")
        if not row.get("event_id") and not state and fields.get("dimension") == "relation":
            state = "present"
        self.state.setCurrentIndex(max(0, self.state.findData(state)))
        self.scope.clear()
        self.scope.addItem("选中区间整段" if row.get("event_id") else "新区间（起止帧）", "segment")
        if row.get("event_id"):
            self.scope.addItem(f"仅当前帧 #{frame}（例外）", "frame")
        total = total_frames or max(frame, int(row["end_frame"]))
        for spin in (self.start_frame, self.end_frame):
            spin.setRange(1, max(1, total))
        self.start_frame.setValue(int(row["start_frame"]))
        self.end_frame.setValue(int(row["end_frame"]))
        self.refresh_bounds()
        notes = row.get("notes", "")
        if not preserve_notes and self.notes.toPlainText() != notes:
            self.notes.setPlainText(notes)
        original = row.get("original_behavior") or row.get("behavior_type") or ""
        original = legacy.LABELS.get(original, data.LABELS.get(original, original))
        self.hint.setProperty("editing", False)
        self.hint.style().unpolish(self.hint)
        self.hint.style().polish(self.hint)
        self.hint.setText(f"#{frame}  ·  {original or '新标注'}")
        self.hint.setVisible(row.get("dimension") == "legacy_behavior")
        self.set_error("")
        self.loading = False


class WorkbenchCanvas(QWidget):
    trackClicked = Signal(str)

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.zoom = 1.0
        self.offset = QPointF()
        self.drag = None
        self.hand = False
        self.hovered_track = ""
        self.selection_outline_polygons = []
        self.selection_chip_rect = QRectF()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(200, 160)

    def image_geometry(self):
        if not self.window.frames:
            return None
        size = self.window.frame_image_size(self.window.frame_index)
        if not size.isValid():
            return None
        scale = min(self.width() / size.width(), self.height() / size.height()) * self.zoom
        width, height = (size.width() * scale, size.height() * scale)
        return desktop.DisplayGeometry(
            (self.width() - width) / 2 + self.offset.x(),
            (self.height() - height) / 2 + self.offset.y(),
            width,
            height,
            scale,
            scale,
        )

    def fit(self):
        self.zoom, self.offset = (1.0, QPointF())
        self.update()

    def one_to_one(self):
        if self.window.frames:
            size = self.window.frame_image_size(self.window.frame_index)
            fit = min(self.width() / size.width(), self.height() / size.height())
            self.zoom, self.offset = (1 / fit, QPointF())
            self.update()

    def zoom_at(self, factor, point=None):
        point = point or QPointF(self.width() / 2, self.height() / 2)
        old = self.image_geometry()
        if old is None:
            return
        new_zoom = max(0.2, min(20.0, self.zoom * factor))
        ratio = new_zoom / self.zoom
        origin = QPointF(old.x, old.y)
        self.zoom = new_zoom
        new = self.image_geometry()
        desired = point - (point - origin) * ratio
        self.offset += desired - QPointF(new.x, new.y)
        self.update()

    def wheelEvent(self, event):
        self.zoom_at(math.pow(1.2, event.angleDelta().y() / 120), event.position())
        event.accept()

    def mousePressEvent(self, event):
        self.setFocus()
        if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton and self.hand):
            self.drag = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() != Qt.LeftButton:
            return
        if self.window.pick_relation_target(event.position()):
            return
        hit = self.window.relation_at_position(event.position())
        if hit:
            self.window.activate_visual_relation(hit)
            return
        geometry = self.image_geometry()
        if geometry:
            self.window.display_geometry = geometry
        track = self.window.track_at_position(event.position().x(), event.position().y())
        if track:
            self.trackClicked.emit(track)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.offset += event.position() - self.drag
            self.drag = event.position()
            self.update()
            return
        if self.hand:
            self.setCursor(Qt.OpenHandCursor)
            return
        geometry = self.image_geometry()
        if geometry:
            self.window.display_geometry = geometry
        track = (
            self.window.track_at_position(event.position().x(), event.position().y())
            if geometry and (not self.window.target_picking)
            else ""
        )
        if track != self.hovered_track:
            self.hovered_track = track
            self.setToolTip(f"点击选择主体：猪 {track}" if track else "")
            self.update()
        self.setCursor(
            Qt.CrossCursor
            if self.window.target_picking
            else Qt.PointingHandCursor
            if track
            else Qt.ArrowCursor
        )

    def leaveEvent(self, event):
        self.hovered_track = ""
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, _event):
        self.drag = None
        self.setCursor(Qt.OpenHandCursor if self.hand else Qt.ArrowCursor)

    def paintEvent(self, _event):
        w = self.window
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#dde2e8"))
        w.relation_hit_regions, w.legacy_hit_regions = ([], [])
        self.selection_outline_polygons = []
        self.selection_chip_rect = QRectF()
        geometry = self.image_geometry()
        if geometry is None:
            painter.setPen(QColor(THEMES[w.theme_mode]["muted"]))
            painter.drawText(
                self.rect(), Qt.AlignCenter, "打开片段开始标注\nCtrl+O 选择图片与 SEG 目录"
            )
            return
        w.display_geometry = geometry
        g = geometry
        painter.setRenderHint(QPainter.SmoothPixmapTransform, not w.play_timer.isActive())
        pixmap = w.get_display_pixmap(w.frame_index)
        painter.drawPixmap(QRectF(g.x, g.y, g.width, g.height), pixmap, QRectF(pixmap.rect()))
        snapshot = w.current_visualization()
        anchors = {}
        selection = None
        for obj in snapshot["objects"]:
            point = visual.instance_anchor(obj)
            anchor = QPointF(g.x + point.x() * g.scale_x, g.y + point.y() * g.scale_y)
            anchors[obj["instance_id"]] = anchor
            pig = obj["label"] == "pig"
            track = obj["instance_id"].removeprefix("pig:")
            color = QColor(w.object_display_color(obj))
            selected = pig and track == w.selected_track_id
            if w.show_masks.isChecked() or selected:
                for part in obj.get("polygons") or ([obj["polygon"]] if obj.get("polygon") else []):
                    polygon = QPolygonF(
                        [QPointF(g.x + p[0] * g.scale_x, g.y + p[1] * g.scale_y) for p in part]
                    )
                    if w.show_masks.isChecked():
                        fill = QColor(color)
                        fill.setAlpha(32)
                        painter.setBrush(fill)
                        painter.setPen(QPen(QColor("#090c10"), 5))
                        painter.drawPolygon(polygon)
                        painter.setBrush(Qt.NoBrush)
                        painter.setPen(QPen(color, 2.8))
                        painter.drawPolygon(polygon)
                    if track == self.hovered_track and (not selected):
                        painter.setPen(QPen(QColor("#ffffff"), 2, Qt.DotLine))
                        painter.drawPolygon(polygon)
                    if selected:
                        self.selection_outline_polygons.append(polygon)
            text = visual.object_name(obj)
            if selected:
                selection = (anchor, text, color)
                continue
            metrics = QFontMetricsF(painter.font())
            width = min(metrics.horizontalAdvance(text) + 14, self.width() - 8)
            rect = QRectF(
                max(4, min(anchor.x() + 8, self.width() - width - 4)),
                max(4, min(anchor.y() + 8, self.height() - 30)),
                width,
                25,
            )
            visual.draw_chip(painter, text, rect, color, solid=True)
        bounds = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        badges = snapshot["postures"] if w.show_postures.isChecked() else []
        if w.show_relations.isChecked():
            badges = badges + w.displayed_activities(snapshot)
        self.posture_badges = visual.draw_posture_badges(painter, badges, anchors, bounds)
        if w.show_postures.isChecked() or w.show_relations.isChecked():
            w.legacy_hit_regions = visual.draw_legacy_labels(
                painter,
                w.displayed_legacy(snapshot),
                anchors,
                bounds,
                posture_subjects=[b["subject_id"] for b in self.posture_badges],
            )
        if w.show_relations.isChecked():
            rows = [
                dict(r, _display_color=annotation_style(r)["color"], _solid_chip=True)
                for r in w.displayed_relations(snapshot)
            ]
            w.relation_hit_regions = visual.draw_relation_edges(
                painter, rows, anchors, bounds, w.active_event_id, medium_font=True
            )
        if selection:
            anchor, text, color = selection
            painter.setBrush(Qt.NoBrush)
            for polygon in self.selection_outline_polygons:
                painter.setPen(QPen(QColor("#ffffff"), 9))
                painter.drawPolygon(polygon)
                painter.setPen(QPen(QColor("#1b2430"), 5, Qt.DashLine))
                painter.drawPolygon(polygon)
                painter.setPen(QPen(color, 2.4))
                painter.drawPolygon(polygon)
                painter.setPen(QPen(QColor("#1b2430"), 1.5))
                painter.setBrush(QColor("#ffffff"))
                for point in (polygon[0], polygon[len(polygon) // 2]):
                    painter.drawRect(QRectF(point.x() - 3.5, point.y() - 3.5, 7, 7))
                painter.setBrush(Qt.NoBrush)
            font = QFont(painter.font())
            font.setPixelSize(15)
            font.setWeight(QFont.Medium)
            painter.setFont(font)
            text = "▶ 当前主体 · " + text
            metrics = QFontMetricsF(font)
            width = min(metrics.horizontalAdvance(text) + 20, self.width() - 16)
            rect = QRectF(
                max(8, min(anchor.x() + 8, self.width() - width - 8)),
                max(8, min(anchor.y() + 2, self.height() - 40)),
                width,
                32,
            )
            painter.setPen(QPen(QColor("#1b2430"), 2))
            painter.setBrush(QColor("#ffffff"))
            painter.drawRoundedRect(rect.adjusted(-3, -3, 3, 3), 3, 3)
            visual.draw_chip(painter, text, rect, color, solid=True)
            self.selection_chip_rect = rect
        painter.end()
        gaze = getattr(w, "gaze", None)
        if gaze is not None:
            gaze.presented(geometry)


class WorkbenchTimeline(QWidget):
    """A subject's complete two-track history, independent of edit mode/filters."""

    seekRequested = Signal(float)
    eventSelected = Signal(str)
    eventDragged = Signal(str, str, float)
    dragFinished = Signal()
    pendingDragged = Signal(float)
    LEFT = 100

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.expanded = True
        self.regions = []
        self.drag = None
        self.active_dimension = None
        self.context_summary = ""
        self.context_status = ""
        self.model = build_subject_timeline([], "", 25, 0)
        self.current_summary = "姿态：未标注 | 行为：未标注"
        self._model_signature = None
        self._last_frame = None
        self.view = None
        self.playhead_geometry = None
        self.scrub_timer = QTimer(self)
        self.scrub_timer.setSingleShot(True)
        self.scrub_timer.timeout.connect(self._flush_scrub)
        self.refresh_height()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)

    def set_expanded(self, value):
        self.expanded = bool(value) or True
        self.refresh_height()
        self.update()

    def refresh_height(self):
        self.ruler_height = 20 if self.expanded else 0
        self.row_height = max(40 if self.expanded else 22, self.fontMetrics().height() + 2)
        heights = {d: self.row_height for d in ("posture", "relation")}
        self.group_heights = heights
        height = self.ruler_height + sum(heights.values())
        changed = height != self.height()
        self.setFixedHeight(height)
        if changed and getattr(self.window, "workbench_ready", False):
            QTimer.singleShot(0, self.window.apply_layout_budget)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.FontChange and hasattr(self, "expanded"):
            self.refresh_height()

    def lane_centers(self):
        return {d: self.lane_rect(d).center().y() for d in ("posture", "relation")}

    def lane_rect(self, dimension):
        top = self.ruler_height + (self.group_heights["posture"] if dimension == "relation" else 0)
        return QRectF(0, top, self.width(), self.group_heights[dimension])

    def refresh_model(self):
        w = self.window
        rows = w.selected_track_events()
        signature = (
            w.selected_track_id,
            len(w.frames),
            w.fps(),
            w.clip_generation,
            tuple(
                (
                    r["event_id"],
                    r.get("dimension"),
                    r.get("behavior_type"),
                    r["start_frame"],
                    r["end_frame"],
                    repr(r.get("_completion")),
                    r.get("posture"),
                    r.get("predicate"),
                    r.get("state"),
                    r.get("object_id"),
                    r.get("review_status"),
                    r.get("original_behavior"),
                    r.get("completion_status"),
                    repr(r.get("label_definition")),
                )
                for r in rows
            ),
        )
        if signature != self._model_signature:
            previous = self._model_signature
            self.model = build_subject_timeline(rows, w.selected_track_id, w.fps(), len(w.frames))
            self._model_signature = signature
            self.refresh_height()
            if previous is None or previous[1] != signature[1] or previous[3] != signature[3]:
                self.stop_scrubbing()
                self.view = None
        frame = w.frame_index + 1
        if frame != self._last_frame and self.view:
            first, last = self.view_bounds()
            if not first <= frame <= last:
                self.pan_to(frame - (last - first) // 2)
        self._last_frame = frame
        self.current_summary = current_subject_summary(self.model, frame)

    def view_bounds(self):
        return self.view or (1, max(1, len(self.window.frames)))

    def frame_x(self, frame):
        first, last = self.view_bounds()
        return self.LEFT + (frame - first) / max(1, last - first + 1) * max(
            1, self.width() - 12 - self.LEFT
        )

    def boundary_x(self, frame, kind):
        return self.frame_x(frame + (kind == "end"))

    def frame_at(self, x):
        first, last = self.view_bounds()
        ratio = max(0, min(1, (x + 0.5 - self.LEFT) / max(1, self.width() - 12 - self.LEFT)))
        return max(first, min(last, first + math.floor(ratio * (last - first + 1))))

    def boundary_frame(self, x, kind):
        first, last = self.view_bounds()
        ratio = max(0, min(1, (x - self.LEFT) / max(1, self.width() - 12 - self.LEFT)))
        frame = first + round(ratio * (last - first + 1)) - (kind == "end")
        return max(first, min(last, frame))

    def zoom(self, factor, x=None):
        total = len(self.window.frames)
        if total < 2 or self.drag:
            return
        first, last = self.view_bounds()
        anchor = (
            self.frame_at(x)
            if x is not None
            else max(first, min(last, self.window.frame_index + 1))
        )
        span = max(1, min(total - 1, round((last - first) / factor)))
        fraction = (anchor - first) / max(1, last - first)
        start = max(1, min(total - span, round(anchor - fraction * span)))
        self.view = (start, start + span)
        self.update()

    def pan_to(self, first):
        a, b = self.view_bounds()
        span = b - a
        first = max(1, min(max(1, len(self.window.frames) - span), first))
        self.view = (first, first + span)
        self.update()

    def reset_view(self):
        self.view = None
        self.update()

    def set_context(self, dimension, summary, status):
        self.active_dimension = dimension
        self.context_summary, self.context_status = (summary, status)
        self.refresh_model()
        self.setToolTip(
            "拖动红色指针或时间刻度定位，拖动白色端点调整区间。Ctrl+滚轮缩放，Shift+滚轮平移。"
        )
        self.setAccessibleName(f"猪 {self.window.selected_track_id} · {self.current_summary}")
        self.update()

    def paintEvent(self, _event):
        w, t = (self.window, THEMES[self.window.theme_mode])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(t["input"]))
        self.regions, self.painted_segments, self.painted_gaps = ([], [], [])
        self.playhead_geometry = None
        if not w.frames:
            painter.setPen(QColor(t["muted"]))
            painter.drawText(self.rect(), Qt.AlignCenter, "选择猪只后显示姿态 / 行为的完整时间轴")
            return
        frame = w.frame_index + 1
        if self.expanded:
            painter.fillRect(QRectF(0, 0, self.width(), self.ruler_height), QColor(t["panel"]))
            painter.setPen(QColor(t["text"]))
            painter.drawText(QRectF(4, 0, self.LEFT - 8, 20), Qt.AlignCenter, "时间")
            first, last = self.view_bounds()
            playhead_badge = self.playhead_badge_rect(frame, painter.font())
            for index in range(6):
                tick_frame = first + (last - first + 1) * index / 5
                x = self.frame_x(tick_frame)
                caption = f"{(tick_frame - 1) / w.fps():.2f}s"
                box = QRectF(max(self.LEFT, min(x - 28, self.width() - 70)), 0, 58, 18)
                if playhead_badge is not None and box.intersects(
                    playhead_badge.adjusted(-4, 0, 4, 0)
                ):
                    continue
                painter.drawText(box, Qt.AlignVCenter | Qt.AlignHCenter, caption)
        for dimension in ("posture", "relation"):
            self.draw_track(painter, dimension)
        frame = w.frame_index + 1
        self.pending_preview = None
        if w.pending_start and w.pending_start["track_id"] == w.selected_track_id:
            first = round(float(w.pending_start["start_sec"]) * w.fps()) + 1
            dimension = w.pending_start.get("dimension", "relation")
            lane = self.lane_rect(dimension)
            a = max(self.LEFT, self.frame_x(first))
            b = min(self.width() - 12, self.frame_x(frame + 1))
            box = QRectF(a, lane.y() + 1, max(1, b - a), lane.height() - 2)
            color = QColor(annotation_style(w.pending_start)["color"])
            color.setAlpha(210)
            painter.setBrush(color)
            painter.setPen(QPen(QColor(t["text"]), 2, Qt.DashLine))
            if frame >= first and b >= a:
                painter.drawRect(box)
                text = f"待结束 #{first}–{frame} · {(frame - first + 1) / w.fps():.3f}s"
                painter.setPen(QColor(CATEGORY_TEXT))
                if box.width() > painter.fontMetrics().horizontalAdvance(text) + 8:
                    painter.drawText(box.adjusted(4, 0, -4, 0), Qt.AlignCenter, text)
            self.pending_preview = dict(first=first, last=frame, dimension=dimension, rect=box)
        self.draw_playhead(painter, frame)

    def playhead_badge_rect(self, frame, font):
        if not self.expanded or not self.view_bounds()[0] <= frame <= self.view_bounds()[1]:
            return None
        font = QFont(font)
        font.setBold(True)
        width = math.ceil(QFontMetricsF(font).horizontalAdvance(f"#{frame}")) + 12
        left = max(self.LEFT, min(self.frame_x(frame) - width / 2, self.width() - 12 - width))
        return QRectF(left, 1, width, self.ruler_height - 2)

    def draw_playhead(self, painter, frame):
        if not self.view_bounds()[0] <= frame <= self.view_bounds()[1]:
            return
        t = THEMES[self.window.theme_mode]
        x = self.frame_x(frame)
        top, bottom = (self.ruler_height, self.height() - 1)
        painter.save()
        for color, width in ((t["playhead_halo"], 7), (t["playhead_edge"], 5), (t["playhead"], 3)):
            painter.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.FlatCap))
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        head = QPolygonF([QPointF(x - 6, top + 1), QPointF(x + 6, top + 1), QPointF(x, top + 9)])
        painter.setBrush(QColor(t["playhead"]))
        painter.setPen(QPen(QColor(t["playhead_halo"]), 4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolygon(head)
        painter.setPen(QPen(QColor(t["playhead_edge"]), 1))
        painter.drawPolygon(head)
        label = f"#{frame}"
        badge = self.playhead_badge_rect(frame, painter.font())
        if self.expanded:
            font = QFont(painter.font())
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QPen(QColor(t["playhead_edge"]), 1))
            painter.setBrush(QColor(t["playhead"]))
            painter.drawRoundedRect(badge, 2, 2)
            painter.setPen(QColor(t["playhead_halo"]))
            painter.drawText(badge, Qt.AlignCenter, label)
        painter.restore()
        self.playhead_geometry = dict(frame=frame, x=x, head=head, badge=badge, label=label)

    def draw_track(self, painter, dimension):
        w, t = (self.window, THEMES[self.window.theme_mode])
        lane = self.lane_rect(dimension)
        active_mode = dimension == self.active_dimension
        painter.fillRect(lane, QColor("#e3efff" if active_mode else "#f8fafc"))
        if active_mode:
            painter.fillRect(QRectF(0, lane.y(), 3, lane.height()), QColor(t["accent"]))
        painter.setPen(QColor("#004a9f" if active_mode else t["muted"]))
        painter.drawText(
            QRectF(4, lane.y(), self.LEFT - 8, lane.height()),
            Qt.AlignCenter,
            DIMENSION_LABELS[dimension],
        )
        painter.setPen(QPen(QColor(t["line"]), 1))
        painter.drawLine(QPointF(0, lane.bottom()), QPointF(self.width(), lane.bottom()))
        left, right = (self.LEFT, self.width() - 12)
        viewport = QRectF(left, lane.y(), max(1, right - left), lane.height())
        painter.save()
        painter.setClipRect(viewport)
        for first, last in self.model["gaps"][dimension]:
            a, b = (max(left, self.frame_x(first)), min(right, self.frame_x(last + 1)))
            if b < a:
                continue
            box = QRectF(a, lane.y() + 2, max(2, b - a), lane.height() - 4)
            self.painted_gaps.append(dict(dimension=dimension, first=first, last=last, rect=box))
            painter.setPen(QPen(QColor(t["line"]), 1, Qt.DotLine))
            painter.setBrush(QColor("#f1f5f9"))
            painter.drawRect(box)
            text = f"未标注 {(last - first + 1) / w.fps():.3f}s"
            if box.width() > painter.fontMetrics().horizontalAdvance(text) + 8:
                painter.setPen(QColor(t["muted"]))
                painter.drawText(box, Qt.AlignCenter, text)
        entries = sorted(
            self.model["groups"][dimension], key=lambda s: s["event_id"] == w.active_event_id
        )
        for segment in entries:
            first, last = (segment["first"], segment["last"])
            preview = w._timeline_resize
            resizing = (
                preview is not None
                and preview["row"]["event_id"] == segment["event_id"]
                and (not segment.get("clipped"))
            )
            if resizing:
                first, last = (preview["first"], preview["last"])
            if last < self.view_bounds()[0] or first > self.view_bounds()[1]:
                continue
            a, b = (self.frame_x(first), self.frame_x(last + 1))
            y = lane.center().y()
            height = 22 if self.expanded else 18
            box = QRectF(max(left, a), y - height / 2, max(1, min(right, b) - max(left, a)), height)
            selected = segment["event_id"] == w.active_event_id
            current = first <= w.frame_index + 1 <= last
            painter.setPen(
                QPen(
                    QColor(t["text"]),
                    2 if selected or current else 1,
                    Qt.DashLine
                    if segment["row"].get("review_status") == "needs_review"
                    else Qt.SolidLine,
                )
            )
            painter.setBrush(QColor(segment["color"]))
            painter.drawRect(box)
            prefix = ("▶ " if current else "") + (
                "○ " if segment["row"].get("review_status") == "needs_review" else ""
            )
            duration = (last - first + 1) / w.fps()
            text = prefix + (f"{segment['label']} {duration:.3f}s" if resizing else segment["text"])
            painter.setPen(QColor(CATEGORY_TEXT))
            if box.width() > painter.fontMetrics().horizontalAdvance(text) + 8:
                painter.drawText(box.adjusted(4, 0, -4, 0), Qt.AlignVCenter | Qt.AlignHCenter, text)
            elif box.width() >= 32:
                short = painter.fontMetrics().elidedText(
                    text, Qt.ElideRight, round(box.width() - 8)
                )
                painter.drawText(box.adjusted(4, 0, -4, 0), Qt.AlignVCenter, short)
            hit = box.adjusted(-3, 0, 3, 0) if box.width() < 6 else box
            self.regions.append(dict(rect=hit, event_id=segment["event_id"], segment=segment))
            self.painted_segments.append(
                dict(
                    segment,
                    first=first,
                    last=last,
                    duration=duration,
                    current=current,
                    rect=box,
                    displayed_color=segment["color"],
                )
            )
            if selected and (not segment.get("clipped")) and (not segment.get("conflict")):
                painter.setBrush(QColor("#ffffff"))
                painter.setPen(QPen(QColor(t["text"]), 2))
                for x, kind in (
                    (a - 5 if abs(b - a) < 14 else a, "start"),
                    (b + 5 if abs(b - a) < 14 else b, "end"),
                ):
                    if left - 5 <= x <= right + 5:
                        painter.drawRect(QRectF(x - 3, y - 8, 6, 16))
                        single = abs(b - a) < 14
                        self.regions.append(
                            dict(
                                rect=QRectF(
                                    x - (5 if single else 8), y - 10, 10 if single else 16, 20
                                ),
                                event_id=segment["event_id"],
                                kind=kind,
                                segment=segment,
                            )
                        )
                if resizing and preview["error"]:
                    painter.setPen(QPen(QColor(t["danger"]), 2, Qt.DashLine))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawRect(box.adjusted(-2, -2, 2, 2))
                    painter.drawText(box.adjusted(4, 0, -4, 0), Qt.AlignVCenter, "! 冲突")
        painter.restore()

    @property
    def scrubbing(self):
        return self.drag is not None and self.drag["kind"] == "playhead"

    def _hit_at(self, pos):
        hit = next((h for h in reversed(self.regions) if h["rect"].contains(pos)), None)
        # Keep selected interval handles usable when the red line crosses them.
        if hit and hit.get("kind") and not self.window.pending_start:
            return hit
        frame = self.window.frame_index + 1
        first, last = self.view_bounds()
        if first <= frame <= last:
            x = self.frame_x(frame)
            badge = (
                self.playhead_badge_rect(frame, self.font())
                if pos.y() < self.ruler_height
                else None
            )
            if abs(pos.x() - x) <= 6 or (badge is not None and badge.contains(pos)):
                return {"kind": "playhead", "offset": pos.x() - x}
        if pos.y() < self.ruler_height and pos.x() >= self.LEFT:
            return {"kind": "playhead", "offset": None}
        return hit

    def _scrub_to(self, x, *, final=False):
        # A badge at the edge of the viewport can be offset from its red line.
        offset = self.drag["offset"]
        if x < self.LEFT:
            frame = self.view_bounds()[0]
        elif x >= self.width() - 12:
            frame = self.view_bounds()[1]
        elif offset is None:
            frame = self.frame_at(x)
        else:
            frame = self.boundary_frame(x - offset, "start")
        self.drag["frame"] = frame
        if final or not self.scrub_timer.isActive():
            self._flush_scrub()

    def _flush_scrub(self):
        if not self.scrubbing:
            return
        frame = self.drag.pop("frame", None)
        if frame is None or frame == self.window.frame_index + 1:
            return
        self.seekRequested.emit((frame - 1) / self.window.fps())
        if frame != self.window.frame_index + 1:
            # A failed autosave or disk read must not be retried on every move.
            self.stop_scrubbing()
        elif self.scrubbing:
            # Keep only the newest request between previews. Release always seeks immediately.
            self.scrub_timer.start(16)

    def stop_scrubbing(self):
        if self.scrubbing:
            self.scrub_timer.stop()
            self.drag = None
            self.unsetCursor()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or not self.window.frames or self.drag:
            return
        self.setFocus()
        hit = self._hit_at(event.position())
        if hit and hit.get("kind") == "playhead":
            self.window.pause_playback_for_edit()
            self.drag = hit
            self.setCursor(Qt.ClosedHandCursor)
            QToolTip.hideText()
            if hit["offset"] is None:
                self._scrub_to(event.position().x())
            return
        if hit:
            if hit.get("kind"):
                if self.window.begin_timeline_drag(hit["event_id"], hit["kind"]):
                    self.drag = dict(hit)
            else:
                frame = self.frame_at(event.position().x())
                if hit["segment"].get("conflict"):
                    self.conflict_menu(hit["segment"], frame).exec(event.globalPosition().toPoint())
                else:
                    self.window.select_timeline_interval(hit["event_id"], frame)
            return
        if event.position().y() < self.ruler_height:
            return
        dimension = min(
            self.lane_centers(), key=lambda d: abs(self.lane_centers()[d] - event.position().y())
        )
        if not self.window.switch_annotation_dimension(dimension):
            return
        if event.position().x() < self.LEFT:
            return
        self.seekRequested.emit((self.frame_at(event.position().x()) - 1) / self.window.fps())

    def mouseMoveEvent(self, event):
        if self.scrubbing and not event.buttons() & Qt.LeftButton:
            # A modal dialog can receive the release during a slow frame read.
            self.stop_scrubbing()
        if self.scrubbing:
            self._scrub_to(event.position().x())
        elif self.drag:
            self.eventDragged.emit(
                self.drag["event_id"],
                self.drag["kind"],
                (self.boundary_frame(event.position().x(), self.drag["kind"]) - 1)
                / self.window.fps(),
            )
        else:
            hit = self._hit_at(event.position()) if self.window.frames else None
            if hit and hit.get("kind") == "playhead":
                self.setCursor(
                    Qt.OpenHandCursor if hit["offset"] is not None else Qt.PointingHandCursor
                )
                QToolTip.hideText()
                return
            self.setCursor(Qt.SizeHorCursor if hit and hit.get("kind") else Qt.PointingHandCursor)
            if hit and hit.get("segment"):
                QToolTip.showText(event.globalPosition().toPoint(), hit["segment"]["tooltip"], self)
            elif event.position().x() < self.LEFT:
                self.show_totals_tooltip(event)
            else:
                QToolTip.hideText()

    def show_totals_tooltip(self, event):
        dimension = min(
            self.lane_centers(), key=lambda d: abs(self.lane_centers()[d] - event.position().y())
        )
        title = f"猪 {self.window.selected_track_id} · {DIMENSION_LABELS[dimension]}"
        lines = [title + " · 累计时长（可分多段）"]
        for (key, state), duration in self.model["totals"][dimension].items():
            label = (
                self.window.label_name(key)
                if self.window.label_spec(key)
                else data.LABELS.get(key, legacy.LABELS.get(key, "待填标签"))
            )
            state_text = (
                " · " + data.STATE_LABELS.get(state, "判断待填") if dimension == "relation" else ""
            )
            lines.append(f"{label}{state_text}：{duration:.3f}s")
        conflict_seconds = sum(s["duration"] for s in self.model["conflicts"][dimension])
        if conflict_seconds:
            lines.append(f"⚠ 冲突待处理：{conflict_seconds:.3f}s（不计入类别时长）")
        lines.extend("类型待定：" + s["text"] for s in self.model["untyped"])
        QToolTip.showText(event.globalPosition().toPoint(), "\n".join(lines), self)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self.scrubbing:
            self._scrub_to(event.position().x(), final=True)
            self.stop_scrubbing()
        elif self.drag:
            self.drag = None
            self.dragFinished.emit()

    def wheelEvent(self, event):
        if self.drag:
            event.accept()
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if event.modifiers() & Qt.ControlModifier:
            self.zoom(1.6 if delta > 0 else 1 / 1.6, event.position().x())
        elif event.modifiers() & Qt.ShiftModifier:
            first, last = self.view_bounds()
            self.pan_to(first + (-1 if delta > 0 else 1) * max(1, round((last - first) * 0.15)))
        event.accept()

    def conflict_menu(self, segment, frame, parent=None):
        from annot_pipeline.workbench_theme import color_swatch

        menu = QMenu(parent or self)
        menu.setTitle(
            f"⚠ {DIMENSION_LABELS[segment['dimension']]}冲突 #{segment['first']}–{segment['last']}"
        )
        menu.addAction("选择原标注，修改起止帧或删除整段").setEnabled(False)
        for source in segment["sources"]:
            fields = source["row"].get("_completion", source["row"])
            target = fields.get("object_id") if segment["dimension"] == "relation" else None
            title = source["label"] + (f" → {target}" if target else "")
            action = menu.addAction(
                color_swatch(source["color"]),
                f"{title} · #{source['first']}–{source['last']} · {source['duration']:.3f}s",
                lambda _checked=False, s=source: self.edit_conflict_source(s, frame),
            )
            action.setToolTip(source["tooltip"])
        return menu

    def edit_conflict_source(self, source, frame):
        if self.window.select_timeline_interval(source["event_id"], frame):
            self.window.edit_selected_event()
            self.window.set_status(
                f"⚠ 正在编辑冲突原区间 #{source['first']}–{source['last']}；"
                "请修改起止帧或删除整段，其他人工标签不会自动改动。"
            )

    def contextMenuEvent(self, event):
        from annot_pipeline.workbench_theme import LEGACY_CATEGORY_COLORS, color_swatch

        menu = QMenu(self)
        for text, callback in (
            ("放大时间轴 · Ctrl+Alt+=", lambda: self.zoom(2)),
            ("缩小时间轴 · Ctrl+Alt+-", lambda: self.zoom(0.5)),
            ("显示整个片段 · Ctrl+Alt+0", self.reset_view),
        ):
            menu.addAction(text, callback)
        conflicts = [s for entries in self.model["conflicts"].values() for s in entries]
        if conflicts:
            conflict_menu = menu.addMenu(f"⚠ 冲突区间（{len(conflicts)}处，待处理）")
            for segment in conflicts:
                conflict_menu.addMenu(self.conflict_menu(segment, segment["first"], conflict_menu))
        if self.model["judgments"]:
            judgments = menu.addMenu("未发生 / 无法判断（不计入发生行为）")
            for segment in self.model["judgments"]:
                judgments.addAction(
                    f"#{segment['first']}–{segment['last']} · {segment['text']}",
                    lambda _checked=False, s=segment: self.window.activate_event(s["event_id"]),
                )
        legend = menu.addMenu("颜色图例（与快捷标签一致）")
        for key, color in CATEGORY_COLORS.items():
            legend.addAction(color_swatch(color), data.LABELS[key]).setEnabled(False)
        for entry in self.window.custom_label_definitions:
            legend.addAction(color_swatch(entry["color"]), entry["name_zh"]).setEnabled(False)
        legend.addSeparator()
        for key, color in LEGACY_CATEGORY_COLORS.items():
            legend.addAction(color_swatch(color), "旧：" + legacy.LABELS[key]).setEnabled(False)
        if self.model["untyped"]:
            other = menu.addMenu("类型待定的旧标签（不强行归类）")
            for segment in self.model["untyped"]:
                other.addAction(
                    segment["text"],
                    lambda _checked=False, s=segment: self.window.activate_event(s["event_id"]),
                )
        menu.exec(event.globalPos())
