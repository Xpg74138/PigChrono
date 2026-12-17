import os
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline import annotation_store as store
from annot_pipeline import desktop
from scripts.create_demo import create_demo
from scripts.smoke_desktop import data_drive


def sharing_error(code=32):
    exc = PermissionError("file in use")
    exc.winerror = code
    return exc


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drive letters")
def test_windows_cross_drive_preserves_selected_clip_and_annotation(window, tmp_path):
    folder = tmp_path / "other-disk"
    frames = create_demo(folder / "测试 片段", 20)
    with data_drive(folder, Path(sys.executable)) as drive:
        clip = drive / frames.name
        assert clip.drive.lower() != Path(sys.executable).drive.lower()
        window.path_input.setText(clip.as_posix())
        window.load_selected_dir()
        assert window.frame_dir == clip
        assert all(image.parent == clip for image in window.frames)
        window.select_track("1")
        window.assign_label("standing")
        window.step_frame(3)
        assert window.mark_start()
        window.toggle_playback()
        for _ in range(100):
            QTest.qWait(20)
            if window.frame_index > 3:
                break
        window.pause_playback_for_edit()
        assert window.frame_index > 3
        assert window.mark_end()
        filename = frames.name + "__annotations.json"
        assert window.output_path == drive / filename
        assert store.read(folder / filename)["postures"][0]["start_frame"] == 4
        assert not (tmp_path / filename).exists()
        assert window.undo_annotation() and window.undo_annotation(redo=True)
        window.load_selected_dir()
        assert len(window.events) == 1 and not window.annotation_load_error
        window.annotation_scan_timer.stop()
        assert window.image_thread_pool.waitForDone(5000)


def test_inaccessible_drive_sibling_does_not_block_clip_discovery(tmp_path, monkeypatch):
    protected = tmp_path / "System Volume Information"
    protected.mkdir()
    clip = create_demo(tmp_path / "clip", 1)
    scan = desktop._images

    def guarded(directory):
        if directory == protected:
            raise PermissionError("Access denied")
        return scan(directory)

    monkeypatch.setattr(desktop, "_images", guarded)
    assert desktop.find_frame_dir(tmp_path) == clip
    with pytest.raises(PermissionError):
        desktop.find_frame_dir(protected)


def test_transient_seg_lock_and_annotation_lock_are_retried(window, monkeypatch):
    image = window.frames[8]
    original_open = Path.open
    original_replace = os.replace
    path = window.output_path
    blocked = []

    def open_once(file, *args, **kwargs):
        if file == image.with_suffix(".json") and not blocked:
            blocked.append(file)
            raise sharing_error()
        return original_open(file, *args, **kwargs)

    def replace_once(source, target):
        if target == path and path not in blocked:
            assert Path(source).parent == path.parent
            blocked.append(path)
            raise sharing_error(5)
        original_replace(source, target)

    monkeypatch.setattr(Path, "open", open_once)
    monkeypatch.setattr(os, "replace", replace_once)
    window.step_frame(8)
    assert window.frame_index == 8 and window.visible_tracks()
    window.assign_label("standing")
    assert window.mark_start() and window.mark_end()
    assert blocked == [image.with_suffix(".json"), path]
    assert store.read(path)["postures"][0]["start_frame"] == 9
    assert not list(path.parent.glob(".pigchrono-*"))


def test_retry_checks_for_another_writer_again(window, monkeypatch):
    window.assign_label("standing")
    assert window.mark_start() and window.mark_end()
    path = window.output_path
    original = store.read(path)
    changed = deepcopy(original)
    changed["postures"][0]["notes"] = "another editor"
    write = store.write

    def conflict(file, document):
        write(file, changed)
        raise sharing_error(33)

    monkeypatch.setattr(store, "write", conflict)
    with pytest.raises(ValueError, match="其他程序修改"):
        store.write_checked(path, original, original, True)
    assert store.read(path) == changed


def test_load_error_remains_visible_and_copyable_after_scan(window, app):
    path = window.output_path
    path.write_text("{", encoding="utf-8")
    window.load_selected_dir()
    window.set_status("已加载 10 帧")
    assert window.annotation_load_error and "载入失败" in window.error_latched
    assert window.copy_error_action.isVisible()
    window.copy_error_action.trigger()
    details = app.clipboard().text()
    assert str(path) in details and window.annotation_load_error in details
    with pytest.raises(ValueError, match="禁止覆盖"):
        window.autosave()
    assert path.read_text(encoding="utf-8") == "{"


def test_read_only_destination_recover_edit_and_restore_original(window, tmp_path, monkeypatch):
    window._ui_settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    window.assign_label("standing")
    assert window.mark_start() and window.mark_end()
    original = window.output_path
    before = original.read_bytes()
    write = store.write

    def read_only(file, document):
        if file == original:
            raise PermissionError("read-only media")
        write(file, document)

    monkeypatch.setattr(store, "write", read_only)
    window.inline_editor.notes.setPlainText("未写入移动盘的备注")
    assert not window.save_inline_edit()
    assert "更改标注保存目录" in window.status_label.text()
    dest = tmp_path / "另存 标注"
    dest.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(dest))
    window.choose_annotation_directory()
    target = dest / original.name
    assert window.output_path == target and window.restore_directory_action.isVisible()
    assert window.save_indicator.toolTip() == str(target)
    assert (
        not window.editor_dirty
        and store.read(target)["postures"][0]["notes"] == "未写入移动盘的备注"
    )
    assert window.undo_annotation() and window.undo_annotation(redo=True)
    window._ui_settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    window.load_selected_dir()
    assert window.output_path == target and window.events[0]["notes"] == "未写入移动盘的备注"
    assert original.read_bytes() == before
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    window.restore_annotation_directory()
    assert window.output_path == original and not window.events[0]["notes"]
    assert target.exists() and original.read_bytes() == before


def test_failed_end_can_change_dir_and_finish_without_losing_start(window, tmp_path, monkeypatch):
    original = window.output_path
    window.assign_label("standing")
    assert window.mark_start()
    window.step_frame(5)
    with monkeypatch.context() as context:

        def fail(*args):
            raise OSError("disk full")

        context.setattr(store, "write", fail)
        assert not window.mark_end()
        assert window.pending_start and not window.events
    dest = tmp_path / "destination"
    dest.mkdir()
    assert window.change_annotation_directory(dest)
    assert window.pending_start and window.mark_end()
    saved = store.read(dest / original.name)["postures"]
    assert len(saved) == 1 and (saved[0]["start_frame"], saved[0]["end_frame"]) == (1, 6)
    assert not original.exists()


def test_output_override_never_overwrites_another_clip_or_falls_back_silently(window, tmp_path):
    original = window.output_path
    dest = tmp_path / "annotations"
    dest.mkdir()
    target = dest / original.name
    store.write(target, window.annotation_document)
    saved = target.read_bytes()
    assert not window.change_annotation_directory(dest)
    assert window.output_path == original and target.read_bytes() == saved
    target.unlink()
    assert window.change_annotation_directory(dest)
    target.unlink()
    window.load_selected_dir()
    assert window.annotation_load_error and not original.exists()
    with pytest.raises(ValueError, match="禁止覆盖"):
        window.autosave()
    assert not target.exists() and not original.exists()


def test_very_long_clip_name_does_not_expand_temporary_filename(tmp_path):
    prefix = tmp_path / ("x" * 232)
    document, _ = store.load_clip(prefix, frame_count=2)
    path = store.paths(prefix)["annotations"]
    store.write_checked(path, document, document, False)
    assert store.read(path) == document
