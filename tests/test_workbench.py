import json
import os
from copy import deepcopy

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyleOptionButton,
)

from annot_pipeline import annotations as data
from annot_pipeline.workbench_ui import ManualWorkbenchWindow
from annot_pipeline.workbench_widgets import AnnotationModeSwitch


def seed_label(window, key):
    """Explicitly save fixture postures; UI label selection no longer writes anchors."""
    window.assign_label(key)
    if key not in data.TARGET_CLASSES and window.editor_dirty:
        assert window.save_inline_edit()


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(tmp_path, app):
    directory = tmp_path / "clip"
    directory.mkdir()
    for i in range(10):
        image = directory / f"frame_{i:05d}.jpg"
        Image.new("RGB", (640, 360), "#777777").save(image)
        data.atomic_json(
            image.with_suffix(".json"),
            {
                "imageWidth": 640,
                "imageHeight": 360,
                "shapes": [
                    {
                        "label": "pig",
                        "group_id": instance,
                        "shape_type": "polygon",
                        "points": [[x, 60], [x + 130, 60], [x + 130, 280], [x, 280]],
                    }
                    for instance, x in ((1, 40), (2, 260))
                ],
            },
        )
    facilities = tmp_path / "facilities.json"
    data.atomic_json(
        facilities,
        {
            "cameras": {
                "default": {
                    "facilities": [
                        {
                            "instance_id": key,
                            "class": category,
                            "confirmed": True,
                            "image_width": 640,
                            "image_height": 360,
                            "polygon": [[x, 90], [x + 25, 90], [x + 25, 140], [x, 140]],
                        }
                        for key, category, x in (("D1", "drinker", 480), ("F1", "feeder", 550))
                    ]
                }
            }
        },
    )
    config = tmp_path / "config.json"
    data.atomic_json(config, {"workspace_dir": str(tmp_path), "facilities_file": str(facilities)})
    result = ManualWorkbenchWindow(str(config), str(directory))
    result.annotation_scan_timer.stop()
    result.resize(1600, 900)
    result.show()
    app.processEvents()
    result.select_track("1")
    result.canvas.setFocus()
    app.processEvents()
    yield result
    result.editor_dirty = False
    result.pending_start = None
    result.play_timer.stop()
    result.image_thread_pool.waitForDone(5000)
    result.close()
    app.processEvents()


@pytest.mark.parametrize(
    "size", [(1920, 1080), (1800, 1000), (1600, 900), (1440, 900), (1366, 768), (1080, 680)]
)
def test_manual_layout_pins_editor_and_expanded_timeline_without_shrinking_font(window, app, size):
    window.resize(*size)
    app.processEvents()
    assert window.canvas_ratio() >= 0.50
    assert window.inspector.isVisible()
    assert window.timeline.isVisible() and window.timeline.expanded
    assert not hasattr(window, "label_palette")
    assert window.canvas.findChild(QFrame, "labelPalette") is None
    assert window.top_bar.height() == 40
    assert window.font().pixelSize() == 13
    assert window.fps_input.isHidden()
    assert not any(label.text() == "FPS" for label in window.transport.findChildren(QLabel))
    assert not hasattr(window, "interval_hint")
    assert window.transport.findChild(QLabel, "intervalHint") is None


def test_manual_editor_and_timeline_stay_pinned_when_opening_queue_or_using_old_toggles(
    window, app
):
    window.toggle_inspector()
    app.processEvents()
    assert window.inspector.isVisible()
    window.show_left("samples")
    app.processEvents()
    assert window._queue_dialog.isVisible() and window.inspector.isVisible()
    window.toggle_timeline()
    app.processEvents()
    assert window.timeline.expanded and window.inspector.isVisible()
    assert not hasattr(window, "timeline_toggle")
    assert not hasattr(window, "inspector_toggle")
    assert "T" not in window.key_commands
    assert window.key_commands["Ctrl+2"][0] == "聚焦属性"


@pytest.mark.parametrize("screen_size", [(1366, 768), (1280, 720), (960, 640)])
def test_initial_window_fits_small_or_scaled_screen_without_hiding_footer(window, app, screen_size):
    available = QRect(0, 0, *screen_size)
    window.fit_initial_window_to_screen(available)
    app.processEvents()
    assert available.contains(window.frameGeometry())
    assert window.timeline.isVisible() and window.transport.isVisible()
    bottom = window.timeline.mapToGlobal(QPoint(0, window.timeline.height())).y()
    assert bottom < available.bottom()


def test_focus_restores_frame_zoom_and_selection(window, app):
    window.canvas.zoom_at(1.4)
    state = (window.frame_index, window.selected_track_id, window.canvas.zoom)
    window.toggle_focus()
    app.processEvents()
    assert window.inspector.isVisible() and window.timeline.isVisible()
    assert window.timeline.expanded
    assert not window.top_bar.isVisible()
    window.toggle_focus()
    app.processEvents()
    assert (window.frame_index, window.selected_track_id, window.canvas.zoom) == state
    assert window.top_bar.isVisible()


def test_subject_click_has_linked_identity_thumbnail_label_and_canvas_feedback(window, app):
    seed_label(window, "standing")
    window.select_track("2")
    seed_label(window, "lateral_lying")
    window.select_track("1")
    before = window.paths()["annotations"].read_bytes()
    count = window.subject_header.emphasis_count
    g = window.canvas.image_geometry()
    QTest.mouseClick(
        window.canvas,
        Qt.LeftButton,
        pos=QPoint(round(g.x + 320 * g.scale_x), round(g.y + 170 * g.scale_y)),
    )
    app.processEvents()
    assert window.selected_track_id == window.subject_header.track_id == "2"
    assert window.subject_header.name.text() == "猪 2"
    assert window.subject_header.name.font().pixelSize() >= 20
    assert window.subject_header.name.text() == "猪 2"
    assert window.subject_header.thumbnail.instance_id == "pig:2"
    assert window.inline_editor.subject.currentData() == "pig:2"
    assert window.inline_editor.label.currentData() == "lateral_lying"
    assert window.subject_header.emphasis_count == count + 1
    assert window.subject_header.emphasis_timer.isActive()
    assert window.canvas.selection_outline_polygons
    assert window.canvas.selection_chip_rect.height() >= 30
    assert window.canvas.hasFocus()
    assert window.paths()["annotations"].read_bytes() == before


def test_identity_stays_obvious_after_emphasis_and_frame_navigation_without_flashing(window, app):
    window.select_track("2")
    header = window.subject_header
    header.clear_emphasis()
    header.emphasis_timer.stop()
    count = header.emphasis_count
    window.step_frame(1)
    window.apply_styles()
    app.processEvents()
    assert header.emphasis_count == count and not header.property("recent")
    assert header.name.text() == "猪 2" and header.caption.text() == "当前标注主体"
    assert "#2" in header.detail.text()
    window.resize(1080, 680)
    app.processEvents()
    assert window.inspector.isVisible()
    assert window.subject_header.name.text() == "猪 2"
    QTest.keyClick(window.canvas, Qt.Key_D)
    assert window.selected_track_id == header.track_id == "1"
    assert header.emphasis_count == count + 1


def test_seg_thumbnail_clips_background_and_clears_if_subject_not_visible(window, app, monkeypatch):
    thumbnail = window.subject_header.thumbnail
    rendered = thumbnail.grab().toImage()
    assert rendered.pixelColor(2, 2).name() == "#ffffff"
    assert rendered.pixelColor(28, 28).name() == "#777777"
    monkeypatch.setattr(window, "current_visualization", lambda: {"objects": []})
    window.update_subject_context()
    assert thumbnail.instance_id is None and not thumbnail.parts
    assert "不可见" in window.subject_header.detail.text()


def test_reselecting_same_pig_or_event_preserves_unsaved_editor_draft(window, app):
    seed_label(window, "standing")
    event_id = window.active_event_id
    window.inline_editor.notes.setPlainText("do not discard this draft")
    window.select_track("1")
    window.activate_event(event_id)
    app.processEvents()
    assert window.editor_dirty
    assert window.inline_editor.notes.toPlainText() == "do not discard this draft"
    assert window.active_event_id == event_id
    assert "自动保存" in window.subject_header.caption.text()
    assert window.save_inline_edit()


def test_switch_pig_saves_previous_draft_but_failed_save_never_shows_false_switch(
    window, monkeypatch
):
    seed_label(window, "standing")
    window.inline_editor.notes.setPlainText("previous subject notes")
    window.select_track("2")
    assert window.events[0]["track_id"] == "1"
    assert window.events[0]["notes"] == "previous subject notes"
    seed_label(window, "drinking_from")
    assert window.save_inline_edit()
    window.inline_editor.notes.setPlainText("keep changed relation notes")
    count = window.subject_header.emphasis_count

    def fail(*_args):
        raise OSError("test write failure")

    monkeypatch.setattr(window, "write_all_events", fail)
    window.select_track("1")
    assert window.selected_track_id == window.subject_header.track_id == "2"
    assert window.subject_header.emphasis_count == count
    assert window.editor_dirty and "失败" in window.canvas_notice.text()


def test_pending_interval_cannot_switch_subject_and_target_click_is_not_subject_switch(window, app):
    seed_label(window, "standing")
    window.mark_start()
    window.select_track("2")
    assert window.selected_track_id == window.subject_header.track_id == "1"
    assert "区间" in window.status_label.text()
    window.clear_pending()
    seed_label(window, "attacking")
    count = window.subject_header.emphasis_count
    assert "主体锁定" in window.subject_header.caption.text()
    g = window.canvas.image_geometry()
    QTest.mouseClick(
        window.canvas,
        Qt.LeftButton,
        pos=QPoint(round(g.x + 320 * g.scale_x), round(g.y + 170 * g.scale_y)),
    )
    app.processEvents()
    assert window.inline_editor.target.currentData() == "pig:2"
    assert window.selected_track_id == window.subject_header.track_id == "1"
    assert window.subject_header.emphasis_count == count
    assert window.save_inline_edit()


def test_changing_subject_in_inline_editor_updates_all_identity_feedback(window, app):
    seed_label(window, "drinking_from")
    window.inline_editor.subject.setCurrentIndex(window.inline_editor.subject.findData("pig:2"))
    app.processEvents()
    assert window.selected_track_id == window.subject_header.track_id == "2"
    assert window.subject_header.thumbnail.instance_id == "pig:2"
    assert window.subject_header.name.text() == "猪 2"
    assert window.save_inline_edit()


def test_hover_advertises_clickable_pig_without_selecting_or_writing(window, app):
    path = window.paths()["annotations"]
    before = path.read_bytes() if path.exists() else None
    g = window.canvas.image_geometry()
    QTest.mouseMove(
        window.canvas, QPoint(round(g.x + 320 * g.scale_x), round(g.y + 170 * g.scale_y))
    )
    app.processEvents()
    assert window.canvas.hovered_track == "2"
    assert window.canvas.cursor().shape() == Qt.PointingHandCursor
    assert "猪 2" in window.canvas.toolTip()
    assert window.selected_track_id == "1"
    assert (path.read_bytes() if path.exists() else None) == before


def test_selection_survives_hidden_seg_and_narrow_editor_keeps_identity_header(window, app):
    window.show_masks.setChecked(False)
    window.canvas.repaint()
    app.processEvents()
    assert window.canvas.selection_outline_polygons
    window.resize(1080, 680)
    app.processEvents()
    window.show_narrow_inspector()
    app.processEvents()
    assert window.subject_header.isVisible()
    assert window.subject_header.parentWidget() is window.inspector
    window.select_track("2")
    assert window.subject_header.name.text() == "猪 2"
    assert not hasattr(window, "_narrow_dialog")
    app.processEvents()
    assert window.subject_header.parentWidget() is window.inspector


def test_category_colours_separate_hues_and_use_readable_solid_swatches(window, app):
    from annot_pipeline.relation_visualization import PREDICATE_COLORS
    from annot_pipeline.workbench_theme import CATEGORY_COLORS, CATEGORY_TEXT, color_swatch

    def luminance_of(color):
        channels = (color.redF(), color.greenF(), color.blueF())
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))

    hues = []
    text_luminance = luminance_of(QColor(CATEGORY_TEXT))
    for key, hex_color in CATEGORY_COLORS.items():
        color = QColor(hex_color)
        luminance = luminance_of(color)
        assert luminance >= 0.30  # Keep all categories visibly bright, not just saturated.
        assert (luminance + 0.05) / (text_luminance + 0.05) >= 4.5
        if key != "unknown":
            assert color.hsvSaturationF() >= 0.45
            hues.append(color.hsvHue())
        swatch = color_swatch(hex_color).pixmap(14, 14).toImage()
        assert swatch.pixelColor(7, 7).name() == hex_color
    for i, first in enumerate(hues):
        for second in hues[i + 1 :]:
            separation = abs(first - second)
            assert min(separation, 360 - separation) >= 25
    assert PREDICATE_COLORS == {key: CATEGORY_COLORS[key] for key, _ in data.PREDICATES}
    seed_label(window, "standing")
    assert window.inline_editor.label.currentData() == "standing"
    assert "站立" in window.inline_editor.mode_summary.text()


@pytest.mark.parametrize(
    "ids", [list(range(1, 14)), list(range(13)), [1 + i * 13 for i in range(13)]]
)
def test_thirteen_pig_ids_have_stable_unique_bright_colours(ids):
    from annot_pipeline.workbench_theme import InstancePalette

    palette, reverse = InstancePalette(), InstancePalette()
    palette.register(ids)
    reverse.register(reversed(ids))
    colours = [palette.color(track) for track in ids]
    assert len(set(colours)) == 13
    assert colours == [reverse.color(track) for track in ids]
    for track, colour in zip(ids, colours, strict=True):
        assert palette.color(f"pig:{track}") == colour
        color = QColor(colour)
        assert color.valueF() >= 0.85
        channels = (color.redF(), color.greenF(), color.blueF())
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        luminance = sum(
            c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
        )
        assert luminance >= 0.30
    # A hidden identity keeps its reservation, even if new IDs appear later.
    palette.register([ids[-1]])
    palette.register(["new-pig", "another-pig"])
    assert [palette.color(track) for track in ids] == colours
    assert len(set(palette.assigned.values())) == 15


