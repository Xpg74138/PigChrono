from copy import deepcopy

import pytest

from annot_pipeline import legacy_annotations as legacy


def raw(behavior="drinking", **extra):
    return dict(
        event_id="old1",
        track_id="0",
        behavior_type=behavior,
        start_sec="0.000",
        end_sec="0.160",
        **extra,
    )


@pytest.mark.parametrize(
    "behavior",
    ["drinking", "feeding", "walking", "lying", "linger_no_behavior", "custom_old_label"],
)
def test_old_human_facts_visible_without_inventing_target_or_posture(behavior):
    records = [raw(behavior)]
    before = deepcopy(records)
    view = legacy.views(records, 25, 5)[0]
    assert records == before
    assert view["subject_id"] == "pig:0" and view["track_id"] == "0"
    assert view["original_behavior"] == behavior
    assert view["_completion"]["posture"] is None and view["_completion"]["object_id"] is None
    assert view["start_frame"] == "1" and view["end_frame"] == "5"


def test_blank_subject_and_target_are_distinct_from_unknown_or_absent():
    records = [raw()]
    row = legacy.views(records, 25, 5)[0]
    fields = dict(row["_completion"], subject_id=None, object_id=None, state=None)
    updated = legacy.supplement(records, row, fields, 3, 3)
    chunks = legacy.views(updated, 25, 5)
    assert [(r["start_frame"], r["end_frame"]) for r in chunks] == [
        ("1", "2"),
        ("3", "3"),
        ("4", "5"),
    ]
    assert chunks[1]["subject_id"] == "" and chunks[1]["_completion"]["state"] is None
    assert chunks[0]["subject_id"] == chunks[2]["subject_id"] == "pig:0"
    assert {k: v for k, v in updated[0].items() if k != "supplements"} == records[0]


def test_latest_supplement_wins_only_on_its_interval():
    records = [raw()]
    row = legacy.views(records, 25, 5)[0]
    records = legacy.supplement(
        records, row, dict(row["_completion"], object_id="facility:A"), 1, 5
    )
    row = legacy.views(records, 25, 5)[0]
    records = legacy.supplement(records, row, dict(row["_completion"], object_id=None), 3, 3)
    assert [r["object_id"] for r in legacy.views(records, 25, 5)] == [
        "facility:A",
        "",
        "facility:A",
    ]


def test_linked_or_deleted_labels_do_not_resurrect_as_old_annotations():
    records = [raw()]
    row = legacy.views(records, 25, 5)[0]
    converted = legacy.supplement(records, row, row["_completion"], 3, 3, linked_event_id="new")
    assert [(r["start_frame"], r["end_frame"]) for r in legacy.views(converted, 25, 5)] == [
        ("1", "2"),
        ("4", "5"),
    ]
    deleted = legacy.supplement(records, row, row["_completion"], 1, 5, deleted=True)
    assert legacy.views(deleted, 25, 5) == [] and deleted[0]["behavior_type"] == "drinking"


def test_duplicate_old_records_without_ids_still_have_distinct_view_ids():
    record = raw()
    record.pop("event_id")
    rows = legacy.views([record, record], 25, 5)
    assert len({r["event_id"] for r in rows}) == 2


def test_candidate_uses_modern_nullable_fields_and_preserves_original_behavior():
    row = legacy.views([raw("lying")], 25, 5)[0]
    incomplete = legacy.candidate(
        row, row["_completion"], 1, 5, fps=25, clip_id="clip", camera_id="default"
    )
    assert incomplete["posture"] is None and incomplete["completion_status"] == "needs_completion"
    candidate = legacy.candidate(
        row,
        dict(row["_completion"], posture="lateral_lying"),
        1,
        5,
        fps=25,
        clip_id="clip",
        camera_id="default",
    )
    assert candidate["posture"] == "lateral_lying" and candidate["original_behavior"] == "lying"
    assert candidate["track_id"] == "0" and candidate["review_status"] == "confirmed"
    assert "completion_status" not in candidate


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {"start_frame": 0, "end_frame": 3},
        {"start_frame": 1, "end_frame": 8},
        {"start_frame": 1, "end_frame": 3, "fields": None},
    ],
)
def test_invalid_supplements_rejected_before_paint(bad):
    with pytest.raises(ValueError):
        legacy.validate_records([dict(raw(), supplements=[bad])], 25)
