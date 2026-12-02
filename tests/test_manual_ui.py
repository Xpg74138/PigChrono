import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QMessageBox, QPushButton

from annot_pipeline import annotation_store as store
from annot_pipeline import annotations as data
from annot_pipeline import desktop
from annot_pipeline.manual_ui import ManualRelationAnnotatorWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def manual(tmp_path, app, monkeypatch):
    facilities = tmp_path / "facilities.json"
    templates = [
        {
            "instance_id": name,
            "class": category,
            "confirmed": True,
            "image_width": 100,
            "image_height": 100,
            "polygon": [[x, 30], [x + 12, 30], [x + 12, 45], [x, 45]],
        }
        for name, category, x in (("D1", "drinker", 40), ("F1", "feeder", 70))
    ]
    data.atomic_json(facilities, {"cameras": {"default": {"facilities": templates}}})
    config = tmp_path / "manual.json"
    data.atomic_json(
        config,
        {
            "workspace_dir": str(tmp_path),
            "facilities_file": str(facilities),
            # Intentionally unusable model configuration must never be inspected.
            "relation_assist": {"provider": "invalid", "base_url": None, "model": None},
        },
    )
    frames = tmp_path / "clip"
    frames.mkdir()
    for index in range(5):
        image = frames / f"frame_{index:05d}.jpg"
        Image.new("RGB", (100, 100), "white").save(image)
        data.atomic_json(
            image.with_suffix(".json"),
            {
                "imageWidth": 100,
                "imageHeight": 100,
                "shapes": [
                    {
                        "label": "pig",
                        "group_id": instance,
                        "shape_type": "polygon",
                        "points": [[x, 10], [x + 30, 10], [x + 30, 60], [x, 60]],
                    }
                    for instance, x in ((1, 10), (2, 45))
                ],
            },
        )
    # Existing AI sidecars are deliberately unreadable. Manual review must neither
    # load nor rewrite them; all reusable labels live in the event CSV files.
    sidecars = [
        tmp_path / ("clip" + suffix)
        for suffix in (
            "__lm_suggestions.json",
            "__vlm_feedback.json",
            "__vlm_batch.json",
            "__prompt_optimization.json",
        )
    ]
    for path in sidecars:
        path.write_text("preserve-existing-AI-state", encoding="utf-8")
    original_read = desktop.read_json

    def guarded_read(path):
        assert Path(path) not in sidecars, "Manual mode read an AI sidecar"
        return original_read(path)

    monkeypatch.setattr(desktop, "read_json", guarded_read)
    window = ManualRelationAnnotatorWindow(str(config), str(frames))
    window.annotation_scan_timer.stop()
    window.show()
    app.processEvents()
    window.select_track("1")
    yield window
    window.image_thread_pool.waitForDone(5000)
    window.close()
    app.processEvents()
    assert all(
        path.read_text(encoding="utf-8") == "preserve-existing-AI-state" for path in sidecars
    )


def test_manual_window_constructs_only_workflow_tabs_without_hidden_ai_controls(manual):
    assert manual.paths() == store.paths(manual.frame_dir.parent / manual.current_clip_id())
    assert [manual.tabs.tabText(i) for i in range(manual.tabs.count())] == [
        "标注",
        "关系图",
        "设施 / 导出",
    ]
    assert manual.tabs.currentIndex() == 0
    for name in (
        "assist_pool",
        "assist_page",
        "provider_combo",
        "api_key_input",
        "prompt_state",
        "feedback_input",
        "optimize_button",
    ):
        assert not hasattr(manual, name)
    labels = " ".join(w.text() for w in manual.findChildren(QLabel) if w.isVisible())
    buttons = " ".join(w.text() for w in manual.findChildren(QPushButton))
    assert all(word not in labels + buttons for word in ("VLM", "Ollama", "DeepSeek", "提示词"))
    assert manual.confirmed_only_export.isChecked()
    assert all(row.polygons for row in manual.visible_tracks())


def test_loaded_annotation_lists_are_detached_from_saved_document(manual):
    manual.save_current_frame()
    document = deepcopy(manual.annotation_document)
    document["legacy_behaviors"] = [
        {"track_id": "2", "behavior_type": "lying", "start_sec": "0.04", "end_sec": "0.08"}
    ]
    document["manual_corrections"] = [{"notes": "original"}]
    before = deepcopy(document)

    manual.apply_annotation_document(document)
    assert manual.events and not manual.partial_events
    manual.events[0]["notes"] = "edited event"
    manual.legacy_events[0]["notes"] = "edited legacy"
    manual.correction_log[0]["notes"] = "edited correction"

    assert manual.annotation_document == document == before