def test_identity_colours_do_not_follow_posture_frame_or_selection(window, app):
    first, second = window.pig_color("1"), window.pig_color("2")
    assert first != second
    seed_label(window, "standing")
    window.select_track("2")
    seed_label(window, "standing")
    objects = window.current_visualization()["objects"]
    assert window.object_display_color(objects[0]) == first
    assert window.object_display_color(objects[1]) == second
    window.select_track("1")
    seed_label(window, "lateral_lying")
    assert window.object_display_color(objects[0]) == first
    window.step_frame(1)
    app.processEvents()
    assert window.subject_header.identity_color == first
    assert window.pig_color("2") == second
    assert window.inline_editor.label.currentData() is None  # no pose on the new frame
    assert window.object_display_color(window.current_visualization()["objects"][0]) == first
    g = window.canvas.image_geometry()
    image = window.canvas.grab().toImage()
    x, y = round(g.x + 40 * g.scale_x), round(g.y + 220 * g.scale_y)
    assert first in {image.pixelColor(x + delta, y).name() for delta in range(-4, 5)}


def test_identity_colours_match_sidebar_list_graph_and_export_without_writing(window, app):
    seed_label(window, "standing")
    before = window.paths()["annotations"].read_bytes()
    colour = window.pig_color("1")
    window.decorate_tracks()
    window.update_subject_context()
    app.processEvents()
    obj = next(o for o in window.current_visualization()["objects"] if o["instance_id"] == "pig:1")
    assert window.subject_header.identity_color == colour
    assert colour in window.subject_header.styleSheet()
    swatch = window.track_items["1"].icon(0).pixmap(14, 14).toImage()
    assert swatch.pixelColor(7, 7).name() == colour
    assert window.scene_graph.color_lookup(obj) == colour
    rendered = window.visualization_image()
    assert colour in {rendered.pixelColor(x, 220).name() for x in range(37, 44)}
    assert window.paths()["annotations"].read_bytes() == before


def assert_annotation_mode(window, dimension):
    assert window.annotation_dimension == window.inline_editor.dimension.currentData() == dimension
    assert window.timeline.active_dimension == dimension
    switch = window.inline_editor.mode_switch
    assert switch.buttons[dimension].isChecked()
    assert sum(button.isChecked() for button in switch.buttons.values()) == 1


def test_floating_labels_stay_removed_after_navigation_focus_and_restyling(window, app):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    for focused in (True, False):
        window.toggle_focus()
        window.select_track("2" if focused else "1")
        window.step_frame(1)
        window.apply_styles()
        app.processEvents()
        assert window.focus_mode == focused
        assert not hasattr(window, "label_palette")
        assert window.canvas.findChild(QFrame, "labelPalette") is None
        assert window.inspector.isVisible() and window.timeline.isVisible()
        assert window.transport.isVisible()
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize(
    "key, shortcut",
    [
        ("lateral_lying", Qt.Key_1),
        ("sternal_lying", Qt.Key_2),
        ("dog_sitting", Qt.Key_3),
        ("standing", Qt.Key_4),
        ("drinking_from", Qt.Key_5),
        ("feeding_from", Qt.Key_6),
        ("attacking", Qt.Key_7),
        ("unknown", Qt.Key_8),
        ("sleeping", Qt.Key_9),
    ],
)
def test_sidebar_labels_and_keyboard_shortcuts_work_without_canvas_palette(
    window, app, key, shortcut
):
    window.resize(1080, 680)
    QTest.keyClick(window.canvas, shortcut)
    app.processEvents()
    editor = window.inline_editor
    assert editor.label.currentData() == key
    assert editor.label.isVisible()
    assert_annotation_mode(window, "relation" if key in data.BEHAVIOR_TARGET_CLASSES else "posture")
    assert window.editor_dirty and not window.paths()["annotations"].exists()
    assert not hasattr(window, "label_palette")
    assert window.canvas_ratio() >= 0.50
    for button in (window.start_button, window.end_button, window.clear_button):
        assert button.height() >= button.fontMetrics().height() + 6
        assert button.text() and button.isVisible()
    window.start_button.click()
    app.processEvents()
    assert window.pending_start and not editor.isEnabled()
    assert window.end_button.isEnabled() and window.clear_button.isEnabled()
    assert not window.paths()["annotations"].exists()


def test_mouse_focus_is_quiet_but_keyboard_focus_is_visible_without_black_borders(window, app):
    button = window.play_button
    button.setFocus(Qt.MouseFocusReason)
    QTest.mouseClick(button, Qt.LeftButton)
    app.processEvents()
    assert not button.property("keyboardFocus")
    assert window.play_timer.isActive()
    QTest.keyClick(button, Qt.Key_Space)
    assert button.property("keyboardFocus")
    assert not window.play_timer.isActive()
    window.canvas.setFocus()
    assert not button.property("keyboardFocus")
    button.setFocus(Qt.TabFocusReason)
    assert button.property("keyboardFocus")
    # Filled keyboard focus uses an inset white boundary, not a black outline.
    assert "border: 2px solid #1b2430" not in window.styleSheet()
    assert 'keyboardFocus="true"' in window.styleSheet()


def test_toolbar_omits_duplicate_subject_and_mode_controls(window, app):
    seed_label(window, "standing")
    before = window.paths()["annotations"].read_bytes()
    window.select_track("2")
    window.inline_editor.mode_switch.buttons["relation"].click()
    app.processEvents()
    assert window.top_bar.findChild(QLabel, "activeSubject") is None
    assert not window.top_bar.findChildren(AnnotationModeSwitch)
    assert window.subject_header.name.text() == "猪 2"
    assert window.subject_header.name.text() == "猪 2"
    assert_annotation_mode(window, "relation")
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize("entry", ["inline", "timeline", "keyboard"])
def test_all_mode_switch_entries_are_linked_without_rewriting_posture(window, app, entry):
    seed_label(window, "standing")
    before = window.paths()["annotations"].read_bytes()
    colour = window.pig_color("1")
    if entry == "inline":
        window.inline_editor.mode_switch.buttons["relation"].click()
    elif entry == "timeline":
        QTest.mouseClick(
            window.timeline,
            Qt.LeftButton,
            pos=QPoint(20, round(window.timeline.lane_centers()["relation"])),
        )
    else:
        QTest.keyClick(window.canvas, Qt.Key_4, Qt.ControlModifier)
    app.processEvents()
    assert_annotation_mode(window, "relation")
    assert "未标注" in window.timeline.context_summary
    assert "行为" in window.inline_editor.mode_summary.text()
    assert "行为" in window.timeline.context_summary
    assert window.inline_editor.target.isVisible()
    assert window.inline_editor.label.currentData() is None
    assert window.pig_color("1") == colour
    assert len(window.events) == 1 and window.events[0]["posture"] == "standing"
    assert window.paths()["annotations"].read_bytes() == before


def test_mode_switch_loads_both_saved_dimensions_and_persists_across_frames_and_pigs(window, app):
    seed_label(window, "standing")
    posture_id = window.active_event_id
    window.switch_annotation_dimension("relation")
    seed_label(window, "drinking_from")
    window.inline_editor.target.setCurrentIndex(window.inline_editor.target.findData("facility:D1"))
    assert window.save_inline_edit()
    assert len(window.events) == 2
    before = window.paths()["annotations"].read_bytes()
    assert window.switch_annotation_dimension("posture")
    assert window.inline_editor.label.currentData() == "standing"
    assert "已保存" in window.timeline.context_summary
    assert window.switch_annotation_dimension("relation")
    assert window.inline_editor.label.currentData() == "drinking_from"
    assert "饮水" in window.timeline.context_summary
    window.step_frame(1)
    window.select_track("2")
    app.processEvents()
    assert_annotation_mode(window, "relation")
    assert "未标注" in window.timeline.context_summary
    assert window.paths()["annotations"].read_bytes() == before
    window.seek_seconds(0)
    window.activate_event(posture_id)
    assert_annotation_mode(window, "posture")


def test_timeline_titles_only_show_time_posture_behaviour_when_switching_pigs_and_modes(
    window, app, monkeypatch
):
    from annot_pipeline import workbench_widgets

    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    captions = []

    class RecordingPainter(QPainter):
        def drawText(self, *args):  # noqa: N802
            if isinstance(args[-1], str):
                captions.append(args[-1])
            return super().drawText(*args)

    monkeypatch.setattr(workbench_widgets, "QPainter", RecordingPainter)
    for track in ("1", "2"):
        window.select_track(track)
        for mode in ("posture", "relation"):
            window.switch_annotation_dimension(mode)
            app.processEvents()
            captions.clear()
            window.timeline.grab()
            assert {"时间", "姿态", "行为"} <= set(captions)
            assert not any("猪" in caption for caption in captions)
            assert window.selected_track_id == track
            assert_annotation_mode(window, mode)
    assert window.paths()["annotations"].read_bytes() == before


def test_timeline_active_lane_is_visible_even_without_labels_and_no_click_seek_on_caption(
    window, app
):
    window.step_frame(3)
    frame = window.frame_index
    QTest.mouseClick(
        window.timeline,
        Qt.LeftButton,
        pos=QPoint(20, round(window.timeline.lane_centers()["relation"])),
    )
    app.processEvents()
    assert window.frame_index == frame
    image = window.timeline.grab().toImage()
    assert (
        image.pixelColor(5, round(window.timeline.lane_rect("posture").top() + 2)).name()
        == "#f8fafc"
    )
    assert (
        image.pixelColor(5, round(window.timeline.lane_rect("relation").top() + 2)).name()
        == "#e3efff"
    )
    assert "未标注" in window.timeline.context_status
    assert_annotation_mode(window, "relation")


def test_failed_save_blocks_mode_switch_and_keeps_all_highlights_on_original_dimension(
    window, app, monkeypatch
):
    seed_label(window, "standing")
    before = window.paths()["annotations"].read_bytes()
    window.inline_editor.notes.setPlainText("keep this posture draft")

    def fail(*_args):
        raise OSError("test disk failure")

    monkeypatch.setattr(window, "write_all_events", fail)
    window.inline_editor.mode_switch.buttons["relation"].click()
    app.processEvents()
    assert_annotation_mode(window, "posture")
    assert window.editor_dirty and "保存失败" in window.timeline.context_summary
    assert window.inline_editor.notes.toPlainText() == "keep this posture draft"
    assert window.paths()["annotations"].read_bytes() == before


def test_draft_saves_before_mode_change_and_pending_interval_locks_all_switches(window, app):
    seed_label(window, "standing")
    window.inline_editor.notes.setPlainText("posture notes")
    assert window.switch_annotation_dimension("relation")
    assert window.events[0]["notes"] == "posture notes"
    assert not window.inline_editor.notes.toPlainText()
    window.switch_annotation_dimension("posture")
    window.mark_start()
    assert not window.inline_editor.mode_switch.isEnabled()
    assert not window.switch_annotation_dimension("relation")
    assert_annotation_mode(window, "posture")
    assert "区间待结束" in window.timeline.context_status
    window.clear_pending()


def test_focused_mode_button_space_controls_playback_without_activating_button(window, app):
    button = window.inline_editor.mode_switch.buttons["relation"]
    button.setFocus()
    QTest.keyClick(button, Qt.Key_Space)
    app.processEvents()
    assert_annotation_mode(window, "posture")
    assert window.play_timer.isActive()
    QTest.keyClick(button, Qt.Key_Space)
    assert not window.play_timer.isActive()


def test_posture_keys_save_whole_intervals_only_after_end_and_undo_redo_persist(window, app):
    QTest.keyClick(window.canvas, Qt.Key_4)
    app.processEvents()
    assert not window.events and window.editor_dirty
    assert window.inline_editor.scope.currentData() == "segment"
    assert not window.paths()["annotations"].exists()
    QTest.keyClick(window.canvas, Qt.Key_BracketLeft)
    window.step_frame(3)
    assert not window.events and window.pending_start
    QTest.keyClick(window.canvas, Qt.Key_BracketRight)
    assert len(window.events) == 1 and window.events[0]["posture"] == "standing"
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("1", "4")
    QTest.keyClick(window.canvas, Qt.Key_Right)
    QTest.keyClick(window.canvas, Qt.Key_1)
    QTest.keyClick(window.canvas, Qt.Key_BracketLeft)
    window.step_frame(3)
    QTest.keyClick(window.canvas, Qt.Key_Return)
    assert len(window.events) == 2
    assert window.undo_annotation()
    assert len(window.events) == 1 and window.frame_index == 7
    doc = json.loads(window.paths()["annotations"].read_text())
    assert len(doc["postures"]) == 1
    assert window.undo_annotation(True)
    assert len(window.events) == 2


def test_letters_digits_and_arrows_do_not_annotate_or_navigate_inside_text(window, app):
    window.inline_editor.notes.setFocus()
    QTest.keyClicks(window.inline_editor.notes, "1234 GYN")
    QTest.keyClick(window.inline_editor.notes, Qt.Key_Right)
    app.processEvents()
    assert window.inline_editor.notes.toPlainText() == "1234 GYN"
    assert not window.events and window.frame_index == 0
    window.editor_dirty = False


def test_relation_picks_actual_seg_target_after_zoom_and_pan(window, app):
    window.canvas.zoom_at(1.8)
    window.pan_canvas(40, -20)
    seed_label(window, "drinking_from")
    assert window.inline_editor.fields()["object_id"] is None
    app.processEvents()
    g = window.canvas.image_geometry()
    point = QPointF(g.x + 492 * g.scale_x, g.y + 115 * g.scale_y)
    assert window.pick_relation_target(point)
    assert window.inline_editor.fields()["object_id"] == "facility:D1"
    assert window.save_inline_edit()
    assert window.events[0]["object_id"] == "facility:D1"
    assert window.events[0]["predicate"] == "drinking_from"


