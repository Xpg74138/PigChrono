import json
import math
from pathlib import Path

import pytest

from annot_pipeline.gaze_data import (
    CALIBRATION_POINTS,
    VALIDATION_POINTS,
    DisplayHistory,
    GazeSession,
    load_trace,
    project_sample,
    validation_result,
    xy,
)


def view(frame=1, **updates):
    return dict(
        frame=frame,
        view_id=frame,
        visible=True,
        canvas_rect=[100, 100, 1000, 700],
        image_rect=[0, 100, 1000, 500],
        image_size=[2000, 1000],
        context={"selected_subject": "pig:3"},
        **updates,
    )


def test_delayed_sample_matches_capture_frame_not_delivery_frame():
    history = DisplayHistory()
    first = view(1)
    first.pop("view_id")
    second = view(2)
    second.pop("view_id")
    history.add(first, 100)
    history.add(second, 200)
    sample = {"capture_ns": 150, "valid": True, "screen_norm_xy": [0.3, 0.4]}
    result = project_sample(sample, history.at(150), [0, 0, 2000, 1000])
    assert result["frame"] == 1 and result["image_xy"] == [1000, 400]
    assert history.at(99) is None
    assert history.add(second, 300) is None


def test_negative_monitor_origin_and_qt_logical_coordinates():
    snapshot = view()
    snapshot["canvas_rect"] = [-1900, 100, 1000, 700]
    sample = {"valid": True, "screen_norm_xy": [0.25, 0.4]}
    result = project_sample(sample, snapshot, [-2000, 0, 2000, 1000])
    assert result["screen_logical_xy"] == [-1500, 400]
    assert result["image_xy"] == [800, 400]


@pytest.mark.parametrize(
    "point,region",
    [([0.3, 0.15], "canvas_margin"), ([0.9, 0.4], "interface"), ([1.1, 0.4], "off_screen")],
)
def test_non_image_gaze_is_not_clamped_to_image(point, region):
    result = project_sample({"valid": True, "screen_norm_xy": point}, view(), [0, 0, 2000, 1000])
    assert result["region"] == region and result["image_xy"] is None


@pytest.mark.parametrize("point", [None, [float("nan"), 0], [True, 0], [0], "bad"])
def test_invalid_pairs_never_become_zero_gaze(point):
    assert xy(point) is None
    result = project_sample({"valid": False, "screen_norm_xy": point}, view(), [0, 0, 2000, 1000])
    assert result["image_xy"] is None and result["region"] == "invalid"
    assert result["frame"] == 1 and result["context"]["selected_subject"] == "pig:3"


def test_occluded_canvas_does_not_create_training_coordinates():
    snapshot = view()
    snapshot["visible"] = False
    result = project_sample(
        {"valid": True, "screen_norm_xy": [0.3, 0.4]}, snapshot, [0, 0, 2000, 1000]
    )
    assert result["region"] == "occluded_or_inactive" and result["image_xy"] is None


def test_validation_is_held_out_and_requires_samples_at_every_target():
    assert not set(VALIDATION_POINTS) & set(CALIBRATION_POINTS)
    samples = [
        dict(point=i, screen_norm_xy=point, valid=True)
        for i, point in enumerate(VALIDATION_POINTS)
        for _ in range(10)
    ]
    result = validation_result(samples, [1920, 1080])
    assert result["passed"] and result["median_error_percent"] == 0
    assert not validation_result(samples[:-10], [1920, 1080])["passed"]
    assert not validation_result([], [1920, 1080])["passed"]
    assert not validation_result([dict(s, screen_norm_xy=[0, 0]) for s in samples], [1920, 1080])[
        "passed"
    ]


def test_validation_keeps_all_sample_errors_and_reports_spatial_bias():
    samples = []
    for index, target in enumerate(VALIDATION_POINTS):
        samples.extend(
            dict(point=index, screen_norm_xy=[target[0] + 0.15, target[1]], valid=True)
            for _ in range(25)
        )
        samples.extend(dict(point=index, screen_norm_xy=target, valid=True) for _ in range(10))
    result = validation_result(samples, [1536, 960])
    assert not result["passed"]
    assert result["metric"] == "all-valid-samples-screen-diagonal-percent"
    assert result["median_error_percent"] > 10
    assert all(point["valid_count"] == 35 for point in result["points"])
    assert all(point["predicted"][0] > point["target"][0] for point in result["points"])


