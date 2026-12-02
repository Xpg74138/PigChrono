import csv
import json
from copy import deepcopy

import pytest

from annot_pipeline import annotation_store as store
from annot_pipeline import annotations as data


def posture(**changes):
    return dict(
        event_id="p1",
        dimension="posture",
        track_id="0",
        clip_id="clip",
        camera_id="default",
        fps="25.0",
        posture="standing",
        behavior_type="standing",
        start_frame="1",
        end_frame="3",
        start_sec="0.000000",
        end_sec="0.080000",
        source="manual",
        review_status="confirmed",
        notes="中文,备注\n第二行",
        **changes,
    )


def relation():
    return dict(
        posture(),
        event_id="r1",
        dimension="relation",
        subject_id="pig:0",
        object_id="facility:01",
        object_class="drinker",
        predicate="drinking_from",
        state="present",
        observed_frames="[1, 3]",
        request_ids='["request"]',
    )


def document():
    return store.build(
        clip_id="clip",
        camera_id="default",
        fps=25,
        frame_count=3,
        frames_directory="clip",
        event_rows=[posture(), relation()],
        legacy_behaviors=[
            {"track_id": "0", "behavior_type": "lying", "start_sec": "0.000", "end_sec": "0.080"}
        ],
    )


def test_document_roundtrip_typed_intervals_ids_and_independent_dimensions(tmp_path):
    doc = document()
    path = tmp_path / "clip__annotations.json"
    store.write(path, doc)
    loaded = store.read(path)
    assert loaded == doc
    assert loaded["postures"][0]["start_frame"] == 1
    assert loaded["postures"][0]["start_sec"] == 0.0
    assert loaded["relations"][0]["observed_frames"] == [1, 3]
    rows = store.events(loaded)
    assert rows[0]["track_id"] == "0" and rows[1]["object_id"] == "facility:01"
    assert rows[0]["notes"] == posture()["notes"]
    assert rows[0]["start_sec"] == "0.000000"
    assert rows[1]["observed_frames"] == "[1, 3]"
    assert rows[1]["state"] == "present"
    assert loaded["legacy_behaviors"][0]["behavior_type"] == "lying"


def test_csv_migration_is_lossless_and_read_only(tmp_path):
    prefix = tmp_path / "clip"
    paths = store.paths(prefix)
    data.write_events(paths["posture"], [posture()], "posture")
    data.write_events(paths["relation"], [relation()], "relation")
    paths["legacy"].write_text("track_id,behavior_type,start_sec,end_sec\n0,lying,0,0.08\n")
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    doc, unified = store.load_clip(prefix, frame_count=3, frames_directory="clip")
    assert not unified and doc["fps"] == 25.0
    assert len(doc["postures"]) == len(doc["relations"]) == len(doc["legacy_behaviors"]) == 1
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    for dimension in ("posture", "relation"):
        original = data.load_events(paths[dimension], dimension)[0]
        actual = next(r for r in store.events(doc) if r["dimension"] == dimension)
        assert actual == original


def test_unified_json_is_authoritative_including_empty_lists(tmp_path):
    prefix = tmp_path / "clip"
    doc = document()
    doc["postures"] = []
    doc["relations"] = []
    doc["legacy_behaviors"] = []
    store.write(store.paths(prefix)["annotations"], doc)
    data.write_events(store.paths(prefix)["posture"], [posture()], "posture")
    store.paths(prefix)["legacy"].write_text("track_id,behavior_type\n0,lying\n")
    loaded, unified = store.load_clip(prefix)
    assert unified and not store.events(loaded) and not loaded["legacy_behaviors"]


@pytest.mark.parametrize(
    "kind",
    [
        "syntax",
        "version",
        "missing_array",
        "bad_array",
        "bad_fps",
        "duplicate_id",
        "bad_interval",
        "bad_state",
        "wrong_clip",
    ],
)
def test_bad_unified_json_never_falls_back_to_csv(tmp_path, kind):
    prefix = tmp_path / "clip"
    data.write_events(store.paths(prefix)["posture"], [posture()], "posture")
    doc = document()
    if kind == "syntax":
        content = "{broken"
    else:
        if kind == "version":
            doc["schema_version"] = "future/version"
        elif kind == "missing_array":
            del doc["relations"]
        elif kind == "bad_array":
            doc["postures"] = [None]
        elif kind == "bad_fps":
            doc["fps"] = 0
        elif kind == "duplicate_id":
            doc["relations"][0]["event_id"] = "p1"
        elif kind == "bad_interval":
            doc["postures"][0]["end_frame"] = 0
        elif kind == "bad_state":
            doc["relations"][0]["state"] = "maybe"
        elif kind == "wrong_clip":
            doc["clip_id"] = "another_clip"
        content = json.dumps(doc)
    path = store.paths(prefix)["annotations"]
    path.write_text(content)
    with pytest.raises((ValueError, KeyError)):
        store.load_clip(prefix)
    assert path.read_text() == content


