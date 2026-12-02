import json
from copy import deepcopy

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox
from test_manual_ui import manual as manual
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline import annotation_store as store
from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline import relation_visualization as visual
from annot_pipeline.timeline_model import build_subject_timeline
from annot_pipeline.workbench_theme import CATEGORY_COLORS


def sleeping_row():
    return legacy.candidate(
        {"behavior_type": ""},
        dict(dimension="relation", subject_id="pig:1", predicate="sleeping", state="present"),
        2,
        7,
        fps=25,
        clip_id="clip",
        camera_id="default",
    )


def sleeping_document(row):
    return store.build(
        clip_id="clip",
        camera_id="default",
        fps=25,
        frame_count=10,
        frames_directory="clip",
        event_rows=[row],
        legacy_behaviors=[],
    )


def test_sleeping_has_bilingual_definition_and_no_target():
    spec = next(item for item in catalog.builtin_definitions() if item["key"] == "sleeping")
    assert spec["name_zh"] == "睡觉" and spec["name_en"] == "Sleeping"
    assert spec["target_class"] == "none" and spec["dimension"] == "relation"
    assert "短暂静止不能" in spec["definition"]
    assert "sleeping" in dict(data.BEHAVIORS) and "sleeping" in data.LABELS
    assert "sleeping" not in data.TARGET_CLASSES


def test_sleeping_native_json_csv_and_activity_graph_roundtrip(tmp_path):
    row = sleeping_row()
    assert data.annotation_complete(row) and not data.is_partial_annotation(row)
    data.validate_event(row, {"1"}, [], 0.36)
    path = tmp_path / "annotations.json"
    store.write(path, sleeping_document(row))
    saved = store.read(path)["relations"][0]
    assert saved["predicate"] == "sleeping" and saved["object_class"] == "none"
    assert not saved.get("object_id") and not saved.get("label_definition")
    objects = [dict(instance_id="pig:1", label="pig")]
    snapshot = visual.annotations_at_frame([row], objects, 3, 25)
    assert snapshot["activities"] == [row]
    assert not snapshot["relations"] and not snapshot["unresolved"]
    graph = data.frame_graph(3, 25, tmp_path / "frame.jpg", "clip", "default", objects, [row])
    assert graph["activities"][0]["predicate"] == "sleeping"
    assert "object_id" not in graph["activities"][0] and not graph["relations"]
    prefix = tmp_path / "clip"
    data.write_events(store.paths(prefix)["relation"], [row], "relation")
    loaded, unified = store.load_clip(prefix, frame_count=10)
    assert not unified and loaded["relations"][0]["predicate"] == "sleeping"


@pytest.mark.parametrize("change", [dict(object_id="pig:2"), dict(object_class="pig")])
def test_sleeping_rejects_invented_target(change):
    row = dict(sleeping_row(), **change)
    with pytest.raises(ValueError):
        data.validate_event(row, {"1", "2"}, [], 0.36)
    with pytest.raises(ValueError):
        sleeping_document(row)


def test_sleeping_remains_exclusive_with_other_behaviors_not_posture():
    sleep = sleeping_row()
    drink = dict(sleep, event_id="drink", predicate="drinking_from", object_id="facility:D1")
    posture = dict(sleep, event_id="posture", dimension="posture", posture="sternal_lying")
    assert data.overlap_conflict(sleep, [drink])
    assert not data.overlap_conflict(sleep, [posture])
    timeline = build_subject_timeline([sleep, posture], "1", 25, 10)
    assert timeline["groups"]["relation"][0]["key"] == "sleeping"
    assert "目标：无需客体" in timeline["groups"]["relation"][0]["tooltip"]
    assert not timeline["conflicts"]["relation"]
    uncertain = dict(sleep, state="unknown")
    timeline = build_subject_timeline([uncertain], "1", 25, 10)
    assert not timeline["groups"]["relation"] and timeline["judgments"]