def test_empty_target_is_modern_nullable_record_and_inline_editable(window, app):
    seed_label(window, "drinking_from")
    assert window.save_inline_edit()
    saved = json.loads(window.paths()["annotations"].read_text())["relations"][0]
    assert saved["object_id"] is None and saved["completion_status"] == "needs_completion"
    assert not window.current_visualization()["relations"]
    assert window.inline_editor.row["event_id"] == window.partial_events[0]["event_id"]
    index = window.inline_editor.target.findData("facility:D1")
    window.inline_editor.target.setCurrentIndex(index)
    assert window.save_inline_edit()
    assert len(window.events) == 1 and not window.partial_events


def test_old_annotation_edits_whole_selected_interval_by_default(window, app):
    window.legacy_events = [
        {
            "event_id": "old1",
            "track_id": "1",
            "behavior_type": "lying",
            "start_sec": "0",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    row = window.legacy_rows()[0]
    window.activate_event(row["event_id"])
    seed_label(window, "standing")
    assert not window.tools_dialog.isVisible()
    assert window.events[0]["start_frame"] == "1"
    assert window.events[0]["end_frame"] == "10"
    assert not window.legacy_rows()
    assert window.undo_annotation()
    assert not window.events and window.legacy_rows()[0]["start_frame"] == "1"


@pytest.mark.parametrize(
    "behavior,track",
    [("lying", "1"), ("drinking", "1"), ("linger_no_behavior", "1"), ("lying", "")],
)
def test_click_old_row_then_edit_targets_that_exact_record(window, app, behavior, track):
    seed_label(window, "standing")
    window.legacy_events = [
        {
            "event_id": "old-click",
            "track_id": track,
            "behavior_type": behavior,
            "start_sec": "0",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    window.render_event_list()
    row = window.legacy_rows()[0]
    item = next(
        window.event_tree.topLevelItem(i)
        for i in range(window.event_tree.topLevelItemCount())
        if window.event_tree.topLevelItem(i).data(0, Qt.UserRole) == row["event_id"]
    )
    window.event_tree.scrollToItem(item)
    app.processEvents()
    QTest.mouseClick(
        window.event_tree.viewport(),
        Qt.LeftButton,
        pos=window.event_tree.visualItemRect(item).center(),
    )
    app.processEvents()
    assert window.active_event_id == row["event_id"]
    assert window.inline_editor.row["event_id"] == row["event_id"]
    assert not hasattr(window, "review_panel")
    QTest.mouseDClick(
        window.event_tree.viewport(),
        Qt.LeftButton,
        pos=window.event_tree.visualItemRect(window.event_tree.currentItem()).center(),
    )
    app.processEvents()
    assert window.inline_editor.row["event_id"] == row["event_id"]
    assert window.inline_editor.row["dimension"] == "legacy_behavior"


def test_select_old_interval_outside_current_frame_does_not_fall_back_to_modern_posture(
    window, app
):
    seed_label(window, "standing")
    window.legacy_events = [
        {
            "event_id": "future-old",
            "track_id": "1",
            "behavior_type": "lying",
            "start_sec": "0.16",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    window.event_scope_combo.setCurrentIndex(window.event_scope_combo.findData("track"))
    window.render_event_list()
    row = window.legacy_rows()[0]
    item = next(
        window.event_tree.topLevelItem(i)
        for i in range(window.event_tree.topLevelItemCount())
        if window.event_tree.topLevelItem(i).data(0, Qt.UserRole) == row["event_id"]
    )
    window.event_tree.scrollToItem(item)
    app.processEvents()
    QTest.mouseClick(
        window.event_tree.viewport(),
        Qt.LeftButton,
        pos=window.event_tree.visualItemRect(item).center(),
    )
    app.processEvents()
    assert window.active_event_id == row["event_id"]
    QTest.mouseDClick(
        window.event_tree.viewport(),
        Qt.LeftButton,
        pos=window.event_tree.visualItemRect(window.event_tree.currentItem()).center(),
    )
    assert window.inline_editor.row["event_id"] == row["event_id"]
    assert window.frame_index + 1 == 5


@pytest.mark.parametrize(
    "behavior,track", [("lying", "1"), ("drinking", "1"), ("linger_no_behavior", "")]
)
def test_delete_old_label_button_keeps_modern_labels_and_other_frames_and_can_undo(
    window, app, behavior, track
):
    seed_label(window, "standing")
    modern = deepcopy(window.events)
    original = {
        "event_id": "delete-old",
        "track_id": track,
        "behavior_type": behavior,
        "start_sec": "0",
        "end_sec": "0.36",
    }
    window.legacy_events = [original]
    window.write_all_events(window.events)
    modern_saved = deepcopy(window.annotation_document["postures"])
    window.rebuild_event_indices()
    row = window.legacy_rows()[0]
    window.activate_event(row["event_id"])
    window.canvas.setFocus()
    QTest.keyClick(window.canvas, Qt.Key_F2)
    app.processEvents()
    assert window.inline_editor.hint.property("editing")
    assert "正在编辑旧标注" in window.inline_editor.hint.text()
    assert (
        window.delete_annotation_button.isVisible() and window.delete_annotation_button.isEnabled()
    )
    assert window.delete_annotation_button.text() == "删除整段"
    window.inline_editor.scope.setCurrentIndex(window.inline_editor.scope.findData("frame"))
    assert window.delete_annotation_button.text() == "删除本帧"
    window.delete_annotation_button.click()
    app.processEvents()
    assert window.events == modern
    assert window.legacy_rows()[0]["start_frame"] == "2"
    assert window.legacy_rows()[0]["end_frame"] == "10"
    doc = json.loads(window.paths()["annotations"].read_text())
    saved_old = doc["legacy_behaviors"][0]
    assert {k: v for k, v in saved_old.items() if k != "supplements"} == original
    assert saved_old["supplements"][-1]["deleted"]
    assert window.undo_annotation()
    assert window.legacy_rows()[0]["start_frame"] == "1"
    # Reload/undo normalizes optional empty row fields; the saved annotations
    # themselves must stay byte-for-byte equivalent as JSON records.
    assert window.annotation_document["postures"] == modern_saved


def test_delete_old_interval_requires_confirmation_persists_and_never_resurrects_on_reload(
    window, app, monkeypatch
):
    seed_label(window, "standing")
    modern = deepcopy(window.events)
    window.legacy_events = [
        {
            "event_id": "whole-old",
            "track_id": "1",
            "behavior_type": "lying",
            "start_sec": "0.16",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    modern_saved = deepcopy(window.annotation_document["postures"])
    window.rebuild_event_indices()
    window.activate_event(window.legacy_rows()[0]["event_id"])
    window.inline_editor.scope.setCurrentIndex(window.inline_editor.scope.findData("segment"))
    assert window.delete_annotation_button.text() == "删除整段"
    before = window.paths()["annotations"].read_bytes()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
    window.delete_annotation_button.click()
    assert window.paths()["annotations"].read_bytes() == before
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    window.delete_annotation_button.click()
    assert not window.legacy_rows() and window.events == modern
    window.load_selected_dir()
    window.annotation_scan_timer.stop()
    app.processEvents()
    assert not window.legacy_rows()
    assert window.annotation_document["postures"] == modern_saved


def test_edit_again_preserves_unsaved_old_fields_and_narrow_delete_is_available(window, app):
    window.legacy_events = [
        {
            "event_id": "edit-draft-old",
            "track_id": "1",
            "behavior_type": "lying",
            "start_sec": "0",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    window.activate_event(window.legacy_rows()[0]["event_id"])
    window.inline_editor.notes.setPlainText("preserve unsaved old notes")
    window.canvas.setFocus()
    QTest.keyClick(window.canvas, Qt.Key_F2)
    assert window.editor_dirty
    assert window.inline_editor.notes.toPlainText() == "preserve unsaved old notes"
    window.resize(1080, 680)
    app.processEvents()
    window.edit_selected_event()
    app.processEvents()
    assert window.inspector.isVisible() and not hasattr(window, "_narrow_dialog")
    assert (
        window.delete_annotation_button.isVisible() and window.delete_annotation_button.isEnabled()
    )
    assert window.delete_annotation_button.window() is window
    window.editor_dirty = False


def test_old_delete_write_failure_preserves_all_labels_and_draft(window, monkeypatch):
    seed_label(window, "standing")
    window.legacy_events = [
        {
            "event_id": "fail-old",
            "track_id": "1",
            "behavior_type": "lying",
            "start_sec": "0",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    window.activate_event(window.legacy_rows()[0]["event_id"])
    window.inline_editor.scope.setCurrentIndex(window.inline_editor.scope.findData("frame"))
    before = window.paths()["annotations"].read_bytes()
    old = deepcopy(window.legacy_events)
    modern = deepcopy(window.events)

    def fail(*_args):
        raise OSError("test full disk")

    monkeypatch.setattr(window, "write_all_events", fail)
    assert not window.delete_selected_event()
    assert window.paths()["annotations"].read_bytes() == before
    assert window.legacy_events == old and window.events == modern
    assert "未保存" in window.status_label.text()


def test_sidebar_label_and_bottom_buttons_save_all_observed_frames(window, app):
    window.step_frame(2)
    window.inline_editor.label.setCurrentIndex(window.inline_editor.label.findData("standing"))
    assert not window.events and window.editor_dirty
    assert window.inline_editor.scope.currentData() == "segment"
    assert window.inline_editor.range_fields.isVisible()
    assert not window.paths()["annotations"].exists()
    window.start_button.click()
    assert window.pending_start and not window.events
    assert window.end_button.isEnabled()
    assert "结束" in window.end_button.text()
    assert not window.inline_editor.label.isEnabled()
    window.step_frame(4)
    app.processEvents()
    window.timeline.grab()
    assert window.timeline.pending_preview["first"] == 3
    assert window.timeline.pending_preview["last"] == 7
    assert "0.200s" in window.inline_editor.range_summary.text()
    assert not window.paths()["annotations"].exists()
    window.end_button.click()
    assert not window.pending_start
    assert len(window.events) == 1
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("3", "7")
    assert "已保存整段" in window.status_label.text()
    assert window.undo_annotation()
    assert not window.events
    assert window.undo_annotation(redo=True)
    assert window.events[0]["end_frame"] == "7"


@pytest.mark.parametrize("with_target", [False, True])
def test_floating_relation_records_one_interval_even_when_target_is_blank(window, with_target):
    QTest.keyClick(window.canvas, Qt.Key_5)
    if with_target:
        window.inline_editor.target.setCurrentIndex(
            window.inline_editor.target.findData("facility:D1")
        )
    window.inline_editor.notes.setPlainText("continuous contact")
    assert window.mark_start()
    assert not window.paths()["annotations"].exists()
    window.step_frame(5)
    assert window.mark_end()
    rows = window.events if with_target else window.partial_events
    assert len(rows) == 1 and rows[0]["start_frame"] == "1" and rows[0]["end_frame"] == "6"
    assert rows[0]["notes"] == "continuous contact"
    assert rows[0]["object_id"] == ("facility:D1" if with_target else None)


def test_new_draft_navigation_and_playback_never_autosave_an_anchor(window, app):
    QTest.keyClick(window.canvas, Qt.Key_4)
    window.step_frame(2)
    assert window.frame_index == 2 and window.editor_dirty
    assert not window.events and not window.paths()["annotations"].exists()
    QTest.keyClick(window.canvas, Qt.Key_Space)
    assert window.play_timer.isActive()
    # Wait for the first decoded frame, including on slower external drives.
    for _ in range(100):
        QTest.qWait(20)
        if window.frame_index > 2:
            break
    QTest.keyClick(window.canvas, Qt.Key_Space)
    assert not window.play_timer.isActive() and window.frame_index > 2
    assert not window.events and not window.paths()["annotations"].exists()
    current = window.frame_index + 1
    assert window.mark_start()
    assert window.pending_start["start_frame"] == str(current)
    window.step_frame(1)
    assert window.mark_end()
    assert window.events[0]["start_frame"] == str(current)


@pytest.mark.parametrize("name", ["start_button", "play_button", "delete_annotation_button"])
def test_space_on_focused_action_button_plays_without_triggering_that_action(window, app, name):
    button = getattr(window, name)
    window.assign_label("standing")
    button.setEnabled(True)
    button.setFocus()
    assert button.hasFocus()
    QTest.keyClick(button, Qt.Key_Space)
    assert window.play_timer.isActive() and not window.pending_start
    QTest.qWait(85)
    assert window.frame_index >= 1 and not window.events
    QTest.keyClick(button, Qt.Key_Space)
    assert not window.play_timer.isActive() and not window.pending_start


def test_space_in_notes_is_text_not_playback(window):
    window.inline_editor.notes.setFocus()
    QTest.keyClicks(window.inline_editor.notes, "one two")
    assert window.inline_editor.notes.toPlainText() == "one two"
    assert not window.play_timer.isActive()


def test_holding_space_does_not_toggle_playback_repeatedly(window, app):
    window.canvas.setFocus()
    QTest.keyClick(window.canvas, Qt.Key_Space)
    repeat = QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier, " ", True, 5)
    QApplication.sendEvent(window.canvas, repeat)
    assert window.play_timer.isActive()
    QTest.keyClick(window.canvas, Qt.Key_Space)
    assert not window.play_timer.isActive()


def test_clip_navigation_never_auto_saves_new_interval_draft(window):
    window.assign_label("standing")
    current = window.frame_dir
    window.next_clip(1)
    assert window.frame_dir == current and window.editor_dirty
    assert not window.events and not window.paths()["annotations"].exists()
    assert "新区间" in window.status_label.text()


def test_playback_reaches_clip_end_without_committing_pending_interval(window, monkeypatch):
    from annot_pipeline import desktop

    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    for index in range(len(window.frames)):
        window.get_base_pixmap(index)
    window.assign_label("standing")
    assert window.mark_start()
    window.toggle_playback()
    for _ in range(11):
        now[0] += 0.04
        window.play_tick()
    assert window.frame_index == 9 and not window.play_timer.isActive()
    assert window.pending_start and not window.paths()["annotations"].exists()
    window.toggle_playback()  # A pending interval must not wrap to the first frame.
    assert window.frame_index == 9 and not window.play_timer.isActive()
    assert window.mark_end()
    assert len(window.events) == 1 and window.events[0]["end_frame"] == "10"


def test_enter_ends_interval_and_stops_at_exact_displayed_frame(window):
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(3)
    window.toggle_playback()
    assert window.play_timer.isActive()
    current = window.frame_index + 1
    QTest.keyClick(window.canvas, Qt.Key_Return)
    assert not window.pending_start and not window.play_timer.isActive()
    assert window.events[0]["end_frame"] == str(current)


def test_end_save_failure_preserves_interval_and_can_retry_without_partial_writes(
    window, monkeypatch
):
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(4)
    with monkeypatch.context() as failing:

        def fail(*_):
            raise OSError("test full disk")

        failing.setattr(window, "write_all_events", fail)
        assert not window.mark_end()
    assert window.pending_start and not window.events
    assert not window.paths()["annotations"].exists()
    assert window.end_button.isEnabled()
    assert window.mark_end()
    assert len(window.events) == 1 and window.events[0]["end_frame"] == "5"


def test_interval_can_cancel_without_writing_and_cannot_end_before_start(window):
    window.step_frame(4)
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(-2)
    assert not window.mark_end()
    assert window.pending_start and "早于" in window.status_label.text()
    window.clear_button.click()
    assert not window.pending_start and not window.editor_dirty
    assert not window.events and not window.paths()["annotations"].exists()


def test_new_numeric_range_is_default_and_is_saved_as_one_segment(window):
    window.assign_label("standing")
    assert window.inline_editor.scope.currentData() == "segment"
    window.inline_editor.start_frame.setValue(2)
    window.inline_editor.end_frame.setValue(8)
    assert window.save_inline_edit()
    assert len(window.events) == 1
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("2", "8")


def test_label_shortcut_on_existing_interval_relabels_the_whole_segment(window):
    row = seed_interval(window, "posture", 2, 8)
    window.assign_label("lateral_lying")
    assert len(window.events) == 1 and window.events[0]["posture"] == "lateral_lying"
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("2", "8")
    assert (
        window.events[0]["event_id"] != row["event_id"]
        or window.events[0]["source"] == "manual_correction"
    )


def test_redefining_selected_interval_is_atomic_and_keeps_original_until_end(window):
    seed_interval(window, "posture", 2, 8)
    before = window.paths()["annotations"].read_bytes()
    window.seek_seconds(3 / window.fps())
    assert window.mark_start()
    window.step_frame(2)
    assert window.paths()["annotations"].read_bytes() == before
    assert window.mark_end()
    assert len(window.events) == 1
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("4", "6")


def seed_interval(window, kind, first=3, last=8):
    if kind in {"posture", "partial", "relation"}:
        seed_label(window, "standing" if kind == "posture" else "drinking_from")
        if kind == "relation":
            window.inline_editor.target.setCurrentIndex(
                window.inline_editor.target.findData("facility:D1")
            )
        if kind != "posture":
            assert window.save_inline_edit()
        row = (window.partial_events if kind == "partial" else window.events)[0]
        row.update(
            start_frame=str(first),
            end_frame=str(last),
            start_sec=f"{(first - 1) / window.fps():.6f}",
            end_sec=f"{(last - 1) / window.fps():.6f}",
        )
        event_id = row["event_id"]
    else:
        window.legacy_events = [
            {
                "event_id": "old-resize",
                "track_id": "" if kind == "untyped" else "1",
                "behavior_type": "linger_no_behavior" if kind == "untyped" else kind,
                "start_sec": str((first - 1) / window.fps()),
                "end_sec": str((last - 1) / window.fps()),
                "notes": "retain this note",
            }
        ]
        event_id = window.legacy_rows()[0]["event_id"]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    assert window.activate_event(event_id)
    return window.event_row(event_id)


@pytest.mark.parametrize(
    "kind", ["posture", "relation", "partial", "lying", "walking", "drinking", "untyped"]
)
def test_segment_numeric_resize_replaces_whole_interval_and_survives_reload_undo(window, app, kind):
    original = seed_interval(window, kind)
    assert window.inline_editor.scope.currentData() == "segment"
    assert window.inline_editor.bounds() == (3, 8)
    assert window.delete_annotation_button.text() == "删除整段"
    before = deepcopy(window.annotation_document)
    cursor = window.history.cursor
    window.inline_editor.start_frame.setValue(4)
    window.inline_editor.end_frame.setValue(6)
    assert window.editor_dirty and "3帧" in window.inline_editor.range_summary.text()
    assert window.save_inline_edit()
    assert window.history.cursor == cursor + 1
    rows = window.events + window.partial_rows() + window.legacy_rows()
    assert len(rows) == 1
    row = rows[0]
    assert (row["start_frame"], row["end_frame"]) == ("4", "6")
    assert (row["start_sec"], row["end_sec"]) == ("0.120000", "0.200000")
    if kind in {"posture", "partial", "relation"}:
        assert row["event_id"] == original["event_id"]
    if kind in {"lying", "walking"}:
        assert row["_completion"]["posture"] is None
        assert row["original_behavior"] == kind
    if kind == "drinking":
        assert row["_completion"]["object_id"] is None
    if kind == "untyped":
        assert row["_completion"]["dimension"] is None
        assert row["_completion"]["subject_id"] is None
    assert window.frame_index + 1 == 4
    saved = deepcopy(window.annotation_document)
    assert window.undo_annotation() and window.annotation_document == before
    assert window.undo_annotation(True) and window.annotation_document == saved
    window.load_selected_dir()
    window.annotation_scan_timer.stop()
    app.processEvents()
    assert window.annotation_document == saved
    assert len(window.events + window.partial_rows() + window.legacy_rows()) == 1


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("kind", ["start", "end"])
def test_actual_mouse_drag_old_endpoint_previews_without_writing_and_commits_once(
    window, app, expanded, kind
):
    old = seed_interval(window, "lying")
    timeline = window.timeline
    timeline.set_expanded(expanded)
    window.apply_layout_budget()
    app.processEvents()
    timeline.grab()
    handle = next(h for h in timeline.regions if h.get("kind") == kind)
    point = handle["rect"].center().toPoint()
    dest_frame = 4 if kind == "start" else 7
    dest = QPoint(
        round(window.frame_to_x(dest_frame, timeline.LEFT, timeline.width() - 12)), point.y()
    )
    before = window.paths()["annotations"].read_bytes()
    cursor = window.history.cursor
    QTest.mousePress(timeline, Qt.LeftButton, pos=point)
    QTest.mouseMove(timeline, dest)
    app.processEvents()
    assert window._timeline_resize is not None
    assert "预览" in window.status_label.text()
    assert window.paths()["annotations"].read_bytes() == before
    assert window.event_row(old["event_id"])["end_frame"] == "8"
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=dest)
    app.processEvents()
    row = window.inline_editor.row
    assert (row["start_frame"], row["end_frame"]) == (("4", "8") if kind == "start" else ("3", "7"))
    assert not window.legacy_rows()
    assert window.history.cursor == cursor + 1


def test_timeline_escape_and_noop_click_never_convert_or_write_old_label(window, app):
    old = seed_interval(window, "walking")
    before = window.paths()["annotations"].read_bytes()
    cursor = window.history.cursor
    assert window.begin_timeline_drag(old["event_id"], "end")
    assert not window.finish_timeline_drag()
    assert window.paths()["annotations"].read_bytes() == before
    window.drag_event_boundary(old["event_id"], "end", 0.16)
    QTest.keyClick(window.timeline, Qt.Key_Escape)
    assert window._timeline_resize is None
    assert not window.finish_timeline_drag()
    assert window.history.cursor == cursor
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize("kind", ["posture", "partial", "lying", "untyped"])
def test_failed_timeline_resize_is_atomic_and_preserves_selection(window, kind, monkeypatch):
    old = seed_interval(window, kind)
    before = window.paths()["annotations"].read_bytes()
    state = deepcopy(
        (window.events, window.partial_events, window.legacy_events, window.correction_log)
    )
    cursor = window.history.cursor

    def fail(*_args):
        raise OSError("test disk full")

    monkeypatch.setattr(window, "write_all_events", fail)
    window.drag_event_boundary(old["event_id"], "end", 0.16)
    assert not window.finish_timeline_drag()
    assert (
        window.events,
        window.partial_events,
        window.legacy_events,
        window.correction_log,
    ) == state
    assert window.paths()["annotations"].read_bytes() == before
    assert window.history.cursor == cursor and window.active_event_id == old["event_id"]
    assert "未保存" in window.status_label.text()


def test_expanding_endpoint_into_adjacent_old_posture_is_rejected_without_moving_neighbour(window):
    old = seed_interval(window, "posture", 3, 6)
    window.legacy_events = [
        {
            "event_id": "neighbour",
            "track_id": "1",
            "behavior_type": "lying",
            "start_sec": "0.24",
            "end_sec": "0.36",
        }
    ]
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    before = window.paths()["annotations"].read_bytes()
    window.drag_event_boundary(old["event_id"], "end", 0.28)
    assert "冲突" in window._timeline_resize["error"]
    assert not window.finish_timeline_drag()
    assert window.paths()["annotations"].read_bytes() == before
    assert window.events[0]["end_frame"] == "6"
    assert window.legacy_rows()[0]["start_frame"] == "7"


def test_numeric_single_frame_scope_still_splits_when_explicitly_chosen(window):
    seed_interval(window, "lying")
    window.inline_editor.scope.setCurrentIndex(window.inline_editor.scope.findData("frame"))
    window.inline_editor.label.setCurrentIndex(window.inline_editor.label.findData("standing"))
    assert window.save_inline_edit()
    assert window.events[0]["start_frame"] == window.events[0]["end_frame"] == "3"
    assert window.legacy_rows()[0]["start_frame"] == "4"


def test_whole_delete_ignores_unsaved_time_preview_and_confirms_original_interval(
    window, monkeypatch
):
    seed_interval(window, "lying")
    window.inline_editor.start_frame.setValue(5)
    window.inline_editor.end_frame.setValue(6)
    questions = []

    def confirm(*args):
        questions.append(args[2])
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    assert window.delete_selected_event()
    assert "3–8" in questions[0]
    assert not window.legacy_rows()
    assert window.undo_annotation()
    assert window.legacy_rows()[0]["start_frame"] == "3"
    assert window.legacy_rows()[0]["end_frame"] == "8"


@pytest.mark.parametrize("kind", ["posture", "partial", "lying", "untyped"])
def test_numeric_resize_can_extend_to_clip_boundaries_without_fabricating_labels(window, kind):
    seed_interval(window, kind)
    window.inline_editor.start_frame.setValue(1)
    window.inline_editor.end_frame.setValue(10)
    assert window.save_inline_edit()
    row = window.inline_editor.row
    assert (row["start_frame"], row["end_frame"]) == ("1", "10")
    if kind == "lying":
        assert row["_completion"]["posture"] is None


def test_resize_conflict_keeps_numeric_draft_and_file_and_other_dimensions_are_independent(window):
    old = seed_interval(window, "posture", 3, 6)
    neighbour = dict(
        old,
        event_id="next-posture",
        start_frame="7",
        end_frame="10",
        start_sec="0.240000",
        end_sec="0.360000",
        posture="sternal_lying",
    )
    window.events.append(neighbour)
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    before = window.paths()["annotations"].read_bytes()
    window.inline_editor.end_frame.setValue(9)
    assert not window.save_inline_edit()
    assert window.editor_dirty and window.inline_editor.bounds() == (3, 9)
    assert window.paths()["annotations"].read_bytes() == before
    window.reset_inline_edit()
    # A posture does not exclude simultaneous drinking.
    window.events[-1].update(
        dimension="relation",
        predicate="drinking_from",
        subject_id="pig:1",
        object_id="facility:D1",
        object_class="drinker",
        state="present",
    )
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    window.inline_editor.end_frame.setValue(9)
    assert window.save_inline_edit()
    assert len(window.events) == 2


@pytest.mark.parametrize("kind", ["relation", "drinking"])
def test_new_feeding_cannot_overlap_existing_drinking_including_targetless_legacy(window, kind):
    from annot_pipeline.workbench_commands import editor_view

    old = seed_interval(window, kind, 1, 5)
    before = window.paths()["annotations"].read_bytes()
    blank = editor_view(window)
    blank["_completion"].update(
        dimension="relation", predicate="feeding_from", object_id="facility:F1", state="present"
    )
    window.inline_editor.load(blank, window.current_visualization()["objects"], 2, 10)
    window.editor_dirty = True
    assert not window.save_inline_edit()
    assert "冲突" in window.status_label.text()
    assert window.event_row(old["event_id"]) is not None
    assert window.paths()["annotations"].read_bytes() == before


def test_resizing_positive_behaviour_into_different_behaviour_is_rejected_and_can_be_cancelled(
    window,
):
    from annot_pipeline.workbench_commands import check_resize_conflicts

    seed_subject_history(window)
    drink = window.event_row("drink-1")
    before = window.paths()["annotations"].read_bytes()
    with pytest.raises(ValueError, match="冲突"):
        check_resize_conflicts(window, drink, 2, 6)
    window.begin_timeline_drag("drink-1", "end")
    window.drag_event_boundary("drink-1", "end", 5 / window.fps())
    assert "冲突" in window._timeline_resize["error"]
    assert not window.finish_timeline_drag()
    assert window.paths()["annotations"].read_bytes() == before


def test_negative_judgments_do_not_create_second_behaviour_on_subject_timeline(window, app):
    seed_subject_history(window)
    negative = dict(
        window.event_row("drink-1"),
        event_id="not-attacking",
        predicate="attacking",
        object_class="pig",
        object_id="pig:2",
        state="absent",
    )
    window.events.append(negative)
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    window.update_labels()
    app.processEvents()
    window.timeline.grab()
    assert not window.timeline.model["conflicts"]["relation"]
    assert [s["event_id"] for s in window.timeline.model["judgments"]] == ["not-attacking"]
    assert "not-attacking" not in timeline_ids(window)


def test_existing_legacy_conflict_can_be_trimmed_without_resurrecting_tail_and_undone(window, app):
    old = seed_interval(window, "drinking", 1, 5)
    seed_subject_history(window)
    assert window.timeline.model["conflicts"]["relation"]
    before = window.paths()["annotations"].read_bytes()
    assert window.activate_event(old["event_id"])
    window.inline_editor.end_frame.setValue(1)
    assert window.save_inline_edit()
    app.processEvents()
    assert not window.timeline.model["conflicts"]["relation"]
    assert not window.legacy_rows()
    assert window.inline_editor.bounds() == (1, 1)
    assert window.undo_annotation()
    assert window.timeline.model["conflicts"]["relation"]
    assert window.legacy_rows()[0]["end_frame"] == "5"
    assert window.undo_annotation(redo=True)
    assert not window.timeline.model["conflicts"]["relation"]
    window.load_selected_dir()
    window.annotation_scan_timer.stop()
    assert not window.legacy_rows()
    assert any(r["end_frame"] == "1" for r in window.partial_events)
    # Reload clears per-clip undo history; perform a fresh edit/undo after reload.
    event_id = window.partial_events[0]["event_id"]
    window.activate_event(event_id)
    window.inline_editor.notes.setPlainText("check conflict-free result")
    assert window.save_inline_edit()
    assert window.undo_annotation()
    assert not window.timeline.model["conflicts"]["relation"]
    assert window.paths()["annotations"].read_bytes() != before


def test_resize_external_file_change_is_never_overwritten(window):
    old = seed_interval(window, "lying")
    external = deepcopy(window.annotation_document)
    external["external_note"] = "retain external change"
    data.atomic_json(window.paths()["annotations"], external)
    window.drag_event_boundary(old["event_id"], "end", 0.16)
    assert not window.finish_timeline_drag()
    assert json.loads(window.paths()["annotations"].read_text()) == external
    assert window.legacy_rows()[0]["end_frame"] == "8"


def test_drag_with_unsaved_draft_is_blocked_and_scope_and_bounds_survive_label_shortcut(window):
    old = seed_interval(window, "lying")
    window.inline_editor.start_frame.setValue(4)
    window.inline_editor.end_frame.setValue(6)
    window.inline_editor.notes.setPlainText("retain resize draft")
    assert not window.begin_timeline_drag(old["event_id"], "end")
    seed_label(window, "standing")
    assert not window.editor_dirty
    assert window.events[0]["start_frame"] == "4" and window.events[0]["end_frame"] == "6"
    assert window.events[0]["notes"] == "retain resize draft"


def test_explicit_single_frame_scope_survives_label_shortcut(window):
    seed_interval(window, "lying")
    window.inline_editor.scope.setCurrentIndex(window.inline_editor.scope.findData("frame"))
    seed_label(window, "standing")
    assert window.events[0]["start_frame"] == window.events[0]["end_frame"] == "3"
    assert window.legacy_rows()[0]["start_frame"] == "4"


def test_single_frame_has_separate_draggable_endpoint_targets(window, app):
    row = seed_interval(window, "posture", 3, 3)
    timeline = window.timeline
    app.processEvents()
    timeline.grab()
    handles = {h["kind"]: h for h in timeline.regions if h.get("kind")}
    assert handles["start"]["rect"].center() != handles["end"]["rect"].center()
    point = handles["end"]["rect"].center().toPoint()
    dest = QPoint(round(window.frame_to_x(6, timeline.LEFT, timeline.width() - 12)), point.y())
    QTest.mousePress(timeline, Qt.LeftButton, pos=point)
    QTest.mouseMove(timeline, dest)
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=dest)
    assert window.event_row(row["event_id"])["end_frame"] == "6"


def test_ctrl_s_commits_typed_boundary_before_reading_spin_value(window, app):
    seed_interval(window, "posture")
    spin = window.inline_editor.end_frame
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, "6")
    QTest.keyClick(spin, Qt.Key_S, Qt.ControlModifier)
    app.processEvents()
    assert window.events[0]["end_frame"] == "6"
    assert not window.editor_dirty


def seed_subject_history(window):
    rows = []
    for event_id, track, label, first, last in (
        ("standing-1", "1", "standing", 1, 3),
        ("sternal-1", "1", "sternal_lying", 4, 6),
        ("lateral-1", "1", "lateral_lying", 7, 10),
        ("drink-1", "1", "drinking_from", 2, 5),
        ("feed-1", "1", "feeding_from", 6, 10),
        ("sitting-2", "2", "dog_sitting", 1, 10),
    ):
        relation = label in data.TARGET_CLASSES
        row = dict(
            event_id=event_id,
            track_id=track,
            subject_id=f"pig:{track}",
            clip_id=window.current_clip_id(),
            camera_id="default",
            fps="25.0",
            dimension="relation" if relation else "posture",
            source="manual",
            start_frame=str(first),
            end_frame=str(last),
            start_sec=f"{(first - 1) / 25:.6f}",
            end_sec=f"{(last - 1) / 25:.6f}",
            review_status="confirmed",
            confidence="high",
            notes="",
        )
        if relation:
            row.update(
                predicate=label,
                object_id="facility:D1" if label == "drinking_from" else "facility:F1",
                object_class=data.TARGET_CLASSES[label],
                state="present",
                behavior_type=label,
            )
        else:
            row.update(posture=label, behavior_type=label)
        rows.append(row)
    window.events = rows
    window.write_all_events(rows)
    window.rebuild_event_indices()
    window.select_track("1")
    window.update_labels()
    return rows


def timeline_ids(window):
    return {s["event_id"] for entries in window.timeline.model["groups"].values() for s in entries}


def test_subject_click_shows_all_states_on_both_axes_and_switches_to_other_pig_without_writes(
    window, app
):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    assert timeline_ids(window) == {"standing-1", "sternal-1", "lateral-1", "drink-1", "feed-1"}
    assert "站立 0.120s" in window.timeline.current_summary
    window.seek_seconds(0.08)
    assert "饮水 0.160s" in window.timeline.current_summary
    g = window.canvas.image_geometry()
    QTest.mouseClick(
        window.canvas,
        Qt.LeftButton,
        pos=QPoint(round(g.x + 320 * g.scale_x), round(g.y + 170 * g.scale_y)),
    )
    app.processEvents()
    assert window.selected_track_id == "2"
    assert timeline_ids(window) == {"sitting-2"}
    assert "犬坐 0.400s" in window.timeline.current_summary
    assert window.timeline.model["gaps"]["relation"] == [(1, 10)]
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize("mode", ["posture", "relation"])
def test_edit_mode_and_frame_review_filters_do_not_hide_other_axis_or_future_history(
    window, app, mode
):
    seed_subject_history(window)
    expected = timeline_ids(window)
    before = window.paths()["annotations"].read_bytes()
    window.switch_annotation_dimension(mode)
    for index in range(window.event_scope_combo.count()):
        window.event_scope_combo.setCurrentIndex(index)
        app.processEvents()
        window.timeline.grab()
        assert timeline_ids(window) == expected
        assert {s["event_id"] for s in window.timeline.painted_segments} == expected
    assert window.paths()["annotations"].read_bytes() == before


def test_timeline_canvas_badges_and_list_use_identical_category_colors(window, app):
    from annot_pipeline.workbench_theme import CATEGORY_COLORS

    seed_subject_history(window)
    window.seek_seconds(0.08)
    app.processEvents()
    window.canvas.grab()
    window.timeline.grab()
    for s in window.timeline.painted_segments:
        key = s["key"]
        assert s["displayed_color"] == CATEGORY_COLORS[key]
    badge = next(b for b in window.canvas.posture_badges if b["subject_id"] == "pig:1")
    assert badge["color"] == CATEGORY_COLORS["standing"]
    assert window.subject_header.identity_color == window.pig_color("1")
    assert badge["color"] != window.pig_color("1")
    item = next(
        window.event_tree.topLevelItem(i)
        for i in range(window.event_tree.topLevelItemCount())
        if window.event_tree.topLevelItem(i).data(0, Qt.UserRole) == "standing-1"
    )
    assert item.icon(0).pixmap(14, 14).toImage().pixelColor(7, 7).name() == badge["color"]


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("pending", [False, True])
def test_playhead_is_visible_on_both_lanes_above_saved_and_pending_blocks(
    window, app, expanded, pending
):
    from annot_pipeline.workbench_theme import THEMES

    if pending:
        window.assign_label("attacking")
        assert window.mark_start()
        window.step_frame(4)
    else:
        seed_subject_history(window)
        window.seek_seconds(4 / 25)
    path = window.paths()["annotations"]
    before = path.read_bytes() if path.exists() else None
    timeline = window.timeline
    timeline.set_expanded(expanded)
    window.apply_layout_budget()
    app.processEvents()
    image = timeline.grab().toImage()
    head = timeline.playhead_geometry
    assert head["frame"] == 5
    assert head["x"] == pytest.approx(timeline.frame_x(5))
    assert timeline.rect().contains(head["head"].boundingRect().toAlignedRect())
    for center in timeline.lane_centers().values():
        assert (
            image.pixelColor(round(head["x"]), round(center)).name() == THEMES["light"]["playhead"]
        )
    if timeline.expanded:
        assert head["label"] == "#5"
        assert timeline.rect().contains(head["badge"].toAlignedRect())
        assert head["badge"].bottom() < timeline.ruler_height
    else:
        assert head["badge"] is None
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize("expanded", [False, True])
def test_playhead_tracks_first_last_and_zoomed_frames_without_writing(window, app, expanded):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    timeline = window.timeline
    timeline.set_expanded(expanded)
    for first, last, frame in ((1, 10, 1), (1, 10, 10), (3, 8, 3), (3, 8, 8), (10, 10, 10)):
        window.seek_seconds((frame - 1) / 25)
        timeline.view = (first, last)
        app.processEvents()
        timeline.grab()
        head = timeline.playhead_geometry
        assert head["frame"] == frame
        assert head["x"] == pytest.approx(timeline.frame_x(frame))
        assert timeline.rect().contains(head["head"].boundingRect().toAlignedRect())
        if timeline.expanded:
            assert head["badge"].left() >= timeline.LEFT
            assert head["badge"].right() <= timeline.width() - 12
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize("part", ["badge", "triangle", "posture", "relation"])
def test_playhead_drags_across_intervals_without_editing_or_switching_lane(window, app, part):
    seed_subject_history(window)
    window.seek_seconds(1 / window.fps())
    timeline = window.timeline
    app.processEvents()
    timeline.grab()
    head = timeline.playhead_geometry
    if part == "badge":
        origin = head["badge"].center().toPoint()
    elif part == "triangle":
        origin = head["head"].boundingRect().center().toPoint()
    else:
        origin = QPoint(round(head["x"]), round(timeline.lane_centers()[part]))
    before = window.output_path.read_bytes()
    cursor = window.history.cursor
    QTest.mouseMove(timeline, origin)
    assert timeline.cursor().shape() == Qt.OpenHandCursor
    QTest.mousePress(timeline, Qt.LeftButton, pos=origin)
    assert timeline.cursor().shape() == Qt.ClosedHandCursor
    assert window.frame_index == 1
    QTest.mouseMove(timeline, QPoint(round(timeline.frame_x(5)), origin.y()))
    assert window.frame_index == 4 and window.frame_spin.value() == 5
    assert window.active_event_id == "sternal-1" and window._timeline_resize is None
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(round(timeline.frame_x(9)), 10))
    app.processEvents()
    assert window.frame_index == 8 and window.active_event_id == "lateral-1"
    assert not timeline.drag and not timeline.scrub_timer.isActive()
    assert_annotation_mode(window, "posture")
    assert window.output_path.read_bytes() == before and window.history.cursor == cursor


def test_playhead_scrub_preserves_pending_interval_and_pauses_playback(window, app):
    window.assign_label("sleeping")
    assert window.mark_start()
    pending = deepcopy(window.pending_start)
    timeline = window.timeline
    timeline.grab()
    origin = timeline.playhead_geometry["badge"].center().toPoint()
    window.toggle_playback()
    QTest.mousePress(timeline, Qt.LeftButton, pos=origin)
    assert not window.play_timer.isActive() and window.frame_index == 0
    dest = QPoint(round(timeline.frame_x(7)) + origin.x() - timeline.LEFT, 10)
    QTest.mouseMove(timeline, dest)
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=dest)
    app.processEvents()
    assert window.frame_index == 6 and not window.play_timer.isActive()
    assert window.pending_start == pending and not window.output_path.exists()
    assert_annotation_mode(window, "relation")
    assert window.mark_end()
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("1", "7")


def test_ruler_seek_and_drag_clamp_to_zoomed_range_and_keep_lane(window, app):
    assert window.switch_annotation_dimension("relation")
    timeline = window.timeline
    window.step_frame(3)
    timeline.view = (3, 8)
    app.processEvents()
    timeline.grab()
    origin = QPoint(round(timeline.frame_x(6)), 8)
    QTest.mousePress(timeline, Qt.LeftButton, pos=origin)
    assert window.frame_index == 5
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(timeline.width() + 50, 25))
    assert window.frame_index == 7
    QTest.mousePress(timeline, Qt.LeftButton, pos=QPoint(round(timeline.frame_x(8)), 9))
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(-20, 9))
    assert window.frame_index == 2 and timeline.view_bounds() == (3, 8)
    assert_annotation_mode(window, "relation")
    assert not window.output_path.exists()


def test_escape_stops_playhead_drag_without_discarding_pending_interval(window):
    window.assign_label("standing")
    assert window.mark_start()
    timeline = window.timeline
    QTest.mousePress(timeline, Qt.LeftButton, pos=QPoint(timeline.LEFT, 10))
    QTest.mouseMove(timeline, QPoint(round(timeline.frame_x(4)), 10))
    QTest.keyClick(timeline, Qt.Key_Escape)
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(timeline.width(), 10))
    assert window.frame_index == 3 and window.pending_start
    assert not timeline.drag and not timeline.scrub_timer.isActive()
    window.clear_pending()


def test_playhead_stops_on_failed_save_without_dropping_draft(window, monkeypatch):
    seed_interval(window, "posture")
    window.inline_editor.notes.setPlainText("unsaved")
    original_frame = window.frame_index
    before = window.output_path.read_bytes()
    attempts = []

    def fail(*args):
        attempts.append(1)
        raise OSError("read-only drive")

    monkeypatch.setattr(window, "write_all_events", fail)
    timeline = window.timeline
    origin = QPoint(round(timeline.frame_x(original_frame + 1)), 10)
    QTest.mousePress(timeline, Qt.LeftButton, pos=origin)
    QTest.mouseMove(timeline, QPoint(round(timeline.frame_x(6)), 10))
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(round(timeline.frame_x(8)), 10))
    assert attempts == [1] and window.frame_index == original_frame
    assert not timeline.drag and window.editor_dirty
    assert window.inline_editor.notes.toPlainText() == "unsaved"
    assert window.output_path.read_bytes() == before


def test_playhead_does_not_leave_a_stale_marker_when_offscreen_or_empty(window, app, monkeypatch):
    timeline = window.timeline
    timeline.grab()
    assert timeline.playhead_geometry
    timeline.view = (7, 10)
    timeline.grab()
    assert timeline.playhead_geometry is None
    with monkeypatch.context() as patch:
        patch.setattr(window, "frames", [])
        timeline.grab()
        assert timeline.playhead_geometry is None


def test_timeline_interval_click_seeks_clicked_time_and_binds_same_subject_type_and_editor(
    window, app
):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    window.timeline.grab()
    segment = next(s for s in window.timeline.painted_segments if s["event_id"] == "lateral-1")
    point = QPoint(round(window.timeline.frame_x(9)), round(segment["rect"].center().y()))
    QTest.mouseClick(window.timeline, Qt.LeftButton, pos=point)
    app.processEvents()
    assert window.frame_index + 1 == 9
    assert window.active_event_id == window.inline_editor.row["event_id"] == "lateral-1"
    assert window.inline_editor.bounds() == (7, 10)
    assert_annotation_mode(window, "posture")
    assert "0.160s" in window.status_label.text()
    assert window.paths()["annotations"].read_bytes() == before


def test_existing_concurrent_behaviours_are_one_conflict_lane_with_explicit_edit_choice(
    window, app
):
    seed_subject_history(window)
    template = next(r for r in window.events if r["event_id"] == "drink-1")
    window.events.extend(
        dict(
            template,
            event_id=f"attack-{i}",
            predicate="attacking",
            behavior_type="attacking",
            object_class="pig",
            object_id=f"pig:{i + 2}",
        )
        for i in range(4)
    )
    window.write_all_events(window.events)
    before = window.paths()["annotations"].read_bytes()
    window.rebuild_event_indices()
    window.update_labels()
    window.activate_event("attack-3")
    app.processEvents()
    window.timeline.grab()
    assert window.timeline.model["row_counts"]["relation"] == 1
    conflict = window.timeline.model["conflicts"]["relation"][0]
    assert "冲突" in window.timeline.current_summary
    assert len(conflict["sources"]) == 5
    menu = window.timeline.conflict_menu(conflict, 3)
    assert len(menu.actions()) == 6
    next(a for a in menu.actions() if "pig:4" in a.text()).trigger()
    assert window.active_event_id == window.inline_editor.row["event_id"] == "attack-2"
    assert window.inline_editor.bounds() == (2, 5)
    assert "冲突原区间" in window.status_label.text()
    assert window.paths()["annotations"].read_bytes() == before
    visible = [s for s in window.timeline.painted_segments if s["dimension"] == "relation"]
    for index, first in enumerate(visible):
        for second in visible[index + 1 :]:
            assert not first["rect"].intersects(second["rect"])


def test_zoomed_timeline_mouse_resize_uses_visible_frame_range_not_full_clip(window, app):
    original = seed_interval(window, "posture")
    timeline = window.timeline
    timeline.view = (2, 9)
    app.processEvents()
    timeline.grab()
    handle = next(h for h in timeline.regions if h.get("kind") == "end")
    origin = handle["rect"].center().toPoint()
    target = QPoint(round(timeline.boundary_x(6, "end")), origin.y())
    QTest.mousePress(timeline, Qt.LeftButton, pos=origin)
    QTest.mouseMove(timeline, target)
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=target)
    assert window.event_row(original["event_id"])["end_frame"] == "6"
    assert timeline.view_bounds() == (2, 9)
    before = window.paths()["annotations"].read_bytes()
    timeline.zoom(2)
    assert timeline.view_bounds()[1] - timeline.view_bounds()[0] < 7
    timeline.reset_view()
    assert timeline.view_bounds() == (1, 10)
    assert window.paths()["annotations"].read_bytes() == before


def test_conflict_preview_retains_class_color_and_updates_duration_without_writes(window, app):
    from annot_pipeline.workbench_theme import CATEGORY_COLORS

    seed_subject_history(window)
    window.activate_event("standing-1")
    before = window.paths()["annotations"].read_bytes()
    window.drag_event_boundary("standing-1", "end", 4 / 25)
    app.processEvents()
    window.timeline.grab()
    preview = next(s for s in window.timeline.painted_segments if s["event_id"] == "standing-1")
    assert preview["duration"] == 5 / 25
    assert preview["displayed_color"] == CATEGORY_COLORS["standing"]
    assert "冲突" in window.status_label.text()
    assert window.paths()["annotations"].read_bytes() == before
    window.cancel_edit()


@pytest.mark.parametrize("size", [(1600, 900), (1800, 1000)])
def test_time_boundary_fields_are_visible_without_scrolling_in_pinned_editor(window, app, size):
    seed_interval(window, "drinking")
    window.resize(*size)
    window.edit_selected_event()
    app.processEvents()
    assert window.inspector.isVisible()
    viewport = window.editor_scroll.viewport()
    for field in (window.inline_editor.start_frame, window.inline_editor.end_frame):
        rectangle = QRect(field.mapTo(viewport, QPoint()), field.size())
        assert field.isVisible() and viewport.rect().contains(rectangle)
    assert window.editor_scroll.verticalScrollBar().value() == 0


@pytest.mark.parametrize("size", [(1600, 900), (1366, 768)])
def test_editor_uses_content_height_and_gives_remaining_space_to_annotations(window, app, size):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    window.resize(*size)
    window.event_scope_combo.setCurrentIndex(window.event_scope_combo.findData("track"))
    heights = []
    for event_id in ("standing-1", "drink-1", "standing-1"):
        window.activate_event(event_id)
        for _ in range(3):
            app.processEvents()
        scroll, editor = window.editor_scroll, window.inline_editor
        assert abs(scroll.height() - scroll.sizeHint().height()) <= 2
        assert scroll.verticalScrollBar().maximum() == 0
        assert not editor.error.isVisible()
        notes_bottom = editor.notes.mapTo(window.inspector, QPoint(0, editor.notes.height())).y()
        assert 0 <= window.editor_buttons.y() - notes_bottom <= 12
        assert window.event_tree.height() > 128
        last = window.event_tree.topLevelItem(window.event_tree.topLevelItemCount() - 1)
        assert window.event_tree.viewport().rect().contains(window.event_tree.visualItemRect(last))
        heights.append((scroll.height(), window.event_tree.height()))
    assert heights[1][0] > heights[0][0]
    assert heights[1][1] < heights[0][1]
    assert heights[0] == heights[2]
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize("size", [(1600, 900), (928, 576)])
def test_compact_editor_keeps_buttons_and_list_visible_during_save_failure(
    window, app, monkeypatch, size
):
    seed_subject_history(window)
    window.resize(*size)
    window.activate_event("drink-1")
    window.inline_editor.notes.setPlainText("keep this draft after a failed save")
    before = window.paths()["annotations"].read_bytes()
    original_write = window.write_all_events

    def fail(*_args):
        raise OSError("保存失败，请检查磁盘空间和目录写入权限，然后重试。")

    monkeypatch.setattr(window, "write_all_events", fail)
    assert not window.save_inline_edit()
    for _ in range(3):
        app.processEvents()
    editor, scroll = window.inline_editor, window.editor_scroll
    assert editor.error.isVisible() and "磁盘空间" in editor.error.text()
    assert window.editor_dirty and "重试保存" in editor.error.text()
    assert window.paths()["annotations"].read_bytes() == before
    assert window.event_tree.height() >= 96
    for widget in (window.editor_buttons, window.event_scope_combo, window.event_tree):
        assert window.inspector.rect().contains(widget.geometry())
    scroll.ensureWidgetVisible(editor.error)
    app.processEvents()
    assert (
        scroll.viewport()
        .rect()
        .contains(QRect(editor.error.mapTo(scroll.viewport(), QPoint()), editor.error.size()))
    )
    if size[1] < 600:
        assert scroll.verticalScrollBar().maximum() > 0
    monkeypatch.setattr(window, "write_all_events", original_write)
    assert window.save_inline_edit()
    for _ in range(3):
        app.processEvents()
    assert not editor.error.isVisible()
    assert not window.editor_dirty
    assert window.event_row("drink-1")["notes"] == "keep this draft after a failed save"
    assert window.timeline.isVisible() and window.timeline.expanded


def test_resizing_one_visible_old_fragment_preserves_other_fragments_and_deleted_gap(window):
    from annot_pipeline import legacy_annotations as legacy

    old = seed_interval(window, "lying", 1, 10)
    window.legacy_events = legacy.supplement(
        window.legacy_events, old, old["_completion"], 4, 6, deleted=True
    )
    window.write_all_events(window.events)
    window.rebuild_event_indices()
    part = window.legacy_rows()[0]
    window.activate_event(part["event_id"])
    window.drag_event_boundary(part["event_id"], "end", 0.04)
    assert window.finish_timeline_drag()
    assert [(r["start_frame"], r["end_frame"]) for r in window.partial_rows()] == [("1", "2")]
    assert [(r["start_frame"], r["end_frame"]) for r in window.legacy_rows()] == [("7", "10")]
    window.load_selected_dir()
    window.annotation_scan_timer.stop()
    assert [(r["start_frame"], r["end_frame"]) for r in window.legacy_rows()] == [("7", "10")]


def test_timeline_block_widths_are_proportional_to_inclusive_frame_duration(window, app):
    seed_subject_history(window)
    app.processEvents()
    window.timeline.grab()
    width = window.timeline.width() - 12 - window.timeline.LEFT
    for segment in window.timeline.painted_segments:
        assert segment["rect"].width() / width == pytest.approx(
            (segment["last"] - segment["first"] + 1) / 10
        )
    postures = sorted(
        (s for s in window.timeline.painted_segments if s["dimension"] == "posture"),
        key=lambda s: s["first"],
    )
    assert postures[0]["rect"].right() == pytest.approx(postures[1]["rect"].left())


def test_relation_absence_keeps_semantic_color_and_differs_by_line_style_only():
    from annot_pipeline.relation_visualization import edge_style
    from annot_pipeline.workbench_theme import CATEGORY_COLORS

    for state in ("present", "absent", "unknown"):
        color, _ = edge_style(
            dict(predicate="feeding_from", state=state, review_status="confirmed")
        )
        assert color.name() == CATEGORY_COLORS["feeding_from"]


def test_timeline_keyboard_zoom_is_read_only_and_does_not_hide_either_axis(window, app):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    expected = timeline_ids(window)
    QTest.keyClick(window.canvas, Qt.Key_Equal, Qt.ControlModifier | Qt.AltModifier)
    first, last = window.timeline.view_bounds()
    assert last - first < 9
    QTest.keyClick(window.canvas, Qt.Key_0, Qt.ControlModifier | Qt.AltModifier)
    assert window.timeline.view_bounds() == (1, 10)
    assert timeline_ids(window) == expected
    assert window.paths()["annotations"].read_bytes() == before


def test_save_failure_keeps_draft_frame_history_and_file(window, monkeypatch):
    seed_label(window, "standing")
    seed_label(window, "drinking_from")
    assert window.save_inline_edit()
    original = window.paths()["annotations"].read_bytes()
    cursor = window.history.cursor
    window.inline_editor.notes.setPlainText("keep this existing interval draft")

    def fail(*_args):
        raise OSError("test disk full")

    monkeypatch.setattr(window, "write_all_events", fail)
    window.step_frame(1)
    assert window.frame_index == 0 and window.editor_dirty
    assert window.history.cursor == cursor
    assert window.paths()["annotations"].read_bytes() == original
    assert "失败" in window.status_label.text()


def test_external_file_change_blocks_overwrite_and_undo(window):
    seed_label(window, "standing")
    path = window.paths()["annotations"]
    external = json.loads(path.read_text())
    external["external_note"] = "preserve external edit"
    data.atomic_json(path, external)
    assert not window.undo_annotation()
    assert json.loads(path.read_text()) == external
    window.assign_label("lateral_lying")
    assert window.editor_dirty and json.loads(path.read_text()) == external


def test_light_only_ui_has_no_theme_commands_and_restyling_does_not_write_data(window, app):
    from annot_pipeline.workbench_theme import THEMES

    seed_label(window, "standing")
    before = window.paths()["annotations"].read_bytes()
    saved = deepcopy(window.events)
    window.apply_styles()
    app.processEvents()
    assert window.theme_mode == "light" and set(THEMES) == {"light"}
    assert "B" not in window.key_commands and "@theme" not in window.key_commands
    assert all("主题" not in action.text() for action in window.file_menu.actions())
    assert all(name != "sun" for _, name in window.symbol_buttons)
    assert not hasattr(window, "toggle_theme")
    assert window.events == saved and window.paths()["annotations"].read_bytes() == before
    assert window.event_tree.topLevelItem(0).foreground(0).color().name() == "#1b2430"


def test_old_dark_preferences_cannot_restore_dark_mode(window, app, tmp_path, monkeypatch):
    from annot_pipeline import workbench_ui

    settings = QSettings(str(tmp_path / "old-ui.ini"), QSettings.IniFormat)
    settings.setValue("theme", "dark")
    settings.setValue("canvas_dark", True)
    settings.setValue("inspector", False)
    settings.setValue("timeline", False)
    monkeypatch.setattr(workbench_ui, "QSettings", lambda *_: settings)
    monkeypatch.setattr(QApplication, "platformName", staticmethod(lambda: "test"))
    other = ManualWorkbenchWindow(window.config["_config_path"], str(window.frame_dir))
    try:
        other.annotation_scan_timer.stop()
        other.show()
        app.processEvents()
        assert other.theme_mode == "light"
        assert not settings.contains("theme") and not settings.contains("canvas_dark")
        assert other.palette().window().color().name() == "#e9edf2"
        assert other.inspector.isVisible() and other.timeline.expanded
    finally:
        other.image_thread_pool.waitForDone(5000)
        other.close()
    assert not settings.contains("theme") and not settings.contains("canvas_dark")


def test_small_screen_wraps_transport_and_keeps_the_editor_and_timeline_visible(window, app):
    window.fit_initial_window_to_screen(QRect(0, 0, 960, 640))
    app.processEvents()
    assert window.inspector.isVisible() and window.timeline.expanded
    assert window.transport.height() == 68
    assert not hasattr(window, "label_palette")
    for control in (
        window.play_button,
        window.playback_speed_combo,
        window.frame_spin,
        window.start_button,
        window.end_button,
        window.clear_button,
    ):
        rectangle = QRect(control.mapTo(window.transport, QPoint()), control.size())
        assert window.transport.rect().contains(rectangle)
    assert window.timeline.geometry().bottom() < window.canvas_workspace.height()


def test_pinned_panels_survive_keyboard_frame_and_subject_changes_without_writing(window, app):
    seed_subject_history(window)
    before = window.paths()["annotations"].read_bytes()
    window.timeline.set_expanded(False)
    QTest.keyClick(window.canvas, Qt.Key_T)
    window.step_frame(4)
    window.select_track("2")
    window.apply_styles()
    window.resize(1080, 680)
    window.apply_layout_budget()
    QTest.keyClick(window.canvas, Qt.Key_2, Qt.ControlModifier)
    app.processEvents()
    assert window.inline_editor.label.hasFocus()
    assert window.inspector.isVisible() and window.timeline.isVisible() and window.timeline.expanded
    assert not hasattr(window, "timeline_toggle")
    assert window.paths()["annotations"].read_bytes() == before


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("size", [(1600, 900), (1366, 768), (1080, 680)])
def test_footer_and_timeline_lanes_are_not_clipped_or_covered(window, app, expanded, size):
    window.resize(*size)
    window.timeline.set_expanded(expanded)
    window.apply_layout_budget()
    app.processEvents()
    footer = window.transport
    timeline = window.timeline
    assert footer.geometry().top() > window.canvas.geometry().bottom()
    assert timeline.geometry().top() > footer.geometry().bottom()
    assert timeline.geometry().bottom() < window.canvas_workspace.height()
    timeline_bottom = timeline.mapTo(window.centralWidget(), QPoint(0, timeline.height())).y()
    assert timeline_bottom <= window.status_bar.geometry().top()
    # Both captions must fit their lanes without touching each other or the edges.
    centers = timeline.lane_centers()
    line_height = timeline.fontMetrics().height()
    assert centers["posture"] - line_height / 2 >= 0
    assert centers["relation"] + line_height / 2 <= timeline.height()
    assert centers["relation"] - centers["posture"] >= line_height + 4
    for control in (
        window.start_button,
        window.end_button,
        window.clear_button,
        window.frame_spin,
    ):
        assert footer.rect().contains(QRect(control.mapTo(footer, QPoint()), control.size()))
        assert control.height() >= control.fontMetrics().height() + 6
        if isinstance(control, QPushButton):
            option = QStyleOptionButton()
            option.initFrom(control)
            content = control.style().subElementRect(QStyle.SE_PushButtonContents, option, control)
            assert content.height() >= control.fontMetrics().height()
    assert window.canvas.findChild(QFrame, "labelPalette") is None


def test_primary_button_enabled_and_disabled_text_remains_readable(window, app):
    from annot_pipeline.workbench_theme import THEMES

    def contrast(a, b):
        def luminance(hex_color):
            values = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
            values = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in values]
            return sum(
                c * factor for c, factor in zip(values, (0.2126, 0.7152, 0.0722), strict=True)
            )

        light, dark = sorted((luminance(a), luminance(b)), reverse=True)
        return (light + 0.05) / (dark + 0.05)

    tokens = THEMES["light"]
    assert contrast(tokens["text"], tokens["input"]) >= 4.5
    assert contrast(tokens["muted"], tokens["raised"]) >= 4.5
    assert contrast("#ffffff", "#2563eb") >= 4.5
    button = window.start_button
    button.setEnabled(False)
    app.processEvents()
    image = button.grab().toImage()
    assert image.pixelColor(5, 5).name() == tokens["raised"]
    button.setEnabled(True)
    app.processEvents()
    assert button.grab().toImage().pixelColor(5, 5).name() == "#2563eb"
    window.update_action_hierarchy()