@pytest.mark.parametrize("error_type", [OSError, ValueError, RuntimeError])
def test_annotation_transaction_restores_all_staged_lists_on_failure(
    manual, monkeypatch, error_type
):
    manual.save_current_frame()
    previous = manual.events, manual.partial_events, manual.legacy_events, manual.correction_log
    document = deepcopy(manual.annotation_document)
    path = manual.paths()["annotations"]
    original_bytes = path.read_bytes()
    events = [dict(manual.events[0], notes="staged event")]
    partial = [{"notes": "staged partial"}]
    old = [{"notes": "staged legacy"}]
    corrections = [{"notes": "staged correction"}]

    def fail_save(rows):
        assert rows is events and manual.events is previous[0]
        assert manual.partial_events is partial and manual.legacy_events is old
        assert manual.correction_log is corrections
        raise error_type("save failed")

    with monkeypatch.context() as patch:
        patch.setattr(manual, "write_all_events", fail_save)
        with pytest.raises(error_type, match="save failed"):
            manual.commit_annotation_state(
                events, partial_events=partial, legacy_events=old, corrections=corrections
            )

    current = manual.events, manual.partial_events, manual.legacy_events, manual.correction_log
    assert all(actual is original for actual, original in zip(current, previous, strict=True))
    assert manual.annotation_document == document and path.read_bytes() == original_bytes


def test_annotation_transaction_publishes_events_only_after_successful_save(manual, monkeypatch):
    manual.save_current_frame()
    previous_events = manual.events
    events = [dict(manual.events[0], notes="saved change")]
    corrections = [{"notes": "saved correction"}]
    write_all_events = manual.write_all_events

    def save(rows):
        assert manual.events is previous_events
        write_all_events(rows)

    with monkeypatch.context() as patch:
        patch.setattr(manual, "write_all_events", save)
        manual.commit_annotation_state(
            events, partial_events=[], legacy_events=[], corrections=corrections
        )

    assert manual.events is events and manual.correction_log is corrections
    document = store.read(manual.paths()["annotations"])
    assert document["postures"][0]["notes"] == "saved change"
    assert document["manual_corrections"] == corrections


@pytest.mark.parametrize(
    "predicate,target",
    [("drinking_from", "facility:D1"), ("feeding_from", "facility:F1"), ("attacking", "pig:2")],
)
def test_save_independent_posture_and_directed_relation_and_reload(manual, predicate, target):
    source_files = {p: p.read_bytes() for p in manual.frame_dir.iterdir()}
    manual.set_behavior("standing")
    manual.save_current_frame()
    manual.dimension_combo.setCurrentIndex(1)
    manual.set_behavior(predicate)
    assert manual.target_combo.currentData() == target
    manual.save_current_frame()
    assert len(manual.events) == 2
    relation = next(r for r in manual.events if r["dimension"] == "relation")
    assert relation["subject_id"] == "pig:1" and relation["object_id"] == target
    assert all(r["source"] == "manual" and r["review_status"] == "confirmed" for r in manual.events)
    assert not any(r["model"] or r["request_id"] for r in manual.events)
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    assert len(manual.events) == 2
    assert all(p.read_bytes() == content for p, content in source_files.items())


@pytest.mark.parametrize("state", ["present", "absent", "unknown"])
def test_manual_relation_preserves_three_distinct_states(manual, state):
    manual.dimension_combo.setCurrentIndex(1)
    manual.set_behavior("drinking_from")
    manual.state_combo.setCurrentIndex(manual.state_combo.findData(state))
    manual.save_current_frame()
    assert manual.events[0]["state"] == state
    assert manual.events[0]["review_status"] == "confirmed"


def interval(manual, posture="standing"):
    manual.set_behavior(posture)
    manual.mark_start()
    manual.seek_seconds(4 / manual.fps())
    manual.mark_end()
    return manual.events[0]


