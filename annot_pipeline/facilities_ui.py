"""One-time, per-camera facility instance annotation (separate from screening ROIs)."""

from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline.facility_labels import normalized_segmentation, validate_templates


class FacilityCanvas(QWidget):
    def __init__(self, editor: FacilityEditor, image: QPixmap) -> None:
        super().__init__()
        self.editor, self.image = editor, image
        self.points: list[list[float]] = []
        self.hover = None
        self.drawing = True
        self.append_part = False
        self.drag_vertex = None
        self.pan_start = None
        self.zoom = 1.0
        self.offset = QPointF(0, 0)
        self.setMinimumSize(280, 200)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)

    def geometry_info(self) -> tuple[float, float, float]:
        scale = (
            min(self.width() / self.image.width(), self.height() / self.image.height()) * self.zoom
        )
        return (
            (self.width() - self.image.width() * scale) / 2 + self.offset.x(),
            (self.height() - self.image.height() * scale) / 2 + self.offset.y(),
            scale,
        )

    def to_image(self, point: QPointF) -> QPointF:
        x, y, scale = self.geometry_info()
        return QPointF(
            max(0, min(self.image.width(), (point.x() - x) / scale)),
            max(0, min(self.image.height(), (point.y() - y) / scale)),
        )

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        x, y, scale = self.geometry_info()
        painter.fillRect(self.rect(), QColor("#111827"))
        painter.drawPixmap(
            QRectF(x, y, self.image.width() * scale, self.image.height() * scale),
            self.image,
            QRectF(self.image.rect()),
        )

        def paint_parts(parts, color):
            fill = QColor(color)
            fill.setAlpha(45)
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(color), 2))
            for part in parts:
                painter.drawPolygon(
                    QPolygonF([QPointF(x + p[0] * scale, y + p[1] * scale) for p in part])
                )
            painter.setBrush(Qt.NoBrush)

        for index, facility in enumerate(self.editor.items):
            if facility.get("needs_segmentation"):
                continue
            if index == self.editor.list.currentRow():
                continue
            color = QColor("#34d399" if facility.get("confirmed") else "#fbbf24")
            parts = facility.get("polygons") or (
                [facility["polygon"]] if facility.get("polygon") else []
            )
            paint_parts(parts, color)
            if parts:
                painter.drawText(
                    QPointF(x + parts[0][0][0] * scale, y + parts[0][0][1] * scale + 16),
                    facility["instance_id"],
                )
        paint_parts(self.editor.pending_polygons, "#38bdf8")
        if not self.drawing:
            painter.setPen(QPen(QColor("#111827"), 1))
            painter.setBrush(QColor("#ffffff"))
            for part in self.editor.pending_polygons:
                for px, py in part:
                    painter.drawEllipse(QPointF(x + px * scale, y + py * scale), 4, 4)
            painter.setBrush(Qt.NoBrush)
        if self.points:
            painter.setPen(QPen(QColor("#38bdf8"), 3))
            points = [QPointF(x + p[0] * scale, y + p[1] * scale) for p in self.points]
            painter.drawPolyline(QPolygonF(points))
            if self.hover:
                painter.setPen(QPen(QColor("#38bdf8"), 1, Qt.DashLine))
                painter.drawLine(
                    points[-1], QPointF(x + self.hover.x() * scale, y + self.hover.y() * scale)
                )
            painter.setBrush(QColor("#fbbf24"))
            for point in points:
                painter.drawEllipse(point, 4, 4)

    def begin_polygon(self, append: bool = False) -> None:
        self.points, self.hover = [], None
        self.drawing, self.append_part = True, append
        self.drag_vertex = None
        self.setFocus()
        self.editor.geometry_label.setText("左键依次描点；Enter / 右键 / 双击闭合轮廓")
        self.update()

    def close_polygon(self) -> bool:
        if not self.points:
            return bool(self.editor.pending_polygons)
        try:
            parts = (self.editor.pending_polygons if self.append_part else []) + [self.points]
            normalized_segmentation(
                {
                    "polygons": parts,
                    "image_width": self.image.width(),
                    "image_height": self.image.height(),
                }
            )
        except ValueError as exc:
            QMessageBox.warning(self, "轮廓尚未完成", str(exc))
            return False
        self.editor.set_polygon(self.points, append=self.append_part)
        self.points, self.hover = [], None
        self.drawing = False
        self.update()
        return True

    def undo_point(self) -> None:
        if self.points:
            self.points.pop()
            self.update()

    def cancel_drawing(self) -> None:
        self.points, self.hover = [], None
        self.drawing = not bool(self.editor.pending_polygons)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.setFocus()
        if event.button() == Qt.MiddleButton:
            self.pan_start = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() == Qt.RightButton:
            if self.points:
                self.close_polygon()
            return
        if event.button() != Qt.LeftButton:
            return
        x, y, scale = self.geometry_info()
        if not (
            x <= event.position().x() <= x + self.image.width() * scale
            and y <= event.position().y() <= y + self.image.height() * scale
        ):
            return
        point = self.to_image(event.position())
        if self.drawing:
            tolerance = 8 / self.geometry_info()[2]
            if (
                len(self.points) >= 3
                and (point - QPointF(*self.points[0])).manhattanLength() < tolerance
            ):
                self.close_polygon()
            elif not self.points or (point - QPointF(*self.points[-1])).manhattanLength() > 0.0001:
                self.points.append([point.x(), point.y()])
            self.hover = point
        else:
            tolerance = 8 / self.geometry_info()[2]
            for part_index, part in enumerate(self.editor.pending_polygons):
                for vertex, coord in enumerate(part):
                    if (point - QPointF(*coord)).manhattanLength() <= tolerance:
                        self.drag_vertex = (part_index, vertex)
                        return
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self.pan_start is not None:
            self.offset += event.position() - self.pan_start
            self.pan_start = event.position()
        elif self.drag_vertex is not None:
            part, vertex = self.drag_vertex
            point = self.to_image(event.position())
            self.editor.pending_polygons[part][vertex] = [point.x(), point.y()]
            self.editor.confirmed.setChecked(False)
        else:
            self.hover = self.to_image(event.position())
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self.drag_vertex = None
        if event.button() == Qt.MiddleButton:
            self.pan_start = None
            self.setCursor(Qt.CrossCursor)
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.drawing and self.points:
            self.close_polygon()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.close_polygon()
        elif event.key() in (Qt.Key_Backspace, Qt.Key_Delete):
            self.undo_point()
        elif event.key() == Qt.Key_Escape:
            self.cancel_drawing()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802
        point = self.to_image(event.position())
        self.zoom = max(1.0, min(12.0, self.zoom * 1.2 ** (event.angleDelta().y() / 120)))
        x, y, scale = self.geometry_info()
        self.offset += event.position() - QPointF(x + point.x() * scale, y + point.y() * scale)
        if self.zoom == 1.0:
            self.offset = QPointF(0, 0)
        self.update()
        event.accept()


