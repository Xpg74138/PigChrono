import json
from copy import deepcopy

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox
from test_workbench import app as app
from test_workbench import window as window

from annot_pipeline import annotation_store as store
from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline import relation_visualization as visual
from annot_pipeline.timeline_model import build_subject_timeline
from annot_pipeline.workbench_theme import annotation_style


def definition(dimension="posture", **changes):
    return catalog.validate_definition(
        dict(
            key="kneeling",
            name_zh="跪姿",
            name_en="Kneeling",
            dimension=dimension,
            definition="前肢屈曲跪地，后躯仍由后肢支撑；不将全躯落地的腹卧计入。",
            target_class="none",
            **changes,
        )
    )


def custom_behavior(target="none"):
    return catalog.validate_definition(
        dict(
            key="grooming" if target == "none" else "sniffing",
            name_zh="梳理" if target == "none" else "嗅闻",
            name_en="Grooming" if target == "none" else "Sniffing",
            definition="可见重复的身体梳理动作。"
            if target == "none"
            else "主体鼻端朝向指定客体并出现持续嗅闻动作。",
            dimension="relation",
            target_class=target,
        )
    )


def candidate(entry, *, target=None, first=2, last=7, event_id="custom"):
    fields = dict(
        dimension=entry["dimension"],
        subject_id="pig:1",
        object_id=target,
        posture=entry["key"] if entry["dimension"] == "posture" else None,
        predicate=entry["key"] if entry["dimension"] == "relation" else None,
        state="present" if entry["dimension"] == "relation" else None,
        label_definition=entry,
    )
    return dict(
        legacy.candidate(
            {"behavior_type": ""},
            fields,
            first,
            last,
            fps=25,
            clip_id="clip",
            camera_id="default",
        ),
        event_id=event_id,
    )


def document(rows):
    return store.build(
        clip_id="clip",
        camera_id="default",
        fps=25,
        frame_count=10,
        frames_directory="clip",
        event_rows=rows,
        legacy_behaviors=[],
    )


@pytest.mark.parametrize("field", ["key", "name_zh", "name_en", "definition"])
def test_required_fields_reject_blank(field):
    entry = definition()
    entry[field] = "  "
    with pytest.raises(ValueError):
        catalog.validate_definition(entry)


@pytest.mark.parametrize(
    "field,value",
    [
        ("key", "standing"),
        ("key", "Bad Key"),
        ("name_zh", "Only English"),
        ("name_en", "中文"),
        ("definition", "x" * 4001),
        ("dimension", "other"),
        ("target_class", "feeder"),
        ("name_zh", "站立"),
        ("color", "#111111"),
    ],
)
def test_invalid_definitions_rejected(field, value):
    entry = definition()
    entry[field] = value
    with pytest.raises(ValueError):
        catalog.validate_definition(entry)


def test_keys_colors_and_catalog_validation_do_not_mutate_builtins(tmp_path):
    before = deepcopy((data.POSTURES, data.PREDICATES, data.LABELS, data.TARGET_CLASSES))
    entry = definition()
    assert catalog.english_key("Kneeling Down") == "kneeling_down"
    assert entry["color"] == catalog.category_color(entry["key"])
    path = tmp_path / "label_catalog.json"
    assert catalog.read_catalog(path) == []
    catalog.write_catalog(path, [entry], expected=[])
    assert catalog.read_catalog(path) == [entry]
    assert before == (data.POSTURES, data.PREDICATES, data.LABELS, data.TARGET_CLASSES)
    saved = path.read_bytes()
    with pytest.raises(ValueError, match="其他窗口"):
        catalog.write_catalog(path, [], expected=[])
    assert path.read_bytes() == saved
    with pytest.raises(ValueError, match="不同定义"):
        catalog.merge_definitions([entry], [dict(entry, definition="另一套判定标准")])
    with pytest.raises(ValueError, match="名称"):
        catalog.merge_definitions([entry], [dict(entry, key="another")])


