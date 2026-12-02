"""Editable views of old human labels; originals remain intact, blanks stay blank."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from copy import deepcopy

from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog

LABELS = {
    "walking": "走动",
    "lying": "躺卧（未细分）",
    "feeding": "采食",
    "drinking": "饮水",
    "linger_no_behavior": "停留 / 未标行为",
}
PREDICATES = {"feeding": "feeding_from", "drinking": "drinking_from", "attacking": "attacking"}


def interval(raw: dict, fps: float, total: int) -> tuple[int, int]:
    start, end = float(raw.get("start_sec", 0)), float(raw.get("end_sec", 0))
    if not all(map(math.isfinite, (start, end))) or start < 0 or end < start:
        raise ValueError("旧标注的时间区间无效，原始数据已保留。")
    first, last = round(start * fps) + 1, round(end * fps) + 1
    return max(1, first), min(total, last) if total else last


def identity(raw: dict) -> str:
    key = raw.get("event_id")
    if not key:
        original = {k: v for k, v in raw.items() if k != "supplements"}
        key = hashlib.sha256(
            json.dumps(original, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:20]
    return "legacy:" + str(key)


def defaults(raw: dict) -> dict:
    behavior = raw.get("behavior_type", "")
    track = raw.get("track_id")
    subject = f"pig:{track}" if track is not None and str(track).strip() else None
    predicate = PREDICATES.get(behavior)
    result = {
        "dimension": "relation"
        if predicate
        else "posture"
        if behavior in {"lying", "walking"}
        else None,
        "subject_id": subject,
        "posture": None,
        "predicate": predicate,
        "object_id": None,
        "state": "present" if predicate else None,
    }
    result.update({key: raw[key] for key in result if key in raw})
    return result


def views(records: list[dict], fps: float, total: int) -> list[dict]:
    result = []
    for index, raw in enumerate(records):
        first, last = interval(raw, fps, total)
        if last < first:
            continue
        supplements = raw.get("supplements", [])
        cuts = {first, last + 1}
        for supplement in supplements:
            a, b = int(supplement["start_frame"]), int(supplement["end_frame"])
            if a <= last and b >= first:
                cuts.update((max(first, a), min(last, b) + 1))
        cuts = sorted(cuts)
        for a, stop in zip(cuts, cuts[1:], strict=False):
            match = next(
                (
                    s
                    for s in reversed(supplements)
                    if int(s["start_frame"]) <= a and int(s["end_frame"]) >= stop - 1
                ),
                {},
            )
            if match.get("linked_event_id") or match.get("deleted"):
                continue  # Never resurrect a converted/deleted historical label.
            fields = dict(defaults(raw), **match.get("fields", {}))
            subject = fields.get("subject_id") or ""
            result.append(
                {
                    "event_id": f"{identity(raw)}:{index}:{a}:{stop - 1}",
                    "dimension": "legacy_behavior",
                    "track_id": subject.removeprefix("pig:"),
                    "subject_id": subject,
                    "behavior_type": raw.get("behavior_type", ""),
                    "original_behavior": raw.get("behavior_type", ""),
                    "start_frame": str(a),
                    "end_frame": str(stop - 1),
                    "start_sec": f"{(a - 1) / fps:.6f}",
                    "end_sec": f"{(stop - 2) / fps:.6f}",
                    "confidence": raw.get("confidence", ""),
                    "source": "manual_legacy",
                    "fps": str(fps),
                    "review_status": "confirmed",
                    "completion_status": "needs_completion",
                    "notes": match.get("notes", raw.get("notes", "")),
                    "object_id": fields.get("object_id") or "",
                    "predicate": fields.get("predicate") or "",
                    "_legacy_index": index,
                    "_legacy_identity": identity(raw),
                    "_completion": fields,
                }
            )
    return result


def label(row: dict) -> str:
    fields = row.get("_completion", {})
    original_key = row.get("original_behavior") or row.get("behavior_type")
    original = LABELS.get(original_key, original_key or "未填写标签")
    current = (
        fields.get("posture") if fields.get("dimension") == "posture" else fields.get("predicate")
    )
    text = catalog.label_name(row) or data.LABELS.get(current, original)
    if text != original:
        text += f"（原：{original}）"
    return text


def detail(row: dict) -> str:
    fields = row["_completion"]
    subject = f"猪 {row['track_id']}" if row.get("track_id") else "主体待补充"
    if fields.get("dimension") == "relation":
        target = fields.get("object_id") or (
            "目标待补充" if catalog.target_required(fields) else "无需客体"
        )
        return f"{subject} → {label(row)} → {target}"
    if fields.get("dimension") == "posture":
        return f"{subject} · " + (label(row) if fields.get("posture") else "姿态细分待补充")
    return f"{subject} · 标注类型待补充"


def validate_fields(fields: dict) -> None:
    if not isinstance(fields, dict):
        raise ValueError("旧标注补充字段必须是对象。")
    if fields.get("dimension") not in {None, "posture", "relation"}:
        raise ValueError("补充标注维度无效。")
    subject = fields.get("subject_id")
    if subject and (
        not isinstance(subject, str) or not subject.startswith("pig:") or not subject[4:]
    ):
        raise ValueError("主体必须是猪实例或留空。")
    custom = catalog.row_definition(fields)
    postures, targets = dict(data.POSTURES), dict(data.BEHAVIOR_TARGET_CLASSES)
    if custom:
        (postures if custom["dimension"] == "posture" else targets)[custom["key"]] = custom[
            "target_class"
        ]
    for key, allowed in (
        ("posture", postures),
        ("predicate", targets),
        ("state", dict(data.STATES)),
    ):
        if fields.get(key) and fields[key] not in allowed:
            raise ValueError(f"无效的补充字段：{key}")
    target = fields.get("object_id")
    if target and (not isinstance(target, str) or not target.startswith(("pig:", "facility:"))):
        raise ValueError("目标必须是实例 ID 或留空。")


def validate_records(records: list[dict], fps: float) -> None:
    for raw in records:
        first, last = interval(raw, fps, 0)
        validate_fields(defaults(raw))
        supplements = raw.get("supplements", [])
        if not isinstance(supplements, list):
            raise ValueError("旧标注 supplements 必须是列表。")
        for entry in supplements:
            if not isinstance(entry, dict):
                raise ValueError("旧标注补充条目必须是对象。")
            try:
                a, b = int(entry["start_frame"]), int(entry["end_frame"])
                if (
                    float(entry["start_frame"]) != a
                    or float(entry["end_frame"]) != b
                    or not first <= a <= b <= last
                ):
                    raise ValueError
            except (KeyError, ValueError, TypeError) as exc:
                raise ValueError("旧标注补充区间无效。") from exc
            validate_fields(entry.get("fields", {}))


def supplement(
    records: list[dict],
    row: dict,
    fields: dict,
    first: int,
    last: int,
    *,
    notes="",
    linked_event_id="",
    deleted=False,
) -> list[dict]:
    if not int(row["start_frame"]) <= first <= last <= int(row["end_frame"]):
        raise ValueError("补充范围必须位于选中旧标注区间内。")
    validate_fields(fields)
    result = deepcopy(records)
    item = {"start_frame": first, "end_frame": last, "fields": deepcopy(fields), "notes": notes}
    if linked_event_id:
        item["linked_event_id"] = linked_event_id
    if deleted:
        item["deleted"] = True
    result[row["_legacy_index"]].setdefault("supplements", []).append(item)
    return result


def candidate(
    row: dict,
    fields: dict,
    first: int,
    last: int,
    *,
    fps: float,
    clip_id: str,
    camera_id: str,
    notes="",
) -> dict:
    validate_fields(fields)
    subject = fields.get("subject_id") or None
    dimension = fields.get("dimension")
    if dimension == "posture":
        specific = {"posture": fields.get("posture"), "behavior_type": fields.get("posture")}
    elif dimension == "relation":
        specific = {
            "predicate": fields.get("predicate"),
            "object_id": fields.get("object_id"),
            "object_class": (catalog.row_definition(fields) or {}).get("target_class")
            or data.BEHAVIOR_TARGET_CLASSES.get(fields.get("predicate")),
            "state": fields.get("state"),
            "behavior_type": fields.get("predicate"),
        }
    else:
        raise ValueError("请选择个体姿态或交互关系，具体字段可留空。")
    result = dict(
        specific,
        event_id=uuid.uuid4().hex,
        dimension=dimension,
        track_id=subject.removeprefix("pig:") if subject else None,
        subject_id=subject,
        clip_id=clip_id,
        clip_filename=clip_id,
        camera_id=camera_id,
        fps=str(fps),
        start_frame=str(first),
        end_frame=str(last),
        start_sec=f"{(first - 1) / fps:.6f}",
        end_sec=f"{(last - 1) / fps:.6f}",
        source="manual_legacy",
        review_status="confirmed",
        confidence=row.get("confidence") or "high",
        annotator="",
        notes=notes,
        legacy_origin_id=row.get("_legacy_identity") or row.get("legacy_origin_id", ""),
        original_behavior=row.get("original_behavior") or row["behavior_type"],
    )
    if fields.get("label_definition"):
        result["label_definition"] = catalog.row_definition(fields)
    if not data.annotation_complete(result):
        result["completion_status"] = "needs_completion"
    return result


def partial_views(rows: list[dict]) -> list[dict]:
    """Editable UI views; storage remains in the native posture/relation arrays."""
    result = []
    for row in rows:
        fields = {
            key: row.get(key) or None
            for key in ("dimension", "subject_id", "posture", "predicate", "object_id", "state")
        }
        if row.get("label_definition"):
            fields["label_definition"] = catalog.row_definition(row)
        result.append(
            dict(
                row,
                dimension="partial_annotation",
                subject_id=fields["subject_id"] or "",
                track_id=row.get("track_id") or "",
                behavior_type=row.get("original_behavior") or row.get("behavior_type") or "",
                object_id=row.get("object_id") or "",
                _completion=fields,
            )
        )
    return result


def remaining_parts(row: dict, first: int, last: int, fps: float) -> list[dict]:
    start, end = int(row["start_frame"]), int(row["end_frame"])
    if not start <= first <= last <= end:
        raise ValueError("修改范围必须位于选中标注区间内。")
    result = []
    for a, b in ((start, first - 1), (last + 1, end)):
        if a <= b:
            result.append(
                dict(
                    row,
                    event_id=uuid.uuid4().hex,
                    start_frame=str(a),
                    end_frame=str(b),
                    start_sec=f"{(a - 1) / fps:.6f}",
                    end_sec=f"{(b - 1) / fps:.6f}",
                )
            )
    return result