def test_manual_interval_edit_keeps_adjacent_frames_and_uses_own_correction_log(manual):
    original = interval(manual)
    assert original["start_frame"] == "1" and original["end_frame"] == "5"
    manual.seek_seconds(2 / manual.fps())
    changed = dict(
        original, posture="lateral_lying", behavior_type="lateral_lying", evidence="人工核对"
    )
    assert manual.apply_human_correction(original, changed, 3, "frame")
    assert [(r["start_frame"], r["end_frame"], r["posture"]) for r in manual.events] == [
        ("1", "2", "standing"),
        ("3", "3", "lateral_lying"),
        ("4", "5", "standing"),
    ]
    log = json.loads(manual.paths()["annotations"].read_text())
    assert len(log["manual_corrections"]) == 1
    assert not manual.paths()["manual_corrections"].exists()
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    assert len(manual.correction_log) == 1


def test_historical_status_metadata_is_preserved_without_review_api(manual):
    row = interval(manual)
    row.update(source="vlm_prelabel", review_status="needs_review", model="historical-model")
    manual.write_all_events(manual.events)
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    assert not hasattr(manual, "confirm_selected_prelabel")
    assert manual.events[0]["review_status"] == "needs_review"
    assert manual.events[0]["model"] == "historical-model"


def test_manual_export_respects_confirmed_filter_for_csv_and_jsonl(manual, monkeypatch, tmp_path):
    manual.set_behavior("standing")
    manual.save_current_frame()
    manual.select_track("2")
    manual.save_current_frame()
    manual.events[-1]["review_status"] = "needs_review"
    output = tmp_path / "export"
    output.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: str(output))
    manual.export_current_csv()
    from annot_pipeline import annotation_store

    exported = annotation_store.read_csv(output / "clip__events.csv")
    assert len(exported) == 1 and exported[0]["review_status"] == "confirmed"
    graph_file = output / "graphs.jsonl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(graph_file), ""))
    manual.export_graphs()
    graphs = [json.loads(line) for line in graph_file.read_text().splitlines()]
    assert len(graphs) == 5 and len(graphs[0]["postures"]) == 1
    manual.confirmed_only_export.setChecked(False)
    manual.export_current_csv()
    assert len(annotation_store.read_csv(output / "clip__events.csv")) == 2


def test_filtered_csv_export_cannot_overwrite_source_annotations(manual, monkeypatch):
    manual.set_behavior("standing")
    manual.save_current_frame()
    original = manual.paths()["annotations"].read_bytes()
    manual.events[0]["review_status"] = "needs_review"
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_args: str(manual.frame_dir.parent)
    )
    manual.export_current_csv()
    assert manual.paths()["annotations"].read_bytes() == original
    assert "不能覆盖" in manual.status_label.text()


def test_manual_saves_one_json_with_posture_relation_and_no_csv_or_meta(manual):
    from annot_pipeline import annotation_store

    manual.set_behavior("standing")
    manual.save_current_frame()
    manual.dimension_combo.setCurrentIndex(1)
    manual.set_behavior("drinking_from")
    manual.save_current_frame()
    assert manual.paths()["annotations"].is_file()
    for kind in ("posture", "relation", "meta", "manual_corrections"):
        assert not manual.paths()[kind].exists()
    doc = annotation_store.read(manual.paths()["annotations"])
    assert len(doc["postures"]) == len(doc["relations"]) == 1
    assert doc["frame_count"] == 5 and doc["fps"] == 25
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    assert len(manual.events) == 2


def test_manual_json_export_filter_and_source_seg_guards(manual, monkeypatch, tmp_path):
    from annot_pipeline import annotation_store

    manual.save_current_frame()
    manual.select_track("2")
    manual.save_current_frame()
    manual.events[-1]["review_status"] = "needs_review"
    exported = tmp_path / "export.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(exported), ""))
    manual.export_annotations_json()
    assert len(annotation_store.read(exported)["postures"]) == 1
    manual.confirmed_only_export.setChecked(False)
    manual.export_annotations_json()
    assert len(annotation_store.read(exported)["postures"]) == 2
    for protected in (manual.paths()["annotations"], manual.frames[0].with_suffix(".json")):
        original = protected.read_bytes()
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_, p=protected: (str(p), ""))
        manual.export_annotations_json()
        assert protected.read_bytes() == original
        assert "不能覆盖" in manual.status_label.text()


def test_corrupt_unified_json_disables_saving_instead_of_reviving_stale_csv(manual):
    manual.save_current_frame()
    path = manual.paths()["annotations"]
    path.write_text("{broken")
    data.write_events(manual.paths()["posture"], manual.events, "posture")
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    assert manual.annotation_load_error and not manual.events
    manual.select_track("1")
    manual.save_current_frame()
    assert path.read_text() == "{broken"
    assert "禁止覆盖" in manual.status_label.text()