@pytest.mark.parametrize("kind", ["posture", "none", "pig", "feeder", "drinker"])
def test_custom_labels_roundtrip_json_csv_graph_and_exclusivity(tmp_path, kind):
    entry = definition() if kind == "posture" else custom_behavior(kind)
    target = "pig:2" if kind == "pig" else "facility:X" if kind in {"feeder", "drinker"} else None
    row = candidate(entry, target=target)
    facilities = [{"instance_id": "X", "class": kind}]
    data.validate_event(row, {"1", "2"}, facilities, 0.36)
    assert data.annotation_complete(row) and not data.is_partial_annotation(row)
    doc = document([row])
    path = tmp_path / "annotations.json"
    store.write(path, doc)
    restored = store.events(store.read(path))[0]
    assert restored["label_definition"] == entry
    assert annotation_style(restored)["label"] == entry["name_zh"]
    assert annotation_style(restored)["color"] == entry["color"]
    csv = tmp_path / "custom.csv"
    data.write_events(csv, [restored], entry["dimension"])
    assert catalog.row_definition(data.load_events(csv, entry["dimension"])[0]) == entry
    prefix = tmp_path / "clip"
    data.write_events(store.paths(prefix)[entry["dimension"]], [restored], entry["dimension"])
    migrated, unified = store.load_clip(prefix, frame_count=10, frames_directory="clip")
    assert not unified and store.events(migrated)[0]["label_definition"] == entry
    store.write_merged_csv(csv, [restored], [])
    assert json.loads(store.read_csv(csv)[0]["label_definition"]) == entry
    builtin = dict(
        row,
        event_id="builtin",
        **(
            dict(posture="standing")
            if kind == "posture"
            else dict(predicate="attacking", object_id="pig:2")
        ),
    )
    builtin.pop("label_definition")
    assert data.overlap_conflict(row, [builtin])
    objects = [dict(instance_id="pig:1", label="pig"), dict(instance_id="pig:2", label="pig")]
    if kind in {"feeder", "drinker"}:
        objects.append(dict(instance_id=target, label=kind))
    snapshot = visual.annotations_at_frame([restored], objects, 3, 25)
    assert not snapshot["unresolved"]
    group = "postures" if kind == "posture" else "activities" if kind == "none" else "relations"
    assert snapshot[group] == [restored]
    graph = data.frame_graph(3, 25, tmp_path / "image.jpg", "clip", "default", objects, [row])
    group = "postures" if kind == "posture" else "activities" if kind == "none" else "relations"
    assert graph[group][0]["label_definition"] == entry
    if kind == "none":
        assert not graph["relations"] and "object_id" not in graph["activities"][0]
        timeline = build_subject_timeline([restored], "1", 25, 10)
        assert "目标：无需客体" in timeline["groups"]["relation"][0]["tooltip"]


def test_no_target_behavior_rejects_fabricated_target_and_invalid_metadata():
    entry = custom_behavior()
    row = candidate(entry)
    with pytest.raises(ValueError):
        data.validate_event(dict(row, object_id="pig:2"), {"1", "2"}, [], 0.36)
    with pytest.raises(ValueError):
        document([dict(row, predicate="another")])
    with pytest.raises(ValueError):
        document([dict(row, label_definition=None)])
    changed = dict(row, event_id="other", label_definition=dict(entry, definition="不同定义"))
    with pytest.raises(ValueError, match="不同定义"):
        document([row, changed])


def test_management_dialog_requires_all_fields_and_keeps_current_draft(window, app):
    window.assign_label("drinking_from")
    editor = window.inline_editor
    editor.target.setCurrentIndex(editor.target.findData("facility:D1"))
    editor.end_frame.setValue(6)
    editor.notes.setPlainText("待保存的区间备注")
    fields, bounds = editor.fields(), editor.bounds()
    dialog = window.open_label_manager("posture")
    assert dialog.isVisible() and window.label_manager_button.isVisible()
    assert not dialog.add_label()
    assert not window.label_catalog_path().exists()
    entry = definition()
    dialog.name_zh.setText(entry["name_zh"])
    dialog.name_en.setText(entry["name_en"])
    assert dialog.key.text() == entry["key"]
    assert not dialog.add_label()
    dialog.definition.setPlainText(entry["definition"])
    assert dialog.add_label()
    assert catalog.read_catalog(window.label_catalog_path()) == [entry]
    assert editor.fields() == fields and editor.bounds() == bounds
    assert editor.notes.toPlainText() == "待保存的区间备注"
    assert window.editor_dirty
    assert not window.paths()["annotations"].exists()
    window.reset_inline_edit()
    window.inline_editor.mode_switch.buttons["posture"].click()
    assert editor.label.findData(entry["key"]) >= 0
    assert not window.paths()["annotations"].exists()
    dialog.close()


