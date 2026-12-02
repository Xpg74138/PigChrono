from copy import deepcopy

import pytest
from PIL import Image
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtTest import QTest
from test_manual_ui import manual as manual
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline import annotation_store as store
from annot_pipeline import desktop


def cache_frames(window):
    """Clock tests use ready images; buffering is tested independently below."""
    for index in range(len(window.frames)):
        window.get_base_pixmap(index)


@pytest.mark.parametrize(
    "rate,interval", [(0.25, 160), (0.5, 80), (1, 40), (1.5, 27), (2, 20), (4, 20)]
)
def test_speed_selector_never_changes_fps_frame_or_annotation_files(window, rate, interval):
    before = {p: p.read_bytes() for p in window.frame_dir.iterdir()}
    assert window.playback_speed_combo.currentData() == window.playback_speed == 1.0
    original = window.fps_input.text(), window.frame_index
    window.playback_speed_combo.setCurrentIndex(window.playback_speed_combo.findData(rate))
    assert window.playback_speed == rate and window.playback_interval_ms() == interval
    assert (window.fps_input.text(), window.frame_index) == original
    assert window.fps_input.isHidden()
    assert not window.play_timer.isActive() and not window.events
    assert not window.paths()["annotations"].exists()
    assert {p: p.read_bytes() for p in window.frame_dir.iterdir()} == before


@pytest.mark.parametrize("rate", [0, -1, 3, float("inf"), float("nan"), None, "bad"])
def test_invalid_speed_is_rejected_without_changing_playback(window, rate):
    with pytest.raises(ValueError, match="倍速"):
        window.set_playback_speed(rate)
    assert window.playback_speed == 1 and not window.play_timer.isActive()


def test_hidden_fps_retains_saved_clip_timing_after_reload(window):
    window.fps_input.setText("30")
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(5)
    assert window.mark_end()
    saved = store.read(window.paths()["annotations"])
    assert saved["fps"] == 30
    assert saved["postures"][0]["end_sec"] == pytest.approx(5 / 30, abs=1e-6)
    window.load_selected_dir()
    window.annotation_scan_timer.stop()
    assert window.fps() == 30 and window.fps_input.isHidden()
    assert window.playback_interval_ms() == 33


def test_switching_speed_while_playing_keeps_frame_and_pending_interval(window, monkeypatch):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.assign_label("standing")
    assert window.mark_start()
    pending = deepcopy(window.pending_start)
    window.toggle_playback()
    now[0] = 0.08
    window.play_tick()
    assert window.frame_index == 2
    window.playback_speed_combo.setCurrentIndex(window.playback_speed_combo.findData(4))
    assert window.play_timer.isActive() and window.play_timer.interval() == 20
    assert window.frame_index == 2 and window.pending_start == pending
    now[0] = 0.11
    window.play_tick()
    assert window.frame_index == 5
    assert not window.paths()["annotations"].exists()
    assert window.mark_end()
    saved = store.read(window.paths()["annotations"])
    assert saved["fps"] == 25 and saved["postures"][0]["fps"] == 25
    assert (saved["postures"][0]["start_frame"], saved["postures"][0]["end_frame"]) == (1, 6)
    assert not window.play_timer.isActive()


def test_late_display_catches_up_at_selected_speed_but_saved_time_remains_source_time(
    window, monkeypatch
):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.assign_label("sleeping")
    assert window.mark_start()
    window.set_playback_speed(4)
    window.toggle_playback()
    now[0] = 0.08
    window.play_tick()
    assert window.frame_index == 8 and window.current_time() == 0.32
    assert window.playback_speed_combo.currentText() == "4×"
    assert not window.paths()["annotations"].exists()
    assert window.mark_end()
    row = store.read(window.paths()["annotations"])["relations"][0]
    assert row["end_frame"] == 9 and row["end_sec"] == 0.32
    assert row["predicate"] == "sleeping" and row["object_class"] == "none"
    assert not window.play_timer.isActive()


def test_pause_and_manual_seek_reset_playback_clock_without_backtracking(window, monkeypatch):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.toggle_playback()
    now[0] = 0.08
    window.play_tick()
    assert window.frame_index == 2
    window.toggle_playback()
    now[0] = 100.0
    window.toggle_playback()
    now[0] += 0.04
    window.play_tick()
    assert window.frame_index == 3
    window.seek_seconds(5 / 25)
    now[0] += 0.04
    window.play_tick()
    assert window.frame_index == 6