def test_key_actions_emphasize_start_and_commit_without_redundant_save_buttons(window, app):
    from annot_pipeline.workbench_theme import THEMES

    tokens = THEMES["light"]
    assert not window.start_button.isEnabled()
    assert not window.end_button.isEnabled()
    assert not hasattr(window, "top_save")
    assert not hasattr(window, "editor_save_button")
    assert window.play_button.text() == "播放" and window.play_button.isEnabled()
    window.assign_label("standing")
    app.processEvents()
    assert window.start_button.isEnabled()
    assert window.start_button.property("role") == "primary"
    assert window.start_button.font().weight() >= 600
    assert window.inline_editor.label.font().pixelSize() == 14
    assert window.save_indicator.property("workflow") == "dirty"
    assert window.start_button.grab().toImage().pixelColor(5, 5).name() == tokens["action"]
    assert window.mark_start()
    window.step_frame(2)
    app.processEvents()
    assert not window.start_button.isEnabled()
    assert window.end_button.isEnabled()
    assert "结束保存" in window.end_button.text()
    assert window.end_button.property("role") == "commit"
    assert window.end_button.grab().toImage().pixelColor(5, 5).name() == tokens["commit"]
    assert window.save_indicator.property("workflow") == "pending"
    assert window.inline_editor.mode_summary.property("workflow") == "pending"
    assert window.mark_end()
    assert window.save_indicator.property("workflow") == "saved"
    assert not window.end_button.isEnabled()
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("1", "3")


