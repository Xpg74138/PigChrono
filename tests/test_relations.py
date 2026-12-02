import json

import pytest

from annot_pipeline import annotations as data


def obj(index, instance, label, box):
    return {"id": index, "instance_id": instance, "label": label, "box": box}


@pytest.fixture
def context():
    objects = [
        obj(1, "pig:0", "pig", [10, 10, 50, 60]),
        obj(2, "pig:2", "pig", [45, 10, 85, 60]),
        obj(3, "facility:D1", "drinker", [49, 30, 60, 40]),
    ]
    frames = [{"frame": 1, "width": 100, "height": 100, "objects": objects}]
    return {
        "objects": objects,
        "frames": frames,
        "subject_ids": [1, 2],
    }


def event(**kwargs):
    return {
        "event_id": "one",
        "clip_id": "clip",
        "track_id": "0",
        "dimension": "posture",
        "posture": "standing",
        "behavior_type": "standing",
        "start_sec": "0",
        "end_sec": "1",
        "review_status": "confirmed",
        **kwargs,
    }


def test_independent_dimensions_but_postures_and_occurring_behaviours_are_exclusive():
    posture = event()
    drinking = event(
        dimension="relation", predicate="drinking_from", object_id="facility:D1", state="present"
    )
    assert not data.overlap_conflict(drinking, [posture])
    assert data.overlap_conflict(event(posture="lateral_lying"), [posture])
    assert data.overlap_conflict(dict(drinking, state="absent"), [drinking])
    assert data.overlap_conflict(dict(drinking, object_id="facility:D2"), [drinking])
    feeding = dict(drinking, predicate="feeding_from", object_id="facility:F1")
    assert data.overlap_conflict(feeding, [drinking])
    assert not data.overlap_conflict(dict(feeding, state="absent"), [drinking])
    assert not data.overlap_conflict(dict(feeding, state="unknown"), [drinking])
    assert not data.overlap_conflict(dict(feeding, clip_id="other"), [drinking])
    assert not data.overlap_conflict(dict(feeding, start_sec="1.04", end_sec="2"), [drinking])
    assert not data.overlap_conflict(dict(drinking, track_id="2"), [drinking])
    assert data.overlap_conflict(event(start_sec="1", end_sec="2"), [posture])


def test_graph_preserves_positive_negative_unknown_and_missing(tmp_path, context):
    rows = [
        event(),
        event(
            event_id="attack",
            dimension="relation",
            subject_id="pig:0",
            object_id="pig:2",
            predicate="attacking",
            state="present",
        ),
        event(
            event_id="no_drink",
            dimension="relation",
            subject_id="pig:0",
            object_id="facility:D1",
            predicate="drinking_from",
            state="absent",
        ),
        event(
            event_id="unknown",
            dimension="relation",
            track_id="2",
            subject_id="pig:2",
            object_id="facility:D1",
            predicate="drinking_from",
            state="unknown",
        ),
        event(
            event_id="missing",
            dimension="relation",
            subject_id="pig:0",
            object_id="pig:99",
            predicate="attacking",
            state="present",
        ),
    ]
    graph = data.frame_graph(
        1, 25, tmp_path / "frame.jpg", "clip", "default", context["objects"], rows
    )
    assert graph["relations"] == [
        {"subject_id": 0, "predicate": "attacking", "object_id": 1, "event_id": "attack"}
    ]
    assert len(graph["relation_judgments"]) == 3
    assert [r["state"] for r in graph["relation_judgments"]] == ["present", "absent", "unknown"]
    assert graph["postures"][0]["posture"] == "standing"
    assert graph["unresolved_annotations"] == ["missing"]


def test_atomic_text_preserves_newlines_with_windows_translation_default(tmp_path, monkeypatch):
    original = data.tempfile.NamedTemporaryFile

    def windows_default(*args, **kwargs):
        kwargs.setdefault("newline", "\r\n")
        return original(*args, **kwargs)

    monkeypatch.setattr(data.tempfile, "NamedTemporaryFile", windows_default)
    text = "中文备注\n第二行\r\n第三行\n"
    path = tmp_path / "notes.txt"
    data.atomic_text(path, text)
    assert path.read_bytes() == text.encode("utf-8")


def test_csv_roundtrip_and_frame_validation(tmp_path):
    row = event(fps="25", start_frame="1", end_frame="26", notes="中文,换行\n备注")
    path = tmp_path / "postures.csv"
    data.write_events(path, [row], "posture")
    loaded = data.load_events(path, "posture")
    assert loaded[0]["notes"] == row["notes"]
    data.validate_event(loaded[0], {"0"}, [], 2)
    with pytest.raises(ValueError):
        data.validate_event(event(start_sec="nan"), {"0"}, [], 2)


def test_facilities_need_matching_resolution():
    facilities = [
        {
            "instance_id": "D1",
            "class": "drinker",
            "box": [0, 0, 10, 10],
            "polygon": [[0, 0], [10, 2], [5, 10]],
            "image_width": 100,
            "image_height": 100,
        }
    ]
    assert data.facility_objects(facilities, 100, 100)[0]["instance_id"] == "facility:D1"
    with pytest.raises(ValueError):
        data.facility_objects(facilities, 200, 100)


def test_parser_preserves_zero_id_and_polygon_and_ignores_facility(tmp_path):
    from annot_pipeline.desktop import parse_frame_annotation_json

    path = tmp_path / "frame.json"
    polygon = [[10, 10], [50, 10], [45, 60], [10, 60]]
    path.write_text(
        json.dumps(
            {
                "shapes": [
                    {"label": "pig", "group_id": 0, "points": polygon, "shape_type": "polygon"},
                    {
                        "label": "drinker",
                        "group_id": 3,
                        "points": [[0, 0], [10, 10]],
                        "shape_type": "rectangle",
                    },
                ]
            }
        )
    )
    rows = parse_frame_annotation_json(path, 1)
    assert len(rows) == 1
    assert rows[0].track_id == "0"
    assert rows[0].points == polygon


def test_real_label_alias_pigs_rectangle_and_multiple_mask_parts(tmp_path):
    from annot_pipeline.desktop import parse_frame_annotation_json

    path = tmp_path / "frame.json"
    a, b = [[1, 1], [10, 1], [10, 10]], [[15, 10], [20, 10], [20, 20]]
    path.write_text(
        json.dumps(
            {
                "shapes": [
                    {"label": "pigs", "group_id": 1, "shape_type": "polygon", "points": a},
                    {
                        "label": "pigs",
                        "group_id": 1,
                        "shape_type": "rectangle",
                        "points": [[1, 1], [21, 21]],
                    },
                    {"label": "pigs", "group_id": 1, "shape_type": "polygon", "points": b},
                ]
            }
        )
    )
    rows = parse_frame_annotation_json(path, 1)
    assert len(rows) == 1
    assert rows[0].polygons == [a, b]
    assert rows[0].w == 20
    assert parse_frame_annotation_json(path, 1, pig_labels=["custom"]) == []