def add_old_labels(manual, behavior="drinking", track_id="1"):
    manual.legacy_events = [
        {
            "event_id": "original-human",
            "track_id": track_id,
            "behavior_type": behavior,
            "start_sec": "0.000",
            "end_sec": "0.160",
            "confidence": "high",
            "notes": "原人工备注",
        }
    ]
    manual.write_all_events(manual.events)
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    manual.select_track(track_id)
    return manual.legacy_rows()[0]


def test_old_labels_visible_in_main_table_timeline_and_image_without_targets(manual, app):
    row = add_old_labels(manual)
    assert not manual.events
    assert manual.event_tree.topLevelItemCount() == 1
    assert "饮水" in manual.event_tree.topLevelItem(0).text(0)
    assert "目标待补充" in manual.event_tree.topLevelItem(0).text(1)
    assert manual.selected_track_events() == [row]
    assert manual.current_visualization()["legacy_behaviors"] == [row]
    assert not manual.current_visualization()["relations"]
    assert manual.visual_relation_tree.topLevelItemCount() == 1
    manual.canvas.repaint()
    app.processEvents()
    assert len(manual.legacy_hit_regions) == 1 and not manual.relation_hit_regions
    point = manual.legacy_hit_regions[0]["label_rect"].center()
    assert manual.relation_at_position(point) == row["event_id"]
    manual.fps_input.setText("10")
    manual.validate_fps()
    assert manual.fps() == 25


def test_old_completion_dialog_defaults_to_empty_target_and_pose_not_first_option(manual):
    from annot_pipeline.legacy_completion_ui import LegacyCompletionDialog

    row = add_old_labels(manual)
    dialog = LegacyCompletionDialog(manual, row, manual.current_visualization()["objects"], 1)
    assert dialog.fields()["subject_id"] == "pig:1"
    assert dialog.fields()["predicate"] == "drinking_from"
    assert dialog.fields()["object_id"] is None
    buttons = {button.text() for button in dialog.findChildren(QPushButton)}
    assert "保存" in buttons
    assert not any("保存补充" in text or "转为新标注" in text for text in buttons)
    dialog.finish()
    assert dialog.result() == QDialog.Accepted
    dialog.close()
    row = add_old_labels(manual, "lying")
    dialog = LegacyCompletionDialog(manual, row, manual.current_visualization()["objects"], 1)
    assert dialog.fields()["posture"] is None
    dialog.close()


def test_partial_old_completion_persists_nulls_and_keeps_neighboring_frames(manual):
    row = add_old_labels(manual)
    original = deepcopy(manual.legacy_events[0])
    fields = dict(row["_completion"], subject_id=None, object_id=None, state=None)
    assert manual.apply_legacy_completion(row, fields, 3, 3)
    doc = json.loads(manual.paths()["annotations"].read_text())
    assert len(doc["relations"]) == 1
    saved = doc["relations"][0]
    assert saved["subject_id"] is None and saved["track_id"] is None
    assert saved["object_id"] is None and saved["state"] is None
    assert saved["predicate"] == "drinking_from"
    assert saved["completion_status"] == "needs_completion"
    assert {k: v for k, v in doc["legacy_behaviors"][0].items() if k != "supplements"} == original
    assert not doc["postures"]
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    chunks = manual.legacy_rows()
    assert [(r["start_frame"], r["end_frame"]) for r in chunks] == [
        ("1", "2"),
        ("4", "5"),
    ]
    incomplete = manual.partial_rows()[0]
    assert incomplete["start_frame"] == incomplete["end_frame"] == "3"
    assert incomplete["subject_id"] == "" and incomplete["_completion"]["state"] is None
    manual.select_track("2")
    assert any(
        "待补主体" in manual.event_tree.topLevelItem(i).text(0)
        for i in range(manual.event_tree.topLevelItemCount())
    )


