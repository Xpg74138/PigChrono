import json
import threading

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline import annotation_store as store
from annot_pipeline import desktop, label_catalog
from annot_pipeline.facilities_ui import FacilityEditor


@pytest.mark.parametrize("focus", ["label", "subject", "target", "state", "scope", "start_frame"])
def test_range_shortcuts_from_inspector_and_delete(window, app, monkeypatch, focus):
    assert window.switch_annotation_dimension("relation")
    editor = window.inline_editor
    editor.label.setCurrentIndex(editor.label.findData("drinking_from"))
    assert editor.state.currentData() == "present"
    editor.target.setCurrentIndex(editor.target.findData("facility:D1"))
    control = getattr(editor, focus)
    control.setFocus()
    QTest.keyClick(control, Qt.Key_BracketLeft)
    assert window.pending_start
    window.step_frame(3)
    window.playback_speed_combo.setFocus()
    QTest.keyClick(window.playback_speed_combo, Qt.Key_BracketRight)
    assert window.events[0]["state"] == "present" and not window.partial_events
    assert window.inline_editor.bounds() == (1, 4)
    assert not window.event_tree.topLevelItem(0).isHidden()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    editor.label.setFocus()
    QTest.keyClick(editor.label, Qt.Key_Delete)
    assert not window.events
    assert window.undo_annotation()
    assert window.inline_editor.bounds() == (1, 4)


def test_text_edit_keeps_plain_keys_and_ctrl_bracket_starts(window):
    window.assign_label("standing")
    notes = window.inline_editor.notes
    notes.setFocus()
    QTest.keyClicks(notes, "[]")
    QTest.keyClick(notes, Qt.Key_Home)
    QTest.keyClick(notes, Qt.Key_Delete)
    assert notes.toPlainText() == "]" and not window.pending_start
    QTest.keyClick(notes, Qt.Key_BracketLeft, Qt.ControlModifier)
    assert window.pending_start
    window.clear_pending()


@pytest.mark.parametrize("missing", ["subject", "label", "state"])
def test_unfilled_interval_does_not_create_hidden_rows(window, missing):
    window.assign_label("sleeping")
    editor = window.inline_editor
    getattr(editor, missing).setCurrentIndex(0)
    assert not window.start_button.isEnabled()
    window.start_button.click()
    window.end_button.click()
    QTest.keyClick(window.canvas, Qt.Key_BracketLeft)
    QTest.keyClick(window.canvas, Qt.Key_BracketRight)
    assert not window.pending_start and not window.accept_edit()
    assert not window.events and not window.partial_events
    assert not window.paths()["annotations"].exists()


def test_legacy_empty_state_is_preserved_and_empty_relabel_is_rejected(window):
    window.assign_label("sleeping")
    assert window.mark_start() and window.mark_end()
    path = window.paths()["annotations"]
    before = path.read_bytes()
    window.inline_editor.label.setCurrentIndex(0)
    assert not window.mark_start()
    assert not window.save_inline_edit()
    assert path.read_bytes() == before
    window.reset_inline_edit()
    saved = store.read(path)
    saved["relations"][0].update(state=None, completion_status="needs_completion")
    store.write(path, saved)
    window.load_selected_dir()
    window.select_track("1")
    assert window.inline_editor.state.currentData() is None
    assert not window.mark_start()
    assert store.read(path) == saved


def fill(dialog, zh, en, definition):
    dialog.name_zh.setText(zh)
    dialog.name_en.setText(en)
    dialog.definition.setPlainText(definition)
    assert dialog.add_label(), dialog.error.text()


