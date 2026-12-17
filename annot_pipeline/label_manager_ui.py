"""Manage the workspace ethogram and facility types with stable identifiers."""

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
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline import label_catalog as catalog


class LabelManagerDialog(QDialog):
    def __init__(self, parent, dimension="posture"):
        super().__init__(parent)
        self.owner = parent
        self.editing = None
        self.key_edited = False
        self.setWindowTitle("标签与目标类型管理")
        self.setWindowModality(Qt.WindowModal)
        self.resize(730, 610)
        outer = QVBoxLayout(self)
        self.kind = QTabBar()
        self.kind.addTab("姿态 / 行为标签")
        self.kind.addTab("目标类型")
        self.kind.setExpanding(False)
        self.kind.setDrawBase(False)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索中文名、英文名、标识或定义")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_list)
        self.new_button = QPushButton("新建")
        self.new_button.clicked.connect(self.new_entry)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.kind)
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.new_button)
        outer.addLayout(toolbar)
        columns = QHBoxLayout()
        self.listing = QListWidget()
        self.listing.setMinimumWidth(190)
        columns.addWidget(self.listing, 2)
        right = QWidget()
        form_column = QVBoxLayout(right)
        form_column.setContentsMargins(0, 0, 0, 0)
        self.heading = QLabel()
        form_column.addWidget(self.heading)
        self.form = form = QFormLayout()
        form.setFormAlignment(Qt.AlignTop)
        form.setVerticalSpacing(10)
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
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #b91c1c;")
        form_column.addWidget(self.error)
        self.add_button = QPushButton("新增标签")
        self.add_button.setProperty("role", "primary")
        self.add_button.clicked.connect(self.add_label)
        self.delete_button = QPushButton("删除")
        self.delete_button.setProperty("role", "danger")
        self.delete_button.clicked.connect(self.delete_entry)
        for button in (self.new_button, self.add_button, self.delete_button):
            button.setAutoDefault(False)
        actions = QHBoxLayout()
        actions.addWidget(self.delete_button)
        actions.addWidget(self.add_button, 1)
        form_column.addLayout(actions)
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
        self.kind.currentChanged.connect(self.refresh_list)
        self.refresh_list()

    def suggest_key(self, text):
        if not self.key_edited:
            self.key.setText(catalog.english_key(text))

    def update_target(self):
        posture = self.dimension.currentData() == "posture"
        self.target.setEnabled(not posture and self.kind.currentIndex() == 0)
        self.target.setItemText(0, "不适用（姿态无客体）" if posture else catalog.TARGETS["none"])
        self.name_zh.setPlaceholderText("例如：跪姿" if posture else "例如：梳理")
        self.name_en.setPlaceholderText("例如：Kneeling" if posture else "例如：Grooming")
        if posture:
            self.target.setCurrentIndex(0)

    def refresh_list(self):
        self.search.clear()
        self.listing.clear()
        self.target.clear()
        for key, name in catalog.TARGETS.items():
            self.target.addItem(name, key)
        for spec in self.owner.custom_target_types:
            self.target.addItem(spec["name_zh"], spec["key"])
        types = self.kind.currentIndex() == 1
        self.form.setRowVisible(self.dimension, not types)
        self.form.setRowVisible(self.target, not types)
        if types:
            builtin = [
                dict(
                    key=key,
                    name_zh=name,
                    name_en=key.title(),
                    definition="内置目标类型",
                    dimension="target",
                )
                for key, name in catalog.TARGETS.items()
            ]
            custom = self.owner.custom_target_types
        else:
            builtin = catalog.builtin_definitions()
            custom = self.owner.custom_label_definitions
        for built_in, entries in ((True, builtin), (False, custom)):
            for entry in entries:
                category = (
                    "" if types else ("姿态 · " if entry["dimension"] == "posture" else "行为 · ")
                )
                self.listing.addItem(("内置 · " if built_in else "") + category + entry["name_zh"])
                item = self.listing.item(self.listing.count() - 1)
                item.setData(Qt.UserRole, entry)
                item.setData(Qt.UserRole + 1, built_in)
                item.setToolTip(
                    entry["name_zh"] + " / " + entry["name_en"] + "\n" + entry["definition"]
                )
        self.new_entry()

    def filter_list(self, text):
        for index in range(self.listing.count()):
            item = self.listing.item(index)
            haystack = item.toolTip() + " " + item.data(Qt.UserRole)["key"]
            item.setHidden(text.strip().casefold() not in haystack.casefold())
        if self.listing.currentItem() and self.listing.currentItem().isHidden():
            self.new_entry()

    def new_entry(self):
        self.listing.setCurrentRow(-1)
        self.show_definition(None)
        self.name_zh.setFocus()

    def show_definition(self, current, _previous=None):
        entry = current.data(Qt.UserRole) if current else {}
        builtin = bool(current and current.data(Qt.UserRole + 1))
        types = self.kind.currentIndex() == 1
        title = "目标类型" if types else "标签"
        self.editing = entry or None
        self.key_edited = bool(entry)
        self.heading.setText(("内置 · 只读" if builtin else "编辑" if entry else "新增") + title)
        self.add_button.setText("保存修改" if entry else "新增" + title)
        writable = not builtin and not self.owner.label_catalog_error
        self.add_button.setEnabled(bool(writable))
        self.delete_button.setEnabled(bool(entry and writable))
        self.dimension.setEnabled(not entry)
        self.key.setReadOnly(bool(entry))
        for widget in (self.name_zh, self.name_en, self.definition):
            widget.setReadOnly(builtin)
        self.name_zh.setText(entry.get("name_zh", ""))
        self.name_en.setText(entry.get("name_en", ""))
        self.key.setText(entry.get("key", ""))
        self.definition.setPlainText(entry.get("definition", ""))
        if entry and not types:
            self.dimension.setCurrentIndex(self.dimension.findData(entry["dimension"]))
        self.update_target()
        if types:
            self.name_zh.setPlaceholderText("例如：玩具")
            self.name_en.setPlaceholderText("例如：Toy")
        self.target.setCurrentIndex(max(0, self.target.findData(entry.get("target_class"))))
        if builtin:
            self.target.setEnabled(False)
        self.details.setPlainText(current.toolTip() if current else "")
        self.details.setVisible(builtin)
        self.form.setRowVisible(self.definition, not builtin)
        self.add_button.setVisible(not builtin)
        self.delete_button.setVisible(bool(entry and not builtin))
        self.error.setStyleSheet("color: #b91c1c;")
        self.error.setText(
            "标签库读取失败：" + self.owner.label_catalog_error
            if self.owner.label_catalog_error
            else ""
        )

    def add_label(self):
        entry = dict(
            name_zh=self.name_zh.text(),
            name_en=self.name_en.text(),
            key=self.key.text().strip(),
            definition=self.definition.toPlainText(),
        )
        if self.kind.currentIndex() == 0:
            entry.update(
                dimension=self.dimension.currentData(), target_class=self.target.currentData()
            )
            if self.editing and self.editing.get("color"):
                entry["color"] = self.editing["color"]
            if entry["target_class"] not in catalog.TARGETS:
                entry["target_definition"] = next(
                    (
                        t
                        for t in self.owner.custom_target_types
                        if t["key"] == entry["target_class"]
                    ),
                    None,
                )
        return self.save_entry(entry)

    def delete_entry(self):
        if not self.editing or not self.delete_button.isEnabled():
            return False
        if (
            QMessageBox.question(
                self,
                "删除自定义项",
                f"从标签库删除「{self.editing['name_zh']}」？已有标注保留。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return False
        return self.save_entry(None)

    def save_entry(self, entry):
        if not self.add_button.isEnabled():
            return False
        original_key = self.editing["key"] if self.editing else None
        try:
            self.owner.change_catalog_entry(
                "target" if self.kind.currentIndex() else "label", entry, original_key
            )
        except (ValueError, OSError) as exc:
            self.error.setStyleSheet("color: #b91c1c;")
            self.error.setText("未保存：" + str(exc))
            return False
        self.refresh_list()
        if entry:
            for index in range(self.listing.count()):
                if self.listing.item(index).data(Qt.UserRole)["key"] == entry["key"]:
                    self.listing.setCurrentRow(index)
                    break
        self.error.setStyleSheet("color: #166534;")
        self.error.setText("已保存。" if entry else "已删除。")
        return True
