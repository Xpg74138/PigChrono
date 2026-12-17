"""Manual annotation, facilities, storage and visualization services."""

from __future__ import annotations

import json
import math
import os
import tempfile
import uuid
from copy import deepcopy
from functools import partial
from pathlib import Path

from PIL import Image
from PySide6.QtCore import (
    QIODevice,
    QPointF,
    QRectF,
    QSaveFile,
    QSignalBlocker,
    Qt,
)
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline import annotation_store, desktop
from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline import relation_visualization as visual
from annot_pipeline.config import resolve_project_path
from annot_pipeline.disk_io import run_disk_task
from annot_pipeline.facilities_ui import FacilityEditor
from annot_pipeline.facility_labels import (
    normalized_segmentation,
    propagate_facilities,
    read_facilities,
)
from annot_pipeline.legacy_completion_ui import LegacyCompletionDialog

desktop.BEHAVIOR_LABELS.update(data.LABELS)


class WorkspaceTabs(QTabWidget):
    def heightForWidth(self, width: int) -> int:
        page = self.currentWidget()
        if page is None or page.layout() is None:
            return super().heightForWidth(width)
        layout = page.layout()
        height = max(layout.minimumSize().height(), layout.minimumHeightForWidth(max(1, width - 4)))
        return height + self.tabBar().sizeHint().height() + 4