def test_playback_and_action_icons_retain_readable_state_after_restyling(window, app):
    window.assign_label("standing")
    window.apply_styles()
    assert window.start_button._action_icon == ("range_start", "#ffffff")
    window.toggle_playback()
    app.processEvents()
    assert window.play_button.text() == "暂停"
    assert window.play_button.property("playing")
    assert window.play_button._action_icon == ("pause", "#ffffff")
    window.apply_styles()
    assert window.play_button._action_icon == ("pause", "#ffffff")
    window.toggle_playback()
    assert window.play_button.text() == "播放"
    assert not window.play_button.property("playing")
    assert window.play_button._action_icon == ("play", "#004a9f")


def test_failed_interval_commit_keeps_prominent_retry_action_and_error_state(window, monkeypatch):
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(3)
    original_write = window.write_all_events

    def fail(*_args):
        raise OSError("test disk failure")

    monkeypatch.setattr(window, "write_all_events", fail)
    assert not window.mark_end()
    assert window.pending_start and window.end_button.isEnabled()
    assert window.save_indicator.property("workflow") == "error"
    assert window.inline_editor.mode_summary.property("workflow") == "error"
    assert window.end_button.property("role") == "commit"
    assert not window.events
    monkeypatch.setattr(window, "write_all_events", original_write)
    assert window.mark_end()
    assert not window.error_latched
    assert window.save_indicator.property("workflow") == "saved"
    assert (window.events[0]["start_frame"], window.events[0]["end_frame"]) == ("1", "4")