def test_custom_posture_interval_save_reload_undo_and_portable_definitions(window, app):
    entry = definition()
    window.add_custom_label(entry)
    window.inline_editor.label.setCurrentIndex(window.inline_editor.label.findData(entry["key"]))
    assert window.inline_editor.fields()["label_definition"] == entry
    window.step_frame(1)
    assert window.mark_start()
    assert not window.paths()["annotations"].exists()
    window.step_frame(5)
    app.processEvents()
    assert window.mark_end()
    saved = store.read(window.paths()["annotations"])
    row = saved["postures"][0]
    assert (row["posture"], row["start_frame"], row["end_frame"]) == (entry["key"], 2, 7)
    assert row["label_definition"] == entry
    window.canvas.repaint()
    app.processEvents()
    assert window.canvas.posture_badges[0]["color"] == entry["color"]
    assert window.undo_annotation()
    assert not window.events
    assert window.undo_annotation(redo=True)
    assert window.events[0]["posture"] == entry["key"]
    # A copied annotation JSON is self-contained, without its project catalog.
    window.label_catalog_path().unlink()
    window.custom_label_definitions = []
    window.load_events()
    assert window.label_spec(entry["key"]) == entry
    assert not window.label_catalog_path().exists()
    window.refresh_after_command()
    assert window.inline_editor.label.currentData() == entry["key"]
    assert entry["name_zh"] in window.inline_editor.mode_summary.text()
    window.assign_label("standing")
    assert window.events[0]["posture"] == "standing"
    assert not window.events[0].get("label_definition")


@pytest.mark.parametrize("target", ["none", "pig", "drinker"])
def test_custom_behavior_interval_ui_visualization_and_target_modes(window, app, target):
    entry = custom_behavior(target)
    window.add_custom_label(entry)
    window.assign_label(entry["key"])
    editor = window.inline_editor
    if target != "none":
        identity = "pig:2" if target == "pig" else "facility:D1"
        assert editor.target.isEnabled() and editor.target.isVisible()
        editor.target.setCurrentIndex(editor.target.findData(identity))
    else:
        assert not editor.target.isVisible() and not window.target_picking
        editor.notes.setPlainText("个体行为无需目标")
        assert not window.target_picking
    assert window.mark_start()
    window.step_frame(5)
    assert window.mark_end()
    assert len(window.events) == 1 and not window.partial_events
    row = window.events[0]
    assert row["label_definition"] == entry and row["state"] == "present"
    snapshot = window.current_visualization()
    window.canvas.repaint()
    app.processEvents()
    if target == "none":
        assert not snapshot["relations"] and snapshot["activities"] == [row]
        assert not window.relation_hit_regions
        assert window.canvas.posture_badges[0]["key"] == entry["key"]
    else:
        assert snapshot["relations"] == [row]
        assert visual.edge_style(row)[0].name() == entry["color"]
        assert window.relation_hit_regions
    assert not window.visualization_image().isNull()
    item = window.visual_relation_tree.topLevelItem(0)
    assert item.text(1) == entry["name_zh"]
    assert item.text(2) == (
        "无需客体" if target == "none" else "猪 2" if target == "pig" else "饮水器 D1"
    )
    # Returning to built-in behavior restores the target selector.
    window.assign_label("drinking_from")
    assert editor.target.isEnabled() and editor.target.isVisible()


def test_partial_custom_behavior_can_be_completed_and_deleted(window, app, monkeypatch):
    entry = custom_behavior("pig")
    window.add_custom_label(entry)
    window.assign_label(entry["key"])
    assert window.mark_start()
    window.step_frame(4)
    assert window.mark_end()
    assert len(window.partial_events) == 1 and not window.events
    editor = window.inline_editor
    assert editor.fields()["label_definition"] == entry
    editor.target.setCurrentIndex(editor.target.findData("pig:2"))
    assert window.save_inline_edit()
    assert not window.partial_events and len(window.events) == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)
    assert window.delete_selected_event()
    assert not window.events and not window.partial_events


def test_bad_catalog_is_read_only_and_management_shortcut_is_available(window, app):
    path = window.label_catalog_path()
    path.write_text("{broken", encoding="utf-8")
    QTest.keyClick(window.canvas, Qt.Key_L, Qt.ControlModifier)
    app.processEvents()
    dialog = window._label_manager
    assert dialog.isVisible() and not dialog.add_button.isEnabled()
    assert "读取失败" in dialog.error.text()
    assert path.read_text() == "{broken"
    dialog.close()
