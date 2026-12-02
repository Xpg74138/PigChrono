"""Compact, explicit additions to the manual annotation ethogram."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline import label_catalog as catalog


class LabelManagerDialog(QDialog):
    def __init__(self, parent, definitions, add_callback, dimension="posture"):
        super().__init__(parent)
        self.definitions = definitions
        self.add_callback = add_callback
        self.key_edited = False
        self.setWindowTitle("标签管理 · 姿态 / 行为")
        self.setWindowModality(Qt.WindowModal)
        self.resize(730, 610)
        outer = QVBoxLayout(self)
        columns = QHBoxLayout()
        self.listing = QListWidget()
        self.listing.setMinimumWidth(190)
        columns.addWidget(self.listing, 2)
        right = QWidget()
        form_column = QVBoxLayout(right)
        form_column.setContentsMargins(0, 0, 0, 0)
        form_column.addWidget(QLabel("新增标签（* 必填）"))
        form = QFormLayout()
        self.dimension = QComboBox()
        self.dimension.addItem("姿态", "posture")
        self.dimension.addItem("行为", "relation")
        self.dimension.setCurrentIndex(max(0, self.dimension.findData(dimension)))
        self.name_zh, self.name_en, self.key = QLineEdit(), QLineEdit(), QLineEdit()
        self.name_zh.setMaxLength(40)
        self.name_en.setMaxLength(80)
        self.key.setMaxLength(64)
        self.name_zh.setPlaceholderText("例如：梳理")
        self.name_en.setPlaceholderText("例如：Grooming")
        self.key.setPlaceholderText("自动生成，保存后不变")
        self.name_en.textChanged.connect(self.suggest_key)
        self.key.textEdited.connect(lambda: setattr(self, "key_edited", True))
        self.definition = QPlainTextEdit()
        self.definition.setPlaceholderText("判定依据与排除条件")
        self.definition.setMaximumHeight(105)
        self.target = QComboBox()
        for key, label in catalog.TARGETS.items():
            self.target.addItem(label, key)
        for title, field in (
            ("类型 *", self.dimension),
            ("中文名称 *", self.name_zh),
            ("英文名称 *", self.name_en),
            ("英文标识 *", self.key),
            ("定义 / 判定标准 *", self.definition),
            ("目标类型", self.target),
        ):
            form.addRow(title, field)
        form_column.addLayout(form)
        self.dimension.currentIndexChanged.connect(self.update_target)
        self.update_target()
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #b91c1c;")
        form_column.addWidget(self.error)
        self.add_button = QPushButton("新增标签")
        self.add_button.setProperty("role", "primary")
        self.add_button.clicked.connect(self.add_label)
        form_column.addWidget(self.add_button)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("选择标签查看定义")
        self.details.setMaximumHeight(130)
        form_column.addWidget(self.details)
        columns.addWidget(right, 5)
        outer.addLayout(columns, 1)
        self.details.setToolTip("查看中文名、英文名和人工标注判定标准。")
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("关闭")
        close.rejected.connect(self.reject)
        outer.addWidget(close)
        self.listing.currentItemChanged.connect(self.show_definition)
        self.refresh_list()

    def suggest_key(self, text):
        if not self.key_edited:
            self.key.setText(catalog.english_key(text))

    def update_target(self):
        posture = self.dimension.currentData() == "posture"
        self.target.setEnabled(not posture)
        self.target.setItemText(0, "不适用（姿态无客体）" if posture else catalog.TARGETS["none"])
        self.name_zh.setPlaceholderText("例如：跪姿" if posture else "例如：梳理")
        self.name_en.setPlaceholderText("例如：Kneeling" if posture else "例如：Grooming")
        if posture:
            self.target.setCurrentIndex(0)

    def refresh_list(self):
        self.listing.clear()
        for custom, entries in ((False, catalog.builtin_definitions()), (True, self.definitions)):
            for entry in entries:
                self.listing.addItem(
                    ("＋ " if custom else "内置 · ")
                    + ("姿态 · " if entry["dimension"] == "posture" else "行为 · ")
                    + entry["name_zh"]
                )
                self.listing.item(self.listing.count() - 1).setData(Qt.UserRole, entry)
                self.listing.item(self.listing.count() - 1).setToolTip(
                    entry["name_zh"] + " / " + entry["name_en"] + "\n" + entry["definition"]
                )

    def show_definition(self, current, _previous=None):
        if current:
            entry = current.data(Qt.UserRole)
            target = (
                "不适用（姿态无客体）"
                if entry["dimension"] == "posture"
                else catalog.TARGETS[entry["target_class"]]
            )
            self.details.setPlainText(
                f"{entry['name_zh']} / {entry['name_en']}\n标识：{entry['key']}\n"
                f"目标：{target}\n定义：{entry['definition']}"
            )

    def add_label(self):
        try:
            entry = catalog.validate_new_definition(
                dict(
                    dimension=self.dimension.currentData(),
                    name_zh=self.name_zh.text(),
                    name_en=self.name_en.text(),
                    key=self.key.text(),
                    definition=self.definition.toPlainText(),
                    target_class=self.target.currentData(),
                )
            )
            if any(entry["key"] == existing["key"] for existing in self.definitions):
                raise ValueError("英文标识已存在，请使用新的唯一标识。")
            definitions = catalog.merge_definitions(self.definitions, [entry])
            self.add_callback(entry)
        except (ValueError, OSError) as exc:
            self.error.setStyleSheet("color: #b91c1c;")
            self.error.setText("新增未保存：" + str(exc))
            return False
        self.definitions = definitions
        self.refresh_list()
        self.listing.setCurrentRow(self.listing.count() - 1)
        self.error.setStyleSheet("color: #166534;")
        self.error.setText(f"已新增 {entry['name_zh']} / {entry['name_en']}。")
        self.name_zh.clear()
        self.name_en.clear()
        self.key_edited = False
        self.key.clear()
        self.definition.clear()
        return True