def test_edit_retire_and_reopen_label_preserves_snapshots(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    dialog = window.open_label_manager()
    dialog.listing.setCurrentRow(0)
    assert not dialog.delete_button.isEnabled()
    dialog.new_button.click()
    fill(dialog, "跪姿", "Kneeling", "前肢弯曲")
    dialog.close()
    window.assign_label("kneeling")
    assert window.mark_start() and window.mark_end()
    original = window.paths()["annotations"].read_bytes()
    dialog = window.open_label_manager()
    dialog.listing.setCurrentRow(dialog.listing.count() - 1)
    assert dialog.key.isReadOnly()
    fill(dialog, "前跪", "Front kneeling", "前肢跪地")
    assert dialog.key.text() == "kneeling"
    assert window.paths()["annotations"].read_bytes() == original
    dialog.close()
    window.step_frame(1)
    window.assign_label("kneeling")
    assert window.mark_start() and window.mark_end()
    dialog = window.open_label_manager()
    dialog.listing.setCurrentRow(dialog.listing.count() - 1)
    assert dialog.delete_entry()
    dialog.close()
    window.load_selected_dir()
    window.select_track("1")
    assert window.label_spec("kneeling") is None
    assert window.inline_editor.fields()["label_definition"]["name_zh"] == "跪姿"
    window.step_frame(1)
    assert window.inline_editor.fields()["label_definition"]["name_zh"] == "前跪"
    window.step_frame(1)
    assert window.inline_editor.label.findData("kneeling") < 0
    assert len(store.read(window.paths()["annotations"])["postures"]) == 2


def test_target_type_to_seg_to_behavior_and_export(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    dialog = window.open_label_manager("relation")
    dialog.kind.setCurrentIndex(1)
    fill(dialog, "玩具", "Toy", "猪可接触的玩具")
    fill(dialog, "吊球", "Ball", "悬挂的玩具球")
    dialog.search.setText("ball")
    assert not dialog.listing.currentItem().isHidden()
    assert dialog.listing.item(0).isHidden()
    dialog.kind.setCurrentIndex(0)
    dialog.target.setCurrentIndex(dialog.target.findData("toy"))
    assert dialog.target.currentText() == "吊球"
    fill(dialog, "拱球", "Pushing", "鼻端推动吊球")
    dialog.kind.setCurrentIndex(1)
    dialog.listing.setCurrentRow(dialog.listing.count() - 1)
    assert not dialog.delete_entry() and "引用" in dialog.error.text()
    dialog.close()

    def add_ball(editor):
        editor.new_item()
        editor.class_combo.setCurrentIndex(editor.class_combo.findData("toy"))
        editor.id_input.setText("T1")
        editor.set_polygon([[10, 10], [10, 50], [50, 50]])
        editor.confirm_and_accept()
        return editor.result()

    monkeypatch.setattr(FacilityEditor, "exec", add_ball)
    window.edit_facilities()
    window.load_selected_dir()
    window.select_track("1")
    window.assign_label("pushing")
    target = window.inline_editor.target
    assert target.count() == 2 and target.itemText(1) == "吊球 T1"
    target.setCurrentIndex(1)
    assert window.mark_start()
    window.step_frame(4)
    assert window.mark_end()
    row = window.events[0]
    assert row["object_class"] == "toy" and row["object_id"] == "facility:T1"
    assert window.current_visualization()["relations"] == [row]
    objects, _, _ = window.objects_at_frame(10)
    assert any(o["label"] == "toy" and o["instance_id"] == "facility:T1" for o in objects)
    dialog = window.open_label_manager("relation")
    dialog.listing.setCurrentRow(dialog.listing.count() - 1)
    assert dialog.delete_entry()
    dialog.kind.setCurrentIndex(1)
    dialog.listing.setCurrentRow(dialog.listing.count() - 1)
    assert not dialog.delete_entry() and "设施" in dialog.error.text()
    dialog.new_button.click()
    fill(dialog, "墙面", "Wall", "猪栏侧壁")
    assert dialog.delete_entry()
    assert [
        t["key"] for t in label_catalog.read_library(window.label_catalog_path())["target_types"]
    ] == ["toy"]
    dialog.close()


def test_remove_last_facility_draft_then_sync_preserves_pigs(window, monkeypatch):
    original = [desktop.read_json(i.with_suffix(".json")) for i in window.frames]
    window.propagate_facilities()
    window.assign_label("sleeping")
    assert window.mark_start() and window.mark_end()

    def remove_all(editor):
        while editor.items:
            editor.list.setCurrentRow(0)
            editor.delete_button.click()
        editor.accept()
        return editor.result()

    monkeypatch.setattr(FacilityEditor, "exec", remove_all)
    window.edit_facilities()
    assert not window.facilities and window.removed_facilities
    assert len(desktop.read_json(window.frames[0].with_suffix(".json"))["shapes"]) == 4
    window.load_selected_dir()
    assert all(obj["label"] == "pig" for obj in window.current_visualization()["objects"])

    def sync_empty(editor):
        assert not editor.items
        editor.confirm_and_accept()
        assert editor.result() == QDialog.Accepted and editor.expand_requested
        return editor.result()

    monkeypatch.setattr(FacilityEditor, "exec", sync_empty)
    window.edit_facilities()
    assert not window.removed_facilities and not window.facilities
    assert [desktop.read_json(i.with_suffix(".json")) for i in window.frames] == original
    assert window.events[0]["predicate"] == "sleeping"


def test_removing_referenced_facility_does_not_write(window, monkeypatch):
    window.assign_label("drinking_from")
    window.inline_editor.target.setCurrentIndex(1)
    assert window.mark_start() and window.mark_end()
    original = window.facility_path().read_bytes()
    messages = []

    def remove(editor):
        editor.list.setCurrentRow(0)
        editor.delete_item()
        editor.confirm_and_accept()
        return editor.result()

    monkeypatch.setattr(FacilityEditor, "exec", remove)
    monkeypatch.setattr(QMessageBox, "warning", lambda _, title, msg: messages.append(msg))
    window.edit_facilities()
    assert messages and "D1" in messages[0]
    assert window.facility_path().read_bytes() == original


def test_slow_seek_and_save_process_gui_timers_and_keep_files_together(window, app, monkeypatch):
    main_thread = threading.get_ident()
    ticks = []
    read = desktop.read_frame_annotation
    write = store.write
    parent = window.frame_dir.parent
    assert window.image_thread_pool.waitForDone(5000)
    app.processEvents()
    # The background scan may have read frame 8 before the fixture stopped it.
    window.frame_annotations.pop(8, None)

    def wait_for_gui(operation):
        assert threading.get_ident() != main_thread
        processed = threading.Event()

        def tick():
            ticks.append((operation, threading.get_ident()))
            processed.set()

        # Only let the worker finish after the UI has serviced its event loop.
        # The timeout is a deadlock guard, not a timing assertion.
        QTimer.singleShot(0, window, tick)
        assert processed.wait(timeout=5), f"GUI did not process events during {operation}"

    def slow_read(image, number, pig_labels):
        assert threading.get_ident() != main_thread
        if number == 8:  # Other frames can be prefetched in parallel.
            wait_for_gui("seek")
        return read(image, number, pig_labels)

    def slow_write(path, document):
        assert path.parent == parent
        wait_for_gui("save")
        write(path, document)

    monkeypatch.setattr(desktop, "read_frame_annotation", slow_read)
    monkeypatch.setattr(store, "write", slow_write)
    window.step_frame(7)
    assert window.frame_index == 7
    assert ticks == [("seek", main_thread)]
    window.current_visualization()
    window.assign_label("standing")
    assert window.mark_start()
    assert window.mark_end()
    assert ticks == [("seek", main_thread), ("save", main_thread)]
    assert (
        json.loads(window.paths()["annotations"].read_text(encoding="utf-8"))["postures"][0][
            "start_frame"
        ]
        == 8
    )


def test_prefetched_frames_reuse_seg_on_gui_thread(window, app, monkeypatch):
    window.image_thread_pool.waitForDone(5000)
    app.processEvents()
    main_thread = threading.get_ident()
    original = desktop.read_json
    calls = []

    def checked(path):
        calls.append((path, threading.get_ident()))
        return original(path)

    monkeypatch.setattr(desktop, "read_json", checked)
    window.toggle_playback()
    window.image_thread_pool.waitForDone(5000)
    app.processEvents()
    window.current_visualization()
    window.current_visualization()
    assert calls and all(tid != main_thread for _, tid in calls)
    assert len(calls) == len(set(path for path, _ in calls))


def test_unreadable_seek_leaves_displayed_frame_unchanged(window, monkeypatch):
    def fail(*_):
        raise OSError("disk disconnected")

    monkeypatch.setattr(desktop, "read_qimage", fail)
    window.step_frame(8)
    assert window.frame_index == 0
    assert "disk disconnected" in window.status_label.text()
