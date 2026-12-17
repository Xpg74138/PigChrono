"""Fixed vocabulary, independent event dimensions, and lossless annotation storage."""

from __future__ import annotations

import csv
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from annot_pipeline import label_catalog as catalog
from annot_pipeline.clip_io import legacy_exists

POSTURES = [
    ("lateral_lying", "侧卧"),
    ("sternal_lying", "腹卧"),
    ("dog_sitting", "犬坐"),
    ("standing", "站立（含走动）"),
    ("unknown", "未知"),
]
PREDICATES = [("drinking_from", "饮水"), ("feeding_from", "采食"), ("attacking", "攻击")]
STATES = [("present", "明确发生"), ("absent", "明确未发生"), ("unknown", "无法判断")]
LABELS = dict(POSTURES + PREDICATES)
STATE_LABELS = dict(STATES)
TARGET_CLASSES = {"drinking_from": "drinker", "feeding_from": "feeder", "attacking": "pig"}
# Individual activities are manual labels without a target instance.
ACTIVITY_DEFINITIONS = {
    "sleeping": {
        "name": "睡觉",
        "name_en": "Sleeping",
        "definition": (
            "结合连续帧可观察到持续休息，身体放松、头部安置，且眼部可辨时持续闭合，"
            "无主动采食、饮水、走动或交互动作；证据不足时保留无法判断。"
            "仅侧卧、腹卧或短暂静止不能作为睡觉的充分依据；不把清醒躺卧自动标为睡觉。"
        ),
    },
}
ACTIVITIES = [(key, item["name"]) for key, item in ACTIVITY_DEFINITIONS.items()]
BEHAVIORS = PREDICATES + ACTIVITIES
BEHAVIOR_TARGET_CLASSES = TARGET_CLASSES | dict.fromkeys(ACTIVITY_DEFINITIONS, "none")
LABELS.update(ACTIVITIES)
COMMON_FIELDS = [
    "label_definition",
    "event_id",
    "clip_id",
    "clip_filename",
    "track_source_file",
    "camera_id",
    "track_id",
    "start_sec",
    "end_sec",
    "start_frame",
    "end_frame",
    "fps",
    "confidence",
    "annotator",
    "notes",
    "source",
    "model",
    "request_id",
    "request_ids",
    "observed_frame",
    "observed_frames",
    "evidence",
    "review_status",
]
POSTURE_FIELDS = COMMON_FIELDS + ["posture"]
RELATION_FIELDS = COMMON_FIELDS + ["subject_id", "predicate", "object_id", "object_class", "state"]


def atomic_json(path: Path, payload: Any) -> None:
    atomic_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=".pigchrono-",
            delete=False,
        ) as fh:
            name = fh.name
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def write_events(path: Path, rows: list[dict], dimension: str) -> None:
    import io

    fields = POSTURE_FIELDS if dimension == "posture" else RELATION_FIELDS
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                k: json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v
                for k, v in row.items()
            }
        )
    atomic_text(path, stream.getvalue())


def load_events(path: Path, dimension: str) -> list[dict]:
    if not legacy_exists(path):
        return []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row["dimension"] = dimension
        row["behavior_type"] = row.get("posture" if dimension == "posture" else "predicate", "")
    return rows


def is_partial_annotation(row: dict) -> bool:
    return row.get("completion_status") == "needs_completion"


def annotation_complete(row: dict) -> bool:
    required = (
        ("track_id", "posture")
        if row.get("dimension") == "posture"
        else ("track_id", "subject_id", "predicate", "object_id", "state")
        if catalog.target_required(row)
        else ("track_id", "subject_id", "predicate", "state")
    )
    return all(row.get(key) not in (None, "") for key in required)