def test_high_speed_end_stops_and_preserves_pending_without_automatic_save(window, monkeypatch):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.assign_label("standing")
    assert window.mark_start()
    window.set_playback_speed(4)
    window.toggle_playback()
    now[0] = 1.0
    window.play_tick()
    assert window.frame_index == 9 and not window.play_timer.isActive()
    assert window.pending_start and not window.paths()["annotations"].exists()
    window.toggle_playback()
    assert window.frame_index == 9 and not window.play_timer.isActive()
    assert window.mark_end() and window.events[0]["end_frame"] == "10"


def test_speed_shortcuts_are_discoverable_and_keep_annotation_shortcuts_intact(window):
    QTest.keyClick(window.canvas, Qt.Key_Period, Qt.ControlModifier)
    assert window.playback_speed == window.playback_speed_combo.currentData() == 1.5
    QTest.keyClick(window.canvas, Qt.Key_Comma, Qt.ControlModifier)
    assert window.playback_speed == 1
    for _ in range(10):
        window.change_playback_speed(1)
    assert window.playback_speed == 4
    for _ in range(10):
        window.change_playback_speed(-1)
    assert window.playback_speed == 0.25
    assert "Ctrl+," in window.key_commands and "Ctrl+." in window.key_commands
    QTest.keyClick(window.canvas, Qt.Key_9)
    assert window.inline_editor.label.currentData() == "sleeping"
    assert window.mark_start()
    QTest.keyClick(window.canvas, Qt.Key_Period, Qt.ControlModifier)
    assert window.playback_speed == 0.5 and window.pending_start


def test_copy_is_compact_but_errors_definitions_and_explicit_edit_state_remain(window):
    assert window.inline_editor.hint.isHidden()
    assert window.area_indicator.isHidden()
    assert "首尾" not in window.inline_editor.range_summary.text()
    assert "1帧" in window.inline_editor.range_summary.text()
    assert "首尾" in window.inline_editor.range_summary.toolTip()
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(4)
    assert window.mark_end()
    assert window.inline_editor.hint.isHidden()
    assert window.edit_selected_event()
    assert window.inline_editor.hint.isVisible() and "正在编辑" in window.inline_editor.hint.text()
    window.set_status("保存失败：磁盘只读")
    assert window.canvas_notice.isVisible() and "磁盘只读" in window.canvas_notice.text()
    dialog = window.open_label_manager()
    assert "睡觉" in dialog.listing.item(8).text()
    dialog.listing.setCurrentRow(8)
    assert "Sleeping" in dialog.details.toPlainText() and "判" in dialog.details.toPlainText()
    dialog.close()


def test_classic_playback_menu_exposes_speed_and_keeps_fps(manual):
    actions = manual.playback_speed_actions.actions()
    assert [a.data() for a in actions] == list(desktop.PLAYBACK_SPEEDS)
    action = next(a for a in actions if a.data() == 2)
    action.trigger()
    assert manual.playback_speed == 2 and action.isChecked()
    manual.toggle_playback()
    assert manual.play_timer.isActive() and manual.play_timer.interval() == 20
    assert manual.fps() == 25
    manual.play_timer.stop()


def test_short_copy_keeps_long_clip_identity_in_tooltip(window, monkeypatch):
    original = window.frame_dir
    long_path = original.with_name("long_clip_name_" * 15 + "__Drinking_1__001085400")
    with monkeypatch.context() as patch:
        patch.setattr(window, "frame_dir", long_path)
        window.update_clip_title()
        assert window.clip_title.toolTip() == str(long_path)
        assert window.clip_title.text() != long_path.name
        assert "…" in window.clip_title.text()
    window.update_clip_title()
    assert window.show_relations.text() == "行为"
    assert not window.area_indicator.isVisible()


def test_native_decoder_preview_keeps_source_dimensions_and_does_not_rotate(tmp_path):
    path = tmp_path / "wide.jpg"
    image = Image.new("RGB", (2560, 1440), "#40a070")
    exif = image.getexif()
    exif[274] = 6  # SEG coordinates must not be silently rotated by EXIF.
    image.save(path, exif=exif)
    preview, source = desktop.read_qimage(path, preview_edge=1280)
    assert source == QSize(2560, 1440)
    assert preview.size() == QSize(1280, 720)
    assert desktop.load_qimage(path).size() == source


