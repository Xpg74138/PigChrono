"""Canvas-first manual annotation shell with interval editing and autosave."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QSettings, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QFont, QIcon, QKeySequence, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline import __version__, annotation_store, desktop
from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline.desktop import find_frame_dir as desktop_find_frame_dir
from annot_pipeline.desktop_resources import RESOURCES, install_fonts
from annot_pipeline.disk_io import run_disk_task
from annot_pipeline.gaze_integration import GazeWorkbenchMixin
from annot_pipeline.label_manager_ui import LabelManagerDialog
from annot_pipeline.manual_ui import ManualRelationAnnotatorWindow
from annot_pipeline.workbench_commands import (
    DocumentHistory,
    check_resize_conflicts,
    commit_editor,
    delete_editor_range,
    editor_view,
    interval_error,
    resize_annotation,
)
from annot_pipeline.workbench_theme import (
    CATEGORY_COLORS,
    THEMES,
    InstancePalette,
    annotation_style,
    apply_palette,
    color_swatch,
    icon,
)
from annot_pipeline.workbench_widgets import (
    DIMENSION_LABELS,
    LABEL_KEYS,
    ContentHeightScrollArea,
    FrameListModel,
    InlineEditor,
    SubjectHeader,
    WorkbenchCanvas,
    WorkbenchTimeline,
)


class WorkbenchMixin:
    def __init__(self, *args, **kwargs):
        self.workbench_ready = False
        self.theme_mode = "light"
        self.annotation_dimension = "posture"
        self._pig_palettes = {}
        self.history = DocumentHistory()
        self.editor_dirty = False
        self._saving_editor = False
        self.target_picking = False
        self.inspector_requested = True
        self.left_requested = False
        self.focus_mode = False
        self.error_latched = ""
        self.symbol_buttons = []
        self.command_actions = {}
        self._editor_signature = None
        self._layout_busy = False
        self._ui_settings = (
            QSettings("PigChrono", "Annotator")
            if QApplication.platformName() != "offscreen"
            else None
        )
        self._annotation_dirs = {}
        self._timeline_resize = None
        self._playback_panel_updated_at = float("-inf")
        self.custom_label_definitions = []
        self.custom_target_types = []
        self._library = catalog.library([])
        self.label_catalog_error = ""
        install_fonts()
        super().__init__(*args, **kwargs)
        self.reload_label_catalog()
        self.setWindowIcon(QIcon(str(RESOURCES / "app.svg")))
        self.setWindowTitle("PigChrono · 猪行为时序标注工作台")
        if self._ui_settings:
            self._ui_settings.remove("theme")
            self._ui_settings.remove("canvas_dark")
            geometry = self._ui_settings.value("geometry")
            if geometry:
                self.restoreGeometry(geometry)
        self.fit_initial_window_to_screen()
        self.apply_styles()
        self.update_labels()
        QTimer.singleShot(0, self.apply_layout_budget)

    def fit_initial_window_to_screen(self, available=None):
        """Keep bottom controls on-screen, including restored oversized windows.

        Qt's screen geometry is in logical pixels, so display scaling and desktop
        panels are already accounted for. Leave room for native window borders.
        """
        if available is None:
            available = self.screen().availableGeometry()
        usable = available.adjusted(16, 32, -16, -32)
        self.setMinimumSize(min(1080, usable.width()), min(680, usable.height()))
        self.resize(self.size().boundedTo(usable.size()))
        self.move(
            max(usable.left(), min(self.x(), usable.right() - self.width() + 1)),
            max(usable.top(), min(self.y(), usable.bottom() - self.height() + 1)),
        )

    def tool(self, name, text, callback, parent=None):
        button = QToolButton(parent)
        button.setIcon(icon(name))
        button.setIconSize(QSize(18, 18))
        button.setToolTip(text)
        button.setAccessibleName(text)
        button.setFixedSize(30, 28)
        button.clicked.connect(callback)
        if name in {"select", "hand"}:
            button.setCheckable(True)
            button.setChecked(name == "select")
        self.symbol_buttons.append((button, name))
        return button

    def build_ui(self):
        self.setMinimumSize(1080, 680)
        self.path_input = QLineEdit(self)
        self.path_input.hide()
        self.fps_input = QLineEdit(str(self.config.get("annotation", {}).get("fps", 25)), self)
        self.fps_input.hide()
        self.frame_counter_label = QLabel("0 / 0")
        self.frame_counter_label.setMinimumWidth(80)
        self.status_label = QLabel("打开片段 · Ctrl+O")
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.canvas = WorkbenchCanvas(self)
        self.canvas.trackClicked.connect(self.select_track)
        self.timeline = WorkbenchTimeline(self)
        self.timeline.seekRequested.connect(self.seek_seconds)
        self.timeline.eventSelected.connect(self.activate_event)
        self.timeline.eventDragged.connect(self.drag_event_boundary)
        self.timeline.dragFinished.connect(self.finish_timeline_drag)
        self.tools_dialog = QDialog(self)
        self.tools_dialog.setWindowTitle("工作区 · 关系 / 设施 / 导出")
        self.tools_dialog.resize(940, 720)
        tools_layout = QVBoxLayout(self.tools_dialog)
        tools_layout.setContentsMargins(4, 4, 4, 4)
        self.backend_panel = super().build_right_panel()
        self.scene_graph.color_lookup = self.object_display_color
        tools_layout.addWidget(self.backend_panel)
        self.tabs.setCurrentIndex(0)
        self.tabs.currentChanged.connect(self._workspace_tab_changed)
        self.tools_dialog.finished.connect(lambda *_: self.tabs.setCurrentIndex(0))
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.top_bar = QFrame()
        self.top_bar.setObjectName("workbenchTop")
        self.top_bar.setFixedHeight(40)
        top = QHBoxLayout(self.top_bar)
        top.setContentsMargins(6, 4, 6, 4)
        top.setSpacing(4)
        self.file_menu = QMenu(self)
        self.open_button = self.tool("folder", "打开片段 · Ctrl+O", self.choose_and_load_dir)
        top.addWidget(self.open_button)
        menu_button = QToolButton()
        menu_button.setText("文件")
        menu_button.setMenu(self.file_menu)
        menu_button.setPopupMode(QToolButton.InstantPopup)
        top.addWidget(menu_button)
        self.label_manager_button = QToolButton()
        self.label_manager_button.setText("标签")
        self.label_manager_button.setToolTip("标签与目标类型管理 · Ctrl+L")
        self.label_manager_button.clicked.connect(lambda: self.open_label_manager())
        top.addWidget(self.label_manager_button)
        self.gaze_button = QToolButton()
        self.gaze_button.setText("眼动")
        self.gaze_button.setAccessibleName("眼动采集与轨迹回放")
        top.addWidget(self.gaze_button)
        for name, text, action in (
            ("select", "选择 · V", lambda: self.set_hand(False)),
            ("hand", "平移 · 按住H / 中键拖动", lambda: self.set_hand(True)),
            ("polygon", "首帧设施 SEG · P", self.edit_facilities),
        ):
            top.addWidget(self.tool(name, text, action))
        self.undo_button = self.tool("undo", "撤销 · Ctrl+Z", self.undo_annotation)
        self.redo_button = self.tool(
            "redo", "重做 · Ctrl+Shift+Z", lambda: self.undo_annotation(True)
        )
        top.addWidget(self.undo_button)
        top.addWidget(self.redo_button)
        self.clip_title = QLabel("PIGCHRONO  /  猪行为时序标注")
        self.clip_title.setProperty("muted", True)
        self.clip_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        top.addWidget(self.clip_title, 1)
        for check in (self.show_masks if hasattr(self, "show_masks") else None,):
            if check:
                top.addWidget(check)
        top.addWidget(self.tool("focus", "全屏专注 · F11", self.toggle_focus))
        top.addWidget(self.tool("help", "快捷键 · F1", self.show_shortcuts))
        outer.addWidget(self.top_bar)
        self.body = QWidget()
        body = QHBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.navigation = QFrame()
        self.navigation.setObjectName("navigationRail")
        self.navigation.setFixedWidth(44)
        nav = QVBoxLayout(self.navigation)
        nav.setContentsMargins(2, 5, 2, 5)
        nav.setSpacing(5)
        for name, text, callback in (
            ("queue", "样本", lambda: self.show_left("samples")),
            ("objects", "实例", lambda: self.show_left("objects")),
            ("graph", "关系", lambda: self.open_workspace(self.visualization_page)),
            ("polygon", "设施", lambda: self.open_workspace_name("设施")),
            ("export", "导出", lambda: self.open_workspace_name("设施")),
        ):
            nav.addWidget(self.nav_button(name, text, callback))
        nav.addStretch(1)
        nav.addWidget(self.nav_button("help", "帮助", self.show_shortcuts))
        body.addWidget(self.navigation)
        self.left_stack = QStackedWidget()
        self.frame_model = FrameListModel(self)
        self.frame_list = QListView()
        self.frame_list.setModel(self.frame_model)
        self.frame_list.setUniformItemSizes(True)
        self.frame_list.clicked.connect(lambda index: self.seek_seconds(index.row() / self.fps()))
        sample_page = QWidget()
        samples = QVBoxLayout(sample_page)
        samples.setContentsMargins(7, 5, 7, 5)
        samples.addWidget(QLabel("样本队列"))
        self.frame_search = QLineEdit()
        self.frame_search.setPlaceholderText("跳到帧号，按Enter")
        self.frame_search.returnPressed.connect(self.jump_from_search)
        samples.addWidget(self.frame_search)
        samples.addWidget(self.frame_list, 1)
        self.left_stack.addWidget(sample_page)
        object_page = super().build_left_panel()
        for check in (self.show_masks, self.show_relations, self.show_postures):
            top.insertWidget(max(0, top.count() - 3), check)
        self.left_stack.addWidget(object_page)
        self.left_stack.hide()
        body.addWidget(self.left_stack)
        self.canvas_workspace = QWidget()
        self.canvas_workspace.setObjectName("canvasWorkspace")
        canvas_layout = QVBoxLayout(self.canvas_workspace)
        canvas_layout.setContentsMargins(2, 0, 2, 0)
        canvas_layout.setSpacing(0)
        self.canvas_notice = QLabel(self.canvas)
        self.canvas_notice.setFixedSize(320, 28)
        self.canvas_notice.setStyleSheet(
            "background: #fff7ed; color: #9a3412; border: 1px solid #b45309; padding: 2px;"
        )
        self.canvas_notice.hide()
        self.exit_focus_button = self.tool(
            "focus", "退出专注 · F11", self.toggle_focus, self.canvas
        )
        self.exit_focus_button.hide()
        canvas_layout.addWidget(self.canvas, 1)
        self.transport = QWidget()
        self.transport.setObjectName("frameTransport")
        self.transport.setFixedHeight(34)
        self.transport_layout = QVBoxLayout(self.transport)
        self.transport_layout.setContentsMargins(0, 0, 0, 0)
        self.transport_layout.setSpacing(0)
        self.transport_main = QWidget()
        self.transport_layout.addWidget(self.transport_main)
        transport = QHBoxLayout(self.transport_main)
        transport.setContentsMargins(4, 3, 4, 3)
        transport.setSpacing(3)
        for name, text, callback in (
            ("left", "上一帧 · ←", lambda: self.step_frame(-1)),
            ("play", "播放 / 暂停 · Space", self.toggle_playback),
            ("right", "下一帧 · →", lambda: self.step_frame(1)),
        ):
            button = self.tool(name, text, callback)
            button.setFixedSize(28, 28)
            if name == "play":
                self.play_button = button
                button.setText("播放")
                button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
                button.setFixedWidth(66)
                button.setProperty("role", "playback")
            transport.addWidget(button)
        self.playback_speed_combo = QComboBox()
        self.playback_speed_combo.setFixedSize(74, 28)
        self.playback_speed_combo.setAccessibleName("播放倍速")
        self.playback_speed_combo.setFixedSize(74, 28)
        self.playback_speed_combo.setToolTip(
            "播放倍速 · Ctrl+, / Ctrl+.\n不改变标注FPS；高倍速可能跳过显示帧。"
        )
        for rate in desktop.PLAYBACK_SPEEDS:
            self.playback_speed_combo.addItem(f"{rate:g}×", rate)
        self.playback_speed_combo.setCurrentIndex(
            self.playback_speed_combo.findData(self.playback_speed)
        )
        self.playback_speed_combo.currentIndexChanged.connect(
            lambda: self.set_playback_speed(self.playback_speed_combo.currentData())
        )
        transport.addWidget(self.playback_speed_combo)
        transport.addWidget(self.frame_counter_label)
        self.frame_spin = QSpinBox()
        self.frame_spin.setRange(1, 1)
        self.frame_spin.setPrefix("#")
        self.frame_spin.setFixedWidth(85)
        self.frame_spin.setFixedHeight(28)
        self.frame_spin.valueChanged.connect(
            lambda value: self.seek_seconds((value - 1) / self.fps())
        )
        transport.addWidget(self.frame_spin)
        self.transport_actions = QWidget()
        actions = QHBoxLayout(self.transport_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(3)
        transport.addWidget(self.transport_actions, 1)
        actions.addStretch(1)
        for button, text in (
            (self.start_button, "开始 ["),
            (self.end_button, "结束保存 ]"),
            (self.clear_button, "取消"),
        ):
            button.setText(text)
            button.setFixedHeight(28)
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(text) + 16)
            actions.addWidget(button)
        self.start_button.setProperty("role", "primary")
        self.end_button.setProperty("role", "commit")
        for button in (self.start_button, self.end_button):
            button.setIconSize(QSize(14, 14))
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(button.text()) + 38)
        self.start_button.setAccessibleName("开始标注区间")
        self.end_button.setAccessibleName("结束并保存区间")
        self.start_button.setToolTip("开始区间 · [")
        self.end_button.setToolTip("结束并保存区间 · ] / Enter")
        self.clear_button.setToolTip("取消待结束区间，不删除已保存标注 · Esc")
        canvas_layout.addWidget(self.transport)
        canvas_layout.addWidget(self.timeline)
        body.addWidget(self.canvas_workspace, 1)
        self.inspector = QFrame()
        self.inspector.setObjectName("inspector")
        inspection = QVBoxLayout(self.inspector)
        inspection.setContentsMargins(0, 0, 0, 0)
        inspection.setSpacing(4)
        self.subject_header = SubjectHeader(self.inspector)
        self.inspector_title = self.subject_header.name
        inspection.addWidget(self.subject_header)
        self.editor_scroll = ContentHeightScrollArea()
        self.editor_scroll.setWidgetResizable(True)
        self.editor_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.editor_scroll.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.editor_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.editor_scroll.setMinimumHeight(100)
        self.editor_autosave_timer = QTimer(self)
        self.editor_autosave_timer.setSingleShot(True)
        self.editor_autosave_timer.setInterval(450)
        self.editor_autosave_timer.timeout.connect(self.autosave_editor)
        self.inline_editor = InlineEditor(self.inspector, catalog_owner=self)
        self.inline_editor.saveRequested.connect(self.save_inline_edit)
        self.inline_editor.changed.connect(self.editor_changed)
        self.inline_editor.resetRequested.connect(self.reset_inline_edit)
        self.inline_editor.dimensionRequested.connect(self.switch_annotation_dimension)
        self.inline_editor.scopeChanged.connect(self.update_subject_context)
        self.inline_editor.scopeChanged.connect(self.schedule_editor_autosave)
        for spin in (self.inline_editor.start_frame, self.inline_editor.end_frame):
            spin.editingFinished.connect(self.schedule_editor_autosave)
        self.editor_scroll.setWidget(self.inline_editor)
        inspection.addWidget(self.editor_scroll, 0)
        self.editor_buttons = self.inline_editor.findChild(QDialogButtonBox)
        self.delete_annotation_button = self.editor_buttons.addButton(
            "删除本帧", QDialogButtonBox.DestructiveRole
        )
        self.delete_annotation_button.setProperty("role", "danger")
        self.delete_annotation_button.setAutoDefault(False)
        self.delete_annotation_button.setDefault(False)
        self.delete_annotation_button.clicked.connect(self.delete_selected_event)
        self.delete_annotation_button.setToolTip("Delete 删除选中范围 · Ctrl+Z 可撤销")
        inspection.addWidget(self.editor_buttons)
        self.event_scope_combo = QComboBox()
        self.event_scope_combo.addItem("当前帧标注", "frame")
        self.event_scope_combo.addItem("本帧全部判断", "all")
        self.event_scope_combo.addItem("选中主体全部区间", "track")
        self.event_scope_combo.currentIndexChanged.connect(self.render_event_list)
        inspection.addWidget(self.event_scope_combo)
        self.event_tree.setMinimumHeight(96)
        self.event_tree.setMaximumHeight(16777215)
        self.event_tree.setHeaderHidden(True)
        for column in (1, 2, 3):
            self.event_tree.setColumnHidden(column, True)
        self.event_tree.header().setStretchLastSection(True)
        inspection.addWidget(self.event_tree, 1)
        body.addWidget(self.inspector)
        self.inspector_rail = QFrame()
        self.inspector_rail.setFixedWidth(44)
        ir = QVBoxLayout(self.inspector_rail)
        ir.setContentsMargins(2, 5, 2, 5)
        ir.addStretch(1)
        body.addWidget(self.inspector_rail)
        outer.addWidget(self.body, 1)
        self.status_bar = QWidget()
        self.status_bar.setFixedHeight(20)
        status = QHBoxLayout(self.status_bar)
        status.setContentsMargins(7, 0, 7, 0)
        self.save_indicator = QLabel("— 未打开片段")
        self.save_indicator.setObjectName("saveIndicator")
        status.addWidget(self.save_indicator)
        status.addWidget(self.status_label, 1)
        self.gaze_status = QLabel("眼动 · 未连接")
        self.gaze_status.setAccessibleName("眼动采集状态")
        status.addWidget(self.gaze_status)
        self.area_indicator = QLabel("", self.status_bar)
        self.area_indicator.setProperty("muted", True)
        self.area_indicator.hide()
        outer.addWidget(self.status_bar)
        self.workbench_ready = True
        self.resize(1600, 900)
        self.sync_editor(force=True)

    def nav_button(self, name, text, callback):
        button = self.tool(name, text, callback)
        button.setFixedSize(40, 46)
        button.setText(text)
        button.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        return button

    def build_menu(self):
        self.menuBar().hide()
        for text, callback in (
            ("打开片段  Ctrl+O", self.choose_and_load_dir),
            ("重新加载当前片段", self.load_selected_dir),
            ("更改标注保存目录…", self.choose_annotation_directory),
            ("标签管理  Ctrl+L", self.open_label_manager),
            ("导出标注 JSON", self.export_annotations_json),
            ("导出合并 CSV", self.export_current_csv),
            ("导出逐帧关系图", self.export_graphs),
            ("快捷键  F1", self.show_shortcuts),
        ):
            self.file_menu.addAction(text, callback)
        self.restore_directory_action = self.file_menu.addAction(
            "恢复片段原标注目录", self.restore_annotation_directory
        )
        self.restore_directory_action.setVisible(False)
        self.copy_error_action = self.file_menu.addAction(
            "复制最近错误详情", lambda: QApplication.clipboard().setText(self.last_error_details)
        )
        self.copy_error_action.setVisible(False)

    def _directory_key(self):
        # Separately recorded cameras may have identical clip names.
        identity = os.path.normcase(str(self.frame_dir)).encode("utf-8", "surrogatepass")
        return "annotationDirs/" + hashlib.sha256(identity).hexdigest()

    def annotation_directory(self):
        key = self._directory_key()
        saved = (
            self._ui_settings.value(key) if self._ui_settings else self._annotation_dirs.get(key)
        )
        return Path(saved) if saved else self.frame_dir.parent

    def _remember_directory(self, directory):
        key = self._directory_key()
        if self._ui_settings:
            if directory is None:
                self._ui_settings.remove(key)
            else:
                self._ui_settings.setValue(key, str(directory))
            self._ui_settings.sync()
        else:
            self._annotation_dirs[key] = directory

    def choose_annotation_directory(self):
        if not self.frame_dir or self.annotation_load_error:
            self.set_status("请先成功载入片段及原标注。")
            return
        self.pause_playback_for_edit()
        self.editor_autosave_timer.stop()
        directory = QFileDialog.getExistingDirectory(
            self,
            "为当前片段选择可写目录，保留原标注",
            "",
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if directory:
            self.change_annotation_directory(Path(directory))
        else:
            self.schedule_editor_autosave()

    def change_annotation_directory(self, directory):
        if not self.frame_dir or self.annotation_load_error:
            return False
        target = directory / self.output_path.name
        if target == self.output_path:
            self.set_status("当前已使用此保存目录。")
            self.schedule_editor_autosave()
            return False
        try:
            # Copy the last committed state first. Keep drafts, undo history and
            # the previous destination intact until the copy has succeeded.
            run_disk_task(
                self,
                "正在复制标注…",
                annotation_store.write_checked,
                target,
                self.annotation_document,
                None,
                False,
            )
        except (OSError, ValueError) as exc:
            self.set_status(f"更改保存目录失败，原标注未变：{exc}")
            return False
        self.output_path = target
        self.annotation_file_exists = True
        self._remember_directory(directory if directory != self.frame_dir.parent else None)
        self.update_clip_title()
        if self.editor_dirty and self.inline_editor.row.get("event_id"):
            if not self.save_inline_edit():
                return False
        if self.pending_start:
            self.error_latched = ""
            self.set_status("已切换保存目录，起点已保留。按 ] 保存本段。")
        else:
            self.set_status(f"已保存至 {target}")
        return True

    def restore_annotation_directory(self):
        if not self.frame_dir or self.pending_start or self.editor_dirty:
            self.set_status("请先完成或取消当前编辑。")
            return
        if self.gaze and self.gaze.session:
            self.set_status("请先结束眼动记录。")
            return
        if (
            QMessageBox.question(
                self,
                "恢复原标注目录",
                f"将重新载入帧目录旁的标注。另存文件会保留，内容不会合并。\n{self.output_path}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        self._remember_directory(None)
        self.path_input.setText(str(self.frame_dir))
        self.load_selected_dir()

    def label_catalog_path(self):
        return self.workspace_root / "label_catalog.json"

    def label_spec(self, key):
        return next((d for d in self.custom_label_definitions if d["key"] == key), None)

    def label_name(self, key):
        return (self.label_spec(key) or {}).get("name_zh", data.LABELS.get(key, key or "未选标签"))

    def reload_label_catalog(self):
        embedded = catalog.embedded_definitions(self.events + self.partial_events)
        try:
            self._library = catalog.read_library(self.label_catalog_path())
            self.label_catalog_error = ""
        except (ValueError, OSError) as exc:
            self._library = catalog.library([])
            self.label_catalog_error = str(exc)
        definitions = {d["key"]: d for d in self._library["labels"]}
        targets = {t["key"]: t for t in self._library["target_types"]}
        for item in embedded:
            if item["key"] not in self._library["removed_labels"]:
                definitions.setdefault(item["key"], item)
                if target := item.get("target_definition"):
                    targets.setdefault(target["key"], target)
        self.custom_label_definitions = list(definitions.values())
        self.custom_target_types = list(targets.values())
        if self.workbench_ready:
            self.refresh_label_options()

    def refresh_label_options(self):
        target = self.inline_editor.target.currentData()
        with QSignalBlocker(self.inline_editor.label), QSignalBlocker(self.inline_editor.target):
            self.inline_editor.refresh_labels()
            index = self.inline_editor.target.findData(target)
            if index >= 0:
                self.inline_editor.target.setCurrentIndex(index)
        self.update_annotation_context()

    def add_custom_label(self, entry):
        self.change_catalog_entry("label", entry)

    def change_catalog_entry(self, kind, entry, original_key=None):
        if self.pending_start:
            raise ValueError("请先结束区间，再管理标签。")
        if self.label_catalog_error:
            raise ValueError(self.label_catalog_error)
        labels = deepcopy(self.custom_label_definitions)
        targets = deepcopy(self.custom_target_types)
        removed = set(self._library["removed_labels"])
        entries = targets if kind == "target" else labels
        old = next((d for d in entries if d["key"] == original_key), None)
        if original_key and (not old or (entry and entry["key"] != original_key)):
            raise ValueError("标识不可修改，请重新选择。")
        if not old and (not entry or any(d["key"] == entry["key"] for d in entries)):
            raise ValueError("英文标识已存在或无效。")
        if kind == "target":
            if entry:
                entry = catalog.validate_target(entry)
                pig_labels = self.config.get("annotation", {}).get("pig_labels", [])
                if entry["key"] in {p.strip().casefold() for p in pig_labels}:
                    raise ValueError("目标类型不能与猪只类别重复。")
            if old and not entry:
                payload = desktop.read_json(self.facility_path()) or {}
                facilities = (
                    self.facilities
                    + self.facility_drafts
                    + [
                        f
                        for c in payload.get("cameras", {}).values()
                        for f in c.get("facilities", [])
                    ]
                )
                if any(f["class"] == original_key for f in facilities):
                    raise ValueError("该类型仍有设施实例，请先移除或修改设施。")
                if any(d["target_class"] == original_key for d in labels):
                    raise ValueError("该目标类型仍被行为标签引用，请先修改或删除相关标签。")
            if old and entry:
                for label in labels:
                    if label["target_class"] == original_key:
                        label.update(target_definition=entry, revision=uuid.uuid4().hex)
        else:
            if old and self.editor_dirty and self.inline_editor.label.currentData() == original_key:
                raise ValueError("请先完成或取消正在编辑的标注。")
            if entry:
                entry = catalog.validate_new_definition(entry)
                if old and old["dimension"] != entry["dimension"]:
                    raise ValueError("已保存标签不能切换姿态和行为类型。")
                if old or entry["key"] in removed:
                    entry["revision"] = uuid.uuid4().hex
            elif old:
                removed.add(original_key)
        if old and entry:
            entries[entries.index(old)] = entry
        elif old:
            entries.remove(old)
        else:
            entries.append(entry)
        updated = catalog.library(labels, targets, removed)
        catalog.write_library(self.label_catalog_path(), updated, expected=self._library)
        self._library = updated
        self.custom_label_definitions = updated["labels"]
        self.custom_target_types = updated["target_types"]
        if kind == "target" and self.frames:
            self.refresh_facility_views()
        self.refresh_label_options()
        self.set_status("目标类型已保存。" if kind == "target" else "标签库已保存。")

    def open_label_manager(self, dimension=None):
        if self.pending_start:
            self.set_status("请先结束区间并停止当前任务，再管理标签。")
            return
        existing = getattr(self, "_label_manager", None)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return existing
        self.play_timer.stop()
        self.update_playback_controls()
        self.reload_label_catalog()
        dialog = LabelManagerDialog(
            self, dimension if dimension in DIMENSION_LABELS else self.annotation_dimension
        )
        self._label_manager = dialog
        dialog.show()
        return dialog

    def load_events(self):
        super().load_events()
        if not self.annotation_load_error:
            self.reload_label_catalog()

    def apply_styles(self):
        apply_palette(self, self.theme_mode)
        for button, name in self.symbol_buttons:
            button.setIcon(icon(name, THEMES[self.theme_mode]["muted"]))
            button._action_icon = None
        if hasattr(self, "canvas"):
            self.canvas.update()
            self.timeline.update()
        if self.workbench_ready:
            self.render_event_list()
            self.decorate_tracks()
            self.update_subject_context()

    def _workspace_tab_changed(self, index):
        if not self.workbench_ready:
            return
        if index == 0:
            self.tools_dialog.hide()

    def open_workspace(self, page):
        self.tabs.setCurrentWidget(page)
        self.tools_dialog.show()
        self.tools_dialog.raise_()

    def open_workspace_name(self, name):
        for index in range(self.tabs.count()):
            if name in self.tabs.tabText(index):
                self.open_workspace(self.tabs.widget(index))
                return

    def apply_layout_budget(self):
        if not self.workbench_ready or self._layout_busy:
            return
        self._layout_busy = True
        try:
            for widget in (self.top_bar, self.navigation, self.status_bar):
                widget.setVisible(not self.focus_mode)
            for widget in (self.inspector, self.transport, self.timeline):
                widget.show()
            self.left_stack.hide()
            self.inspector_rail.hide()
            width = self.centralWidget().width()
            preferred = (
                256 if width >= 1800 else 240 if width >= 1600 else 224 if width >= 1280 else 208
            )
            self.inspector.setFixedWidth(min(preferred, max(188, width - 48 - 704)))
            if not self.timeline.expanded:
                self.timeline.set_expanded(True)
            self.centralWidget().layout().activate()
            self.adapt_manual_transport()
            self.canvas_workspace.layout().activate()
            self.update_clip_title()
            self.position_canvas_overlays()
            ratio = self.canvas_ratio()
            self.area_indicator.setText(f"净画布 {ratio:.0%}")
        finally:
            self._layout_busy = False

    def adapt_manual_transport(self):
        """Wrap interval actions on small screens instead of clipping controls."""
        stacked = self.canvas_workspace.width() < 760
        if stacked != bool(getattr(self, "_transport_stacked", False)):
            if stacked:
                self.transport_main.layout().removeWidget(self.transport_actions)
                self.transport_layout.addWidget(self.transport_actions)
                self.transport_actions.layout().setContentsMargins(4, 3, 4, 3)
            else:
                self.transport_layout.removeWidget(self.transport_actions)
                self.transport_main.layout().addWidget(self.transport_actions, 1)
                self.transport_actions.layout().setContentsMargins(0, 0, 0, 0)
            self._transport_stacked = stacked
        self.transport.setFixedHeight(68 if stacked else 34)
        self.transport_main.setFixedHeight(34)
        self.transport_actions.setFixedHeight(34 if stacked else 28)

    def canvas_ratio(self):
        total = self.centralWidget().width() * self.centralWidget().height()
        obstruction = 0
        for widget in (self.canvas_notice, self.exit_focus_button):
            if not widget.isHidden():
                obstruction += widget.width() * widget.height()
        return max(0, self.canvas.width() * self.canvas.height() - obstruction) / max(1, total)

    def position_canvas_overlays(self):
        self.canvas_notice.move(10, 10)
        self.canvas_notice.raise_()
        self.exit_focus_button.move(max(0, self.canvas.width() - 40), 10)
        self.exit_focus_button.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.workbench_ready:
            self.apply_layout_budget()
            QTimer.singleShot(0, self.apply_layout_budget)

    def toggle_inspector(self):
        self.apply_layout_budget()
        self.inline_editor.label.setFocus(Qt.ShortcutFocusReason)
        return

    def show_narrow_inspector(self):
        self.toggle_inspector()
        return

    def show_left(self, page="samples"):
        desired = 0 if page == "samples" else 1
        self.left_requested = not (
            self.left_requested and self.left_stack.currentIndex() == desired
        )
        self.left_stack.setCurrentIndex(desired)
        self.apply_layout_budget()
        if self.left_requested and self.left_stack.isHidden():
            dialog = QDialog(self)
            dialog.setWindowTitle("样本队列" if desired == 0 else "猪只实例")
            dialog.resize(330, 500)
            view = QListView() if desired == 0 else None
            layout = QVBoxLayout(dialog)
            if view:
                view.setModel(self.frame_model)
                view.clicked.connect(lambda index: self.seek_seconds(index.row() / self.fps()))
                layout.addWidget(view)
            else:
                listing = QListWidget()
                listing.addItems([f"猪 {r.track_id}" for r in self.visible_tracks()])
                listing.itemClicked.connect(
                    lambda item: self.select_track(item.text().removeprefix("猪 "))
                )
                layout.addWidget(listing)
            self._queue_dialog = dialog
            dialog.show()

    def toggle_timeline(self):
        self.timeline.set_expanded(True)
        self.apply_layout_budget()

    def toggle_focus(self):
        self.focus_mode = not self.focus_mode
        if self.focus_mode:
            self._focus_geometry = self.saveGeometry()
            self._focus_maximized = self.isMaximized()
            self.showFullScreen()
        else:
            self.showNormal()
            self.restoreGeometry(self._focus_geometry)
            if self._focus_maximized:
                self.showMaximized()
        self.apply_layout_budget()
        self.update_canvas_notice()
        self.canvas.setFocus()

    def update_canvas_notice(self):
        if not self.workbench_ready:
            return
        self.exit_focus_button.setVisible(self.focus_mode)
        message = self.error_latched
        self.canvas_notice.setVisible(bool(message))
        if message:
            self.canvas_notice.setText(
                self.canvas_notice.fontMetrics().elidedText(
                    ("! " if self.error_latched else "") + message, Qt.ElideRight, 310
                )
            )
            self.canvas_notice.setToolTip(message)
        self.area_indicator.setText(f"净画布 {self.canvas_ratio():.0%}")

    def set_hand(self, value):
        self.canvas.hand = value
        self.canvas.setCursor(Qt.OpenHandCursor if value else Qt.ArrowCursor)
        for button, name in self.symbol_buttons:
            if name in {"select", "hand"}:
                button.setChecked((name == "hand") == value)

    @staticmethod
    def row_dimension(row):
        if "_completion" in row:
            return row["_completion"].get("dimension")
        return row.get("dimension")

    def switch_annotation_dimension(self, dimension):
        if dimension not in DIMENSION_LABELS:
            return False
        if self.pending_start:
            self.update_annotation_context()
            self.set_status("请先结束或清除当前区间，再切换标注类型。")
            return False
        self.pause_playback_for_edit()
        if self.inline_editor.dimension.currentData() == dimension:
            self.update_annotation_context()
            return True
        original = self.inline_editor.row
        if original.get("event_id") and self.inline_editor.dimension.currentData() is None:
            self.inline_editor.dimension.setCurrentIndex(
                self.inline_editor.dimension.findData(dimension)
            )
            self.sync_backend_editor()
            self.update_annotation_context()
            return True
        if not self.save_before_context_change():
            self.update_annotation_context()
            return False
        self.annotation_dimension = dimension
        self.active_event_id = ""
        self.target_picking = False
        self.sync_editor(force=True)
        self.sync_backend_editor()
        self.render_event_list()
        self.sync_event_tree_selection()
        self.update_canvas_notice()
        self.set_status(f"当前：{DIMENSION_LABELS[dimension]}")
        return True

    def update_annotation_context(self):
        if not self.workbench_ready:
            return
        fields = self.inline_editor.fields()
        dimension = fields.get("dimension")
        self.annotation_dimension = dimension
        value = fields.get("posture") if dimension == "posture" else fields.get("predicate")
        name = DIMENSION_LABELS.get(dimension, "类型待补充")
        row = self.event_row(self.active_event_id)
        selected_id = self.inline_editor.row.get("event_id")
        self.delete_annotation_button.setEnabled(
            bool(selected_id and self.event_row(selected_id)) and (not self.pending_start)
        )
        self.delete_annotation_button.setText(
            ("删除整段" if self.inline_editor.scope.currentData() == "segment" else "删除本帧")
            if selected_id
            else "删除标注"
        )
        status = (
            "! 保存失败"
            if self.error_latched and self.editor_dirty
            else "区间待结束"
            if self.pending_start
            else "◷ 待自动保存"
            if self.editor_dirty and selected_id
            else "◷ 新区间待开始"
            if self.editor_dirty
            else "△ 待补充"
            if row and row.get("_completion") is not None
            else "○ 待复核"
            if row and row.get("review_status") == "needs_review"
            else "✓ 已保存"
            if row
            else "— 未标注"
        )
        label = (fields.get("label_definition") or {}).get("name_zh", self.label_name(value))
        label = label.replace("（含走动）", "")
        if dimension == "relation" and value and (fields.get("state") != "present"):
            label += " · " + data.STATE_LABELS.get(fields.get("state"), "判断待填")
        summary = f"{name} · {label} | {status}"
        self.inline_editor.mode_summary.setText(summary)
        self.inline_editor.mode_summary.setToolTip(summary)
        self.inline_editor.mode_switch.set_dimension(dimension)
        self.inline_editor.mode_switch.setEnabled(not bool(self.pending_start))
        self.timeline.set_context(dimension, summary, status)
        self.update_action_hierarchy()

    @staticmethod
    def set_visual_property(widget, name, value):
        if widget.property(name) != value:
            widget.setProperty(name, value)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()

    def update_action_hierarchy(self):
        """Emphasize the next valid action without using class/identity colours."""
        if not self.workbench_ready:
            return
        error = interval_error(self.inline_editor.fields())
        pending = bool(self.pending_start)
        busy = bool(self._timeline_resize)
        can_start = bool(self.frames) and not error and not busy
        self.start_button.setToolTip(error or "开始区间 · [")
        self.start_button.setEnabled(can_start and (not pending))
        self.end_button.setEnabled(pending and (not busy))
        self.clear_button.setEnabled(pending and (not busy))
        self.play_button.setEnabled(bool(self.frames) and (not busy))
        for button, name, active_color in (
            (self.start_button, "range_start", "#ffffff"),
            (self.end_button, "save", "#ffffff"),
            (
                self.play_button,
                "pause" if self.play_timer.isActive() else "play",
                "#ffffff" if self.play_timer.isActive() else "#004a9f",
            ),
        ):
            color = active_color if button.isEnabled() else THEMES[self.theme_mode]["muted"]
            signature = (name, color)
            if getattr(button, "_action_icon", None) != signature:
                button._action_icon = signature
                button.setIcon(icon(name, color))
        workflow = (
            "error"
            if self.error_latched
            else "pending"
            if pending
            else "dirty"
            if self.editor_dirty
            else "saved"
            if self.inline_editor.row.get("event_id")
            else "idle"
        )
        self.set_visual_property(self.inline_editor.mode_summary, "workflow", workflow)
        self.set_visual_property(self.save_indicator, "workflow", workflow)
        self.set_visual_property(self.play_button, "playing", self.play_timer.isActive())

    def update_subject_context(self):
        """All selection affordances describe the same committed UI context."""
        if not self.workbench_ready:
            return
        track_id = self.selected_track_id
        frame = self.frame_index + 1
        obj = (
            next(
                (
                    o
                    for o in self.current_visualization()["objects"]
                    if o["instance_id"] == f"pig:{track_id}"
                ),
                None,
            )
            if track_id
            else None
        )
        caption = (
            "保存失败 · 修改已保留"
            if self.error_latched and self.editor_dirty
            else "主体锁定 · 点选目标"
            if self.target_picking
            else "区间待结束 · 主体锁定"
            if self.pending_start
            else "正在编辑 · 自动保存"
            if self.editor_dirty and self.inline_editor.row.get("event_id")
            else "新区间待开始"
            if self.editor_dirty
            else "当前标注主体"
        )
        self.subject_header.set_context(
            (self.clip_generation, track_id), track_id, frame, bool(obj), caption
        )
        self.subject_header.thumbnail.set_subject(
            self.get_display_pixmap(self.frame_index) if obj else None,
            obj,
            self.frame_image_size(self.frame_index) if obj else None,
        )
        identity = self.pig_color(track_id) if track_id else THEMES["light"]["edge"]
        if getattr(self.subject_header, "identity_color", None) != identity:
            self.subject_header.identity_color = identity
            self.subject_header.setStyleSheet(
                f"QFrame#subjectContext {{ border-left-color: {identity}; }}"
            )
        name = f"▶ 猪 {track_id} · 当前主体" if track_id else "未选择主体"
        if hasattr(self, "inspector_toggle"):
            self.inspector_toggle.setText(f"猪{track_id}" if track_id else "属性")
            self.inspector_toggle.setToolTip(name + " · 展开属性 Ctrl+2")
        self.timeline.setAccessibleName(f"猪 {track_id} 的姿态与关系时间轴")
        dialog = getattr(self, "_narrow_dialog", None)
        if dialog is not None:
            dialog.setWindowTitle(f"猪 {track_id} · 编辑标注" if track_id else "编辑标注")
        self.canvas.update()
        self.update_annotation_context()

    def sync_editor(self, *, force=False):
        if not self.workbench_ready:
            return
        if self.editor_dirty and (not force):
            self.update_subject_context()
            return
        pending = self.pending_start is not None
        self.inline_editor.setEnabled(not pending)
        self.editor_buttons.setEnabled(not pending)
        if pending:
            first = round(float(self.pending_start["start_sec"]) * self.fps()) + 1
            row = dict(
                self.pending_start,
                start_frame=str(first),
                end_frame=str(max(first, self.frame_index + 1)),
                fps=str(self.fps()),
            )
            view = editor_view(self, row)
            self.inline_editor.load(
                view,
                self.current_visualization()["objects"],
                self.frame_index + 1,
                len(self.frames),
            )
            self.inline_editor.hint.setText(f"区间待结束 · 起点 #{first}")
            self.update_subject_context()
            return
        row = self.event_row(self.active_event_id)
        frame = self.frame_index + 1
        if row and (
            not int(row["start_frame"]) <= frame <= int(row["end_frame"])
            or self.row_dimension(row) != self.annotation_dimension
        ):
            row = None
        if row is None and self.selected_track_id:
            rows = self.events + self.partial_rows() + self.legacy_rows()
            row = next(
                (
                    r
                    for r in rows
                    if r.get("track_id") == self.selected_track_id
                    and int(r["start_frame"]) <= frame <= int(r["end_frame"])
                    and (self.row_dimension(r) == self.annotation_dimension)
                ),
                None,
            )
        self.active_event_id = row["event_id"] if row else ""
        signature = (
            frame,
            self.selected_track_id,
            (row or {}).get("event_id"),
            self.clip_generation,
            self.annotation_dimension,
        )
        if not force and signature == self._editor_signature:
            self.update_subject_context()
            return
        self._editor_signature = signature
        view = editor_view(self, row)
        if not row:
            view["_completion"]["dimension"] = self.annotation_dimension or "posture"
        self.inline_editor.load(
            view,
            self.current_visualization()["objects"],
            frame,
            len(self.frames),
            preserve_notes=self._saving_editor,
        )
        self.editor_dirty = False
        self.update_subject_context()

    def editor_changed(self):
        if self.play_timer.isActive():
            self.play_timer.stop()
            self.update_playback_controls()
        self.editor_dirty = True
        self.save_indicator.setText(
            "◷ 待自动保存" if self.inline_editor.row.get("event_id") else "◷ 新区间待开始"
        )
        fields = self.inline_editor.fields()
        self.annotation_dimension = fields.get("dimension")
        subject = fields.get("subject_id")
        if subject and subject.startswith("pig:"):
            self.selected_track_id = subject.removeprefix("pig:")
            self.sync_track_tree_selection()
            self.decorate_tracks()
        self.target_picking = (
            fields.get("dimension") == "relation"
            and bool(fields.get("predicate"))
            and catalog.target_required(fields)
            and (not fields.get("object_id"))
        )
        self.update_subject_context()
        self.update_canvas_notice()
        self.update_history_controls()
        self.schedule_editor_autosave()

    def schedule_editor_autosave(self):
        """Only existing intervals auto-commit; a new label remains a range draft."""
        self.editor_autosave_timer.stop()
        if (
            self.workbench_ready
            and self.editor_dirty
            and self.inline_editor.row.get("event_id")
            and (not self._saving_editor)
            and (not self.pending_start)
        ):
            self.editor_autosave_timer.start()

    def autosave_editor(self):
        if not self.editor_dirty or not self.inline_editor.row.get("event_id"):
            return
        if self.pending_start or self._saving_editor:
            return
        focus = QApplication.focusWidget()
        editing_boundary = (
            any(
                (focus is spin or spin.isAncestorOf(focus)) and spin.lineEdit().isModified()
                for spin in (self.inline_editor.start_frame, self.inline_editor.end_frame)
            )
            if focus is not None
            else False
        )
        if (
            getattr(self, "_ime_active", False)
            or editing_boundary
            or QApplication.activePopupWidget() is not None
            or (self._timeline_resize is not None)
        ):
            self.editor_autosave_timer.start()
            return
        self.save_inline_edit()

    def reset_inline_edit(self):
        self.editor_autosave_timer.stop()
        self.editor_dirty = False
        self.target_picking = False
        self.error_latched = ""
        self.sync_editor(force=True)
        self.set_status("已取消修改；已保存标注不变。")
        self.update_history_controls()

    def save_before_context_change(self):
        if (
            self.inline_editor.row.get("event_id")
            and self.inline_editor.scope.currentData() == "segment"
        ):
            for spin in (self.inline_editor.start_frame, self.inline_editor.end_frame):
                spin.interpretText()
        if self.editor_dirty and (not self.inline_editor.row.get("event_id")):
            self.set_status("新区间待保存；[ 起点，] 终点，Esc 取消。")
            return False
        return not self.editor_dirty or self.save_inline_edit()

    def save_inline_edit(self):
        if not self.workbench_ready or self._saving_editor:
            return False
        self.editor_autosave_timer.stop()
        self.pause_playback_for_edit()
        if self.pending_start:
            self.set_status("请先用 ] 结束区间，或清除待结束操作。")
            return False
        if self._timeline_resize is not None:
            self.set_status("请先松开时间轴端点完成调整，或 Esc 取消。")
            return False
        self._saving_editor = True
        try:
            if self.inline_editor.scope.currentData() == "segment":
                for spin in (self.inline_editor.start_frame, self.inline_editor.end_frame):
                    spin.interpretText()
            if not self.editor_dirty:
                return bool(self.frames)
            editor = self.inline_editor
            saved = self.event_row(editor.row.get("event_id", ""))
            unchanged = bool(
                saved
                and editor.fields() == editor_view(self, saved)["_completion"]
                and (editor.notes.toPlainText().strip() == saved.get("notes", "").strip())
                and (
                    editor.scope.currentData() == "frame"
                    or editor.bounds() == (int(saved["start_frame"]), int(saved["end_frame"]))
                )
            )
            if not unchanged:
                candidate = commit_editor(self)
                self.editor_dirty = False
                self.keep_frame_in_interval(candidate)
                self.refresh_after_command()
            else:
                candidate = saved
                self.editor_dirty = False
                editor.set_error("")
            fields = self.inline_editor.fields()
            self.target_picking = bool(
                fields.get("dimension") == "relation"
                and fields.get("predicate")
                and catalog.target_required(fields)
                and (not fields.get("object_id"))
            )
            self.set_status(
                "已保存 · 待补充" if data.is_partial_annotation(candidate) else "已保存"
            )
            self.update_subject_context()
            self.update_history_controls()
            return True
        except (ValueError, OSError, KeyError, IndexError) as exc:
            self.inline_editor.set_error("保存失败：" + str(exc))
            self.set_status("保存失败：" + str(exc) + "；修改已保留，可重试或 Ctrl+Z 撤销。")
            return False
        finally:
            self._saving_editor = False
            self.editor_autosave_timer.stop()

    def refresh_after_command(self):
        self.rebuild_event_indices()
        self.update_labels()
        self.render_event_list()
        self.sync_editor(force=True)
        self.canvas.update()
        self.timeline.update()
        self.update_history_controls()

    def assign_label(self, key):
        if not self.frames or not self.selected_track_id:
            self.set_status("请先在画布选中主体猪只。")
            return
        if self.pending_start:
            self.set_status("请先结束区间并停止当前任务。")
            return
        custom = self.label_spec(key)
        if key not in data.LABELS and (not custom):
            self.set_status("标签不存在，请先在标签管理中新增。")
            return
        self.pause_playback_for_edit()
        dimension = (
            custom["dimension"]
            if custom
            else "relation"
            if key in data.BEHAVIOR_TARGET_CLASSES
            else "posture"
        )
        if (
            dimension != self.annotation_dimension
            and self.editor_dirty
            and self.inline_editor.row.get("event_id")
            and (not self.save_before_context_change())
        ):
            return
        self.annotation_dimension = dimension
        frame = self.frame_index + 1
        row = self.event_row(self.active_event_id)
        if row and (
            (row.get("_completion", {}).get("dimension") or row.get("dimension")) != dimension
            or row.get("track_id") != self.selected_track_id
            or (not int(row["start_frame"]) <= frame <= int(row["end_frame"]))
        ):
            row = None
        if row is None:
            candidates = self.events + self.partial_rows() + self.legacy_rows()
            row = next(
                (
                    r
                    for r in candidates
                    if r.get("track_id") == self.selected_track_id
                    and int(r["start_frame"]) <= frame <= int(r["end_frame"])
                    and (
                        (r.get("_completion", {}).get("dimension") or r.get("dimension"))
                        == dimension
                    )
                    and (
                        dimension == "posture"
                        or (r.get("predicate") or r.get("_completion", {}).get("predicate")) == key
                    )
                ),
                None,
            )
        preserve = bool(
            row
            and self.inline_editor.row.get("event_id") == row["event_id"]
            or (not row and self.editor_dirty and (not self.inline_editor.row.get("event_id")))
        )
        previous_scope = self.inline_editor.scope.currentData() if preserve else None
        previous_bounds = self.inline_editor.bounds() if preserve else None
        previous_notes = (
            self.inline_editor.notes.toPlainText() if preserve and self.editor_dirty else None
        )
        view = editor_view(self, row)
        if not row and preserve:
            view["_completion"] = deepcopy(self.inline_editor.fields())
        fields = view["_completion"]
        previous_predicate = fields.get("predicate")
        fields.update(
            dimension=dimension,
            subject_id=f"pig:{self.selected_track_id}",
            posture=key if dimension == "posture" else None,
            predicate=key if dimension == "relation" else None,
        )
        if custom:
            fields["label_definition"] = deepcopy(custom)
        else:
            fields.pop("label_definition", None)
        if dimension == "relation":
            fields["state"] = "present"
            if previous_predicate != key:
                fields["object_id"] = None
        self.inline_editor.load(
            view, self.current_visualization()["objects"], frame, len(self.frames)
        )
        if preserve:
            self.inline_editor.loading = True
            self.inline_editor.scope.setCurrentIndex(
                self.inline_editor.scope.findData(previous_scope)
            )
            if previous_scope == "segment":
                self.inline_editor.start_frame.setValue(previous_bounds[0])
                self.inline_editor.end_frame.setValue(previous_bounds[1])
            if previous_notes is not None:
                self.inline_editor.notes.setPlainText(previous_notes)
            self.inline_editor.refresh_bounds()
            self.inline_editor.loading = False
        self.editor_changed()
        self.sync_backend_editor()
        if dimension == "posture" and row:
            self.save_inline_edit()
        elif dimension == "relation":
            self.target_picking = catalog.target_required(fields) and (not fields.get("object_id"))
            self.update_subject_context()
            self.set_status(
                f"猪 {self.selected_track_id} · {self.label_name(key)}；"
                + ("目标可留空；" if catalog.target_required(fields) else "无需客体；")
                + "[ 起点，] 终点。"
            )
        else:
            self.set_status(f"{self.label_name(key)} · [ 起点，] 终点，Space 播放。")
        self.canvas.setFocus()

    def sync_backend_editor(self):
        fields = self.inline_editor.fields()
        if fields.get("label_definition"):
            return
        dimension = fields.get("dimension")
        self.dimension_combo.setCurrentIndex(max(0, self.dimension_combo.findData(dimension)))
        value = fields.get("posture") if dimension == "posture" else fields.get("predicate")
        if value:
            self.set_behavior(value)
        if self.target_combo.findData(None) < 0:
            self.target_combo.insertItem(0, "未填写目标", None)
        self.target_combo.setCurrentIndex(
            max(0, self.target_combo.findData(fields.get("object_id")))
        )
        self.state_combo.setCurrentIndex(max(0, self.state_combo.findData(fields.get("state"))))
        self.notes_input.setPlainText(self.inline_editor.notes.toPlainText())

    def pick_relation_target(self, position):
        if not self.target_picking or not (
            self.editor_dirty or self.inline_editor.row.get("event_id")
        ):
            return False
        g = self.canvas.image_geometry()
        if not g:
            return False
        point = QPointF((position.x() - g.x) / g.scale_x, (position.y() - g.y) / g.scale_y)
        fields = self.inline_editor.fields()
        expected = (fields.get("label_definition") or {}).get(
            "target_class"
        ) or data.BEHAVIOR_TARGET_CLASSES.get(fields.get("predicate"))
        for obj in reversed(self.current_visualization()["objects"]):
            if obj["label"] != expected or obj["instance_id"] == fields.get("subject_id"):
                continue
            parts = obj.get("polygons") or ([obj["polygon"]] if obj.get("polygon") else [])
            inside = any(
                QPolygonF([QPointF(*p) for p in part]).containsPoint(point, Qt.OddEvenFill)
                for part in parts
            )
            if not parts:
                x1, y1, x2, y2 = obj["box"]
                inside = x1 <= point.x() <= x2 and y1 <= point.y() <= y2
            if inside:
                index = self.inline_editor.target.findData(obj["instance_id"])
                if index >= 0:
                    self.inline_editor.target.setCurrentIndex(index)
                    self.target_picking = False
                    self.sync_backend_editor()
                    self.update_subject_context()
                    self.set_status(
                        "目标已选择，将自动保存。"
                        if self.inline_editor.row.get("event_id")
                        else "目标已选择；[ 开始，] 结束。"
                    )
                    return True
        self.set_status("请选择类型匹配的目标实例；也可留空按 [ 开始区间，Esc取消草稿。")
        return True

    def select_track(self, track_id):
        if self.workbench_ready and (not self.pending_start):
            self.pause_playback_for_edit()
        if self.workbench_ready and track_id == self.selected_track_id:
            self.update_subject_context()
            return
        if self.workbench_ready and self.pending_start:
            self.set_status("当前主体的区间尚未结束，请先结束或清除，再切换主体。")
            return
        if self.workbench_ready and self.editor_dirty and (track_id != self.selected_track_id):
            if not self.save_before_context_change():
                return
        super().select_track(track_id)
        if self.workbench_ready:
            self.sync_editor(force=True)
            QTimer.singleShot(0, self.apply_layout_budget)

    def activate_event(self, event_id):
        if self.workbench_ready and self.pending_start:
            self.set_status("请先结束或清除当前区间，再选中其他标注。")
            return False
        self.pause_playback_for_edit()
        if self.workbench_ready and self.editor_dirty and (event_id == self.active_event_id):
            self.update_subject_context()
            return True
        if self.workbench_ready and self.editor_dirty and (event_id != self.active_event_id):
            if not self.save_before_context_change():
                return False
        row = self.event_row(event_id)
        if not row:
            self.set_status("该标注已变化或不存在，请重新选中。")
            return False
        first, last = (int(row["start_frame"]), int(row["end_frame"]))
        if not first <= self.frame_index + 1 <= last:
            self.seek_seconds((first - 1) / self.fps())
        self.annotation_dimension = self.row_dimension(row)
        super().activate_event(event_id)
        if self.workbench_ready:
            self.sync_editor(force=True)
            QTimer.singleShot(0, self.apply_layout_budget)
        return self.active_event_id == event_id

    def activate_visual_relation(self, event_id):
        self.activate_event(event_id)

    def select_timeline_interval(self, event_id, frame):
        if not self.activate_event(event_id):
            return False
        row = self.event_row(event_id)
        frame = max(int(row["start_frame"]), min(int(row["end_frame"]), frame))
        self.seek_seconds((frame - 1) / self.fps())
        if not self.activate_event(event_id):
            return False
        style = annotation_style(row)
        duration = (int(row["end_frame"]) - int(row["start_frame"]) + 1) / self.fps()
        self.set_status(
            f"猪 {self.selected_track_id} · {style['label']} · 持续 {duration:.3f}s；"
            "拖动两端调整整段，松开即保存。"
        )
        return True

    def correct_selected_annotation(self):
        row, frame = self.selected_annotation()
        if self.tools_dialog.isVisible() and (
            not row or not row.get("event_id") or (not self.event_row(row["event_id"]))
        ):
            self.set_status("该建议尚未保存；请在画布选择主体后补标。")
            return
        if row and row.get("event_id") and self.event_row(row["event_id"]):
            if not self.activate_event(row["event_id"]):
                return
            if (
                int(row["start_frame"]) <= frame <= int(row["end_frame"])
                and frame != self.frame_index + 1
            ):
                self.seek_seconds((frame - 1) / self.fps())
                if not self.activate_event(row["event_id"]):
                    return
            self.tabs.setCurrentIndex(0)
        self.edit_selected_event()

    def edit_selected_event(self):
        row = self.event_row(self.active_event_id)
        if not row:
            self.set_status("请先在标注列表中选中要编辑的条目。")
            return False
        if self.pending_start:
            self.set_status("请先结束区间并停止当前任务，再编辑标注。")
            return False
        if not self.activate_event(row["event_id"]):
            return False
        if not self.editor_dirty:
            self.sync_editor(force=True)
        if self.focus_mode:
            self.toggle_focus()
        self.inspector_requested = True
        self.left_requested = False
        self.apply_layout_budget()
        if self.inspector.isHidden():
            self.show_narrow_inspector()
        original = self.inline_editor.row
        kind = "旧标注" if original.get("dimension") == "legacy_behavior" else "标注"
        label = (
            original.get("original_behavior")
            or original.get("behavior_type")
            or original.get("posture")
            or original.get("predicate")
            or "未填写标签"
        )
        label = catalog.label_name(row) or legacy.LABELS.get(label, data.LABELS.get(label, label))
        self.inline_editor.hint.setText(
            f"正在编辑{kind} · #{row['start_frame']}–{row['end_frame']}"
        )
        self.inline_editor.hint.show()
        self.inline_editor.hint.setToolTip(label)
        self.inline_editor.hint.setProperty("editing", True)
        self.inline_editor.hint.style().unpolish(self.inline_editor.hint)
        self.inline_editor.hint.style().polish(self.inline_editor.hint)
        self.editor_scroll.verticalScrollBar().setValue(0)
        focus = (
            self.inline_editor.label
            if self.inline_editor.dimension.currentData()
            else self.inline_editor.mode_switch.buttons["posture"]
        )
        focus.setFocus(Qt.OtherFocusReason)
        self.set_status(
            f"正在编辑选中的{kind}：{label}；默认修改整段，可输入起止帧或拖动时间轴端点。"
        )
        return True

    def edit_legacy_annotation(self, row=None):
        if isinstance(row, dict):
            self.activate_event(row["event_id"])
        self.edit_selected_event()

    def render_event_list(self):
        super().render_event_list()
        if not self.workbench_ready:
            return
        mode = self.event_scope_combo.currentData()
        frame = self.frame_index + 1
        for index in range(self.event_tree.topLevelItemCount()):
            item = self.event_tree.topLevelItem(index)
            row = self.event_row(item.data(0, Qt.UserRole))
            if row is None:
                item.setHidden(True)
                continue
            current = row and int(row["start_frame"]) <= frame <= int(row["end_frame"])
            item.setHidden(
                mode != "track"
                and (not current)
                or (mode == "review" and row.get("review_status") != "needs_review")
                or (
                    mode == "frame"
                    and row.get("dimension") == "relation"
                    and (row.get("state") != "present")
                )
            )
            text = item.text(0)
            if row.get("label_definition"):
                text = f"{row['track_id']} · {catalog.label_name(row)}"
            if row.get("dimension") == "relation":
                text += " · " + data.STATE_LABELS.get(row.get("state"), "未填写判断")
            status = (
                "—缺字段"
                if row.get("_completion") is not None
                else "○待复核"
                if row.get("review_status") == "needs_review"
                else "✓"
            )
            item.setText(0, text + "  " + status)
            item.setIcon(0, color_swatch(annotation_style(row)["color"]))
            item.setForeground(0, self.palette().color(self.foregroundRole()))
            item.setToolTip(0, "\n".join([text, item.text(1), item.text(2), status]))

    def render_track_list(self, *args, **kwargs):
        super().render_track_list(*args, **kwargs)
        self.decorate_tracks()

    def update_track_visibility_states(self, *args, **kwargs):
        super().update_track_visibility_states(*args, **kwargs)
        self.decorate_tracks()

    def decorate_tracks(self):
        if not self.workbench_ready:
            return
        visible = {row.track_id for row in self.visible_tracks()}
        for track, item in self.track_items.items():
            item.setIcon(0, color_swatch(self.pig_color(track)))
            item.setText(0, f"猪 {track} · " + ("本帧可见" if track in visible else "本帧不可见"))
            for column in range(item.columnCount()):
                item.setBackground(column, QBrush())
                item.setForeground(column, self.palette().color(self.foregroundRole()))
                font = item.font(column)
                font.setWeight(QFont.Medium if track == self.selected_track_id else QFont.Normal)
                item.setFont(column, font)

    def pig_color(self, track_id):
        scope = str(getattr(self, "frame_dir", None) or "")
        palette = self._pig_palettes.setdefault(scope, InstancePalette())
        palette.register(getattr(self, "track_summary", {}))
        return palette.color(track_id)

    def object_display_color(self, obj):
        if obj["label"] == "pig":
            return self.pig_color(obj["instance_id"])
        if obj["label"] in {"feeder", "drinker"}:
            return CATEGORY_COLORS["drinking_from" if obj["label"] == "drinker" else "feeding_from"]
        return catalog.category_color(obj["label"])

    def selected_annotation(self):
        if self.workbench_ready and (not self.tools_dialog.isVisible()):
            row = self.event_row(self.active_event_id)
            frame = self.frame_index + 1
            if row and (not int(row["start_frame"]) <= frame <= int(row["end_frame"])):
                frame = int(row["start_frame"])
            return (row, frame)
        return super().selected_annotation()

    def update_labels(self):
        super().update_labels()
        if not self.workbench_ready:
            return
        with QSignalBlocker(self.frame_spin):
            self.frame_spin.setRange(1, max(1, len(self.frames)))
            self.frame_spin.setValue(self.frame_index + 1)
        self.update_clip_title()
        self.frame_list.setCurrentIndex(self.frame_model.index(self.frame_index, 0))
        self.sync_editor()
        self.render_event_list()
        self.update_history_controls()

    def update_clip_title(self):
        text = self.frame_dir.name if self.frame_dir else "未打开片段"
        separate = bool(
            self.frame_dir and self.output_path and self.output_path.parent != self.frame_dir.parent
        )
        if separate:
            text = "另存 · " + text
        if hasattr(self, "restore_directory_action"):
            self.restore_directory_action.setVisible(separate)
        self.clip_title.setText(
            self.clip_title.fontMetrics().elidedText(text, Qt.ElideMiddle, self.clip_title.width())
        )
        self.clip_title.setToolTip(str(self.frame_dir or ""))
        self.save_indicator.setToolTip(str(self.output_path or ""))

    def set_status(self, text):
        super().set_status(text)
        if not self.workbench_ready:
            return
        if any(word in text for word in ("失败", "未保存", "禁止覆盖")):
            self.error_latched = text
            self.last_error_details = "\n".join(
                (
                    f"PigChrono {__version__} · {sys.platform} · {Path(sys.executable).anchor}",
                    f"选择路径  {self.path_input.text()}",
                    f"当前片段  {self.frame_dir or '—'}",
                    f"标注文件  {self.output_path or '—'}",
                    text,
                )
            )
            self.copy_error_action.setVisible(True)
            self.save_indicator.setText("! 操作失败")
        elif "已保存" in text or "已撤销" in text or "已重做" in text:
            self.error_latched = ""
            self.save_indicator.setText("✓ 已保存")
        elif self.pending_start and (not self.error_latched):
            self.save_indicator.setText("◷ 区间待结束")
        elif not self.error_latched and (not self.editor_dirty):
            self.save_indicator.setText("✓ 已载入" if self.frames else "— 未打开片段")
        self.status_label.setToolTip(self.error_latched or text)
        self.update_action_hierarchy()
        self.update_canvas_notice()

    def seek_seconds(self, seconds):
        if self.workbench_ready and self.frames:
            target = max(0, min(len(self.frames) - 1, round(seconds * self.fps())))
            if (
                target != self.frame_index
                and self.editor_dirty
                and self.inline_editor.row.get("event_id")
                and (not self.save_inline_edit())
            ):
                self.play_timer.stop()
                return
        super().seek_seconds(seconds)
        if self.workbench_ready and self.frames and self.frame_spin.value() != self.frame_index + 1:
            with QSignalBlocker(self.frame_spin):
                self.frame_spin.setValue(self.frame_index + 1)

    def load_selected_dir(self):
        if self.workbench_ready:
            if self.pending_start:
                self.set_status("请先结束或取消当前区间，再切换片段。")
                return
            if not self.save_before_context_change():
                return
        previous = self.clip_generation
        super().load_selected_dir()
        if self.workbench_ready and previous != self.clip_generation:
            self.history.clear()
            self.editor_dirty = False
            self.target_picking = False
            if not self.annotation_load_error:
                self.error_latched = ""
            self.frame_model.reset()
            self.canvas.fit()
            self.sync_editor(force=True)
            self.update_history_controls()

    def write_all_events(self, events):
        before = self.annotation_document
        super().write_all_events(events)
        if self.workbench_ready and before:
            self.history.record(before, self.annotation_document)
            self.update_history_controls()

    def update_history_controls(self):
        if not self.workbench_ready:
            return
        ready = not self.pending_start
        self.undo_button.setEnabled(ready and (self.editor_dirty or self.history.cursor > 0))
        self.redo_button.setEnabled(
            ready and (not self.editor_dirty) and (self.history.cursor < len(self.history.entries))
        )

    def undo_annotation(self, redo=False):
        if self.pending_start:
            self.set_status("请先结束区间并停止任务，再撤销或重做。")
            return False
        if self.editor_dirty:
            if redo:
                self.set_status("请先等待自动保存，或 Ctrl+Z 取消当前修改。")
                return False
            self.reset_inline_edit()
            return True
        self.editor_autosave_timer.stop()
        target = self.history.peek(redo)
        if target is None:
            return False
        try:
            self.persist_annotations(target)
        except (OSError, ValueError) as exc:
            self.set_status("撤销/重做失败：" + str(exc))
            return False
        self.history.cursor += 1 if redo else -1
        self.apply_annotation_document(target)
        self.active_event_id = ""
        self.refresh_after_command()
        self.set_status("已重做并保存。" if redo else "已撤销并保存。")
        return True

    def delete_selected_event(self):
        if self.pending_start or self._timeline_resize:
            self.set_status("请先结束或取消当前区间操作。")
            return False
        self.pause_playback_for_edit()
        self.editor_autosave_timer.stop()
        row = self.inline_editor.row
        if not row.get("event_id") or not self.event_row(row["event_id"]):
            self.set_status("请先选中要删除的标注；不会删除其他条目。")
            return False
        first, last = (
            (int(row["start_frame"]), int(row["end_frame"]))
            if self.inline_editor.scope.currentData() == "segment"
            else self.inline_editor.bounds()
        )
        if (
            first != last
            and QMessageBox.question(
                self,
                "删除选中标注整段",
                f"删除选中这一条标注的第 {first}–{last} 帧？\n"
                "其他姿态、行为条目保留；Ctrl+Z 可撤销。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            self.schedule_editor_autosave()
            return False
        try:
            delete_editor_range(self)
        except (ValueError, OSError) as exc:
            self.set_status("删除未保存：" + str(exc))
            return False
        self.editor_dirty = False
        self.target_picking = False
        self.refresh_after_command()
        self.set_status(f"已保存删除选中标注的第 {first}–{last} 帧；其他条目保留，Ctrl+Z可撤销。")
        return True

    def keep_frame_in_interval(self, row):
        self.rebuild_event_indices()
        first, last = (int(row["start_frame"]), int(row["end_frame"]))
        self.annotation_dimension = self.row_dimension(row)
        frame = max(first, min(last, self.frame_index + 1))
        if frame != self.frame_index + 1:
            self.seek_seconds((frame - 1) / self.fps())

    def begin_timeline_drag(self, event_id, kind):
        if kind not in {"start", "end"}:
            return False
        if self.pending_start:
            self.set_status("请先结束区间并停止任务，再调整标注时长。")
            return False
        if self.editor_dirty:
            if not self.save_before_context_change():
                return False
        row = self.event_row(event_id)
        if not row:
            return False
        self.play_timer.stop()
        self._timeline_resize = {
            "row": deepcopy(row),
            "kind": kind,
            "first": int(row["start_frame"]),
            "last": int(row["end_frame"]),
            "error": "",
        }
        self.timeline_drag_dirty = False
        return True

    def drag_event_boundary(self, event_id, kind, seconds):
        preview = self._timeline_resize
        if preview is None:
            if not self.begin_timeline_drag(event_id, kind):
                return
            preview = self._timeline_resize
        if preview["row"]["event_id"] != event_id or kind != preview["kind"]:
            return
        frame = max(1, min(len(self.frames), round(seconds * self.fps()) + 1))
        if kind == "start":
            preview["first"] = min(frame, preview["last"])
        else:
            preview["last"] = max(frame, preview["first"])
        try:
            check_resize_conflicts(self, preview["row"], preview["first"], preview["last"])
            preview["error"] = ""
        except ValueError as exc:
            preview["error"] = str(exc)
        self.timeline_drag_dirty = (preview["first"], preview["last"]) != (
            int(preview["row"]["start_frame"]),
            int(preview["row"]["end_frame"]),
        )
        first, last = (preview["first"], preview["last"])
        self.set_status(
            f"预览 #{first}–{last} · {(first - 1) / self.fps():.3f}–{(last - 1) / self.fps():.3f}s"
            f" · {last - first + 1}帧；" + (preview["error"] or "松开保存，Esc取消")
        )
        self.timeline.update()

    def finish_timeline_drag(self):
        preview, self._timeline_resize = (self._timeline_resize, None)
        dirty, self.timeline_drag_dirty = (self.timeline_drag_dirty, False)
        if not preview or not dirty:
            self.timeline.update()
            return False
        try:
            if preview["error"]:
                raise ValueError(preview["error"])
            candidate = resize_annotation(self, preview["row"], preview["first"], preview["last"])
        except (ValueError, OSError) as exc:
            self.timeline.update()
            self.set_status("区间调整未保存：" + str(exc))
            return False
        self.keep_frame_in_interval(candidate)
        self.refresh_after_command()
        self.set_status(f"已保存区间 #{preview['first']}–{preview['last']}；Ctrl+Z可撤销。")
        return True

    def mark_start(self):
        if self.pending_start:
            self.set_status("区间已开始；按 ] / Enter 结束，Esc取消。")
            return False
        if self._timeline_resize:
            self.set_status("请先结束当前任务或时间轴调整。")
            return False
        if not self.frames:
            self.set_status("请先打开片段。")
            return False
        self.pause_playback_for_edit()
        if error := interval_error(self.inline_editor.fields()):
            self.set_status(error)
            return False
        if (
            self.editor_dirty
            and self.inline_editor.row.get("event_id")
            and (not self.save_inline_edit())
        ):
            return False
        self.editor_autosave_timer.stop()
        fields = self.inline_editor.fields()
        value = (
            fields.get("posture")
            if fields.get("dimension") == "posture"
            else fields.get("predicate")
        )
        if error := interval_error(fields):
            self.set_status(error)
            return False
        self.play_timer.stop()
        frame = self.frame_index + 1
        original = deepcopy(self.inline_editor.row)
        try:
            self.validate_fps()
            pending = legacy.candidate(
                original,
                fields,
                frame,
                frame,
                fps=self.fps(),
                clip_id=self.current_clip_id(),
                camera_id=self.camera_id_value,
                notes=self.inline_editor.notes.toPlainText().strip(),
            )
            size = self.frame_image_size(self.frame_index)
            facilities = self.facilities_at_frame(frame, size.width(), size.height())
            data.validate_event(
                pending, set(self.track_summary), facilities, self.duration_seconds()
            )
        except (ValueError, KeyError) as exc:
            self.set_status("区间未开始：" + str(exc))
            self.update_playback_controls()
            return False
        self.pending_start = dict(
            pending, _completion=deepcopy(fields), _interval_original=original
        )
        self.editing_event_id = original.get("event_id", "")
        self.editor_dirty = self.target_picking = False
        self.locked_fps = self.fps()
        self.update_labels()
        self.update_playback_controls()
        self.timeline.update()
        self.canvas.setFocus()
        self.set_status(f"起点 #{frame} · {self.label_name(value)}；] 结束，Esc 取消。")
        return True

    def mark_end(self):
        pending = deepcopy(self.pending_start)
        if not pending:
            self.set_status("请先选类别并按 [ 开始区间。")
            return False
        if error := interval_error(pending.get("_completion", {})):
            self.set_status(error + "请取消后重新开始。")
            return False
        self.play_timer.stop()
        self.update_playback_controls()
        first = round(float(pending["start_sec"]) * self.fps()) + 1
        last = self.frame_index + 1
        if last < first:
            self.set_status(f"结束帧不能早于起点 #{first}；区间仍保留，可重新定位后结束。")
            return False
        view = deepcopy(pending["_interval_original"])
        view["fps"] = str(self.fps())
        view["_completion"] = deepcopy(pending["_completion"])
        self.pending_start = None
        self.inline_editor.load(
            view, self.current_visualization()["objects"], last, len(self.frames)
        )
        self.inline_editor.start_frame.setValue(first)
        self.inline_editor.end_frame.setValue(last)
        self.inline_editor.notes.setPlainText(pending.get("notes", ""))
        self.editor_dirty = True
        if not self.save_inline_edit():
            self.pending_start = pending
            self.editor_dirty = False
            self.sync_editor(force=True)
            self.timeline.update()
            return False
        self.editing_event_id = ""
        self.set_status(f"已保存整段 #{first}–{last} · {(last - first + 1) / self.fps():.3f}s")
        return True

    def clear_pending(self):
        if self.pending_start:
            self.play_timer.stop()
            self.editor_dirty = self.target_picking = False
        super().clear_pending()
        if self.workbench_ready:
            if not (self.events or self.partial_events or self.legacy_events):
                self.locked_fps = None
            self.sync_editor(force=True)
            self.update_playback_controls()

    def update_playback_controls(self):
        if not self.workbench_ready:
            return
        playing = self.play_timer.isActive()
        self.play_button.setText("暂停" if playing else "播放")
        self.play_button.setToolTip(
            "暂停 · Space" if playing else f"播放 {self.playback_speed:g}× · Space"
        )
        self.play_button.setAccessibleName("暂停" if playing else "播放视频帧")
        self.update_action_hierarchy()

    def set_playback_speed(self, rate):
        super().set_playback_speed(rate)
        if self.workbench_ready:
            with QSignalBlocker(self.playback_speed_combo):
                self.playback_speed_combo.setCurrentIndex(
                    self.playback_speed_combo.findData(self.playback_speed)
                )
            self.update_playback_controls()
            self.update_annotation_context()

    def toggle_playback(self):
        if not self.frames:
            self.set_status("请先打开视频帧目录。")
            return
        if not self.play_timer.isActive():
            if self.editor_dirty and self.inline_editor.row.get("event_id"):
                if not self.save_inline_edit():
                    return
            if self.frame_index == len(self.frames) - 1:
                if self.pending_start:
                    self.set_status("已到片段末尾；按 ] / Enter 结束并保存区间。")
                    return
                self.seek_seconds(0)
        super().toggle_playback()
        self.refresh_playback_frame(force=True)

    def pause_playback_for_edit(self):
        """Synchronize the displayed frame before any editing gesture/command."""
        if self.play_timer.isActive():
            self.play_timer.stop()
            self._playback_started_at = None
            self.refresh_playback_frame(force=True)

    def refresh_playback_frame(self, *, force=False):
        if not self.workbench_ready:
            return super().refresh_playback_frame(force=force)
        if not self.play_timer.isActive() and self.frame_index in self.preview_pixmap_frames:
            # Keep the preview available to paint events during a slow full-size read.
            index = self.frame_index
            try:
                image = run_disk_task(
                    self, "正在恢复原图…", desktop.load_qimage, self.frames[index]
                )
                self.cache_base_pixmap(index, QPixmap.fromImage(image))
            except OSError as exc:
                self.set_status(f"原图读取失败，保留预览：{exc}")
        now = desktop.monotonic()
        if force or not self.play_timer.isActive() or now - self._playback_panel_updated_at >= 0.15:
            self._playback_panel_updated_at = now
            self.update_labels()
            self.update_track_visibility_states()
            self.update_playback_controls()
        else:
            self.frame_counter_label.setText(f"{self.frame_index + 1} / {len(self.frames)}")
            with QSignalBlocker(self.frame_spin):
                self.frame_spin.setValue(self.frame_index + 1)
            self.update_annotation_context()
        self.canvas.update()
        self.timeline.update()

    def accept_edit(self):
        if self.pending_start:
            return self.mark_end()
        if not self.inline_editor.row.get("event_id"):
            self.set_status("新区间请用 [ 开始，] / Enter 结束保存。")
            return False
        return self.save_inline_edit()

    def export_annotations_json(self):
        if self.save_before_context_change():
            super().export_annotations_json()

    def export_current_csv(self):
        if self.save_before_context_change():
            super().export_current_csv()

    def export_graphs(self):
        if self.save_before_context_change():
            super().export_graphs()

    def save_event(self, row):
        original = self.event_row(self.editing_event_id) if self.editing_event_id else None
        if original and original.get("dimension") in {"posture", "relation"}:
            row = dict(original, **row)
        super().save_event(row)

    def jump_from_search(self):
        raw = self.frame_search.text().strip()
        if raw.isdigit() and 1 <= int(raw) <= len(self.frames):
            self.seek_seconds((int(raw) - 1) / self.fps())
            self.canvas.setFocus()
        else:
            self.set_status("请输入片段内有效帧号。")

    def jump_to_frame(self):
        if not self.frames:
            return
        value, ok = QInputDialog.getInt(
            self, "跳到帧", "帧号", self.frame_index + 1, 1, len(self.frames)
        )
        if ok:
            self.seek_seconds((value - 1) / self.fps())
            self.canvas.setFocus()

    def next_clip(self, delta):
        if not self.frame_dir:
            self.set_status("请先打开片段并停止当前任务。")
            return
        if self.pending_start:
            self.set_status("请先结束或取消当前区间，再切换片段。")
            return
        if not self.save_before_context_change():
            return
        candidates = []
        for root in (self.frame_dir.parent, self.frame_dir.parent.parent):
            found = {}
            for child in sorted(root.iterdir()):
                if child.is_dir() and (not child.name.startswith(".")):
                    try:
                        directory = desktop_find_frame_dir(child)
                    except OSError:
                        continue
                    if directory:
                        found[desktop.clip_directory(directory)] = directory
            if self.frame_dir in found and len(found) > 1:
                candidates = sorted(found)
                break
        if not candidates:
            self.set_status("附近目录没有其他可打开的片段。")
            return
        index = candidates.index(self.frame_dir) + delta
        if not 0 <= index < len(candidates):
            self.set_status("已经是首个/最后一个片段。")
            return
        self.path_input.setText(str(candidates[index]))
        self.load_selected_dir()

    def cycle_subject(self, delta):
        ids = [r.track_id for r in self.visible_tracks()]
        if ids:
            index = ids.index(self.selected_track_id) if self.selected_track_id in ids else -1
            self.select_track(ids[(index + delta) % len(ids)])

    def cycle_target(self, delta):
        combo = self.inline_editor.target
        if self.inline_editor.dimension.currentData() == "relation" and combo.count() > 1:
            index = combo.currentIndex()
            target = (
                (1 if delta > 0 else combo.count() - 1)
                if index <= 0
                else 1 + (index - 1 + delta) % (combo.count() - 1)
            )
            combo.setCurrentIndex(target)
            self.target_picking = False

    def set_relation_state(self, value):
        if self.inline_editor.dimension.currentData() == "relation":
            self.inline_editor.state.setCurrentIndex(self.inline_editor.state.findData(value))

    def cancel_edit(self):
        if self._timeline_resize is not None:
            self._timeline_resize = None
            self.timeline.drag = None
            self.timeline_drag_dirty = False
            self.timeline.update()
            self.set_status("已取消时间轴调整；已保存标签不变。")
        elif self.focus_mode:
            self.toggle_focus()
        elif self.pending_start:
            self.clear_pending()
        elif self.editor_dirty or self.target_picking:
            self.reset_inline_edit()

    def save_next(self):
        if self.accept_edit():
            self.step_frame(1)

    def build_shortcuts(self):
        self.key_commands = {}

        def bind(key, title, callback, global_key=False):
            self.key_commands[key] = (title, callback, global_key)

        for key, title, callback, global_key in (
            ("Ctrl+O", "打开片段", self.choose_and_load_dir, True),
            ("Ctrl+L", "标签管理", self.open_label_manager, True),
            ("Ctrl+S", "结束区间/重试保存", self.accept_edit, True),
            ("Return", "结束区间/提交当前编辑", self.accept_edit, False),
            ("Enter", "结束区间/提交当前编辑", self.accept_edit, False),
            ("Ctrl+Return", "保存并下一帧", self.save_next, True),
            ("Ctrl+Enter", "保存并下一帧", self.save_next, True),
            ("Left", "上一帧", lambda: self.step_frame(-1), False),
            ("Right", "下一帧", lambda: self.step_frame(1), False),
            ("Shift+Left", "前1秒", lambda: self.step_frame(-round(self.fps())), False),
            ("Shift+Right", "后1秒", lambda: self.step_frame(round(self.fps())), False),
            ("Home", "第一帧", lambda: self.seek_seconds(0), False),
            ("End", "最后一帧", lambda: self.seek_seconds(self.duration_seconds()), False),
            ("G", "跳到帧号", self.jump_to_frame, False),
            ("Ctrl+PgUp", "上一片段", lambda: self.next_clip(-1), True),
            ("Ctrl+PgDown", "下一片段", lambda: self.next_clip(1), True),
            ("Space", "播放/暂停", self.toggle_playback, False),
            ("Ctrl+,", "降低倍速", lambda: self.change_playback_speed(-1), True),
            ("Ctrl+.", "提高倍速", lambda: self.change_playback_speed(1), True),
            ("A", "上一个主体", lambda: self.cycle_subject(-1), False),
            ("D", "下一个主体", lambda: self.cycle_subject(1), False),
            ("Q", "上一个目标", lambda: self.cycle_target(-1), False),
            ("E", "下一个目标", lambda: self.cycle_target(1), False),
            ("Y", "明确发生", lambda: self.set_relation_state("present"), False),
            ("N", "明确未发生", lambda: self.set_relation_state("absent"), False),
            ("U", "无法判断", lambda: self.set_relation_state("unknown"), False),
            ("V", "选择工具", lambda: self.set_hand(False), False),
            ("P", "首帧设施SEG", self.edit_facilities, False),
            ("+", "放大", lambda: self.canvas.zoom_at(1.2), False),
            ("=", "放大", lambda: self.canvas.zoom_at(1.2), False),
            ("-", "缩小", lambda: self.canvas.zoom_at(1 / 1.2), False),
            ("F", "适应窗口", self.canvas.fit, False),
            ("Ctrl+0", "原始100%", self.canvas.one_to_one, False),
            ("[", "标记开始", self.mark_start, False),
            ("]", "标记结束", self.mark_end, False),
            ("Ctrl+[", "标记开始（输入框内）", self.mark_start, True),
            ("Ctrl+]", "标记结束（输入框内）", self.mark_end, True),
            ("Backspace", "清除待结束", self.clear_pending, False),
            ("Delete", "删除选中范围", self.delete_selected_event, False),
            ("F2", "编辑选中标注", self.edit_selected_event, False),
            ("Ctrl+Z", "撤销", self.undo_annotation, False),
            ("Ctrl+Shift+Z", "重做", lambda: self.undo_annotation(True), False),
            ("Ctrl+1", "折叠样本队列", lambda: self.show_left("samples"), True),
            ("Ctrl+2", "聚焦属性", self.toggle_inspector, True),
            ("Ctrl+3", "切换姿态标注", lambda: self.switch_annotation_dimension("posture"), True),
            ("Ctrl+4", "切换行为标注", lambda: self.switch_annotation_dimension("relation"), True),
            ("Ctrl+Alt+=", "放大时间轴", lambda: self.timeline.zoom(2), False),
            ("Ctrl+Alt+-", "缩小时间轴", lambda: self.timeline.zoom(0.5), False),
            ("Ctrl+Alt+0", "时间轴显示整个片段", self.timeline.reset_view, False),
            ("M", "显示SEG", self.show_masks.toggle, False),
            ("R", "显示关系", self.show_relations.toggle, False),
            ("F11", "全屏专注", self.toggle_focus, True),
            ("F1", "快捷键帮助", self.show_shortcuts, True),
            ("Escape", "取消/退出专注", self.cancel_edit, True),
            ("Ctrl+K", "命令搜索", self.show_command_search, True),
            ("Ctrl+Shift+G", "眼动采集", self.open_gaze, True),
        ):
            bind(key, title, callback, global_key)
        for index, label in enumerate(LABEL_KEYS, 1):
            bind(str(index), data.LABELS[label], lambda label=label: self.assign_label(label))
        bind("0", "取消标签修改", self.reset_inline_edit)
        for key, title, callback in (
            ("@json", "导出标注JSON", self.export_annotations_json),
            ("@csv", "导出合并CSV", self.export_current_csv),
            ("@graphs", "导出关系图JSONL", self.export_graphs),
            ("@facilities", "设施/导出工作区", lambda: self.open_workspace_name("设施")),
        ):
            bind(key, title, callback)
        for key, delta in (
            ("Ctrl+Left", (-40, 0)),
            ("Ctrl+Right", (40, 0)),
            ("Ctrl+Up", (0, -40)),
            ("Ctrl+Down", (0, 40)),
        ):
            bind(key, "平移画布", lambda delta=delta: self.pan_canvas(*delta))
        QApplication.instance().installEventFilter(self)

    def pan_canvas(self, x, y):
        self.canvas.offset += QPointF(x, y)
        self.canvas.update()

    def eventFilter(self, obj, event):
        if (
            not self.workbench_ready
            or not isinstance(obj, QWidget)
            or QWidget.window(obj) not in (self, getattr(self, "_narrow_dialog", None))
        ):
            return super().eventFilter(obj, event)
        if (
            self.play_timer.isActive()
            and self.inline_editor.isAncestorOf(obj)
            and (
                event.type() in (QEvent.MouseButtonPress, QEvent.Wheel)
                or (
                    event.type() == QEvent.KeyPress
                    and (event.key() != Qt.Key_Space or isinstance(obj, (QLineEdit, QTextEdit)))
                )
            )
        ):
            self.pause_playback_for_edit()
        if event.type() == QEvent.FocusIn:
            self.set_visual_property(
                obj,
                "keyboardFocus",
                event.reason()
                in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason),
            )
        elif event.type() in (QEvent.FocusOut, QEvent.MouseButtonPress):
            self.set_visual_property(obj, "keyboardFocus", False)
        elif (
            event.type() == QEvent.KeyPress and isinstance(obj, QAbstractButton) and obj.hasFocus()
        ):
            self.set_visual_property(obj, "keyboardFocus", True)
        if event.type() == QEvent.InputMethod:
            self._ime_active = bool(event.preeditString())
        if event.type() == QEvent.WindowDeactivate and obj is self:
            self.timeline.stop_scrubbing()
        if event.type() == QEvent.WindowDeactivate and getattr(self, "_held_hand", False):
            self._held_hand = False
            self.set_hand(getattr(self, "_previous_hand", False))
        if (
            event.type() == QEvent.KeyRelease
            and event.key() == Qt.Key_H
            and getattr(self, "_held_hand", False)
        ):
            self._held_hand = False
            self.set_hand(getattr(self, "_previous_hand", False))
        if event.type() != QEvent.KeyPress:
            return super().eventFilter(obj, event)
        if self.timeline.scrubbing:
            if event.key() == Qt.Key_Escape:
                self.timeline.stop_scrubbing()
            return True
        if self._timeline_resize is not None:
            if event.key() == Qt.Key_Escape:
                self.cancel_edit()
            return True
        focus = QApplication.focusWidget()
        writing_text = (
            isinstance(focus, (QLineEdit, QTextEdit, QSpinBox))
            or (isinstance(focus, QComboBox) and focus.isEditable())
            or bool(getattr(self, "_ime_active", False))
        )
        if event.key() == Qt.Key_Space and (not event.modifiers()) and (not writing_text):
            if not event.isAutoRepeat():
                self.toggle_playback()
            return True
        if (
            isinstance(focus, QAbstractButton)
            and (not event.modifiers())
            and (event.key() in (Qt.Key_Return, Qt.Key_Enter))
        ):
            return super().eventFilter(obj, event)
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and focus is self.frame_list:
            index = self.frame_list.currentIndex()
            if index.isValid():
                self.seek_seconds(index.row() / self.fps())
                self.canvas.setFocus()
            return True
        text_input = isinstance(focus, (QLineEdit, QTextEdit, QComboBox, QSpinBox)) or bool(
            getattr(self, "_ime_active", False)
        )
        if event.key() == Qt.Key_H and (not event.modifiers()) and (not text_input):
            if not event.isAutoRepeat():
                self._held_hand, self._previous_hand = (True, self.canvas.hand)
                self.set_hand(True)
            return True
        key = QKeySequence(event.keyCombination()).toString(QKeySequence.PortableText)
        # Qt serializes Delete as "Del". A closed, non-editable combo keeps
        # keyboard focus after a selection but must not swallow interval commands.
        if not event.modifiers():
            key = {Qt.Key_Delete: "Delete", Qt.Key_BracketLeft: "[", Qt.Key_BracketRight: "]"}.get(
                event.key(), key
            )
        if key in {"[", "]", "Ctrl+[", "Ctrl+]", "Delete"}:
            if QApplication.activePopupWidget() or getattr(self, "_ime_active", False):
                return super().eventFilter(obj, event)
            if not writing_text or (key in {"[", "]"} and isinstance(focus, QSpinBox)):
                text_input = False
            if event.isAutoRepeat() and not text_input:
                return True
        elif key in {"Return", "Enter"} and self.pending_start and not writing_text:
            text_input = False
        if (
            not text_input
            and event.text() in "0123456789"
            and event.text()
            and (not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))
        ):
            key = event.text()
        if event.key() == Qt.Key_Plus and (not text_input):
            key = "+"
        command = self.key_commands.get(key)
        annotation_undo = key in {"Ctrl+Z", "Ctrl+Shift+Z"} and (not writing_text)
        if command and (not text_input or command[2] or annotation_undo):
            command[1]()
            return True
        return super().eventFilter(obj, event)

    def show_shortcuts(self):
        self.show_command_search(help_mode=True)

    def show_command_search(self, help_mode=False):
        dialog = QDialog(self)
        dialog.setWindowTitle("快捷键 · Windows / Ubuntu 共用" if help_mode else "命令搜索")
        dialog.resize(540, 560)
        layout = QVBoxLayout(dialog)
        search = QLineEdit()
        search.setPlaceholderText("输入动作或快捷键…")
        layout.addWidget(search)
        listing = QListWidget()
        seen = set()
        for key, (title, _callback, _) in self.key_commands.items():
            if (key, title) in seen or key in {"Enter", "Ctrl+Enter"}:
                continue
            seen.add((key, title))
            display_key = "菜单命令" if key.startswith("@") else key.replace("Return", "Enter")
            listing.addItem(f"{display_key:<20}  {title}")
            listing.item(listing.count() - 1).setData(Qt.UserRole, key)
        layout.addWidget(listing)
        layout.addWidget(QLabel("输入文字时数字/字母不触发标签；H+拖动或中键平移。"))
        search.textChanged.connect(
            lambda text: [
                listing.item(i).setHidden(text.casefold() not in listing.item(i).text().casefold())
                for i in range(listing.count())
            ]
        )

        def run(item):
            key = item.data(Qt.UserRole)
            dialog.close()
            if not help_mode:
                QTimer.singleShot(0, self.key_commands[key][1])

        listing.itemActivated.connect(run)
        search.returnPressed.connect(
            lambda: next(
                (
                    run(listing.item(i))
                    for i in range(listing.count())
                    if not listing.item(i).isHidden()
                ),
                None,
            )
        )
        self._help_dialog = dialog
        dialog.show()
        search.setFocus()

    def closeEvent(self, event):
        if self.pending_start:
            self.set_status("请先结束区间或清除待结束操作，再关闭窗口。")
            event.ignore()
            return
        if not self.save_before_context_change():
            event.ignore()
            return
        self.editor_autosave_timer.stop()
        if self._ui_settings:
            if not self.focus_mode:
                self._ui_settings.setValue("geometry", self.saveGeometry())
            self._ui_settings.sync()
        QApplication.instance().removeEventFilter(self)
        for name in ("_narrow_dialog", "_queue_dialog", "_help_dialog"):
            dialog = getattr(self, name, None)
            if dialog is not None:
                dialog.close()
        self.tools_dialog.close()
        super().closeEvent(event)


class ManualWorkbenchWindow(GazeWorkbenchMixin, WorkbenchMixin, ManualRelationAnnotatorWindow):
    pass
