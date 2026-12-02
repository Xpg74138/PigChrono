from copy import deepcopy

import pytest

from annot_pipeline import legacy_annotations as legacy
from annot_pipeline.timeline_model import build_subject_timeline, current_subject_summary
from annot_pipeline.workbench_theme import (
    CATEGORY_COLORS,
    LEGACY_CATEGORY_COLORS,
    UNLABELLED_COLOR,
    annotation_style,
)


def row(key, first=1, last=10, subject="1", event_id=None, state="present", target="facility:D1"):
    dimension = "relation" if key in {"drinking_from", "feeding_from", "attacking"} else "posture"
    return dict(
        event_id=event_id or key,
        dimension=dimension,
        track_id=subject,
        subject_id=f"pig:{subject}",
        start_frame=str(first),
        end_frame=str(last),
        posture=key if dimension == "posture" else None,
        predicate=key if dimension == "relation" else None,
        object_id=target if dimension == "relation" else None,
        state=state,
        review_status="confirmed",
    )


@pytest.mark.parametrize("key", list(CATEGORY_COLORS))
def test_canonical_color_matches_exactly_for_all_types_and_statuses(key):
    for state in ("present", "absent", "unknown"):
        item = row(key, state=state)
        assert annotation_style(item)["color"] == CATEGORY_COLORS[key]
        item["review_status"] = "needs_review"
        assert annotation_style(item)["color"] == CATEGORY_COLORS[key]


@pytest.mark.parametrize(
    "old,key",
    [
        ("lying", "lying"),
        ("walking", "walking"),
        ("drinking", "drinking_from"),
        ("feeding", "feeding_from"),
    ],
)
def test_old_and_partial_labels_share_one_mapping_without_guessing_fine_posture(old, key):
    raw = [dict(event_id="old", track_id="1", behavior_type=old, start_sec="0", end_sec="0.36")]
    view = legacy.views(raw, 25, 10)[0]
    style = annotation_style(view)
    assert style["key"] == key
    assert style["color"] == CATEGORY_COLORS.get(key, LEGACY_CATEGORY_COLORS.get(key))
    model = build_subject_timeline([view], "1", 25, 10)
    assert model["groups"][style["dimension"]][0]["duration"] == 0.4
    if old in {"lying", "walking"}:
        assert view["_completion"]["posture"] is None
        assert key not in {"lateral_lying", "sternal_lying", "standing"}


def test_subject_two_axes_future_history_gaps_and_inclusive_duration_are_read_only():
    items = [
        row("standing", 1, 3),
        row("lateral_lying", 6, 10),
        row("drinking_from", 2, 8),
        row("dog_sitting", subject="2"),
    ]
    before = deepcopy(items)
    model = build_subject_timeline(items, "1", 25, 10)
    assert items == before
    assert [s["key"] for s in model["groups"]["posture"]] == ["standing", "lateral_lying"]
    assert [s["key"] for s in model["groups"]["relation"]] == ["drinking_from"]
    assert model["gaps"]["posture"] == [(4, 5)]
    assert model["gaps"]["relation"] == [(1, 1), (9, 10)]
    assert model["groups"]["posture"][0]["duration"] == 3 / 25
    summary = current_subject_summary(model, 2)
    assert "站立 0.120s" in summary and "饮水 0.280s" in summary
    assert "未标注" in current_subject_summary(model, 4)


def test_existing_overlaps_are_neutral_conflicts_not_concurrent_states_or_valid_duration():
    items = [
        row("attacking", 1, 6, event_id="attack-1", target="pig:2"),
        row("attacking", 3, 8, event_id="attack-2", target="pig:3"),
        row("drinking_from", 7, 10),
        row("standing", 1, 10),
    ]
    model = build_subject_timeline(items, "1", 25, 10)
    assert model["row_counts"] == {"posture": 1, "relation": 1}
    assert [(s["first"], s["last"]) for s in model["conflicts"]["relation"]] == [(3, 6), (7, 8)]
    assert model["totals"]["relation"][("attacking", "present")] == 2 / 25
    assert model["totals"]["relation"][("drinking_from", "present")] == 2 / 25
    assert model["groups"]["posture"][0]["slot"] == 0
    assert "冲突待处理" in current_subject_summary(model, 4)
    for segment in model["conflicts"]["relation"]:
        assert segment["key"] is None and len(segment["sources"]) == 2
    assert items[0]["end_frame"] == "6"  # No silent trim or winner selection.


def test_missing_type_is_not_falsely_assigned_to_behaviour_and_missing_is_not_unknown():
    raw = [
        dict(
            event_id="old",
            track_id="1",
            behavior_type="linger_no_behavior",
            start_sec="0",
            end_sec="0.36",
        )
    ]
    model = build_subject_timeline(legacy.views(raw, 25, 10), "1", 25, 10)
    assert len(model["untyped"]) == 1
    assert not model["groups"]["posture"] and not model["groups"]["relation"]
    assert "类型待定" in current_subject_summary(model, 1)
    assert annotation_style(row(None))["color"] == UNLABELLED_COLOR
    assert annotation_style(row("unknown"))["color"] == CATEGORY_COLORS["unknown"]


@pytest.mark.parametrize("state", ["absent", "unknown", None])
def test_negative_uncertain_and_empty_judgments_are_preserved_but_not_on_activity_lane(state):
    model = build_subject_timeline([row("drinking_from", 2, 2, state=state)], "1", 25, 3)
    assert not model["groups"]["relation"]
    assert model["gaps"]["relation"] == [(1, 3)]
    segment = model["judgments"][0]
    assert segment["duration"] == 0.04
    assert segment["color"] == CATEGORY_COLORS["drinking_from"]


def test_posture_overlap_and_duplicate_records_are_also_explicit_conflicts():
    items = [row("standing", 1, 3), row("lateral_lying", 3, 6)]
    model = build_subject_timeline(items, "1", 25, 6)
    assert [(s["first"], s["last"]) for s in model["groups"]["posture"]] == [(1, 2), (3, 3), (4, 6)]
    assert model["conflicts"]["posture"][0]["duration"] == 0.04
    items.append(dict(items[0], event_id="duplicate"))
    model = build_subject_timeline(items, "1", 25, 6)
    assert len(model["conflicts"]["posture"][0]["sources"]) == 2


def test_cleared_relation_label_keeps_original_as_provenance_not_a_current_class():
    missing = dict(row("drinking_from"), predicate=None, original_behavior="drinking")
    style = annotation_style(missing)
    assert style["key"] is None and style["color"] == UNLABELLED_COLOR
    assert "待填" in style["label"] and "饮水" in style["label"]
