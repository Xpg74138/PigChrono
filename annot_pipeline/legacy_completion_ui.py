"""Human completion of old labels, with explicit blanks and interval scope."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QTextEdit,
    QVBoxLayout,
)

from annot_pipeline import annotations as data
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline.relation_visualization import object_name


class LegacyCompletionDialog(QDialog):
    def __init__(self, parent, row: dict, objects: list[dict], frame: int):
        super().__init__(parent)
        self.row, self.objects, self.frame = row, objects, frame
        fields = row["_completion"]
        self.setWindowTitle("编辑标注")
        self.resize(560, 430)
        layout = QVBoxLayout(self)
        hint = QLabel(
            f"原标注：{legacy.LABELS.get(row['behavior_type'], row['behavior_type'])}"
            f" · 第 {row['start_frame']}–{row['end_frame']} 帧\n"
            "保存后直接使用新版格式；未填写的字段保留为空。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self.subject = QComboBox()
        self.subject.addItem("未填写主体", None)
        for obj in objects:
            if obj["label"] == "pig":
                self.subject.addItem(object_name(obj), obj["instance_id"])
        subject = fields.get("subject_id")
        if subject and self.subject.findData(subject) < 0:
            self.subject.addItem(subject + "（原主体，本帧不可见）", subject)
        self.subject.setCurrentIndex(max(0, self.subject.findData(subject)))
        self.dimension = QComboBox()
        for text, key in (
            ("请选择类型", None),
            ("个体姿态", "posture"),
            ("交互关系", "relation"),
        ):
            self.dimension.addItem(text, key)
        self.dimension.setCurrentIndex(max(0, self.dimension.findData(fields.get("dimension"))))
        self.label = QComboBox()
        self.target = QComboBox()
        self.state = QComboBox()
        self.state.addItem("未填写判断", None)
        for key, text in data.STATES:
            self.state.addItem(text, key)
        self.state.setCurrentIndex(max(0, self.state.findData(fields.get("state"))))
        self.scope = QComboBox()
        self.scope.addItem(f"仅当前帧（第 {frame} 帧）", "frame")
        self.scope.addItem(f"选中区间整段（{row['start_frame']}–{row['end_frame']} 帧）", "segment")
        form.addRow("主体（可空）", self.subject)
        form.addRow("标注类型", self.dimension)
        form.addRow("姿态 / 关系（可空）", self.label)
        form.addRow("目标（可空）", self.target)
        form.addRow("关系判断（可空）", self.state)
        form.addRow("修改范围", self.scope)
        layout.addLayout(form)
        self.notes = QTextEdit()
        self.notes.setPlaceholderText("补充说明（可选）")
        self.notes.setPlainText(row.get("notes", ""))
        self.notes.setMaximumHeight(70)
        layout.addWidget(self.notes)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #b45309")
        layout.addWidget(self.error)
        self.dimension.currentIndexChanged.connect(self.refresh_labels)
        self.label.currentIndexChanged.connect(self.refresh_targets)
        self.subject.currentIndexChanged.connect(self.refresh_targets)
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
            self.target.addItem(target + "（已填写，本帧未定位）", target)
        self.target.setCurrentIndex(max(0, self.target.findData(target)))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        save = buttons.addButton("保存", QDialogButtonBox.AcceptRole)
        save.setDefault(True)
        save.clicked.connect(self.finish)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def refresh_labels(self):
        previous = self.label.currentData()
        blocked = self.label.blockSignals(True)
        self.label.clear()
        self.label.addItem("未填写", None)
        dimension = self.dimension.currentData()
        choices = (
            data.POSTURES
            if dimension == "posture"
            else data.BEHAVIORS
            if dimension == "relation"
            else []
        )
        for key, text in choices:
            self.label.addItem(text, key)
        self.label.setCurrentIndex(max(0, self.label.findData(previous)))
        self.label.blockSignals(blocked)
        self.label.setEnabled(dimension is not None)
        self.target.setEnabled(dimension == "relation")
        self.state.setEnabled(dimension == "relation")
        self.refresh_targets()

    def refresh_targets(self):
        previous = self.target.currentData()
        self.target.clear()
        self.target.addItem("未填写目标", None)
        category = data.BEHAVIOR_TARGET_CLASSES.get(self.label.currentData())
        if category == "none":
            self.target.setItemText(0, "无需客体")
        self.target.setEnabled(self.dimension.currentData() == "relation" and category != "none")
        for obj in self.objects:
            if obj["label"] == category and obj["instance_id"] != self.subject.currentData():
                self.target.addItem(object_name(obj), obj["instance_id"])
        self.target.setCurrentIndex(max(0, self.target.findData(previous)))

    def fields(self):
        dimension = self.dimension.currentData()
        return {
            "dimension": dimension,
            "subject_id": self.subject.currentData(),
            "posture": self.label.currentData() if dimension == "posture" else None,
            "predicate": self.label.currentData() if dimension == "relation" else None,
            "object_id": self.target.currentData() if dimension == "relation" else None,
            "state": self.state.currentData() if dimension == "relation" else None,
        }

    def bounds(self):
        return (
            (self.frame, self.frame)
            if self.scope.currentData() == "frame"
            else (int(self.row["start_frame"]), int(self.row["end_frame"]))
        )

    def finish(self):
        try:
            row = legacy.candidate(
                self.row,
                self.fields(),
                *self.bounds(),
                fps=float(self.row["fps"]),
                clip_id="",
                camera_id="",
                notes=self.notes.toPlainText(),
            )
            data.validate_partial_structure(row)
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()