class FacilityEditor(QDialog):
    def __init__(
        self, parent, image: QPixmap, camera_id: str, items: list[dict], zones: list[dict]
    ):
        super().__init__(parent)
        self.setWindowTitle(f"设施实例 · 机位 {camera_id}")
        available = self.screen().availableGeometry()
        self.resize(min(1240, available.width() - 40), min(820, available.height() - 60))
        self.items = deepcopy(items)
        self.had_items = bool(items or getattr(parent, "removed_facilities", None))
        self.width_px, self.height_px = image.width(), image.height()
        for item in self.items:
            try:
                item.update(normalized_segmentation(item))
            except ValueError:
                item.update(confirmed=False, needs_segmentation=True)
            if (item.get("image_width"), item.get("image_height")) != (
                self.width_px,
                self.height_px,
            ):
                item["confirmed"] = False
        self.pending_polygons: list[list[list[float]]] = []
        layout = QVBoxLayout(self)
        hint = QLabel(
            "沿真实设施边界依次左键描点，Enter / 右键 / 双击闭合；可拖动顶点修改。"
            "滚轮缩放、中键拖动画面；每个设施独立 ID。"
            "核对所有轮廓后，点击底部“确认全部设施并扩展到全部帧”；"
            "暂不确认可选择“仅保存草稿”，下次无需重画。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        body = QHBoxLayout()
        self.canvas = FacilityCanvas(self, image)
        body.addWidget(self.canvas, 1)
        controls = QVBoxLayout()
        self.list = QListWidget()
        self.list.setMinimumHeight(80)
        self.list.setMaximumHeight(160)
        self.list.currentRowChanged.connect(self.select_item)
        controls.addWidget(self.list, 1)
        form = QFormLayout()
        self.id_input = QLineEdit()
        self.class_combo = QComboBox()
        self.class_combo.addItem("饮水器", "drinker")
        self.class_combo.addItem("食槽", "feeder")
        self.types = {
            f["class"]: f["target_definition"] for f in items if f.get("target_definition")
        }
        self.types.update({t["key"]: t for t in getattr(parent, "custom_target_types", [])})
        for key, spec in self.types.items():
            self.class_combo.addItem(spec["name_zh"], key)
        self.geometry_label = QLabel("请沿设施轮廓描点，至少 3 个顶点")
        self.geometry_label.setWordWrap(True)
        self.confirmed = QCheckBox("已核对为真实设施本体")
        form.addRow("实例 ID", self.id_input)
        form.addRow("类别", self.class_combo)
        form.addRow("SEG 轮廓", self.geometry_label)
        form.addRow(self.confirmed)
        controls.addLayout(form)
        for actions in (
            (
                ("重画轮廓", lambda: self.canvas.begin_polygon()),
                ("追加分割区域", lambda: self.canvas.begin_polygon(append=True)),
            ),
            (("闭合轮廓", self.canvas.close_polygon), ("撤销一点", self.canvas.undo_point)),
            (("取消绘制", self.canvas.cancel_drawing),),
        ):
            row = QHBoxLayout()
            for text, callback in actions:
                button = QPushButton(text)
                button.setAutoDefault(False)
                button.clicked.connect(callback)
                row.addWidget(button)
            controls.addLayout(row)
        add = QPushButton("保存当前设施 / 更新选中设施")
        add.setAutoDefault(False)
        add.clicked.connect(self.save_item)
        controls.addWidget(add)
        self.confirm_current_button = QPushButton("确认当前设施")
        self.confirm_current_button.setAutoDefault(False)
        self.confirm_current_button.setProperty("role", "success")
        self.confirm_current_button.clicked.connect(self.confirm_current)
        controls.addWidget(self.confirm_current_button)
        new = QPushButton("新增设施")
        new.setAutoDefault(False)
        new.clicked.connect(lambda: self.new_item(save_current=True))
        self.delete_button = delete = QPushButton("删除选中设施")
        delete.setProperty("role", "danger")
        delete.setAutoDefault(False)
        delete.clicked.connect(self.delete_item)
        manage = QHBoxLayout()
        manage.addWidget(new)
        manage.addWidget(delete)
        controls.insertLayout(1, manage)
        draft = QPushButton("从筛选 ROI 导入草稿")
        draft.setAutoDefault(False)
        draft.clicked.connect(lambda: self.import_zones(zones))
        controls.addWidget(draft)
        controls_widget = QWidget()
        controls_widget.setLayout(controls)
        self.controls_scroll = QScrollArea()
        self.controls_scroll.setWidgetResizable(True)
        self.controls_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.controls_scroll.setMinimumWidth(320)
        self.controls_scroll.setMaximumWidth(420)
        self.controls_scroll.setWidget(controls_widget)
        body.addWidget(self.controls_scroll)
        layout.addLayout(body, 1)
        # Keep the actual confirmation outside the scrollable sidebar, always visible.
        footer = QHBoxLayout()
        self.draft_button = QPushButton("仅保存草稿")
        self.draft_button.setAutoDefault(False)
        self.draft_button.clicked.connect(self.accept)
        footer.addWidget(self.draft_button)
        self.confirm_all_button = QPushButton("确认全部设施并扩展到全部帧")
        self.confirm_all_button.setAutoDefault(False)
        self.confirm_all_button.setProperty("role", "primary")
        self.confirm_all_button.clicked.connect(self.confirm_and_accept)
        footer.addWidget(self.confirm_all_button, 1)
        cancel = QPushButton("取消")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        layout.addLayout(footer)
        self.expand_requested = False
        self.render_list()
        if self.items:
            self.list.setCurrentRow(0)
        else:
            self.new_item()

    def render_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for item in self.items:
            state = (
                "待补 SEG"
                if item.get("needs_segmentation")
                else ("已确认 SEG" if item.get("confirmed") else "SEG 待确认")
            )
            index = self.class_combo.findData(item["class"])
            title = self.class_combo.itemText(index) if index >= 0 else item["class"]
            self.list.addItem(f"{item['instance_id']} · {title} · {state}")
        self.list.blockSignals(False)
        self.delete_button.setEnabled(False)
        self.confirm_all_button.setText(
            "确认删除并同步全部帧"
            if self.had_items and not self.items
            else "确认全部设施并扩展到全部帧"
        )
        self.canvas.update()

    def set_polygon(self, points: list, append: bool = False) -> None:
        parts = (deepcopy(self.pending_polygons) if append else []) + [deepcopy(points)]
        self.set_parts(parts)
        self.confirmed.setChecked(False)

    def set_parts(self, parts: list) -> None:
        normalized = normalized_segmentation(
            {"polygons": parts, "image_width": self.width_px, "image_height": self.height_px}
        )
        self.pending_polygons = normalized["polygons"]
        self.confirmed.setEnabled(True)
        self.geometry_label.setText(
            f"{len(self.pending_polygons)} 个分割区域，"
            f"{sum(map(len, self.pending_polygons))} 个顶点"
        )
        self.canvas.drawing = False
        self.canvas.update()

    def select_item(self, index: int) -> None:
        self.delete_button.setEnabled(0 <= index < len(self.items))
        if not 0 <= index < len(self.items):
            return
        item = self.items[index]
        self.id_input.setText(item["instance_id"])
        self.class_combo.setCurrentIndex(self.class_combo.findData(item["class"]))
        self.canvas.points = []
        self.canvas.drag_vertex = None
        self.canvas.drawing = False
        try:
            self.set_parts(
                item.get("polygons") or ([item["polygon"]] if item.get("polygon") else [])
            )
            self.confirmed.setChecked(bool(item.get("confirmed")))
        except ValueError:
            self.pending_polygons = []
            self.confirmed.setChecked(False)
            self.confirmed.setEnabled(False)
            self.geometry_label.setText("该设施只有旧框或无效轮廓，请点击重画轮廓补 SEG")
        self.canvas.update()

    def new_item(self, save_current: bool = False) -> None:
        if save_current and (self.pending_polygons or self.canvas.points):
            if not self.save_item():
                return
        self.list.setCurrentRow(-1)
        self.id_input.clear()
        self.confirmed.setChecked(False)
        self.confirmed.setEnabled(False)
        self.pending_polygons = []
        self.canvas.begin_polygon()

    def save_item(self, *, confirm: bool = False) -> bool:
        name = self.id_input.text().strip()
        if self.canvas.points and not self.canvas.close_polygon():
            return False
        if not name or not self.pending_polygons or ":" in name:
            QMessageBox.warning(self, "设施未完成", "请填写独立 ID（不含冒号）并勾画 SEG 轮廓。")
            return False
        index = self.list.currentRow()
        if any(i != index and item["instance_id"] == name for i, item in enumerate(self.items)):
            QMessageBox.warning(self, "ID 重复", "每个设施需要独立实例 ID。")
            return False
        item = {
            "instance_id": name,
            "class": self.class_combo.currentData(),
            "polygons": deepcopy(self.pending_polygons),
            "image_width": self.width_px,
            "image_height": self.height_px,
            "confirmed": confirm or self.confirmed.isChecked(),
        }
        if item["class"] in self.types:
            item["target_definition"] = self.types[item["class"]]
        try:
            item = normalized_segmentation(item)
        except ValueError as exc:
            QMessageBox.warning(self, "SEG 无效", str(exc))
            return False
        if index >= 0:
            previous = self.items[index]
            if previous["instance_id"] == name and "group_id" in previous:
                item["group_id"] = previous["group_id"]
            self.items[index] = item
        else:
            self.items.append(item)
            index = len(self.items) - 1
        self.render_list()
        self.list.setCurrentRow(index)
        return True

    def confirm_current(self) -> bool:
        """An explicit human action closes, validates and confirms the current SEG."""
        return self.save_item(confirm=True)

    def delete_item(self) -> None:
        index = self.list.currentRow()
        if index >= 0:
            self.items.pop(index)
            self.render_list()
            self.new_item()

    def import_zones(self, zones: list[dict]) -> None:
        for zone in zones:
            name = zone.get("zone_id")
            points = zone.get("polygon", [])
            category = {"drinking": "drinker", "feeding": "feeder"}.get(zone.get("zone_type"))
            if (
                not name
                or not points
                or not category
                or any(f["instance_id"] == name for f in self.items)
            ):
                continue
            try:
                item = normalized_segmentation(
                    {
                        "instance_id": name,
                        "class": category,
                        "polygon": deepcopy(points),
                        "confirmed": False,
                        "image_width": self.width_px,
                        "image_height": self.height_px,
                    }
                )
            except ValueError:
                continue
            self.items.append(item)
        self.render_list()

    def accept(self) -> None:
        # Include a currently drawn/edited row; never silently discard form changes.
        if self.id_input.text().strip() or self.pending_polygons or self.canvas.points:
            if not self.save_item():
                return
        super().accept()

    def confirm_and_accept(self) -> None:
        """Confirm already drawn contours without requiring a hidden checkbox per row."""
        if self.id_input.text().strip() or self.pending_polygons or self.canvas.points:
            if not self.save_item():
                return
        if not self.items and not self.had_items:
            QMessageBox.warning(self, "尚无设施", "请先填写实例 ID 并沿设施边界勾画 SEG 轮廓。")
            return
        try:
            for item in self.items:
                if (item.get("image_width"), item.get("image_height")) != (
                    self.width_px,
                    self.height_px,
                ):
                    raise ValueError(
                        f"设施 {item['instance_id']} 的参考图尺寸不符，请在首帧核对并重画。"
                    )
            confirmed = (
                validate_templates([dict(item, confirmed=True) for item in self.items])
                if self.items
                else []
            )
        except ValueError as exc:
            QMessageBox.warning(self, "设施仍需修改", str(exc))
            return
        self.items = confirmed
        self.expand_requested = True
        # Do not call our draft accept() again: it would overwrite confirmation from the form.
        super().accept()