def test_complete_old_relation_transfers_single_frame_without_losing_legacy(manual):
    row = add_old_labels(manual)
    fields = dict(row["_completion"], object_id="facility:D1")
    assert manual.apply_legacy_completion(row, fields, 3, 3)
    assert len(manual.events) == 1 and manual.events[0]["source"] == "manual_legacy"
    assert manual.events[0]["start_frame"] == manual.events[0]["end_frame"] == "3"
    assert manual.legacy_events[0]["behavior_type"] == "drinking"
    assert [(r["start_frame"], r["end_frame"]) for r in manual.legacy_rows()] == [
        ("1", "2"),
        ("4", "5"),
    ]
    manual.seek_seconds(2 / manual.fps())
    assert len(manual.current_visualization()["relations"]) == 1
    assert not manual.current_visualization()["legacy_behaviors"]
    manual.active_event_id = manual.events[0]["event_id"]
    manual.delete_selected_event()
    assert not manual.events and not manual.current_visualization()["legacy_behaviors"]


def test_saved_nullable_annotation_can_be_completed_after_reload_with_same_save(manual):
    row = add_old_labels(manual)
    assert manual.apply_legacy_completion(row, row["_completion"], 1, 5)
    assert not manual.legacy_rows() and not manual.events
    assert len(manual.partial_events) == 1
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    row = manual.partial_rows()[0]
    manual.seek_seconds(2 / manual.fps())
    assert manual.apply_legacy_completion(
        row, dict(row["_completion"], object_id="facility:D1"), 3, 3
    )
    assert len(manual.events) == 1 and len(manual.partial_events) == 2
    assert [(r["start_frame"], r["end_frame"]) for r in manual.partial_events] == [
        ("1", "2"),
        ("4", "5"),
    ]
    assert len(manual.current_visualization()["relations"]) == 1
    assert not manual.current_visualization()["incomplete_annotations"]
    doc = json.loads(manual.paths()["annotations"].read_text())
    assert len(doc["relations"]) == 3
    assert sum(r.get("completion_status") == "needs_completion" for r in doc["relations"]) == 2
    manual.load_selected_dir()
    manual.annotation_scan_timer.stop()
    assert len(manual.events) == 1 and len(manual.partial_events) == 2
    assert not manual.legacy_rows()


def test_saved_nullable_posture_stays_null_not_unknown_and_can_be_completed(manual):
    row = add_old_labels(manual, "lying")
    assert manual.apply_legacy_completion(row, row["_completion"], 1, 5)
    doc = json.loads(manual.paths()["annotations"].read_text())
    assert doc["postures"][0]["posture"] is None
    assert doc["postures"][0]["original_behavior"] == "lying"
    assert not manual.current_visualization()["postures"]
    row = manual.partial_rows()[0]
    assert manual.apply_legacy_completion(
        row, dict(row["_completion"], posture="lateral_lying"), 1, 5
    )
    assert not manual.partial_events and len(manual.events) == 1
    assert manual.current_visualization()["postures"][0]["posture"] == "lateral_lying"


def test_nullable_modern_annotations_export_once_and_never_create_fake_triples(
    manual, monkeypatch, tmp_path
):
    row = add_old_labels(manual)
    assert manual.apply_legacy_completion(row, row["_completion"], 1, 5)
    manual.seek_seconds(0)
    manual.refresh_relation_visualization()
    assert manual.visual_relation_tree.topLevelItemCount() == 1
    assert "旧" not in manual.visual_relation_tree.topLevelItem(0).text(1)
    export_json = tmp_path / "export.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(export_json), ""))
    manual.export_annotations_json()
    assert len(json.loads(export_json.read_text())["relations"]) == 1
    output = tmp_path / "csv"
    output.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(output))
    manual.export_current_csv()
    from annot_pipeline import annotation_store

    rows = annotation_store.read_csv(output / "clip__events.csv")
    modern = [r for r in rows if r["dimension"] == "relation"]
    assert len(modern) == 1 and modern[0]["completion_status"] == "needs_completion"
    target = tmp_path / "graphs.jsonl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    manual.export_graphs()
    graphs = [json.loads(line) for line in target.read_text().splitlines()]
    assert all(not g["relations"] and not g["relation_judgments"] for g in graphs)
    assert all(not g.get("legacy_annotations") for g in graphs)
    assert all(len(g["incomplete_annotations"]) == 1 for g in graphs)
    event_id = manual.partial_events[0]["event_id"]
    assert all(g["unresolved_annotations"] == [event_id] for g in graphs)