def test_quality_rejections_remain_in_validity_denominator_and_report():
    samples = [
        dict(point=i, screen_norm_xy=point, valid=True)
        for i, point in enumerate(VALIDATION_POINTS)
        for _ in range(10)
    ]
    samples += [
        dict(point=i, screen_norm_xy=None, valid=False, quality_issues=["head_changed"])
        for i in range(5)
        for _ in range(10)
    ]
    result = validation_result(samples, [1536, 960])
    assert result["valid_ratio"] == 0.5 and not result["passed"]
    assert result["quality_rejected_counts"] == {"head_changed": 50}
    assert result["median_error_percent"] == 0


def test_physical_error_uses_measured_sizes_and_distance_not_logical_pixels():
    samples = [
        dict(point=index, screen_norm_xy=[target[0] + 0.1, target[1]], valid=True)
        for index, target in enumerate(VALIDATION_POINTS)
        for _ in range(10)
    ]
    geometry = dict(width_cm=48, height_cm=30, distance_cm=60)
    report = validation_result(samples, [1536, 960], physical_geometry=geometry)
    scaled = validation_result(samples, [3072, 1920], physical_geometry=geometry)
    expected = math.degrees(2 * math.atan(4.8 / 120))
    assert report["median_error_mm"] == pytest.approx(48)
    assert report["median_error_degrees"] == pytest.approx(expected)
    assert scaled["median_error_degrees"] == report["median_error_degrees"]
    assert scaled["median_error_percent"] == report["median_error_percent"]
    assert report["points"][0]["median_error_degrees"] == pytest.approx(expected)
    closer = validation_result(
        samples, [1536, 960], physical_geometry=dict(geometry, distance_cm=30)
    )
    assert closer["median_error_degrees"] > report["median_error_degrees"] * 1.9
    unspecified = validation_result(samples, [1536, 960])
    assert unspecified["physical_geometry"] is None and unspecified["median_error_degrees"] is None
    assert unspecified["passed"] == report["passed"]


@pytest.mark.parametrize(
    "geometry",
    [
        {},
        [],
        dict(width_cm=48, height_cm=30),
        dict(width_cm=0, height_cm=30, distance_cm=60),
        dict(width_cm=48, height_cm=30, distance_cm=float("nan")),
        dict(width_cm=True, height_cm=30, distance_cm=60),
    ],
)
def test_invalid_physical_geometry_is_not_replaced_by_invented_defaults(geometry):
    with pytest.raises(ValueError):
        validation_result([], [1536, 960], physical_geometry=geometry)


def test_session_flushes_jsonl_and_preserves_source_files(tmp_path):
    directory = tmp_path / "clip"
    directory.mkdir()
    original = directory / "frame.json"
    original.write_text('{"shapes": []}')
    session = GazeSession(directory, {})
    for i in range(100):
        session.append(
            "samples",
            {
                "capture_ns": i + 1,
                "frame": 1,
                "valid": True,
                "region": "image",
                "image_xy": [i, 20],
            },
        )
    session.append("events", {"type": "display", "frame": 1})
    session.finish()
    metadata, points, truncated = load_trace(session.path / "session.json")
    assert metadata["state"] == "complete" and metadata["samples"] == 100
    assert metadata["timestamp_source"] == "software_capture_perf_counter_ns"
    assert metadata["timestamp_clock"]["api"] == "perf_counter_ns"
    assert metadata["timestamp_clock"]["resolution_ns"] > 0
    assert len(points) == 100 and not truncated
    assert original.read_text() == '{"shapes": []}'
    assert not (tmp_path / "clip__annotations.json").exists()
    assert json.loads((session.path / "events.jsonl").read_text())["frame"] == 1
    with pytest.raises(OSError):
        session.append("samples", {})


def test_queue_overflow_is_reported_not_silently_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda *_: None)
    session = GazeSession(tmp_path / "clip", {}, capacity=1)
    session.append("samples", {})
    with pytest.raises(OSError, match="队列"):
        session.append("samples", {})
    assert session.error


def test_writer_failure_is_recorded_in_session_metadata(tmp_path, monkeypatch):
    original_open = Path.open

    def fail_samples(path, *args, **kwargs):
        if path.name == "samples.jsonl":
            raise OSError("simulated disk failure")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_samples)
    session = GazeSession(tmp_path / "clip", {})
    session.thread.join(timeout=2)
    assert session.error == "simulated disk failure"
    session.finish()
    assert json.loads((session.path / "session.json").read_text())["state"] == "error"