class ManualRelationAnnotatorWindow(desktop.BehaviorAnnotatorWindow):
    def __init__(self, config_path: str, initial_dir: str | None = None):
        self.facilities: list[dict] = []
        self.facility_drafts: list[dict] = []
        self.facilities_pending_sync = False
        self.removed_facilities = frozenset()
        self.frame_facility_cache: dict[int, tuple[tuple, list[dict]]] = {}
        self.target_signature = None
        self.relation_hit_regions: list[dict] = []
        self.legacy_hit_regions: list[dict] = []
        self.clip_generation = 0
        self.locked_fps: float | None = None
        self.correction_log: list[dict] = []
        self.annotation_document: dict = {}
        self.legacy_events: list[dict] = []
        self.partial_events: list[dict] = []
        self.annotation_load_error = ""
        super().__init__(config_path, None)
        self.setWindowTitle("猪只姿态与关系标注 · 纯人工")
        self.fps_input.editingFinished.connect(self.validate_fps)
        self.update_labels()
        if initial_dir:
            self.path_input.setText(initial_dir)
            self.load_selected_dir()

    def build_ui(self) -> None:
        super().build_ui()
        self.setMinimumSize(1080, 680)
        self.canvas.setMinimumSize(400, 260)
        self.timeline.setMinimumHeight(115)
        self.main_splitter = next(
            s
            for s in self.centralWidget().findChildren(QSplitter)
            if s.orientation() == Qt.Horizontal
        )
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setHandleWidth(6)
        self.main_splitter.widget(0).setMinimumWidth(155)
        self.main_splitter.widget(0).setMaximumWidth(240)
        self.main_splitter.widget(2).setMaximumWidth(16777215)
        self.main_splitter.widget(2).setMinimumWidth(440)
        self.main_splitter.setSizes([185, 900, 650])
        root = self.centralWidget().layout()
        summary = root.itemAt(1).widget()
        summary.layout().removeWidget(self.frame_counter_label)
        self.frame_counter_label.setMinimumWidth(90)
        self.frame_counter_label.setObjectName("valueChip")
        root.itemAt(0).widget().layout().addWidget(self.frame_counter_label)
        summary.hide()
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)
        available = self.screen().availableGeometry()
        self.resize(min(1800, available.width() - 30), min(1000, available.height() - 50))

    def apply_styles(self) -> None:
        super().apply_styles()
        self.setStyleSheet(
            self.styleSheet()
            + """
            QPushButton { padding: 3px 7px; min-height: 20px; border-radius: 5px; }
            QLineEdit, QComboBox { padding: 3px 5px; border-radius: 5px; }
            QTabBar::tab { padding: 5px 9px; }
            QTreeWidget::item { padding: 4px 3px; }
            QToolButton { padding: 2px 4px; text-align: left; }
        """
        )

    @staticmethod
    def button(text, callback, role="") -> QPushButton:
        button = QPushButton(text)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        if role:
            button.setProperty("role", role)
        return button

    @staticmethod
    def button_rows(layout, buttons) -> None:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        for index, button in enumerate(buttons):
            grid.addWidget(button, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

    @staticmethod
    def collapsible(layout, text, widget, expanded=False):
        toggle = QToolButton()
        toggle.setText(text)
        toggle.setCheckable(True)
        toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        toggle.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        toggle.setChecked(expanded)
        widget.setVisible(expanded)

        def changed(checked):
            widget.setVisible(checked)
            toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)

        toggle.toggled.connect(changed)
        layout.addWidget(toggle)
        layout.addWidget(widget)
        return toggle

    @staticmethod
    def configure_result_table(tree, widths, stretch_column=1) -> None:
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        tree.setWordWrap(True)
        tree.setTextElideMode(Qt.ElideNone)
        tree.setHorizontalScrollMode(QTreeWidget.ScrollPerPixel)
        tree.setMinimumHeight(150)
        header = tree.header()
        header.setStretchLastSection(False)
        header.setSectionsMovable(True)
        for index, width in enumerate(widths):
            header.setSectionResizeMode(index, QHeaderView.Interactive)
            tree.setColumnWidth(index, width)
        header.setSectionResizeMode(stretch_column, QHeaderView.Stretch)

    def build_left_panel(self) -> QWidget:
        panel = QFrame()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(5)
        self.show_masks = QCheckBox("显示实例分割轮廓")
        self.show_masks.setChecked(True)
        self.show_masks.toggled.connect(lambda: self.canvas.update())
        self.show_masks.setText("SEG")
        self.show_relations = QCheckBox("行为")
        self.show_relations.setToolTip("显示行为状态与关系箭头")
        self.show_relations.setChecked(True)
        self.show_relations.toggled.connect(lambda: self.canvas.update())
        self.show_postures = QCheckBox("姿态")
        self.show_postures.setChecked(True)
        self.show_postures.toggled.connect(lambda: self.canvas.update())
        self.annotation_status = QLabel("尚未打开帧目录")
        self.annotation_status.setWordWrap(True)
        self.relation_status = QLabel("当前帧尚无关系结果")
        self.relation_status.hide()
        row = QHBoxLayout()
        for check in (self.show_masks, self.show_relations, self.show_postures):
            row.addWidget(check)
        layout.addLayout(row)
        layout.addWidget(self.annotation_status)
        self.track_filter_input = QLineEdit()
        self.track_filter_input.setPlaceholderText("筛选猪只 ID")
        self.track_filter_input.setClearButtonEnabled(True)
        self.track_filter_input.textChanged.connect(self.apply_track_filter)
        layout.addWidget(self.track_filter_input)
        self.track_tree = QTreeWidget()
        self.track_tree.setHeaderLabels(["猪 ID / 帧数", "可见区间", "状态"])
        self.track_tree.setRootIsDecorated(False)
        self.track_tree.setUniformRowHeights(True)
        self.track_tree.itemSelectionChanged.connect(self.on_track_selection_changed)
        self.track_tree.setColumnHidden(2, True)
        self.track_tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.track_tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        layout.addWidget(self.track_tree, 1)
        return panel

    def build_right_panel(self) -> QWidget:
        panel = QScrollArea()
        panel.setWidgetResizable(True)
        panel.setFrameShape(QFrame.NoFrame)
        content = QFrame()
        panel.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setSizeConstraint(QLayout.SetMinimumSize)
        layout.setContentsMargins(6, 6, 6, 6)
        self.tabs = WorkspaceTabs()
        layout.addWidget(self.tabs)
        page = QWidget()
        body = QVBoxLayout(page)
        state = QFormLayout()
        self.selected_track_value = QLabel("")
        self.current_time_value = QLabel("0.000")
        self.pending_label = QLabel("未标记区间")
        self.pending_label.setWordWrap(True)
        current = QHBoxLayout()
        current.addWidget(self.selected_track_value)
        current.addWidget(self.current_time_value)
        state.addRow("主体 / 秒", current)
        state.addRow(self.pending_label)
        body.addLayout(state)
        form = QFormLayout()
        self.event_form = form
        self.dimension_combo = QComboBox()
        self.dimension_combo.addItem("个体姿态", "posture")
        self.dimension_combo.addItem("交互关系", "relation")
        self.dimension_combo.setToolTip("关系由选中的主体指向目标，攻击方向需分别标注。")
        self.behavior_combo = QComboBox()
        self.target_combo = QComboBox()
        self.state_combo = QComboBox()
        for key, label in data.STATES:
            self.state_combo.addItem(label, key)
        self.confidence_combo = QComboBox()
        for key, label in desktop.CONFIDENCES:
            self.confidence_combo.addItem(label, key)
        self.annotator_input = QLineEdit()
        self.notes_input = QTextEdit()
        self.notes_input.setMaximumHeight(42)
        form.addRow("标注维度", self.dimension_combo)
        form.addRow("姿态 / 关系", self.behavior_combo)
        form.addRow("目标实例", self.target_combo)
        form.addRow("关系判断", self.state_combo)
        compact = QHBoxLayout()
        compact.addWidget(self.confidence_combo)
        self.annotator_input.setPlaceholderText("标注人（可选）")
        compact.addWidget(self.annotator_input)
        form.addRow("置信 / 标注人", compact)
        form.addRow("备注", self.notes_input)
        body.addLayout(form)
        buttons = QHBoxLayout()
        self.start_button = QPushButton("标记开始 [")
        self.end_button = QPushButton("标记结束 ]")
        self.start_button.clicked.connect(self.mark_start)
        self.end_button.clicked.connect(self.mark_end)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.end_button)
        body.addLayout(buttons)
        row = QHBoxLayout()
        self.clear_button = QPushButton("清除待结束")
        self.jump_button = QPushButton("跳到起点")
        self.clear_button.clicked.connect(self.clear_pending)
        self.jump_button.clicked.connect(self.jump_to_pending)
        row.addWidget(self.clear_button)
        row.addWidget(self.jump_button)
        body.addLayout(row)
        self.save_frame_button = QPushButton("保存当前帧")
        self.save_frame_button.clicked.connect(self.save_current_frame)
        self.only_selected_events_check = QCheckBox("仅显示当前主体的事件")
        self.only_selected_events_check.setChecked(True)
        self.only_selected_events_check.toggled.connect(self.render_event_list)
        body.addWidget(self.only_selected_events_check)
        self.event_tree = QTreeWidget()
        self.event_tree.setHeaderLabels(["姿态 / 关系", "目标 / 判断", "起止秒", "复核"])
        self.event_tree.setRootIsDecorated(False)
        self.configure_result_table(self.event_tree, [150, 160, 110, 80])
        self.event_tree.itemSelectionChanged.connect(self.on_event_selection_changed)
        body.addWidget(self.event_tree, 1)
        self.legacy_edit_button = self.button("编辑选中标注", self.edit_selected_event)
        self.button_rows(body, [self.save_frame_button, self.legacy_edit_button])
        self.event_tree.itemDoubleClicked.connect(lambda *_: self.edit_selected_event())
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        self.button_rows(
            advanced_layout,
            [
                self.button("编辑整段", self.edit_selected_event),
                self.button("删除整段", self.delete_selected_event),
            ],
        )
        self.collapsible(body, "整段编辑 / 删除", advanced)
        self.tabs.addTab(page, "标注")
        self.build_visualization_tab()
        self.build_facility_tab()
        self.update_tab_layout()
        self.tabs.currentChanged.connect(self.update_tab_layout)
        self.legacy_view = QTextEdit(self)
        self.legacy_view.setReadOnly(True)
        self.legacy_view.hide()
        self.dimension_combo.currentIndexChanged.connect(self.change_dimension)
        self.behavior_combo.currentIndexChanged.connect(self.refresh_targets)
        self.change_dimension()
        self.tabs.setCurrentIndex(0)
        return panel

    def update_tab_layout(self) -> None:
        for index in range(self.tabs.count()):
            page = self.tabs.widget(index)
            page.layout().setSizeConstraint(QLayout.SetNoConstraint)
            policy = (
                QSizePolicy.Preferred if index == self.tabs.currentIndex() else QSizePolicy.Ignored
            )
            page.setSizePolicy(QSizePolicy.Expanding, policy)
        self.tabs.updateGeometry()

    def build_visualization_tab(self) -> None:
        self.visualization_page = QWidget()
        layout = QVBoxLayout(self.visualization_page)
        form = QHBoxLayout()
        self.visual_state_filter = QComboBox()
        for text, key in (
            ("只显示明确发生", "present"),
            ("发生 + 无法判断", "not_absent"),
            ("全部判断（含明确未发生）", "all"),
        ):
            self.visual_state_filter.addItem(text, key)
        self.visual_review_filter = QComboBox()
        for text, key in (
            ("全部标注", "all"),
            ("仅待复核", "needs_review"),
            ("仅已确认", "confirmed"),
            ("仅待补充字段", "needs_completion"),
        ):
            self.visual_review_filter.addItem(text, key)
        form.addWidget(self.visual_state_filter, 1)
        form.addWidget(self.visual_review_filter, 1)
        layout.addLayout(form)
        self.visual_selected_only = QCheckBox("仅选中主体")
        layout.addWidget(self.visual_selected_only)
        self.visual_summary = QLabel("尚无当前帧关系")
        self.visual_summary.setWordWrap(True)
        layout.addWidget(self.visual_summary)
        self.scene_graph = visual.SceneGraphWidget()
        self.scene_graph.eventClicked.connect(self.activate_visual_relation)
        self.graph_toggle = self.collapsible(layout, "节点关系图（可展开）", self.scene_graph)
        self.visual_relation_tree = QTreeWidget()
        self.visual_relation_tree.setHeaderLabels(["主体", "关系", "目标", "判断 / 复核", "置信"])
        self.configure_result_table(self.visual_relation_tree, [65, 85, 95, 170, 70], 2)
        self.visual_relation_tree.itemSelectionChanged.connect(self.select_visual_relation)
        self.visual_relation_tree.itemDoubleClicked.connect(
            lambda *_: self.correct_selected_annotation()
        )
        layout.addWidget(self.visual_relation_tree, 1)
        self.visual_evidence = QTextEdit()
        self.visual_evidence.setReadOnly(True)
        self.visual_evidence.setMaximumHeight(65)
        self.collapsible(layout, "标注详情", self.visual_evidence)
        self.button_rows(layout, [self.button("导出当前图 PNG", self.export_visualization)])
        for control in (self.visual_state_filter, self.visual_review_filter):
            control.currentIndexChanged.connect(self.refresh_relation_visualization)
        self.visual_selected_only.toggled.connect(self.refresh_relation_visualization)
        self.tabs.addTab(self.visualization_page, "关系图")

    def selected_annotation(self) -> tuple[dict | None, int]:
        row = self.event_row(self.active_event_id)
        frame = self.frame_index + 1
        if row and (not int(row["start_frame"]) <= frame <= int(row["end_frame"])):
            frame = int(row["start_frame"])
        return (row, frame)

    def apply_human_correction(self, original, replacement, frame, scope):
        """Save a nullable-compatible correction without any inference/audit service."""
        row = dict(replacement)
        updated = [r for r in self.events if r["event_id"] != original["event_id"]]
        if scope == "frame":
            if not int(original["start_frame"]) <= frame <= int(original["end_frame"]):
                self.set_status("当前帧不在所选区间内。")
                return False
            updated.extend(legacy.remaining_parts(original, frame, frame, self.fps()))
            row.update(
                event_id=uuid.uuid4().hex,
                start_frame=str(frame),
                end_frame=str(frame),
                start_sec=f"{(frame - 1) / self.fps():.6f}",
                end_sec=f"{(frame - 1) / self.fps():.6f}",
            )
        row.update(source="manual_correction", review_status="confirmed")
        previous_log = self.correction_log
        try:
            size = self.frame_image_size(frame - 1)
            facilities = self.facilities_at_frame(frame, size.width(), size.height())
            data.validate_event(row, set(self.track_summary), facilities, self.duration_seconds())
            if data.overlap_conflict(
                row, updated + self.partial_events + self.legacy_conflict_rows()
            ):
                raise ValueError("修正后与其他标注冲突；不会覆盖已有标注。")
            self.correction_log = previous_log + [
                {"frame": frame, "scope": scope, "before": dict(original), "after": dict(row)}
            ]
            self.write_all_events(updated + [row])
        except (ValueError, OSError) as exc:
            self.correction_log = previous_log
            self.set_status(f"人工修正未保存：{exc}")
            return False
        self.events = updated + [row]
        self.active_event_id, self.selected_track_id = row["event_id"], row["track_id"]
        self.rebuild_event_indices()
        self.update_labels()
        self.render_event_list()
        self.timeline.update()
        self.set_status("已保存人工修正。")
        return True

    def current_visualization(self) -> dict:
        result = {"objects": [], "relations": [], "postures": [], "unresolved": []}
        if not self.frames:
            return result
        size = self.frame_image_size(self.frame_index)
        objects = [
            {
                "instance_id": f"pig:{r.track_id}",
                "label": "pig",
                "box": [r.x, r.y, r.x + r.w, r.y + r.h],
                "polygon": r.points,
                "polygons": r.polygons,
            }
            for r in self.visible_tracks()
        ]
        facilities = self.facilities_at_frame(self.frame_index + 1, size.width(), size.height())
        facilities = [
            f
            for f in facilities
            if (f.get("image_width"), f.get("image_height")) == (size.width(), size.height())
        ]
        objects.extend(data.facility_objects(facilities, size.width(), size.height()))
        result = visual.annotations_at_frame(self.events, objects, self.frame_index + 1, self.fps())
        result["objects"] = objects
        result["legacy_behaviors"] = [
            row
            for row in self.legacy_rows()
            if int(row["start_frame"]) <= self.frame_index + 1 <= int(row["end_frame"])
        ]
        result["incomplete_annotations"] = [
            row
            for row in self.partial_rows()
            if int(row["start_frame"]) <= self.frame_index + 1 <= int(row["end_frame"])
        ]
        return result

    def displayed_relations(self, snapshot: dict) -> list[dict]:
        return visual.filter_relations(
            snapshot["relations"],
            self.visual_state_filter.currentData(),
            self.visual_review_filter.currentData(),
            f"pig:{self.selected_track_id}"
            if self.visual_selected_only.isChecked() and self.selected_track_id
            else "",
        )

    def displayed_legacy(self, snapshot: dict) -> list[dict]:
        if self.visual_review_filter.currentData() == "needs_review":
            return []
        return [
            row
            for row in snapshot.get("legacy_behaviors", [])
            + snapshot.get("incomplete_annotations", [])
            if not self.visual_selected_only.isChecked()
            or not self.selected_track_id
            or row["track_id"] in {"", self.selected_track_id}
        ]

    def displayed_activities(self, snapshot: dict) -> list[dict]:
        return visual.filter_relations(
            snapshot.get("activities", []),
            self.visual_state_filter.currentData(),
            self.visual_review_filter.currentData(),
            f"pig:{self.selected_track_id}"
            if self.visual_selected_only.isChecked() and self.selected_track_id
            else "",
        )

    def refresh_relation_visualization(self) -> None:
        if not hasattr(self, "visual_relation_tree") or not hasattr(self, "frames"):
            return
        snapshot = self.current_visualization()
        rows = self.displayed_relations(snapshot)
        activities = self.displayed_activities(snapshot)
        all_behaviors = snapshot["relations"] + snapshot.get("activities", [])
        counts = {
            state: sum(r["state"] == state for r in all_behaviors) for state in data.STATE_LABELS
        }
        summary = (
            f"#{self.frame_index + 1} · 发生 {counts['present']} / 无法判断 {counts['unknown']} / "
            f"未发生 {counts['absent']} · 显示 {len(rows) + len(activities)}"
            if self.frames
            else "未打开片段"
        )
        if snapshot["unresolved"]:
            summary += f" · 实例不可见 {len(snapshot['unresolved'])}"
        self.relation_status.setText(summary)
        self.visual_summary.setText(summary)
        names = {obj["instance_id"]: visual.object_name(obj) for obj in snapshot["objects"]}
        self.visual_relation_tree.blockSignals(True)
        self.visual_relation_tree.clear()
        for row in rows + activities:
            label = catalog.label_name(row) or data.LABELS.get(row["predicate"], row["predicate"])
            target_name = names.get(row.get("object_id"), "无需客体")
            triple = f"{names[row['subject_id']]} → {label} → {target_name}"
            item = QTreeWidgetItem(
                [
                    names[row["subject_id"]],
                    label,
                    target_name,
                    f"{data.STATE_LABELS[row['state']]} / {visual.review_label(row)}",
                    visual.CONFIDENCE_LABELS.get(row.get("confidence"), "未知"),
                ]
            )
            item.setData(0, Qt.UserRole, row["event_id"])
            item.setToolTip(0, triple + "\n" + row.get("evidence", ""))
            item.setForeground(0, visual.edge_style(row)[0])
            self.visual_relation_tree.addTopLevelItem(item)
            if row["event_id"] == self.active_event_id:
                self.visual_relation_tree.setCurrentItem(item)
        for row in self.displayed_legacy(snapshot):
            item = QTreeWidgetItem(
                [
                    f"猪 {row['track_id']}" if row["track_id"] else "主体待补充",
                    legacy.label(row) + ("（旧）" if row["dimension"] == "legacy_behavior" else ""),
                    row.get("object_id") or "待补充 / 不适用",
                    "原人工标注 · 待补充"
                    if row["dimension"] == "legacy_behavior"
                    else "已保存 · 待补充字段",
                    row.get("confidence", ""),
                ]
            )
            item.setData(0, Qt.UserRole, row["event_id"])
            item.setToolTip(0, legacy.detail(row))
            item.setForeground(0, QColor("#b45309"))
            self.visual_relation_tree.addTopLevelItem(item)
            if row["event_id"] == self.active_event_id:
                self.visual_relation_tree.setCurrentItem(item)
        self.visual_relation_tree.blockSignals(False)
        if snapshot.get("legacy_behaviors"):
            summary += f" · 旧标注 {len(snapshot['legacy_behaviors'])}"
        if snapshot.get("incomplete_annotations"):
            summary += f" · 待补充 {len(snapshot['incomplete_annotations'])}"
        self.relation_status.setText(summary)
        self.visual_summary.setText(summary)
        self.scene_graph.set_graph(snapshot["objects"], rows, self.active_event_id)
        self.show_visual_relation_details()
        self.canvas.update()

    def select_visual_relation(self) -> None:
        item = self.visual_relation_tree.currentItem()
        if item:
            self.activate_event(item.data(0, Qt.UserRole))
        self.show_visual_relation_details()

    def activate_visual_relation(self, event_id: str) -> None:
        self.activate_event(event_id)
        self.tabs.setCurrentWidget(self.visualization_page)

    def show_visual_relation_details(self) -> None:
        item = self.visual_relation_tree.currentItem()
        row = self.event_row(item.data(0, Qt.UserRole)) if item else None
        if row is None:
            active = self.event_row(self.active_event_id)
            if active and int(active["start_frame"]) <= self.frame_index + 1 <= int(
                active["end_frame"]
            ):
                row = active
        source = (
            "人工修正"
            if row and row.get("source") == "manual_correction"
            else row.get("model") or row.get("source", "manual")
            if row
            else ""
        )
        self.visual_evidence.setPlainText(
            f"来源：{source} · {visual.review_label(row)}\n"
            f"证据：{row.get('evidence') or row.get('notes') or '未填写'}"
            if row
            else "点击关系箭头或三元组查看证据；箭头由主体指向目标。"
        )

    def rebuild_event_indices(self) -> None:
        super().rebuild_event_indices()
        self.refresh_relation_visualization()

    def legacy_rows(self) -> list[dict]:
        return legacy.views(self.legacy_events, self.fps(), len(self.frames)) if self.frames else []

    def partial_rows(self) -> list[dict]:
        return legacy.partial_views(self.partial_events)

    def event_row(self, event_id: str) -> dict | None:
        return super().event_row(event_id) or next(
            (
                row
                for row in self.legacy_rows() + self.partial_rows()
                if row["event_id"] == event_id
            ),
            None,
        )

    def selected_track_events(self) -> list[dict]:
        return sorted(
            super().selected_track_events()
            + [
                row
                for row in self.legacy_rows() + self.partial_rows()
                if self.selected_track_id and row["track_id"] == self.selected_track_id
            ],
            key=lambda row: float(row["start_sec"]),
        )

    def edit_legacy_annotation(self, row: dict | None = None) -> None:
        if isinstance(row, bool):
            row = None
        if self.pending_start:
            self.set_status("请先停止推理并结束当前待保存区间，再编辑标注。")
            return
        row = row or self.event_row(self.active_event_id)
        if not row or row.get("dimension") not in {"legacy_behavior", "partial_annotation"}:
            self.set_status("请在标注列表或关系图表格中选中一条待编辑标注，或直接双击它。")
            return
        frame = self.frame_index + 1
        if not int(row["start_frame"]) <= frame <= int(row["end_frame"]):
            frame = int(row["start_frame"])
            self.seek_seconds((frame - 1) / self.fps())
        dialog = LegacyCompletionDialog(self, row, self.current_visualization()["objects"], frame)
        if dialog.exec() == QDialog.Accepted:
            self.apply_legacy_completion(
                row, dialog.fields(), *dialog.bounds(), notes=dialog.notes.toPlainText().strip()
            )

    def apply_legacy_completion(
        self, row: dict, fields: dict, first: int, last: int, *, notes=""
    ) -> bool:
        previous_legacy = self.legacy_events
        previous_partial = self.partial_events
        try:
            converted = legacy.candidate(
                row,
                fields,
                first,
                last,
                fps=self.fps(),
                clip_id=self.current_clip_id(),
                camera_id=self.camera_id_value,
                notes=notes,
            )
            updated_partial = list(previous_partial)
            if row["dimension"] == "partial_annotation":
                original = next(r for r in previous_partial if r["event_id"] == row["event_id"])
                updated_partial = [r for r in previous_partial if r["event_id"] != row["event_id"]]
                updated_partial += legacy.remaining_parts(original, first, last, self.fps())
                updated_legacy = previous_legacy
            else:
                if (
                    legacy.identity(previous_legacy[row["_legacy_index"]])
                    != row["_legacy_identity"]
                ):
                    raise ValueError("旧标注已变化，请重新选择后编辑。")
                updated_legacy = legacy.supplement(
                    previous_legacy, row, fields, first, last, linked_event_id=converted["event_id"]
                )
            self.parse_frame_if_needed(first)
            pixmap = self.get_base_pixmap(first - 1)
            facilities = self.facilities_at_frame(first, pixmap.width(), pixmap.height())
            data.validate_event(
                converted, set(self.track_summary), facilities, self.duration_seconds()
            )
            legacy_remaining = [
                dict(r, clip_id=self.current_clip_id())
                for r in legacy.views(updated_legacy, self.fps(), len(self.frames))
            ]
            if data.overlap_conflict(converted, self.events + updated_partial + legacy_remaining):
                raise ValueError("与已有标注冲突，请修改已有条目；不会覆盖已有标签。")
            if data.is_partial_annotation(converted):
                updated_partial.append(converted)
                updated_events = list(self.events)
            else:
                updated_events = self.events + [converted]
            self.commit_annotation_state(
                updated_events, partial_events=updated_partial, legacy_events=updated_legacy
            )
        except (ValueError, OSError, IndexError, KeyError, StopIteration) as exc:
            self.set_status("标注未保存：" + str(exc))
            return False
        self.locked_fps = self.fps()
        self.active_event_id = converted["event_id"]
        self.rebuild_event_indices()
        self.update_labels()
        self.render_event_list()
        self.canvas.update()
        self.timeline.update()
        self.set_status(
            "已按新版格式保存；未填写字段保留为空。"
            if data.is_partial_annotation(converted)
            else "已保存人工确认的新版标注。"
        )
        return True

    def relation_at_position(self, point: QPointF) -> str | None:
        if not self.show_relations.isChecked() and (not self.show_postures.isChecked()):
            return None
        hits = self.relation_hit_regions + self.legacy_hit_regions
        for part in ("label_rect", "path"):
            for hit in reversed(hits):
                if hit[part].contains(point):
                    return hit["event_id"]
        return None

    def visualization_image(self):
        image = self.get_base_pixmap(self.frame_index).toImage().copy()
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        snapshot = self.current_visualization()
        color_lookup = getattr(self, "object_display_color", None)
        bounds = QRectF(image.rect())
        anchors = {o["instance_id"]: visual.instance_anchor(o) for o in snapshot["objects"]}
        if self.show_masks.isChecked():
            for obj in snapshot["objects"]:
                color = QColor(
                    color_lookup(obj)
                    if color_lookup
                    else "#38bdf8"
                    if obj["label"] == "pig"
                    else "#fbbf24"
                )
                painter.setPen(QPen(color, 2))
                fill = QColor(color)
                fill.setAlpha(35)
                painter.setBrush(fill)
                for part in obj.get("polygons") or ([obj["polygon"]] if obj.get("polygon") else []):
                    painter.drawPolygon(QPolygonF([QPointF(*p) for p in part]))
                painter.setBrush(Qt.NoBrush)
        visual.draw_instance_labels(
            painter,
            snapshot["objects"],
            snapshot["postures"],
            anchors,
            bounds,
            self.show_postures.isChecked(),
            color_lookup=color_lookup,
        )
        badge_rows = snapshot["postures"] if color_lookup and self.show_postures.isChecked() else []
        if self.show_relations.isChecked():
            badge_rows = badge_rows + self.displayed_activities(snapshot)
        badges = visual.draw_posture_badges(painter, badge_rows, anchors, bounds)
        if self.show_relations.isChecked() or self.show_postures.isChecked():
            visual.draw_legacy_labels(
                painter,
                self.displayed_legacy(snapshot),
                anchors,
                bounds,
                posture_subjects=[b["subject_id"] for b in badges],
            )
        if self.show_relations.isChecked():
            visual.draw_relation_edges(
                painter, self.displayed_relations(snapshot), anchors, bounds, self.active_event_id
            )
        painter.setPen(QColor("#ffffff"))
        painter.fillRect(QRectF(0, 0, image.width(), 30), QColor(15, 23, 42, 235))
        painter.drawText(
            QRectF(8, 0, image.width() - 16, 30),
            Qt.AlignVCenter,
            f"第 {self.frame_index + 1} 帧 · {self.current_time():.3f}s | 类别颜色与时间轴一致",
        )
        painter.end()
        return image

    def export_visualization(self) -> None:
        if not self.frames:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出当前帧 SEG 与关系箭头",
            str(self.frame_dir.parent / f"{self.frames[self.frame_index].stem}__relations.png"),
            "PNG (*.png)",
        )
        if not path:
            return
        target = Path(path)
        if not target.suffix:
            target = target.with_suffix(".png")
        if target.suffix.casefold() != ".png" or any(
            target.resolve() in {p.resolve(), p.with_suffix(".json").resolve()} for p in self.frames
        ):
            self.set_status("请选择新的 PNG 文件，不能覆盖原始图片或标注。")
            return
        output = QSaveFile(str(target))
        if (
            not output.open(QIODevice.WriteOnly)
            or not self.visualization_image().save(output, "PNG")
            or (not output.commit())
        ):
            output.cancelWriting()
            self.set_status(f"可视化导出失败：{output.errorString()}")
            return
        self.set_status(f"已导出当前帧 SEG 与关系可视化：{target}")

    def build_facility_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.camera_input = QLineEdit("default")
        self.camera_input.editingFinished.connect(self.change_camera)
        layout.addWidget(QLabel("机位"))
        layout.addWidget(self.camera_input)
        self.button_rows(
            layout,
            [
                self.button("首帧 SEG / 确认", self.edit_facilities),
                self.button("同步设施到全部帧", self.propagate_facilities),
            ],
        )
        self.propagation_status = QLabel("首帧描绘 SEG 后同步。")
        self.propagation_status.setWordWrap(True)
        self.propagation_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.propagation_status)
        self.facility_label = QLabel("未载入设施")
        self.facility_label.setWordWrap(True)
        layout.addWidget(self.facility_label)
        exports = [
            self.button("导出 JSON", self.export_annotations_json),
            self.button("导出合并 CSV", self.export_current_csv),
            self.button("导出 JSONL", self.export_graphs),
            self.button("旧标注原文", self.show_legacy_annotations),
        ]
        self.button_rows(layout, exports)
        self.confirmed_only_export = QCheckBox("仅导出人工确认标签")
        self.confirmed_only_export.setChecked(True)
        self.confirmed_only_export.setToolTip("取消勾选将同时导出已有的待复核标注。")
        layout.addWidget(self.confirmed_only_export)
        layout.addStretch()
        self.tabs.addTab(page, "设施 / 导出")

    def show_legacy_annotations(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("旧标注（只读）")
        dialog.resize(750, 500)
        body = QVBoxLayout(dialog)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(self.legacy_view.toPlainText())
        body.addWidget(text)
        body.addWidget(self.button("关闭", dialog.accept))
        dialog.exec()

    def change_dimension(self) -> None:
        previous = self.behavior_combo.currentData()
        self.behavior_combo.blockSignals(True)
        self.behavior_combo.clear()
        relation = self.dimension_combo.currentData() == "relation"
        for key, label in data.BEHAVIORS if relation else data.POSTURES:
            self.behavior_combo.addItem(label, key)
        index = self.behavior_combo.findData(previous)
        if index >= 0:
            self.behavior_combo.setCurrentIndex(index)
        self.behavior_combo.blockSignals(False)
        self.event_form.setRowVisible(self.target_combo, relation)
        self.event_form.setRowVisible(self.state_combo, relation)
        self.target_signature = None
        self.refresh_targets()

    def refresh_targets(self, *_args) -> None:
        if not hasattr(self, "target_combo"):
            return
        predicate = self.behavior_combo.currentData()
        signature = (
            predicate,
            self.selected_track_id,
            len(self.track_summary),
            tuple((f["instance_id"], f["class"]) for f in self.facilities),
        )
        if signature == self.target_signature:
            return
        self.target_signature = signature
        previous = self.target_combo.currentData()
        self.target_combo.clear()
        expected = data.BEHAVIOR_TARGET_CLASSES.get(predicate)
        target_needed = self.dimension_combo.currentData() == "relation" and expected != "none"
        self.event_form.setRowVisible(self.target_combo, target_needed)
        self.target_combo.setEnabled(target_needed)
        if expected == "none":
            self.target_combo.addItem("无需客体", None)
        if expected == "pig":
            for pig in sorted(self.track_summary, key=lambda v: (len(v), v)):
                if pig != self.selected_track_id:
                    self.target_combo.addItem(f"猪 {pig}", f"pig:{pig}")
        else:
            for facility in self.facilities:
                if facility["class"] == expected:
                    self.target_combo.addItem(
                        facility["instance_id"], f"facility:{facility['instance_id']}"
                    )
        index = self.target_combo.findData(previous)
        if index >= 0:
            self.target_combo.setCurrentIndex(index)

    def annotation_directory(self):
        return self.frame_dir.parent

    def paths(self) -> dict[str, Path]:
        paths = annotation_store.paths(self.frame_dir)
        if self.output_path:
            paths["annotations"] = self.output_path
        return paths

    def apply_annotation_document(self, document: dict) -> None:
        """Load editable rows without sharing mutable lists with the saved snapshot."""
        rows = annotation_store.events(document)
        self.annotation_document = document
        self.events = [row for row in rows if not data.is_partial_annotation(row)]
        self.partial_events = [row for row in rows if data.is_partial_annotation(row)]
        self.legacy_events = deepcopy(document["legacy_behaviors"])
        self.correction_log = deepcopy(document["manual_corrections"])

    def load_selected_dir(self) -> None:
        self.play_timer.stop()
        previous = self.clip_generation
        super().load_selected_dir()
        if previous != self.clip_generation and self.annotation_load_error:
            self.set_status("标注载入失败，已禁止覆盖保存：" + self.annotation_load_error)

    def load_events(self) -> None:
        self.clip_generation += 1
        self.frame_facility_cache.clear()
        prefix = self.annotation_directory() / self.current_clip_id()
        self.output_path = annotation_store.paths(prefix)["annotations"]
        self.annotation_load_error = ""
        try:
            document, self.annotation_file_exists = run_disk_task(
                self,
                "正在载入片段标注…",
                partial(
                    annotation_store.load_clip,
                    prefix,
                    require_existing=prefix != self.frame_dir,
                    camera_id=self.camera_id_value,
                    fps=self.fps(),
                    frame_count=len(self.frames),
                    frames_directory=self.frame_dir.name,
                ),
            )
        except (ValueError, OSError, TypeError, KeyError) as exc:
            self.annotation_load_error = str(exc)
            self.events = []
            self.legacy_events = []
            self.partial_events = []
            self.annotation_document = {}
            self.legacy_view.setPlainText("标注载入失败，已禁止覆盖保存：" + str(exc))
            self.set_status(self.legacy_view.toPlainText())
            return
        self.apply_annotation_document(document)
        metadata = document
        cameras = {row["camera_id"] for row in self.events if row.get("camera_id")}
        if len(cameras) == 1:
            self.camera_id_value = next(iter(cameras))
        else:
            self.camera_id_value = metadata.get("camera_id", self.camera_id_value)
        fps_values = {float(row["fps"]) for row in self.events if row.get("fps")}
        self.locked_fps = (
            next(iter(fps_values))
            if len(fps_values) == 1
            else float(metadata["fps"])
            if self.legacy_events or self.partial_events
            else None
        )
        if self.locked_fps:
            self.fps_input.setText(str(self.locked_fps))
        elif metadata.get("fps"):
            self.fps_input.setText(str(metadata["fps"]))
        self.reload_facilities()
        self.camera_input.setText(self.camera_id_value)
        legacy = self.legacy_events
        self.legacy_view.setPlainText(
            "旧版行为已显示在主列表和画面中，编辑保存后直接使用新版格式；下方保留原始内容。\n\n"
            + (
                "\n".join(
                    f"猪 {r.get('track_id')} · {r.get('behavior_type')} · "
                    f"{r.get('start_sec')}–{r.get('end_sec')}s · {r.get('notes', '')}"
                    for r in legacy
                )
                if legacy
                else "此片段没有旧版行为标注。"
            )
        )

    def facility_path(self) -> Path:
        return resolve_project_path(
            self.config, self.config.get("facilities_file", "configs/facilities.json")
        )

    def reload_facilities(self) -> None:
        payload = desktop.read_json(self.facility_path()) or {}
        camera = payload.get("cameras", {}).get(self.camera_id_value, {})
        configured = camera.get("facilities", [])
        self.facilities_pending_sync = bool(camera.get("facilities_pending_sync"))
        self.removed_facilities = frozenset(
            (item["instance_id"], item["class"])
            for item in camera.get("pending_removals", {}).get(str(self.frame_dir), [])
        )
        first = []
        if self.frames:
            size = self.frame_image_size(0)
            first = self.read_frame_facilities(1, size.width(), size.height())
        registry = {f["instance_id"]: f for f in configured}
        for facility in first:
            if (facility["instance_id"], facility["class"]) in self.removed_facilities:
                continue
            existing = registry.get(facility["instance_id"])
            if existing and self.facilities_pending_sync:
                continue
            if facility.get("needs_segmentation") and existing:
                try:
                    normalized_segmentation(existing)
                    continue
                except ValueError:
                    pass
            registry[facility["instance_id"]] = facility
        self.facilities, self.facility_drafts = ([], [])
        for facility in registry.values():
            try:
                normalized = normalized_segmentation(facility)
            except ValueError:
                self.facility_drafts.append(
                    dict(facility, confirmed=False, needs_segmentation=True)
                )
                continue
            if normalized.get("confirmed"):
                self.facilities.append(normalized)
            else:
                self.facility_drafts.append(normalized)
        self.target_signature = None
        self.refresh_targets()
        self.facility_label.setText(
            f"机位 {self.camera_id_value}：{len(self.facilities)} 个已确认 SEG 设施"
            f"（首帧 JSON 含 {len(first)} 个）\n"
            + "\n".join(f"{f['instance_id']} · {f['class']}" for f in self.facilities)
            + (
                f"\n{len(self.facility_drafts)} 个设施待描绘 / 确认 SEG"
                if self.facility_drafts
                else ""
            )
        )

    def change_camera(self) -> None:
        camera = self.camera_input.text().strip() or "default"
        if self.pending_start or (self.events and camera != self.camera_id_value):
            self.camera_input.setText(self.camera_id_value)
            self.set_status("已有事件或待结束事件时不能更换机位；请先完成标注或清理当前片段事件。")
            return
        self.camera_id_value = camera
        self.frame_facility_cache.clear()
        self.reload_facilities()
        self.save_metadata()
        self.canvas.update()

    def edit_facilities(self) -> None:
        if not self.frames:
            self.set_status("请先打开片段。")
            return
        if self.pending_start:
            self.set_status("请先结束或取消标注区间，再修改设施。")
            return
        if getattr(self, "editor_dirty", False) and self.inline_editor.row.get("event_id"):
            if not self.save_inline_edit():
                return
        self.play_timer.stop()
        path = self.facility_path()
        payload = desktop.read_json(path) or {"schema_version": "pig-facilities/1.0", "cameras": {}}
        existing = payload.get("cameras", {}).get(self.camera_id_value, {}).get("facilities", [])
        registry = {f["instance_id"]: f for f in existing}
        registry.update({f["instance_id"]: f for f in self.facility_drafts})
        registry.update({f["instance_id"]: f for f in self.facilities})
        existing = list(registry.values())
        camera = (self.zones or {}).get("cameras", {}).get(self.camera_id_value, {})
        dialog = FacilityEditor(
            self, self.get_base_pixmap(0), self.camera_id_value, existing, camera.get("zones", [])
        )
        dialog.setWindowTitle(f"首帧固定设施标注 · {self.camera_id_value}")
        if dialog.exec() != QDialog.Accepted:
            return
        confirmed = {f"facility:{f['instance_id']}": f for f in dialog.items if f.get("confirmed")}
        removed = self.removed_facilities.union(
            (item["instance_id"], item["class"]) for item in existing
        ).difference((item["instance_id"], item["class"]) for item in dialog.items)
        references = (
            self.events + self.partial_events + [row["_completion"] for row in self.legacy_rows()]
        )
        if getattr(self, "editor_dirty", False):
            references.append(self.inline_editor.fields())
        for event in references:
            object_id = event.get("object_id") or ""
            if not object_id.startswith("facility:"):
                continue
            name = object_id.removeprefix("facility:")
            if not any(item["instance_id"] == name for item in existing):
                continue
            target = confirmed.get(object_id)
            expected = (
                event.get("object_class")
                or (event.get("label_definition") or {}).get("target_class")
                or data.BEHAVIOR_TARGET_CLASSES.get(event.get("predicate"))
            )
            if target is None or (expected and target["class"] != expected):
                QMessageBox.warning(
                    self,
                    "设施仍被引用",
                    f"设施 {name} 仍被引用。请先修改相关行为的目标，或将目标留空。",
                )
                return
        camera_record = payload.setdefault("cameras", {}).setdefault(self.camera_id_value, {})
        camera_record["facilities"] = dialog.items
        camera_record["facilities_pending_sync"] = True
        removals = camera_record.setdefault("pending_removals", {})
        removals[str(self.frame_dir)] = [
            dict(instance_id=name, **{"class": category}) for name, category in sorted(removed)
        ]
        try:
            data.atomic_json(path, payload)
        except OSError as exc:
            self.set_status(f"设施保存失败：{exc}")
            return
        self.reload_facilities()
        self.refresh_facility_views()
        confirmed_items = list(confirmed.values())
        expand = getattr(dialog, "expand_requested", True)
        if expand and (confirmed_items or removed):
            if not self.sync_facility_files(confirmed_items):
                self.set_status("设施草稿已保存，同步失败：" + self.propagation_status.text())
                return
            self.reload_facilities()
            self.refresh_facility_views()
        self.set_status(
            "已保存设施并扩展到全部帧 JSON。"
            if expand and (confirmed_items or removed)
            else "设施草稿已保存。重新打开首帧窗口，点击底部“确认全部设施并扩展到全部帧”。"
        )

    def refresh_facility_views(self):
        self.canvas.update()
        self.refresh_relation_visualization()
        if getattr(self, "workbench_ready", False):
            editor = self.inline_editor
            editor.objects = self.current_visualization()["objects"]
            with QSignalBlocker(editor.target):
                editor.refresh_targets()
            self.update_subject_context()

    def read_frame_facilities(self, frame_number: int, width: int, height: int) -> list[dict]:
        signature = (self.camera_id_value, width, height)
        cached = self.frame_facility_cache.get(frame_number)
        if cached and cached[0] == signature:
            return cached[1]
        self.parse_frame_if_needed(frame_number)
        payload = {"shapes": self.frame_annotations[frame_number].facilities}
        facilities = read_facilities(payload, width, height, self.camera_id_value)
        self.frame_facility_cache[frame_number] = (signature, facilities)
        return facilities

    def facilities_at_frame(self, frame_number: int, width: int, height: int) -> list[dict]:
        registry = {f["instance_id"]: f for f in self.facilities}
        registry.update(
            {
                f["instance_id"]: f
                for f in self.read_frame_facilities(frame_number, width, height)
                if f.get("confirmed")
                and (not f.get("needs_segmentation"))
                and (f["instance_id"], f["class"]) not in self.removed_facilities
            }
        )
        if self.facilities_pending_sync:
            for draft in self.facility_drafts:
                registry.pop(draft["instance_id"], None)
            registry.update({f["instance_id"]: f for f in self.facilities})
        types = {t["key"]: t for t in getattr(self, "custom_target_types", [])}
        return [
            dict(f, target_definition=types[f["class"]]) if f["class"] in types else f
            for f in registry.values()
        ]

    def propagate_facilities(self) -> None:
        if self.facility_drafts:
            self.edit_facilities()
            return
        if self.sync_facility_files(self.facilities):
            self.reload_facilities()
            self.refresh_facility_views()

    def sync_facility_files(self, facilities: list[dict], *, start_frame: int = 1) -> bool:
        if not self.frames:
            self.set_status("请先打开帧目录。")
            return False
        self.play_timer.stop()
        scanning = self.annotation_scan_timer.isActive()
        self.annotation_scan_timer.stop()
        frames = self.frames[start_frame - 1 :]
        self.propagation_status.setText(f"正在检查并同步 {len(frames)} 帧 JSON…")
        self.propagation_status.repaint()
        self.reset_prefetch_queue()
        try:
            result = run_disk_task(
                self,
                "检查、备份并同步设施…",
                partial(
                    propagate_facilities,
                    frames,
                    facilities,
                    self.camera_id_value,
                    removed=self.removed_facilities,
                ),
                with_progress=True,
            )
        except (ValueError, OSError) as exc:
            self.propagation_status.setText(str(exc))
            self.set_status(f"设施同步未完成：{exc}")
            return False
        finally:
            self.frame_facility_cache.clear()
            self.frame_annotations.clear()
            self.base_pixmap_cache.clear()
            self.preview_pixmap_frames.clear()
            self.scaled_pixmap_cache.clear()
            if scanning:
                self.annotation_scan_timer.start(40)
        message = f"共 {result.total} 帧：更新 {result.changed}，新建 JSON {result.created}。"
        if result.backup_dir:
            message += f"\n原文件备份：{result.backup_dir}"
        else:
            message += "设施已一致，无需重复写入。"
        try:
            if start_frame == 1:
                self.clear_synced_facility_drafts(facilities)
        except (OSError, ValueError) as exc:
            message += f"\n设施已写入，但机位模板同步状态未保存：{exc}"
        self.propagation_status.setText(message)
        self.propagation_status.setToolTip(message)
        self.set_status(message.split("\n")[0])
        return True

    def clear_synced_facility_drafts(self, facilities: list[dict]) -> None:
        payload = desktop.read_json(self.facility_path()) or {}
        camera = payload.get("cameras", {}).get(self.camera_id_value, {})
        configured = camera.get("facilities", [])
        if not camera.get("facilities_pending_sync") or any(
            not f.get("confirmed") for f in configured
        ):
            return

        def geometry(items):
            return {
                f["instance_id"]: (f["class"], f["polygons"], f["image_width"], f["image_height"])
                for f in map(normalized_segmentation, items)
            }

        if geometry(configured) == geometry(facilities):
            camera.get("pending_removals", {}).pop(str(self.frame_dir), None)
            camera["facilities_pending_sync"] = bool(camera.get("pending_removals"))
            data.atomic_json(self.facility_path(), payload)
            self.facilities_pending_sync = camera["facilities_pending_sync"]
            self.removed_facilities = frozenset()

    def paint_zones(self, painter) -> None:
        if not self.display_geometry:
            return
        g = self.display_geometry
        size = self.frame_image_size(self.frame_index)
        facilities = self.facilities_at_frame(self.frame_index + 1, size.width(), size.height())
        for facility in facilities:
            if (facility.get("image_width"), facility.get("image_height")) != (
                size.width(),
                size.height(),
            ):
                continue
            painter.setPen(QPen(QColor("#d97706"), 2))
            fill = QColor("#f59e0b")
            fill.setAlpha(40)
            painter.setBrush(fill)
            parts = facility.get("polygons") or [facility["polygon"]]
            for part in parts:
                painter.drawPolygon(
                    QPolygonF(
                        [QPointF(g.x + p[0] * g.scale_x, g.y + p[1] * g.scale_y) for p in part]
                    )
                )
            painter.setBrush(Qt.NoBrush)
            x1, y1 = parts[0][0]
            painter.drawText(
                QPointF(g.x + x1 * g.scale_x, g.y + y1 * g.scale_y + 16), facility["instance_id"]
            )

    def paint_tracks(self, painter) -> None:
        if self.show_masks.isChecked() and self.display_geometry:
            g = self.display_geometry
            for row in self.visible_tracks():
                color = QColor(desktop.color_for_track(row.track_id))
                if row.track_id == self.selected_track_id:
                    color = QColor("#2563eb")
                fill = QColor(color)
                fill.setAlpha(36)
                painter.setPen(QPen(color, 2))
                painter.setBrush(fill)
                for part in row.polygons or ([row.points] if row.points else []):
                    painter.drawPolygon(
                        QPolygonF(
                            [
                                QPointF(
                                    g.x + float(p[0]) * g.scale_x, g.y + float(p[1]) * g.scale_y
                                )
                                for p in part
                            ]
                        )
                    )
                painter.setBrush(Qt.NoBrush)
        super().paint_tracks(painter)
        self.paint_relation_visualization(painter)

    def paint_relation_visualization(self, painter: QPainter) -> None:
        self.relation_hit_regions = []
        self.legacy_hit_regions = []
        if not self.display_geometry:
            return
        if not self.show_relations.isChecked() and (not self.show_postures.isChecked()):
            return
        snapshot = self.current_visualization()
        g = self.display_geometry
        size = self.frame_image_size(self.frame_index)
        bounds = QRectF(g.x, g.y, size.width() * g.scale_x, size.height() * g.scale_y)
        anchors = {}
        for obj in snapshot["objects"]:
            point = visual.instance_anchor(obj)
            anchors[obj["instance_id"]] = QPointF(
                g.x + point.x() * g.scale_x, g.y + point.y() * g.scale_y
            )
        visual.draw_instance_labels(
            painter,
            snapshot["objects"],
            snapshot["postures"],
            anchors,
            bounds,
            self.show_postures.isChecked(),
        )
        self.legacy_hit_regions = visual.draw_legacy_labels(
            painter, self.displayed_legacy(snapshot), anchors, bounds
        )
        if self.show_relations.isChecked():
            self.relation_hit_regions = visual.draw_relation_edges(
                painter, self.displayed_relations(snapshot), anchors, bounds, self.active_event_id
            )

    def update_labels(self) -> None:
        super().update_labels()
        if not hasattr(self, "dimension_combo"):
            return
        self.refresh_targets()
        if self.frames:
            rows = self.visible_tracks()
            count = sum(bool(r.polygons or r.points) for r in rows)
            self.annotation_status.setText(f"当前帧：{len(rows)} 个猪实例，{count} 个分割实例")
            path = self.frames[self.frame_index].with_suffix(".json")
            self.annotation_status.setToolTip(str(path))
            if not rows:
                names = self.frame_annotations[self.frame_index + 1].labels
                self.annotation_status.setText(
                    "标签未读取："
                    + (
                        f"JSON 类别 {', '.join(names)}，请核对 annotation.pig_labels 和实例 ID"
                        if names
                        else f"未找到有效同名 JSON：{path.name}"
                    )
                )
        pending = self.pending_start is not None
        for widget in (
            self.dimension_combo,
            self.behavior_combo,
            self.target_combo,
            self.state_combo,
        ):
            widget.setEnabled(not pending or bool(self.editing_event_id))
        self.save_frame_button.setEnabled(not pending)
        if pending:
            row = self.pending_start
            self.pending_label.setText(
                f"猪 {row['track_id']} · {data.LABELS.get(row['behavior_type'], '')} · "
                f"{row.get('object_id', '')} · 起点 {row['start_sec']}s"
            )
        if not pending:
            self.pending_label.setText("未标记区间")
        self.refresh_relation_visualization()

    def track_at_position(self, x: float, y: float) -> str | None:
        if not self.display_geometry:
            return None
        g = self.display_geometry
        point = QPointF((x - g.x) / g.scale_x, (y - g.y) / g.scale_y)
        for row in reversed(self.visible_tracks()):
            for part in row.polygons or ([row.points] if row.points else []):
                polygon = QPolygonF([QPointF(float(p[0]), float(p[1])) for p in part])
                if polygon.containsPoint(point, Qt.OddEvenFill):
                    return row.track_id
        for row in reversed(self.visible_tracks()):
            if (
                not (row.polygons or row.points)
                and row.x <= point.x() <= row.x + row.w
                and (row.y <= point.y() <= row.y + row.h)
            ):
                return row.track_id
        return None

    def validate_fps(self) -> None:
        try:
            value = float(self.fps_input.text())
            if not math.isfinite(value) or value <= 0 or value > 1000:
                raise ValueError()
        except ValueError:
            self.fps_input.setText(str(self.locked_fps or 25))
            self.set_status("FPS 必须是 0–1000 之间的有效正数。")
            return
        if self.locked_fps and abs(value - self.locked_fps) > 1e-06:
            self.fps_input.setText(str(self.locked_fps))
            self.set_status("已有标注或待结束事件时 FPS 已锁定，以保持帧与时间对应。")

    def render_event_list(self) -> None:
        self.syncing_ui = True
        self.event_tree.clear()
        rows = self.events + self.legacy_rows() + self.partial_rows()
        if self.only_selected_events_check.isChecked() and self.selected_track_id:
            rows = [
                r
                for r in rows
                if r["track_id"] == self.selected_track_id
                or (
                    r["dimension"] in {"legacy_behavior", "partial_annotation"}
                    and (not r["track_id"])
                )
            ]
        rows = sorted(rows, key=lambda r: (float(r["start_sec"]), r["track_id"]))
        for row in rows:
            is_legacy = row["dimension"] == "legacy_behavior"
            editable_partial = is_legacy or row["dimension"] == "partial_annotation"
            detail = (
                f"{row.get('object_id', '')} · {data.STATE_LABELS.get(row.get('state'), '')}"
                if row["dimension"] == "relation"
                else f"猪 {row['track_id']}"
            )
            label = (
                legacy.label(row) + ("（旧）" if is_legacy else "")
                if editable_partial
                else data.LABELS.get(row["behavior_type"], row["behavior_type"])
            )
            if editable_partial:
                detail = legacy.detail(row)
            item = QTreeWidgetItem(
                [
                    f"{row['track_id'] or '待补主体'} · {label}",
                    detail,
                    f"{row['start_sec']}–{row['end_sec']}",
                    "待补充字段" if editable_partial else visual.review_label(row),
                ]
            )
            item.setData(0, Qt.UserRole, row["event_id"])
            item.setToolTip(
                0, f"主体猪 {row['track_id']}\n{row.get('notes', '')}\n{row.get('evidence', '')}"
            )
            item.setToolTip(1, detail)
            item.setToolTip(2, f"{row['start_sec']}–{row['end_sec']} 秒（含首尾帧）")
            item.setForeground(
                0,
                QColor(
                    "#b45309"
                    if editable_partial
                    else "#2563eb"
                    if row["dimension"] == "posture"
                    else "#047857"
                ),
            )
            self.event_tree.addTopLevelItem(item)
            item.setSelected(row["event_id"] == self.active_event_id)
        self.syncing_ui = False

    def select_track(self, track_id: str) -> None:
        super().select_track(track_id)

    def event_from_form(self) -> dict:
        if not self.selected_track_id:
            raise ValueError("请先选择主体猪只。")
        dimension = self.dimension_combo.currentData()
        row = {
            "dimension": dimension,
            "track_id": self.selected_track_id,
            "behavior_type": self.get_behavior(),
            "clip_id": self.current_clip_id(),
            "clip_filename": self.current_clip_id(),
            "camera_id": self.camera_id_value,
            "track_source_file": str(self.frame_dir / "*.json"),
            "fps": str(self.fps()),
            "source": "manual",
            "review_status": "confirmed",
            "model": "",
            "request_id": "",
            "observed_frame": "",
            "evidence": "",
        }
        if dimension == "posture":
            row["posture"] = self.get_behavior()
        else:
            predicate = self.get_behavior()
            if data.BEHAVIOR_TARGET_CLASSES.get(predicate) in {"feeder", "drinker"}:
                pixmap = self.get_base_pixmap(self.frame_index)
                data.facility_objects(self.facilities, pixmap.width(), pixmap.height())
            row.update(
                subject_id=f"pig:{self.selected_track_id}",
                predicate=predicate,
                object_id=self.target_combo.currentData() or "",
                object_class=data.BEHAVIOR_TARGET_CLASSES[predicate],
                state=self.state_combo.currentData(),
            )
        return row

    def mark_start(self) -> None:
        if self.pending_start:
            self.set_status("请先结束或清除当前事件。")
            return
        try:
            self.validate_fps()
            row = self.event_from_form()
            row.update(start_sec=f"{self.current_time():.6f}", end_sec=f"{self.current_time():.6f}")
            data.validate_event(
                row, set(self.track_summary), self.facilities, self.duration_seconds()
            )
        except ValueError as exc:
            self.set_status(str(exc))
            return
        self.pending_start = row
        self.locked_fps = self.fps()
        self.editing_event_id = ""
        self.update_labels()
        self.timeline.update()
        self.set_status("已标记开始；请观察动作并确定结束时间。")

    def mark_end(self) -> None:
        if not self.pending_start:
            self.set_status("请先标记开始。")
            return
        if self.selected_track_id != self.pending_start["track_id"]:
            self.set_status("请选择待结束事件的主体猪只后保存。")
            return
        if self.editing_event_id:
            try:
                row = self.event_from_form()
            except ValueError as exc:
                self.set_status(str(exc))
                return
            for key in ("source", "model", "request_id", "observed_frame", "evidence"):
                row[key] = self.pending_start.get(key, "")
            row["start_sec"] = self.pending_start["start_sec"]
            row["end_sec"] = f"{self.current_time():.6f}"
        else:
            row = dict(self.pending_start, end_sec=f"{self.current_time():.6f}")
        self.save_event(row)

    def save_current_frame(self) -> None:
        try:
            self.validate_fps()
            row = self.event_from_form()
        except ValueError as exc:
            self.set_status(str(exc))
            return
        row.update(start_sec=f"{self.current_time():.6f}", end_sec=f"{self.current_time():.6f}")
        self.save_event(row)

    def save_event(self, row: dict) -> None:
        row["review_status"] = "confirmed"
        if row.get("source") == "vlm_prelabel":
            row["source"] = "manual_correction"
        try:
            data.validate_event(
                row, set(self.track_summary), self.facilities, self.duration_seconds()
            )
            if self.has_overlap_conflict(row, self.editing_event_id):
                raise ValueError(
                    "同一猪同一时刻只能有一个姿态、一个发生行为；同一关系的三态判断也不能重叠。"
                )
            row.update(
                confidence=self.get_confidence(),
                annotator=self.annotator_input.text().strip(),
                notes=self.notes_input.toPlainText().strip(),
                start_frame=str(round(float(row["start_sec"]) * self.fps()) + 1),
                end_frame=str(round(float(row["end_sec"]) * self.fps()) + 1),
            )
            row["event_id"] = self.editing_event_id or uuid.uuid4().hex
            updated = [r for r in self.events if r["event_id"] != row["event_id"]] + [row]
            self.write_all_events(updated)
        except (ValueError, OSError) as exc:
            self.set_status(f"保存失败：{exc}")
            return
        self.events = updated
        self.locked_fps = self.fps()
        self.pending_start = None
        self.editing_event_id = ""
        self.active_event_id = row["event_id"]
        self.rebuild_event_indices()
        self.update_labels()
        self.render_event_list()
        self.canvas.update()
        self.timeline.update()
        self.set_status("已保存人工确认的标注。")

    def has_overlap_conflict(self, candidate: dict, exclude_event_id: str = "") -> bool:
        return data.overlap_conflict(
            candidate,
            self.events + self.partial_events + self.legacy_conflict_rows(),
            exclude_event_id,
        )

    def legacy_conflict_rows(self) -> list[dict]:
        return [dict(r, clip_id=self.current_clip_id()) for r in self.legacy_rows()]

    def edit_selected_event(self) -> None:
        row = self.event_row(self.active_event_id)
        if not row:
            return
        if row.get("dimension") in {"legacy_behavior", "partial_annotation"}:
            self.edit_legacy_annotation(row)
            return
        self.clear_pending()
        self.selected_track_id = row["track_id"]
        self.dimension_combo.setCurrentIndex(self.dimension_combo.findData(row["dimension"]))
        self.set_behavior(row["behavior_type"])
        self.refresh_targets()
        if row["dimension"] == "relation":
            self.target_combo.setCurrentIndex(self.target_combo.findData(row["object_id"]))
            self.state_combo.setCurrentIndex(self.state_combo.findData(row["state"]))
        self.set_confidence(row.get("confidence", "high"))
        self.notes_input.setPlainText(row.get("notes", ""))
        self.pending_start = dict(row)
        self.editing_event_id = row["event_id"]
        self.seek_seconds(float(row["end_sec"]))
        self.update_labels()
        self.set_status("正在编辑：拖动时间轴端点，或定位结束帧后点击标记结束。")

    def clear_pending(self) -> None:
        super().clear_pending()
        if not self.events and (not self.legacy_events) and (not self.partial_events):
            self.locked_fps = None

    def drag_event_boundary(self, event_id: str, kind: str, seconds: float) -> None:
        row = self.event_row(event_id)
        if not row:
            return
        if row.get("dimension") in {"legacy_behavior", "partial_annotation"}:
            self.set_status("请双击标注，选择单帧或整段编辑保存。")
            return
        seconds = max(0, min(self.duration_seconds(), round(seconds * self.fps()) / self.fps()))
        candidate = dict(row)
        if kind == "start":
            candidate["start_sec"] = f"{min(seconds, float(row['end_sec'])):.6f}"
        else:
            candidate["end_sec"] = f"{max(seconds, float(row['start_sec'])):.6f}"
        if self.has_overlap_conflict(candidate, row["event_id"]):
            return
        candidate["start_frame"] = str(round(float(candidate["start_sec"]) * self.fps()) + 1)
        candidate["end_frame"] = str(round(float(candidate["end_sec"]) * self.fps()) + 1)
        if all(candidate[key] == row[key] for key in ("start_frame", "end_frame")):
            return
        candidate.update(
            source="manual_correction",
            review_status="confirmed",
            annotator=self.annotator_input.text().strip(),
        )
        row.update(candidate)
        if self.pending_start and self.editing_event_id == event_id:
            self.pending_start.update(candidate)
        self.timeline_drag_dirty = True
        self.timeline.update()

    def drag_pending(self, seconds: float) -> None:
        if self.pending_start:
            self.pending_start["start_sec"] = f"{round(seconds * self.fps()) / self.fps():.6f}"
            self.update_labels()
            self.timeline.update()

    def write_all_events(self, events: list[dict]) -> None:
        if self.annotation_load_error:
            raise ValueError("原标注载入失败，禁止覆盖保存：" + self.annotation_load_error)
        document = self.annotation_bundle(events)
        self.persist_annotations(document)
        self.annotation_document = document

    def persist_annotations(self, document):
        try:
            run_disk_task(
                self,
                "正在保存标注…",
                annotation_store.write_checked,
                self.output_path,
                document,
                self.annotation_document,
                self.annotation_file_exists,
            )
        except OSError as exc:
            if not hasattr(self, "choose_annotation_directory"):
                raise
            raise OSError(f"无法写入，可用「文件 → 更改标注保存目录」。{exc}") from exc
        self.annotation_file_exists = True

    def commit_annotation_state(
        self,
        events: list[dict],
        *,
        partial_events: list[dict],
        legacy_events: list[dict],
        corrections: list[dict] | None = None,
    ) -> None:
        """Publish staged lists only after saving; restore all staging on failure."""
        previous = self.partial_events, self.legacy_events, self.correction_log
        self.partial_events, self.legacy_events = partial_events, legacy_events
        if corrections is not None:
            self.correction_log = corrections
        try:
            self.write_all_events(events)
        except Exception:
            self.partial_events, self.legacy_events, self.correction_log = previous
            raise
        self.events = events

    def annotation_bundle(self, events: list[dict], *, include_partial=True) -> dict:
        return annotation_store.build(
            clip_id=self.current_clip_id(),
            camera_id=self.camera_id_value,
            fps=self.fps(),
            frame_count=len(self.frames),
            frames_directory=self.frame_dir.name,
            event_rows=events + (self.partial_events if include_partial else []),
            legacy_behaviors=self.legacy_events,
            manual_corrections=self.correction_log,
            template=self.annotation_document,
        )

    def save_metadata(self) -> None:
        if self.frame_dir:
            self.write_all_events(self.events)

    def autosave(self) -> None:
        if self.frame_dir:
            self.write_all_events(self.events)
            if not self.events and (not self.legacy_events) and (not self.partial_events):
                self.locked_fps = None

    def delete_selected_event(self) -> None:
        event_id = self.active_event_id
        row = self.event_row(event_id)
        if row and row.get("dimension") == "partial_annotation":
            previous = self.partial_events
            try:
                self.partial_events = [r for r in previous if r["event_id"] != event_id]
                self.write_all_events(self.events)
            except (ValueError, OSError) as exc:
                self.partial_events = previous
                self.set_status(f"删除未保存：{exc}")
                return
            self.active_event_id = ""
            self.rebuild_event_indices()
            self.render_event_list()
            self.timeline.update()
            self.set_status("已删除选中标注。")
            return
        if row and row.get("dimension") == "legacy_behavior":
            if (
                QMessageBox.question(
                    self, "删除旧标注区间", "仅从标注视图移除选中区间？原始旧标签仍保留在 JSON 中。"
                )
                != QMessageBox.Yes
            ):
                return
            previous = self.legacy_events
            try:
                self.legacy_events = legacy.supplement(
                    previous,
                    row,
                    row["_completion"],
                    int(row["start_frame"]),
                    int(row["end_frame"]),
                    deleted=True,
                )
                self.write_all_events(self.events)
            except (ValueError, OSError) as exc:
                self.legacy_events = previous
                self.set_status(f"删除未保存：{exc}")
                return
            self.active_event_id = ""
            self.rebuild_event_indices()
            self.render_event_list()
            self.timeline.update()
            return
        super().delete_selected_event()

    def export_current_csv(self) -> None:
        if not self.frame_dir:
            return
        directory = QFileDialog.getExistingDirectory(
            self, "导出合并标注 CSV", str(self.frame_dir.parent)
        )
        if directory:
            if Path(directory).resolve() == self.frame_dir.parent.resolve():
                self.set_status("请选择其他导出目录，不能覆盖或混入正在使用的标注文件。")
                return
            try:
                if self.annotation_load_error:
                    raise ValueError(self.annotation_load_error)
                annotation_store.write_merged_csv(
                    Path(directory) / f"{self.current_clip_id()}__events.csv",
                    self.export_event_rows(),
                    self.legacy_events,
                )
            except (ValueError, OSError) as exc:
                self.set_status(f"导出失败：{exc}")
                return
            self.set_status("已导出一个合并 CSV，dimension 区分姿态、关系和旧版行为。")

    def export_event_rows(self) -> list[dict]:
        return [
            row
            for row in self.events + self.partial_events
            if not self.confirmed_only_export.isChecked() or row.get("review_status") == "confirmed"
        ]

    def export_annotations_json(self) -> None:
        if not self.frame_dir:
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "导出完整标注 JSON", str(self.paths()["annotations"]), "JSON (*.json)"
        )
        if not name:
            return
        target = Path(name)
        if target.suffix.lower() != ".json":
            target = target.with_name(target.name + ".json")
        protected = {path.resolve() for path in self.paths().values()}
        protected.add(annotation_store.paths(self.frame_dir)["annotations"].resolve())
        protected.update(image.with_suffix(".json").resolve() for image in self.frames)
        if target.resolve() in protected:
            self.set_status("请选择其他导出文件，不能覆盖源标注或逐帧 SEG。标注已自动保存。")
            return
        try:
            if self.annotation_load_error:
                raise ValueError(self.annotation_load_error)
            annotation_store.write(
                target, self.annotation_bundle(self.export_event_rows(), include_partial=False)
            )
        except (ValueError, OSError) as exc:
            self.set_status(f"导出失败：{exc}")
            return
        self.set_status("已导出一个 JSON，包含姿态、关系、旧版人工行为和帧率信息。")

    def objects_at_frame(self, frame_number: int) -> tuple[list[dict], int, int]:
        with Image.open(self.frames[frame_number - 1]) as image:
            width, height = image.size
        objects = [
            {
                "instance_id": f"pig:{r.track_id}",
                "label": "pig",
                "box": [r.x, r.y, r.x + r.w, r.y + r.h],
                "polygon": r.points,
                "polygons": r.polygons,
                "geometry_source": "x_anylabeling",
            }
            for r in self.parse_frame_if_needed(frame_number)
        ]
        facilities = self.facilities_at_frame(frame_number, width, height)
        objects.extend(data.facility_objects(facilities, width, height))
        return (objects, width, height)

    def export_graphs(self) -> None:
        if not self.frames:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出逐帧关系图",
            str(self.frame_dir.parent / f"{self.current_clip_id()}__scene_graphs.jsonl"),
            "JSONL (*.jsonl)",
        )
        if not path:
            return
        self.play_timer.stop()
        name = None
        missing = 0
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=Path(path).parent, prefix=".scene-graphs-", delete=False
            ) as fh:
                name = fh.name
                for frame in range(1, len(self.frames) + 1):
                    objects, width, height = self.objects_at_frame(frame)
                    graph = data.frame_graph(
                        frame,
                        self.fps(),
                        self.frames[frame - 1],
                        self.current_clip_id(),
                        self.camera_id_value,
                        objects,
                        self.events + self.partial_events,
                        include_prelabels=not self.confirmed_only_export.isChecked(),
                    )
                    graph.update(width=width, height=height)
                    partial_rows = [
                        r
                        for r in self.partial_rows()
                        if int(r["start_frame"]) <= frame <= int(r["end_frame"])
                    ]
                    if partial_rows:
                        graph["incomplete_annotations"] = [
                            {
                                "event_id": r["event_id"],
                                "original_behavior": r.get("original_behavior"),
                                "fields": r["_completion"],
                            }
                            for r in partial_rows
                        ]
                    old_rows = [
                        r
                        for r in self.legacy_rows()
                        if int(r["start_frame"]) <= frame <= int(r["end_frame"])
                    ]
                    if old_rows:
                        graph["legacy_annotations"] = [
                            {
                                "event_id": r["event_id"],
                                "original_behavior": r["behavior_type"],
                                "subject_instance_id": r.get("subject_id") or None,
                                "completion": r["_completion"],
                                "completion_status": "needs_completion",
                            }
                            for r in old_rows
                        ]
                        graph["unresolved_annotations"].extend(r["event_id"] for r in old_rows)
                    missing += len(graph["unresolved_annotations"])
                    fh.write(json.dumps(graph, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(name, path)
            self.set_status(
                f"已导出 {len(self.frames)} 帧关系图；{missing} 个帧事件因字段待补充或实例不可见"
                "记录在 unresolved_annotations。"
            )
        except (ValueError, OSError) as exc:
            self.set_status(f"导出失败：{exc}")
        finally:
            if name and os.path.exists(name):
                os.unlink(name)