def test_buffer_miss_never_decodes_on_gui_thread_or_advances_to_unloaded_frame(
    window, app, monkeypatch
):
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.image_thread_pool.waitForDone(5000)
    app.processEvents()
    window.reset_prefetch_queue()
    first = window.get_base_pixmap(0)
    window.base_pixmap_cache.clear()
    window.cache_base_pixmap(0, first)
    scheduled = []
    monkeypatch.setattr(window, "enqueue_prefetch", lambda index, **kwargs: scheduled.append(index))

    def forbid_sync_decode(*_args, **_kwargs):
        raise AssertionError("A playback cache miss must be handled by the worker queue")

    monkeypatch.setattr(desktop, "load_qimage", forbid_sync_decode)
    window.assign_label("standing")
    assert window.mark_start()
    window.set_playback_speed(4)
    window.toggle_playback()
    now[0] = 0.08
    window.play_tick()
    assert window.frame_index == 0 and window.play_timer.isActive()
    assert 8 in scheduled and window.pending_start
    ready = QImage(640, 360, QImage.Format_RGB32)
    ready.fill(Qt.white)
    window.on_prefetch_loaded(window.prefetch_generation, 8, ready)
    window.play_tick()
    assert window.frame_index == 8 and window.current_time() == 0.32
    assert window.mark_end()
    saved = store.read(window.paths()["annotations"])["postures"][0]
    assert (saved["start_frame"], saved["end_frame"]) == (1, 9)


def test_timer_jitter_does_not_advance_before_source_time_or_double_prefetch_grid(
    window, monkeypatch
):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.set_playback_speed(4)
    window.toggle_playback()
    window.play_tick()
    now[0] = 0.001
    window.play_tick()
    assert window.frame_index == 0
    scheduled = []
    monkeypatch.setattr(window, "enqueue_prefetch", lambda index, **kwargs: scheduled.append(index))
    window.prefetch_playback_frames(2)
    even_grid = scheduled[:]
    scheduled.clear()
    window.prefetch_playback_frames(3)
    assert scheduled == even_grid and all(index % 2 == 0 for index in scheduled)
    scheduled.clear()
    window.prefetch_playback_frames(9)
    assert 9 in scheduled  # Odd-numbered EOF is never lost to the sampling grid.


def test_stale_worker_results_are_ignored_after_reset_and_decode_errors_pause_safely(
    window, monkeypatch
):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    monkeypatch.setattr(window, "enqueue_prefetch", lambda *_args, **_kwargs: None)
    window.assign_label("standing")
    assert window.mark_start()
    window.toggle_playback()
    generation = window.prefetch_generation
    window.on_prefetch_failed(generation - 1, 2, "old clip error")
    window.on_prefetch_loaded(generation - 1, 99, QImage())
    assert not window.failed_image_tasks and 99 not in window.base_pixmap_cache
    window.on_prefetch_failed(generation, 2, "unreadable image")
    now[0] = 0.08
    window.play_tick()
    assert window.frame_index == 0 and not window.play_timer.isActive()
    assert window.pending_start and not window.paths()["annotations"].exists()
    assert "图片读取失败" in window.status_label.text()
    assert window.save_indicator.property("workflow") == "error"
    window.reset_prefetch_queue()
    assert not window.failed_image_tasks and not window.pending_image_tasks


