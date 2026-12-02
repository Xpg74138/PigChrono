import json
from copy import deepcopy

import pytest
from PIL import Image

from annot_pipeline import facility_labels as labels
from annot_pipeline.annotations import atomic_json
from annot_pipeline.desktop import parse_frame_annotation_json


def templates():
    return [
        {
            "instance_id": "1",
            "class": "drinker",
            "box": [1, 2, 9, 10],
            "polygon": [[1, 4], [3, 2], [8, 3], [9, 7], [6, 10], [2, 8]],
            "confirmed": True,
            "image_width": 40,
            "image_height": 30,
        },
        {
            "instance_id": "Feeder_A",
            "class": "feeder",
            "box": [20, 10, 35, 25],
            "polygon": [[20, 12], [30, 10], [35, 15], [33, 25], [21, 22]],
            "confirmed": True,
            "image_width": 40,
            "image_height": 30,
        },
    ]


@pytest.fixture
def clip(tmp_path):
    folder = tmp_path / "clip"
    folder.mkdir()
    images = [folder / f"frame_{i:05d}.jpg" for i in range(3)]
    payloads = {}
    for i, image in enumerate(images):
        Image.new("RGB", (40, 30), "white").save(image)
        if i == 1:
            continue
        payload = {
            "version": "4.0.0-beta.3",
            "imageWidth": 40,
            "imageHeight": 30,
            "imagePath": image.name,
            "imageData": "existing-data-must-stay",
            "flags": {"custom": True},
            "description": "原始备注",
            "extra": {"frame": i},
            "shapes": [
                {
                    "label": "pigs",
                    "group_id": 1,
                    "shape_type": "polygon",
                    "points": [[10, 1], [15, 1], [15, 8]],
                    "attributes": {"original": "保留"},
                    "score": 0.91,
                    "flags": None,
                }
            ],
        }
        atomic_json(image.with_suffix(".json"), payload)
        payloads[image.with_suffix(".json")] = deepcopy(payload)
    return images, payloads


def test_propagation_preserves_pigs_metadata_backups_and_namespace(clip):
    images, payloads = clip
    originals = {p: p.read_bytes() for p in payloads}
    result = labels.propagate_facilities(images, templates(), "default")
    assert (result.total, result.changed, result.created) == (3, 3, 1)
    assert result.backup_dir.is_dir()
    groups = {}
    for image in images:
        path = image.with_suffix(".json")
        payload = json.loads(path.read_text())
        if path in payloads:
            original = payloads[path]
            assert payload["shapes"][0] == original["shapes"][0]
            assert {k: v for k, v in payload.items() if k != "shapes"} == {
                k: v for k, v in original.items() if k != "shapes"
            }
            assert (result.backup_dir / path.name).read_bytes() == originals[path]
            assert len(parse_frame_annotation_json(path, 1)) == 1
        else:
            assert payload["imagePath"] == image.name and payload["version"] == "4.0.0-beta.3"
        facilities = labels.read_facilities(payload, 40, 30, "default")
        assert all(
            s["shape_type"] == "polygon" for s in payload["shapes"] if labels.facility_class(s)
        )
        assert {f["instance_id"] for f in facilities} == {"1", "Feeder_A"}
        for facility in facilities:
            assert type(facility["group_id"]) is int and facility["group_id"] != 1
            groups.setdefault(facility["instance_id"], facility["group_id"])
            assert groups[facility["instance_id"]] == facility["group_id"]
    manifest = json.loads((result.backup_dir / "manifest.json").read_text())
    assert manifest["status"] == "completed"


def test_repeated_sync_is_noop_and_updates_facility_without_duplicates(clip):
    images, _ = clip
    labels.propagate_facilities(images, templates(), "default")
    before = {p.with_suffix(".json"): p.with_suffix(".json").read_bytes() for p in images}
    result = labels.propagate_facilities(images, templates(), "default")
    assert result.changed == 0 and result.backup_dir is None
    assert all(p.read_bytes() == raw for p, raw in before.items())
    changed = templates()
    changed[0]["box"] = [2, 3, 10, 11]
    changed[0]["polygon"] = [[x + 1, y + 1] for x, y in changed[0]["polygon"]]
    labels.propagate_facilities(images, changed, "default")
    for image in images:
        payload = json.loads(image.with_suffix(".json").read_text())
        facilities = labels.read_facilities(payload, 40, 30, "default")
        assert len(facilities) == 2
        assert next(f for f in facilities if f["instance_id"] == "1")["box"] == [2, 3, 10, 11]