def test_old_save_invalid_type_or_conflict_never_overwrites_labels(manual):
    row = add_old_labels(manual, "lying")
    original = manual.paths()["annotations"].read_bytes()
    assert not manual.apply_legacy_completion(row, dict(row["_completion"], dimension=None), 1, 5)
    assert manual.paths()["annotations"].read_bytes() == original
    manual.set_behavior("standing")
    manual.save_current_frame()
    assert "同一猪" in manual.status_label.text()
    assert not manual.events
    assert manual.paths()["annotations"].read_bytes() == original
    # Simulate a pre-existing imported conflict; conversion must not overwrite it.
    from annot_pipeline import legacy_annotations as legacy

    manual.events.append(
        legacy.candidate(
            row,
            dict(row["_completion"], posture="standing"),
            1,
            1,
            fps=manual.fps(),
            clip_id=manual.current_clip_id(),
            camera_id=manual.camera_id_value,
        )
    )
    manual.write_all_events(manual.events)
    original = manual.paths()["annotations"].read_bytes()
    assert not manual.apply_legacy_completion(
        row, dict(row["_completion"], posture="lateral_lying"), 1, 1
    )
    assert "冲突" in manual.status_label.text()
    assert manual.paths()["annotations"].read_bytes() == original


def test_old_drafts_export_as_unresolved_not_fake_relations(manual, monkeypatch, tmp_path):
    row = add_old_labels(manual)
    target = tmp_path / "old_graphs.jsonl"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    manual.export_graphs()
    graphs = [json.loads(line) for line in target.read_text().splitlines()]
    assert all(not g["relations"] and not g["relation_judgments"] for g in graphs)
    assert all(row["event_id"] in g["unresolved_annotations"] for g in graphs)
    assert graphs[0]["legacy_annotations"][0]["completion"]["object_id"] is None


def test_old_edit_entry_saves_whole_segment_with_blank_subject_and_target(manual, monkeypatch):
    from annot_pipeline.legacy_completion_ui import LegacyCompletionDialog

    row = add_old_labels(manual)
    manual.activate_event(row["event_id"])

    def complete(dialog):
        assert isinstance(dialog, LegacyCompletionDialog)
        assert dialog.scope.currentData() == "frame"
        dialog.subject.setCurrentIndex(0)
        dialog.state.setCurrentIndex(0)
        dialog.scope.setCurrentIndex(dialog.scope.findData("segment"))
        dialog.finish()
        return dialog.result()

    monkeypatch.setattr(LegacyCompletionDialog, "exec", complete)
    manual.edit_selected_event()
    assert not manual.legacy_rows()
    result = manual.partial_rows()
    assert len(result) == 1
    assert result[0]["start_frame"] == "1" and result[0]["end_frame"] == "5"
    assert result[0]["_completion"]["subject_id"] is None
    assert result[0]["_completion"]["object_id"] is None
    assert result[0]["_completion"]["state"] is None
    assert not manual.events


def test_old_completion_write_failure_restores_original_view_and_file(manual, monkeypatch):
    row = add_old_labels(manual)
    original = deepcopy(manual.legacy_events)
    original_bytes = manual.paths()["annotations"].read_bytes()

    def fail(_events):
        raise OSError("test disk failure")

    monkeypatch.setattr(manual, "write_all_events", fail)
    assert not manual.apply_legacy_completion(row, dict(row["_completion"], subject_id=None), 3, 3)
    assert manual.legacy_events == original and manual.legacy_rows() == [row]
    assert manual.paths()["annotations"].read_bytes() == original_bytes
    assert "未保存" in manual.status_label.text()


def test_manual_facility_seg_is_explicitly_propagated_to_all_frames(manual, monkeypatch):
    images = {p: p.read_bytes() for p in manual.frames}
    pigs = {
        p: deepcopy(json.loads(p.with_suffix(".json").read_text())["shapes"]) for p in manual.frames
    }
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.Yes)
    manual.propagate_facilities()
    for path in manual.frames:
        payload = json.loads(path.with_suffix(".json").read_text())
        assert [s for s in payload["shapes"] if s["label"] == "pig"] == pigs[path]
        facilities = [s for s in payload["shapes"] if s["label"] in {"drinker", "feeder"}]
        assert len(facilities) == 2 and all(s["shape_type"] == "polygon" for s in facilities)
        assert path.read_bytes() == images[path]


@pytest.mark.parametrize(
    "entry",
    [
        "annotate_behaviors_manual.py",
        "annotate_desktop.py",
    ],
)
def test_manual_launch_entries_expose_cli_without_model_setup(entry, tmp_path):
    path = Path(__file__).resolve().parents[1] / entry
    completed = subprocess.run(
        [sys.executable, str(path), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert completed.returncode == 0 and "--clip-dir" in completed.stdout