def test_action_colours_have_readable_text_and_visible_focus_boundaries():
    from annot_pipeline.workbench_theme import THEMES

    def contrast(first, second):
        def luminance(value):
            channels = [int(value[index : index + 2], 16) / 255 for index in (1, 3, 5)]
            linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            return sum(
                c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
            )

        lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
        return (lighter + 0.05) / (darker + 0.05)

    tokens = THEMES["light"]
    for role in ("action", "action_hover", "commit", "commit_hover"):
        assert contrast("#ffffff", tokens[role]) >= 4.5
    for role in ("action", "commit"):
        assert contrast("#ffffff", tokens[role]) >= 3
    assert contrast(tokens["accent"], tokens["input"]) >= 3
    assert contrast(tokens["pending_text"], tokens["pending_bg"]) >= 4.5
    assert contrast(tokens["muted"], tokens["raised"]) >= 4.5


def test_manual_workbench_omits_review_controls_and_save_needs_no_second_confirmation(window, app):
    from PySide6.QtWidgets import QToolButton

    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(3)
    assert window.mark_end()
    assert window.events[0]["review_status"] == "confirmed"
    before = window.paths()["annotations"].read_bytes()
    assert window.event_scope_combo.findData("review") == -1
    assert not {"C", "Shift+C", "J"} & window.key_commands.keys()
    assert "F2" in window.key_commands
    for rail in (window.navigation, window.inspector_rail):
        assert all(button.text() != "复核" for button in rail.findChildren(QToolButton))
    for index in range(window.tabs.count()):
        window.tabs.setCurrentIndex(index)
        app.processEvents()
        assert not hasattr(window, "review_panel")
        assert not hasattr(window, "review_selected_button")
        assert not hasattr(window, "review_frame_button")
        assert not hasattr(window, "review_next_button")
        assert not hasattr(window, "correct_button")
    window.tabs.setCurrentIndex(0)
    window.canvas.setFocus()
    frame = window.frame_index
    QTest.keyClick(window.canvas, Qt.Key_C)
    QTest.keyClick(window.canvas, Qt.Key_J)
    assert window.frame_index == frame
    assert window.paths()["annotations"].read_bytes() == before