def test_preview_preserves_seg_geometry_and_pause_and_export_restore_full_resolution(
    window, app, monkeypatch
):
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.image_thread_pool.waitForDone(5000)
    app.processEvents()
    window.reset_prefetch_queue()
    monkeypatch.setattr(window, "enqueue_prefetch", lambda *_args, **_kwargs: None)
    window.toggle_playback()
    preview = QPixmap(320, 180)
    preview.fill(Qt.gray)
    window.cache_base_pixmap(1, preview, QSize(640, 360))
    now[0] = 0.04
    window.play_tick()
    window.refresh_playback_frame(force=True)
    assert window.frame_index == 1 and 1 in window.preview_pixmap_frames
    assert window.get_display_pixmap(1).size() == QSize(320, 180)
    assert window.frame_image_size(1) == QSize(640, 360)
    geometry = window.canvas.image_geometry()
    assert geometry.scale_x == pytest.approx(geometry.width / 640)
    snapshot = window.current_visualization()
    assert {o["instance_id"] for o in snapshot["objects"]} >= {"pig:1", "facility:D1"}
    pig = next(o for o in snapshot["objects"] if o["instance_id"] == "pig:1")
    assert pig["polygon"][0] == [40, 60]
    assert window.subject_header.thumbnail.parts[0][0] == [20, 30]
    # Explicit export uses original pixels even while a preview is playing.
    assert window.visualization_image().size() == QSize(640, 360)
    assert 1 not in window.preview_pixmap_frames
    window.cache_base_pixmap(1, preview, QSize(640, 360))
    window.toggle_playback()
    assert window.get_display_pixmap(1).size() == QSize(640, 360)
    assert window.subject_header.thumbnail.parts[0][0] == [40, 60]
    assert 1 not in window.preview_pixmap_frames
    assert not window.paths()["annotations"].exists()


def test_panel_rebuilds_are_throttled_but_editing_first_synchronizes_current_frame(
    window, monkeypatch
):
    cache_frames(window)
    now = [0.0]
    monkeypatch.setattr(desktop, "monotonic", lambda: now[0])
    window.toggle_playback()
    rebuilds = []
    original = window.sync_editor

    def record_rebuild(*args, **kwargs):
        rebuilds.append(window.frame_index)
        return original(*args, **kwargs)

    monkeypatch.setattr(window, "sync_editor", record_rebuild)
    for _ in range(6):
        now[0] += 0.04
        window.play_tick()
    assert window.frame_index == 6
    assert len(rebuilds) == 1
    assert window.frame_spin.value() == 7 and "7 / 10" in window.frame_counter_label.text()
    assert window.inline_editor.frame != 7  # The read-only preview may lag briefly.
    QTest.mouseClick(window.inline_editor.notes.viewport(), Qt.LeftButton)
    assert not window.play_timer.isActive() and window.inline_editor.frame == 7
    assert window.inline_editor.start_frame.value() == 7
    QTest.keyClicks(window.inline_editor.notes, "memo")
    assert window.editor_dirty and not window.paths()["annotations"].exists()


def test_image_cache_has_a_byte_budget_and_never_evicts_displayed_frame(window):
    displayed = window.get_base_pixmap(0)
    large = QPixmap(4096, 4096)  # Entries share pixels; accounting stays conservative.
    for index in range(1, 10):
        window.cache_base_pixmap(index, large)
    assert window.base_pixmap_cache[0] is displayed
    assert (
        sum(
            p.width() * p.height() * max(1, p.depth() // 8)
            for p in window.base_pixmap_cache.values()
        )
        <= 256 * 1024 * 1024
    )
    assert len(window.base_pixmap_cache) <= 24


def test_slow_disk_backpressure_discards_stale_queue_instead_of_growing(window, app, monkeypatch):
    window.image_thread_pool.waitForDone(5000)
    app.processEvents()
    window.reset_prefetch_queue()
    window.base_pixmap_cache.pop(8, None)
    window.pending_image_tasks = set(range(20, 44))
    window.failed_image_tasks[9] = "keep this error until inspected"
    generation = window.prefetch_generation
    submitted = []
    monkeypatch.setattr(
        window.image_thread_pool,
        "start",
        lambda worker, priority: submitted.append((worker.frame_index, priority)),
    )
    window.enqueue_prefetch(8, priority=10)
    assert window.prefetch_generation == generation + 1
    assert window.pending_image_tasks == {8}
    assert submitted == [(8, 10)]
    assert window.failed_image_tasks[9] == "keep this error until inspected"


def test_closing_playing_window_stops_timers_and_discards_prefetch_without_saving(window):
    window.toggle_playback()
    window.annotation_scan_timer.start(40)
    generation = window.prefetch_generation
    window.close()
    assert not window.play_timer.isActive() and not window.annotation_scan_timer.isActive()
    assert not window.pending_image_tasks
    assert window.prefetch_generation > generation
    assert not window.paths()["annotations"].exists()