def test_existing_facility_without_id_gets_stable_id_not_a_duplicate(clip):
    images, _ = clip
    path = images[0].with_suffix(".json")
    payload = json.loads(path.read_text())
    payload["shapes"].append(
        {
            "label": "饮水器",
            "shape_type": "rectangle",
            "points": [[1, 2], [9, 10]],
            "group_id": None,
        }
    )
    atomic_json(path, payload)
    found = labels.read_facilities(payload, 40, 30, "default")
    assert found[0]["instance_id"] == "drinker_1"
    assert not found[0]["confirmed"] and found[0]["needs_segmentation"]
    found[0]["polygon"] = [[2, 4], [5, 3], [10, 6], [8, 11], [3, 9]]
    found[0]["confirmed"] = True  # The human replaces the old box with an actual SEG contour.
    labels.propagate_facilities(images, found, "default")
    assert len(labels.read_facilities(json.loads(path.read_text()), 40, 30, "default")) == 1


def test_box_only_facility_cannot_be_propagated_as_segmentation(clip):
    images, payloads = clip
    before = {p: p.read_bytes() for p in payloads}
    facilities = templates()
    facilities[0].pop("polygon")
    with pytest.raises(ValueError, match="缺少 SEG"):
        labels.propagate_facilities(images, facilities, "default")
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert not images[1].with_suffix(".json").exists()


def test_disconnected_and_concave_segmentation_vertices_are_preserved(clip):
    images, _ = clip
    facilities = templates()
    # An L-shaped mask plus a disconnected visible part, not a bounding rectangle.
    parts = [
        [[1, 2], [9, 2], [9, 5], [5, 5], [5, 10], [1, 10]],
        [[11, 3], [15, 4], [13, 8]],
    ]
    facilities[0]["polygons"] = parts
    facilities[0]["box"] = [0, 0, 40, 30]  # Ignored; bounds must be derived from SEG.
    labels.propagate_facilities(images, facilities, "default")
    for image in images:
        payload = json.loads(image.with_suffix(".json").read_text())
        shapes = [s for s in payload["shapes"] if s.get("facility_id") == "1"]
        assert len(shapes) == 2
        assert [s["points"] for s in shapes] == parts
        assert all(s["shape_type"] == "polygon" and "bbox" not in s for s in shapes)
        assert len({s["group_id"] for s in shapes}) == 1
        restored = next(
            f for f in labels.read_facilities(payload, 40, 30, "default") if f["instance_id"] == "1"
        )
        assert restored["polygons"] == parts
        assert restored["box"] == [1, 2, 15, 10]
    assert labels.propagate_facilities(images, facilities, "default").changed == 0


@pytest.mark.parametrize(
    "polygon",
    [
        [[1, 1], [2, 2]],  # Too few points.
        [[1, 1], [2, 2], [3, 3]],  # Zero area.
        [[1, 1], [9, 9], [1, 8], [8, 1]],  # Crossing edges, with nonzero signed area.
        [[1, 1], [9, 1], [9, 9], [1, 1], [1, 9]],  # Duplicate interior vertex.
        [[-1, 1], [9, 1], [1, 9]],
        [[1, 1], [float("nan"), 1], [1, 9]],
    ],
)
def test_invalid_segmentation_is_rejected(polygon):
    facility = dict(templates()[0], polygon=polygon)
    with pytest.raises(ValueError):
        labels.normalized_segmentation(facility)


def test_invalid_json_preflight_does_not_modify_valid_frames(clip):
    images, _ = clip
    path = images[2].with_suffix(".json")
    path.write_text("not valid json")
    first = images[0].with_suffix(".json").read_bytes()
    with pytest.raises(ValueError, match="有效 JSON"):
        labels.propagate_facilities(images, templates(), "default")
    assert images[0].with_suffix(".json").read_bytes() == first
    assert not images[1].with_suffix(".json").exists()


def test_mismatched_dimensions_abort_before_writing(clip):
    images, _ = clip
    Image.new("RGB", (80, 60), "white").save(images[2])
    first = images[0].with_suffix(".json").read_bytes()
    with pytest.raises(ValueError, match="尺寸"):
        labels.propagate_facilities(images, templates(), "default")
    assert images[0].with_suffix(".json").read_bytes() == first


def test_write_failure_restores_originals_and_removes_only_created_json(clip, monkeypatch):
    images, payloads = clip
    before = {p: p.read_bytes() for p in payloads}
    writer, failed = labels._atomic_bytes, []

    def fail_once(path, raw):
        if path == images[2].with_suffix(".json") and not failed:
            failed.append(True)
            raise OSError("simulated disk failure")
        writer(path, raw)

    monkeypatch.setattr(labels, "_atomic_bytes", fail_once)
    with pytest.raises(ValueError, match="备份"):
        labels.propagate_facilities(images, templates(), "default")
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert not images[1].with_suffix(".json").exists()


def test_concurrent_external_edit_is_preserved(clip):
    images, _ = clip
    first = images[0].with_suffix(".json").read_bytes()

    def edit_after_first(done, _total):
        if done == 1:
            atomic_json(images[1].with_suffix(".json"), {"external": "do not overwrite"})

    with pytest.raises(ValueError, match="其他程序"):
        labels.propagate_facilities(images, templates(), "default", edit_after_first)
    assert images[0].with_suffix(".json").read_bytes() == first
    assert json.loads(images[1].with_suffix(".json").read_text()) == {
        "external": "do not overwrite"
    }