def test_geometry_point_selection_remains_correct_after_zoom(window, app):
    window.canvas.zoom_at(1.4)
    window.pan_canvas(17, 9)
    app.processEvents()
    g = window.canvas.image_geometry()
    window.display_geometry = g
    assert window.track_at_position(g.x + 100 * g.scale_x, g.y + 100 * g.scale_y) == "1"


def test_delete_defaults_to_single_frame_and_is_undoable(window):
    seed_label(window, "standing")
    window.delete_selected_event()
    assert not window.events
    assert window.undo_annotation()
    assert len(window.events) == 1


def test_interval_extends_saved_anchor_without_conflict_or_losing_notes(window):
    seed_label(window, "standing")
    window.inline_editor.notes.setPlainText("observed interval")
    assert window.save_inline_edit()
    window.mark_start()
    assert window.pending_start and window.editing_event_id
    assert not window.inline_editor.isEnabled()
    window.step_frame(3)
    assert window.inline_editor.label.currentData() == "standing"
    window.mark_end()
    assert not window.pending_start
    assert len(window.events) == 1
    assert window.events[0]["start_frame"] == "1" and window.events[0]["end_frame"] == "4"
    assert window.events[0]["notes"] == "observed interval"
    assert window.inline_editor.isEnabled()


def test_negative_relation_is_hidden_by_default_but_explicit_in_all_judgments(window):
    seed_label(window, "drinking_from")
    window.inline_editor.target.setCurrentIndex(window.inline_editor.target.findData("facility:D1"))
    window.inline_editor.state.setCurrentIndex(window.inline_editor.state.findData("absent"))
    assert window.save_inline_edit()
    assert window.event_tree.topLevelItem(0).isHidden()
    window.event_scope_combo.setCurrentIndex(window.event_scope_combo.findData("all"))
    assert not window.event_tree.topLevelItem(0).isHidden()
    assert "明确未发生" in window.event_tree.topLevelItem(0).text(0)


def test_small_window_keeps_delete_button_in_the_pinned_sidebar_without_dialog(window, app):
    window.resize(1080, 680)
    app.processEvents()
    window.show_narrow_inspector()
    app.processEvents()
    assert not hasattr(window, "_narrow_dialog")
    assert window.inspector.isVisible() and window.editor_buttons.isVisible()
    window.inline_editor.label.setCurrentIndex(window.inline_editor.label.findData("standing"))
    assert window.save_inline_edit()
    app.processEvents()
    assert window.editor_scroll.widget() is window.inline_editor
    window.resize(1600, 900)
    app.processEvents()
    assert window.inline_editor.isVisible() and window.editor_buttons.isVisible()


def test_error_notice_remains_visible_in_focus_mode(window, app, monkeypatch):
    window.toggle_focus()
    app.processEvents()
    seed_label(window, "drinking_from")

    def fail(*_args):
        raise OSError("test disk full")

    monkeypatch.setattr(window, "write_all_events", fail)
    assert not window.save_inline_edit()
    assert window.canvas_notice.isVisible() and "失败" in window.canvas_notice.text()
    window.editor_dirty = False
    window.toggle_focus()


def test_history_limits_redo_branch_and_does_not_share_mutable_snapshots():
    from annot_pipeline.workbench_commands import DocumentHistory

    history = DocumentHistory(limit=2)
    before, after = {"value": [1]}, {"value": [2]}
    history.record(before, after)
    after["value"].append(99)
    assert history.peek() == before
    history.record({"value": [2]}, {"value": [3]})
    history.record({"value": [3]}, {"value": [4]})
    assert len(history.entries) == 2
    history.cursor -= 1
    history.record({"value": [3]}, {"value": [5]})
    assert history.peek(True) is None