def test_sleeping_shortcut_saves_interval_displays_and_supports_history(window, app, monkeypatch):
    original_frames = {p: p.read_bytes() for p in window.frame_dir.iterdir()}
    window.assign_label("sternal_lying")
    assert window.mark_start()
    window.step_frame(9)
    assert window.mark_end()
    window.seek_seconds(1 / window.fps())
    QTest.keyClick(window.canvas, Qt.Key_9)
    assert window.annotation_dimension == "relation"
    assert window.inline_editor.label.currentData() == "sleeping"
    assert "睡觉" in window.inline_editor.mode_summary.text()
    assert window.key_commands["9"][0] == data.LABELS["sleeping"]
    assert window.key_commands["8"][0] == data.LABELS["unknown"]
    assert not window.target_picking and not window.inline_editor.target.isVisible()
    window.inline_editor.notes.setPlainText("根据连续帧人工核查")
    assert not window.target_picking
    assert window.mark_start()
    window.step_frame(5)
    assert window.mark_end()
    saved = store.read(window.paths()["annotations"])
    assert len(saved["postures"]) == len(saved["relations"]) == 1
    assert saved["relations"][0]["start_frame"] == 2
    assert saved["relations"][0]["end_frame"] == 7
    assert not window.partial_events
    window.canvas.repaint()
    app.processEvents()
    badge = next(b for b in window.canvas.posture_badges if b["key"] == "sleeping")
    assert badge["color"] == CATEGORY_COLORS["sleeping"]
    assert not window.relation_hit_regions
    item = window.visual_relation_tree.topLevelItem(0)
    assert item.text(1) == "睡觉" and item.text(2) == "无需客体"
    assert item.foreground(0).color().name() == CATEGORY_COLORS["sleeping"]
    assert not window.visualization_image().isNull()
    assert window.undo_annotation() and len(window.events) == 1
    assert window.undo_annotation(redo=True) and len(window.events) == 2
    window.load_events()
    window.refresh_after_command()
    sleep = next(row for row in window.events if row.get("predicate") == "sleeping")
    assert window.activate_event(sleep["event_id"])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.Yes)
    assert window.delete_selected_event()
    assert all(r["dimension"] == "posture" for r in window.events)
    assert original_frames == {p: p.read_bytes() for p in window.frame_dir.iterdir()}
    assert not window.label_catalog_path().exists()


def test_switch_sleeping_and_drinking_restores_target_selection(window):
    window.assign_label("sleeping")
    assert not window.inline_editor.target.isVisible()
    window.assign_label("drinking_from")
    assert window.inline_editor.target.isVisible() and window.target_picking
    window.inline_editor.target.setCurrentIndex(window.inline_editor.target.findData("facility:D1"))
    window.assign_label("sleeping")
    assert not window.inline_editor.fields()["object_id"] and not window.target_picking


def test_rounded_timeline_frame_boundaries_are_stable_after_palette_layout_change(window):
    timeline = window.timeline
    for frame in range(1, len(window.frames) + 1):
        assert timeline.frame_at(round(timeline.frame_x(frame))) == frame


def test_existing_custom_sleeping_definition_is_preserved_but_new_duplicate_is_rejected(tmp_path):
    previous = catalog.validate_definition(
        dict(
            key="sleeping",
            name_zh="睡觉",
            name_en="Sleeping",
            dimension="relation",
            target_class="none",
            definition="此前人工约定的睡觉判定标准。",
            color="#ffeb75",
        )
    )
    path = tmp_path / "label_catalog.json"
    data.atomic_json(path, dict(schema_version=catalog.SCHEMA, labels=[previous]))
    before = path.read_bytes()
    assert catalog.read_catalog(path) == [previous]
    row = dict(sleeping_row(), label_definition=deepcopy(previous))
    assert sleeping_document(row)["relations"][0]["label_definition"] == previous
    assert path.read_bytes() == before
    with pytest.raises(ValueError, match="内置"):
        catalog.validate_new_definition(previous)


def test_manual_form_supports_sleeping_without_a_target(manual):
    manual.dimension_combo.setCurrentIndex(manual.dimension_combo.findData("relation"))
    manual.set_behavior("sleeping")
    manual.refresh_targets()
    row = manual.event_from_form()
    assert row["predicate"] == "sleeping" and row["object_class"] == "none"
    assert not row["object_id"] and not manual.target_combo.isEnabled()
    assert manual.mark_start() is None
    manual.seek_seconds(3 / manual.fps())
    manual.mark_end()
    saved = json.loads(manual.paths()["annotations"].read_text())
    assert saved["relations"][0]["predicate"] == "sleeping"
    saved_row = next(r for r in manual.events if r.get("predicate") == "sleeping")
    assert saved_row["object_class"] == "none" and not saved_row["object_id"]