def validate_partial_structure(row: dict) -> None:
    """Nullable modern annotations retain facts without inventing missing fields."""
    for key in (
        "track_id",
        "subject_id",
        "posture",
        "predicate",
        "object_id",
        "object_class",
        "state",
    ):
        if row.get(key) is not None and not isinstance(row.get(key), str):
            raise ValueError(f"{key} 必须是字符串或空值。")
    custom = catalog.row_definition(row)
    postures = dict(POSTURES)
    targets = dict(BEHAVIOR_TARGET_CLASSES)
    if custom:
        (postures if custom["dimension"] == "posture" else targets)[custom["key"]] = custom[
            "target_class"
        ]
    for key, allowed in (
        ("posture", postures),
        ("predicate", targets),
        ("state", dict(STATES)),
    ):
        if row.get(key) and row[key] not in allowed:
            raise ValueError(f"无效的标注字段：{key}")
    track, subject, target = row.get("track_id"), row.get("subject_id"), row.get("object_id")
    if (track or subject) and (not track or subject != f"pig:{track}"):
        raise ValueError("主体猪 ID 与实例 ID 不一致。")
    if target and (not target.startswith(("pig:", "facility:")) or not target.split(":", 1)[1]):
        raise ValueError("目标必须是有效实例 ID 或空值。")
    if target and target == subject:
        raise ValueError("主体和目标不能是同一头猪。")
    expected = targets.get(row.get("predicate"))
    if expected == "none" and target:
        raise ValueError("该个体行为无需客体，不能填写目标实例。")
    if expected and row.get("object_class") and row["object_class"] != expected:
        raise ValueError("关系与目标类别不一致。")
    if target and expected and target.startswith("pig:") != (expected == "pig"):
        raise ValueError("关系与目标实例类型不一致。")


def exclusive_slot(first: dict, second: dict) -> bool:
    """One posture and one occurring behaviour per pig; other judgments are evidence.

    Callers match the pig, clip and time separately. Accept editable legacy views
    as well as native rows so missing targets cannot bypass behaviour exclusivity.
    """
    a, b = first.get("_completion", first), second.get("_completion", second)
    dimension = a.get("dimension")
    if dimension != b.get("dimension"):
        return False
    if dimension == "posture":
        return True
    if dimension == "relation":
        return (a.get("state") == b.get("state") == "present") or (
            (a.get("predicate"), a.get("object_id")) == (b.get("predicate"), b.get("object_id"))
        )
    return False


def overlap_conflict(candidate: dict, rows: list[dict], exclude: str = "") -> bool:
    """Postures and occurring behaviours are each exclusive, not mutually exclusive."""
    if not candidate.get("track_id"):
        return False
    for row in rows:
        if row.get("event_id") == exclude or row.get("clip_id") != candidate.get("clip_id"):
            continue
        if row.get("track_id") != candidate.get("track_id"):
            continue
        if not exclusive_slot(candidate, row):
            continue
        # Endpoints are inclusive frames, so sharing an endpoint is also a conflict.
        if float(candidate["start_sec"]) <= float(row["end_sec"]) and float(
            candidate["end_sec"]
        ) >= float(row["start_sec"]):
            return True
    return False


def validate_event(row: dict, pig_ids: set[str], facilities: list[dict], duration: float) -> None:
    custom = catalog.row_definition(row)
    postures = dict(POSTURES)
    target_classes = dict(BEHAVIOR_TARGET_CLASSES)
    if custom:
        (postures if custom["dimension"] == "posture" else target_classes)[custom["key"]] = custom[
            "target_class"
        ]
    start, end = float(row["start_sec"]), float(row["end_sec"])
    if not all(math.isfinite(v) for v in (start, end)) or not 0 <= start <= end <= duration + 0.001:
        raise ValueError("时间范围无效。")
    if is_partial_annotation(row):
        validate_partial_structure(row)
        if row.get("track_id") and row["track_id"] not in pig_ids:
            raise ValueError("主体必须是已有猪只实例或留空。")
        target = row.get("object_id")
        targets = {f"pig:{pig}": "pig" for pig in pig_ids}
        targets.update({f"facility:{f['instance_id']}": f["class"] for f in facilities})
        if target and (
            target not in targets
            or (row.get("predicate") and targets[target] != target_classes[row["predicate"]])
        ):
            raise ValueError("目标类别或实例无效；未确定时请留空。")
        return
    if row.get("track_id") not in pig_ids:
        raise ValueError("主体必须是已有猪只实例。")
    if row.get("dimension") == "posture":
        if row.get("posture") not in postures:
            raise ValueError("姿态不在固定词表中。")
        return
    predicate = row.get("predicate")
    if predicate not in target_classes or row.get("state") not in dict(STATES):
        raise ValueError("关系或三态判断不在固定词表中。")
    if row.get("subject_id") != f"pig:{row['track_id']}":
        raise ValueError("关系主体与猪只轨迹不一致。")
    if target_classes[predicate] == "none":
        if row.get("object_id") or row.get("object_class") != "none":
            raise ValueError("无需客体的行为必须留空目标，目标类别为 none。")
        return
    targets = {f"pig:{pig}": "pig" for pig in pig_ids}
    targets.update({f"facility:{f['instance_id']}": f["class"] for f in facilities})
    if row.get("object_id") == row.get("subject_id"):
        raise ValueError("主体和目标不能是同一头猪。")
    if targets.get(row.get("object_id")) != target_classes[predicate]:
        raise ValueError("目标类别或实例无效：饮水→饮水器，采食→食槽，攻击→另一头猪。")