def test_open_navigation_and_zoom_never_modify_image_or_seg(window, app):
    before = {p: (p.read_bytes(), p.with_suffix(".json").read_bytes()) for p in window.frames}
    seed_label(window, "standing")
    window.step_frame(2)
    window.apply_styles()
    window.canvas.zoom_at(2)
    window.pan_canvas(30, 20)
    app.processEvents()
    assert all(
        (p.read_bytes(), p.with_suffix(".json").read_bytes()) == pair for p, pair in before.items()
    )


def wait_for_autosave(window):
    QTest.qWait(window.editor_autosave_timer.interval() + 150)


def test_auto_save_ui_only_keeps_delete_and_has_no_top_save_or_reset(window, app):
    for size in ((1600, 900), (928, 576)):
        window.resize(*size)
        for dimension in ("posture", "relation"):
            window.switch_annotation_dimension(dimension)
            app.processEvents()
            assert window.editor_buttons.buttons() == [window.delete_annotation_button]
            assert not hasattr(window, "top_save")
            assert not hasattr(window, "editor_save_button")
            assert window.inspector.isVisible() and window.timeline.isVisible()


@pytest.mark.parametrize("kind", ["posture", "relation", "partial", "lying", "untyped"])
def test_existing_interval_auto_saves_notes_and_can_undo_redo_without_buttons(window, kind):
    seed_interval(window, kind)
    before = deepcopy(window.annotation_document)
    cursor = window.history.cursor
    window.inline_editor.notes.setPlainText("automatic interval edit")
    assert window.editor_dirty and window.editor_autosave_timer.isActive()
    wait_for_autosave(window)
    assert not window.editor_dirty and not window.editor_autosave_timer.isActive()
    row = window.inline_editor.row
    assert row["notes"] == "automatic interval edit"
    assert (row["start_frame"], row["end_frame"]) == ("3", "8")
    assert window.history.cursor == cursor + 1
    assert "已保存" in window.save_indicator.text()
    saved = deepcopy(window.annotation_document)
    assert window.undo_annotation() and window.annotation_document == before
    assert window.undo_annotation(True) and window.annotation_document == saved
    window.load_selected_dir()
    window.annotation_scan_timer.stop()
    assert window.annotation_document == saved


def test_related_combo_edits_are_debounced_as_one_whole_interval_transaction(window):
    seed_interval(window, "relation")
    before = deepcopy(window.annotation_document)
    cursor = window.history.cursor
    editor = window.inline_editor
    editor.label.setCurrentIndex(editor.label.findData("feeding_from"))
    editor.target.setCurrentIndex(editor.target.findData("facility:F1"))
    editor.state.setCurrentIndex(editor.state.findData("present"))
    assert window.annotation_document == before
    wait_for_autosave(window)
    row = window.inline_editor.row
    assert row["predicate"] == "feeding_from" and row["object_id"] == "facility:F1"
    assert (row["start_frame"], row["end_frame"]) == ("3", "8")
    assert window.history.cursor == cursor + 1
    assert window.undo_annotation() and window.annotation_document == before


def test_posture_combo_auto_saves_without_changing_behaviour_or_seg(window):
    seed_subject_history(window)
    window.activate_event("standing-1")
    behaviour = deepcopy(window.event_row("drink-1"))
    sources = {p: (p.read_bytes(), p.with_suffix(".json").read_bytes()) for p in window.frames}
    combo = window.inline_editor.label
    combo.setCurrentIndex(combo.findData("sternal_lying"))
    wait_for_autosave(window)
    assert window.inline_editor.row["posture"] == "sternal_lying"
    assert window.inline_editor.bounds() == (1, 3)
    assert window.event_row("drink-1") == behaviour
    assert all(
        (p.read_bytes(), p.with_suffix(".json").read_bytes()) == pair for p, pair in sources.items()
    )


def test_notes_auto_save_preserves_focus_cursor_whitespace_and_text_undo(window):
    seed_interval(window, "posture")
    notes = window.inline_editor.notes
    notes.setFocus()
    QTest.keyClicks(notes, "first ")
    position = notes.textCursor().position()
    wait_for_autosave(window)
    assert notes.hasFocus() and notes.textCursor().position() == position
    assert notes.toPlainText() == "first "
    assert notes.document().isUndoAvailable()
    assert window.inline_editor.row["notes"] == "first"
    QTest.keyClicks(notes, "second")
    wait_for_autosave(window)
    assert notes.toPlainText() == "first second"
    assert window.inline_editor.row["notes"] == "first second"


def test_new_interval_never_auto_saves_or_ctrl_s_saves_a_single_frame(window):
    path = window.paths()["annotations"]
    before = path.read_bytes() if path.exists() else None
    window.assign_label("standing")
    window.inline_editor.notes.setPlainText("new range")
    wait_for_autosave(window)
    assert window.editor_dirty and not window.editor_autosave_timer.isActive()
    assert not window.events and not window.partial_events
    assert not window.accept_edit()
    assert (path.read_bytes() if path.exists() else None) == before
    assert window.mark_start()
    window.step_frame(4)
    wait_for_autosave(window)
    assert (path.read_bytes() if path.exists() else None) == before
    assert window.accept_edit()
    assert len(window.events) == 1
    assert window.inline_editor.bounds() == (1, 5)


def test_scope_selection_and_no_op_edits_never_split_or_write_interval(window):
    seed_interval(window, "posture")
    before = window.paths()["annotations"].read_bytes()
    cursor = window.history.cursor
    editor = window.inline_editor
    editor.scope.setCurrentIndex(editor.scope.findData("frame"))
    wait_for_autosave(window)
    assert not window.editor_dirty
    assert window.delete_annotation_button.text() == "删除本帧"
    editor.notes.setPlainText("temporary")
    editor.notes.setPlainText(editor.row.get("notes", ""))
    wait_for_autosave(window)
    assert not window.editor_dirty
    assert window.history.cursor == cursor
    assert window.paths()["annotations"].read_bytes() == before
    assert len(window.events) == 1


def test_numeric_end_boundary_auto_saves_after_enter_not_mid_typing(window):
    seed_interval(window, "posture")
    before = window.paths()["annotations"].read_bytes()
    window.inline_editor.notes.setPlainText("range edit")
    spin = window.inline_editor.end_frame
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, "6")
    wait_for_autosave(window)
    assert window.paths()["annotations"].read_bytes() == before
    assert spin.text() == "6" and spin.value() == 8
    QTest.keyClick(spin, Qt.Key_Return)
    wait_for_autosave(window)
    assert not window.editor_dirty
    assert window.inline_editor.bounds() == (3, 6)
    assert window.inline_editor.row["notes"] == "range edit"


def test_context_change_flushes_typed_boundary_even_before_editing_finished(window):
    seed_interval(window, "posture")
    spin = window.inline_editor.end_frame
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, "6")
    assert not window.editor_dirty and spin.value() == 8
    assert window.save_before_context_change()
    assert not window.editor_dirty
    assert window.inline_editor.row["end_frame"] == "6"


def test_failed_auto_save_preserves_draft_stops_retrying_and_exposes_retry_link(
    window, monkeypatch
):
    seed_interval(window, "posture")
    before = window.paths()["annotations"].read_bytes()
    write = window.write_all_events
    calls = []

    def fail(*_args):
        calls.append(True)
        raise OSError("disk is full")

    monkeypatch.setattr(window, "write_all_events", fail)
    window.inline_editor.notes.setPlainText("keep the failed edit")
    wait_for_autosave(window)
    assert len(calls) == 1
    assert window.editor_dirty and not window.editor_autosave_timer.isActive()
    assert "重试保存" in window.inline_editor.error.text()
    assert window.save_indicator.property("workflow") == "error"
    assert window.canvas_notice.isVisible()
    assert window.paths()["annotations"].read_bytes() == before
    wait_for_autosave(window)
    assert len(calls) == 1
    monkeypatch.setattr(window, "write_all_events", write)
    window.inline_editor.error.linkActivated.emit("retry")
    assert not window.editor_dirty and not window.inline_editor.error.isVisible()
    assert window.inline_editor.row["notes"] == "keep the failed edit"


def test_undo_before_auto_save_cancels_only_draft_and_never_writes_it_later(window):
    seed_interval(window, "posture")
    before = window.paths()["annotations"].read_bytes()
    cursor = window.history.cursor
    window.inline_editor.notes.setPlainText("cancel before commit")
    assert window.undo_button.isEnabled()
    assert window.undo_annotation()
    wait_for_autosave(window)
    assert not window.editor_dirty and not window.editor_autosave_timer.isActive()
    assert window.paths()["annotations"].read_bytes() == before
    assert window.history.cursor == cursor


def test_pending_auto_save_is_flushed_when_switching_pigs_and_cannot_leak_to_next_pig(window):
    seed_interval(window, "posture")
    window.inline_editor.notes.setPlainText("only pig one")
    window.select_track("2")
    assert window.selected_track_id == "2" and not window.editor_dirty
    assert window.events[0]["notes"] == "only pig one"
    before = window.paths()["annotations"].read_bytes()
    wait_for_autosave(window)
    assert window.paths()["annotations"].read_bytes() == before
    assert len(window.events) == 1 and window.inline_editor.notes.toPlainText() == ""


@pytest.mark.parametrize("confirm", [True, False])
def test_delete_confirmation_suspends_auto_save_and_cancel_resumes_it(window, monkeypatch, confirm):
    seed_interval(window, "posture")
    before = deepcopy(window.annotation_document)
    window.inline_editor.notes.setPlainText("pending before delete")

    def question(*_args):
        wait_for_autosave(window)
        assert window.annotation_document == before
        return QMessageBox.Yes if confirm else QMessageBox.No

    monkeypatch.setattr(QMessageBox, "question", question)
    assert window.delete_selected_event() == confirm
    wait_for_autosave(window)
    if confirm:
        assert not window.events and not window.editor_dirty
        assert window.undo_annotation() and window.annotation_document == before
    else:
        assert window.inline_editor.row["notes"] == "pending before delete"


def test_relation_target_still_pickable_after_auto_saving_an_empty_target(window):
    seed_interval(window, "relation")
    editor = window.inline_editor
    editor.label.setCurrentIndex(editor.label.findData("feeding_from"))
    wait_for_autosave(window)
    assert not window.editor_dirty and window.target_picking
    assert editor.fields()["object_id"] is None
    geometry = window.canvas.image_geometry()
    point = QPointF(geometry.x + 560 * geometry.scale_x, geometry.y + 110 * geometry.scale_y)
    assert window.pick_relation_target(point)
    wait_for_autosave(window)
    assert not window.editor_dirty and not window.target_picking
    assert editor.row["predicate"] == "feeding_from"
    assert editor.row["object_id"] == "facility:F1"
    assert editor.bounds() == (3, 8)


def test_conflicting_auto_resize_keeps_originals_and_saves_after_correction(window):
    seed_subject_history(window)
    window.activate_event("standing-1")
    before = window.paths()["annotations"].read_bytes()
    window.inline_editor.end_frame.setValue(5)
    wait_for_autosave(window)
    assert window.editor_dirty and "冲突" in window.inline_editor.error.text()
    assert not window.editor_autosave_timer.isActive()
    assert window.paths()["annotations"].read_bytes() == before
    window.inline_editor.end_frame.setValue(2)
    wait_for_autosave(window)
    assert not window.editor_dirty
    assert window.event_row("standing-1")["end_frame"] == "2"
    assert window.event_row("sternal-1")["start_frame"] == "4"


def test_auto_save_blocks_external_overwrite_and_switching_subject(window):
    seed_interval(window, "posture")
    path = window.paths()["annotations"]
    external = deepcopy(window.annotation_document)
    external["manual_corrections"].append({"external": "do not overwrite"})
    data.atomic_json(path, external)
    before = path.read_bytes()
    window.inline_editor.notes.setPlainText("our draft")
    wait_for_autosave(window)
    assert window.editor_dirty and "其他程序" in window.inline_editor.error.text()
    window.select_track("2")
    assert window.selected_track_id == "1" and window.editor_dirty
    assert path.read_bytes() == before
    assert window.undo_annotation()  # Cancel our failed draft, not the other writer's data.
    wait_for_autosave(window)
    assert path.read_bytes() == before


def test_ctrl_z_in_label_combo_undoes_auto_saved_interval_and_ctrl_shift_z_redoes(window):
    seed_interval(window, "posture")
    before = deepcopy(window.annotation_document)
    combo = window.inline_editor.label
    combo.setFocus()
    combo.setCurrentIndex(combo.findData("sternal_lying"))
    wait_for_autosave(window)
    saved = deepcopy(window.annotation_document)
    assert saved != before
    assert combo.hasFocus()
    QTest.keyClick(combo, Qt.Key_Z, Qt.ControlModifier)
    assert window.annotation_document == before
    QTest.keyClick(combo, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
    assert window.annotation_document == saved


@pytest.mark.parametrize(
    "method", ["export_annotations_json", "export_current_csv", "export_graphs"]
)
def test_exports_flush_pending_existing_edit_and_abort_if_save_fails(window, monkeypatch, method):
    from annot_pipeline.manual_ui import ManualRelationAnnotatorWindow

    seed_interval(window, "posture")
    exported = []
    monkeypatch.setattr(
        ManualRelationAnnotatorWindow,
        method,
        lambda self: exported.append(deepcopy(self.annotation_document)),
    )
    window.inline_editor.notes.setPlainText("included in export")
    getattr(window, method)()
    assert exported == [window.annotation_document]
    assert window.inline_editor.row["notes"] == "included in export"

    def fail(*_args):
        raise OSError("cannot save")

    monkeypatch.setattr(window, "write_all_events", fail)
    window.inline_editor.notes.setPlainText("failed edit")
    getattr(window, method)()
    assert len(exported) == 1 and window.editor_dirty