def test_preserves_metadata_extras_and_manual_history():
    doc = document()
    doc["custom_metadata"] = {"note": "人工"}
    doc["manual_corrections"] = [{"frame": 1, "after": {"posture": "standing"}}]
    result = store.build(
        clip_id="clip",
        camera_id="default",
        fps=25,
        frame_count=3,
        frames_directory="clip",
        event_rows=store.events(doc),
        legacy_behaviors=doc["legacy_behaviors"],
        template=doc,
    )
    assert result["custom_metadata"] == doc["custom_metadata"]
    assert result["manual_corrections"] == doc["manual_corrections"]


def test_invalid_write_does_not_replace_existing_document(tmp_path):
    path = tmp_path / "annotations.json"
    store.write(path, document())
    before = path.read_bytes()
    doc = deepcopy(document())
    doc["custom_metadata"] = float("nan")
    with pytest.raises(ValueError):
        store.write(path, doc)
    assert path.read_bytes() == before


def test_merged_csv_keeps_dimension_and_legacy_labels(tmp_path):
    path = tmp_path / "events.csv"
    store.write_merged_csv(path, [posture(), relation()], document()["legacy_behaviors"])
    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["dimension"] for r in rows] == ["posture", "relation", "legacy_behavior"]
    assert rows[0]["notes"] == posture()["notes"]
    assert rows[1]["object_id"] == "facility:01"
    assert rows[2]["behavior_type"] == "lying" and not rows[2]["posture"]


def test_legacy_nullable_supplements_roundtrip_json_and_csv_export(tmp_path):
    doc = document()
    supplements = [
        {"start_frame": 1, "end_frame": 3, "fields": {"subject_id": None, "object_id": None}}
    ]
    doc["legacy_behaviors"][0]["supplements"] = supplements
    path = tmp_path / "annotations.json"
    store.write(path, doc)
    assert store.read(path)["legacy_behaviors"][0]["supplements"] == supplements
    csv_path = tmp_path / "events.csv"
    store.write_merged_csv(csv_path, store.events(doc), doc["legacy_behaviors"])
    exported = store.read_csv(csv_path)[-1]
    assert json.loads(exported["supplements"]) == supplements


def test_native_nullable_annotations_roundtrip_without_legacy_supplements(tmp_path):
    doc = document()
    saved = doc["relations"][0]
    saved.update(
        subject_id=None,
        track_id=None,
        object_id=None,
        state=None,
        original_behavior="drinking",
        completion_status="needs_completion",
    )
    path = tmp_path / "annotations.json"
    store.write(path, doc)
    loaded = store.read(path)
    row = next(r for r in store.events(loaded) if r["dimension"] == "relation")
    rebuilt = store.build(
        clip_id="clip",
        camera_id="default",
        fps=25,
        frame_count=3,
        frames_directory="clip",
        event_rows=store.events(loaded),
        legacy_behaviors=loaded["legacy_behaviors"],
    )
    assert rebuilt["relations"][0] == saved
    assert row["predicate"] == "drinking_from"
    assert row["subject_id"] == row["track_id"] == row["object_id"] == row["state"] == ""


@pytest.mark.parametrize(
    "changes",
    [
        {"predicate": "invalid"},
        {"state": "invalid"},
        {"subject_id": "pig:2"},
        {"object_id": "facility:"},
        {"object_id": "pig:3"},
    ],
)
def test_nullable_records_still_reject_invalid_nonblank_fields(changes):
    doc = document()
    doc["relations"][0].update(completion_status="needs_completion", object_id=None)
    doc["relations"][0].update(changes)
    with pytest.raises(ValueError):
        store.validate(doc)