def frame_graph(
    frame: int,
    fps: float,
    image_path: Path,
    clip_id: str,
    camera_id: str,
    objects: list[dict],
    events: list[dict],
    include_prelabels: bool = False,
) -> dict:
    """Paper-style integer indices refer to the explicit object list in this frame.

    The caller chooses whether needs_review VLM prelabels are included; their
    provenance and review state remain explicit. Omitted cells stay unlabeled.
    Explicit negatives/unknowns are retained in a separate federated judgment table.
    """
    objects = [dict(obj, id=i) for i, obj in enumerate(objects)]
    index = {obj["instance_id"]: obj["id"] for obj in objects}
    graph = {
        "schema_version": "pig-relations/1.0",
        "clip_id": clip_id,
        "camera_id": camera_id,
        "frame": frame,
        "time_sec": (frame - 1) / fps,
        "fps": fps,
        "image": str(image_path.resolve()),
        "bbox_format": "xyxy_pixels",
        "index_base": 0,
        "objects": objects,
        "relations": [],
        "relation_judgments": [],
        "postures": [],
        "unresolved_annotations": [],
    }
    for row in events:
        time = (frame - 1) / fps
        if not float(row["start_sec"]) - 0.00051 <= time <= float(row["end_sec"]) + 0.00051:
            continue
        allowed = {"confirmed", "needs_review"} if include_prelabels else {"confirmed"}
        if row.get("review_status") not in allowed:
            continue
        if is_partial_annotation(row):
            graph["unresolved_annotations"].append(row["event_id"])
            continue
        subject = f"pig:{row['track_id']}"
        target = row.get("object_id")
        activity = row["dimension"] == "relation" and not catalog.target_required(row)
        if subject not in index or (
            row["dimension"] == "relation" and not activity and target not in index
        ):
            graph["unresolved_annotations"].append(row["event_id"])
            continue
        if row["dimension"] == "posture":
            graph["postures"].append(
                {
                    "subject_id": index[subject],
                    "posture": row["posture"],
                    "event_id": row["event_id"],
                }
            )
            if row.get("label_definition"):
                graph["postures"][-1]["label_definition"] = catalog.row_definition(row)
            if include_prelabels:
                graph["postures"][-1].update(
                    review_status=row["review_status"], source=row.get("source", "manual")
                )
        else:
            triple = {
                "subject_id": index[subject],
                "predicate": row["predicate"],
                "event_id": row["event_id"],
            }
            if row.get("label_definition"):
                triple["label_definition"] = catalog.row_definition(row)
            if include_prelabels:
                triple.update(
                    review_status=row["review_status"], source=row.get("source", "manual")
                )
            if activity:
                graph.setdefault("activities", []).append(dict(triple, state=row["state"]))
                continue
            triple["object_id"] = index[target]
            graph["relation_judgments"].append(dict(triple, state=row["state"]))
            if row["state"] == "present":
                graph["relations"].append(triple)
    return graph


def facility_objects(facilities: list[dict], width: int, height: int) -> list[dict]:
    from annot_pipeline.facility_labels import normalized_segmentation

    result = []
    for facility in facilities:
        if facility.get("image_width") != width or facility.get("image_height") != height:
            raise ValueError("设施参考图尺寸与当前帧不同，请在设施编辑器中重新定位。")
        facility = normalized_segmentation(facility)
        result.append(
            {
                "instance_id": f"facility:{facility['instance_id']}",
                "label": facility["class"],
                **(
                    {"target_definition": facility["target_definition"]}
                    if facility.get("target_definition")
                    else {}
                ),
                "box": facility["box"],
                "polygon": facility.get("polygon"),
                "polygons": facility.get("polygons"),
                "geometry_source": facility.get("geometry_source", "facility_annotation"),
            }
        )
    return result
