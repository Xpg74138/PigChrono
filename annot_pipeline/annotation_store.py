"""One editable annotation document per clip; legacy CSVs are read-only inputs."""

from __future__ import annotations

import csv
import io
import json
import math
from copy import deepcopy
from pathlib import Path

from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline.clip_io import file_path, legacy_exists, retry_sharing_errors

SCHEMA_VERSION = "pig-annotations/1.0"
NUMBERS = {
    "start_frame": int,
    "end_frame": int,
    "observed_frame": int,
    "start_sec": float,
    "end_sec": float,
    "fps": float,
}
ARRAYS = {"request_ids", "observed_frames"}


def paths(prefix: Path) -> dict[str, Path]:
    return {
        key: prefix.with_name(prefix.name + suffix)
        for key, suffix in {
            "annotations": "__annotations.json",
            "posture": "__posture_events.csv",
            "relation": "__relation_events.csv",
            "legacy": "__behavior_events.csv",
            "meta": "__annotation_meta.json",
            "manual_corrections": "__manual_corrections.json",
        }.items()
    }


def read_csv(path: Path) -> list[dict]:
    if not legacy_exists(path):
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    if any(None in row for row in rows):
        raise ValueError(f"CSV 列数不一致：{path.name}")
    return rows


def _record(row: dict) -> dict:
    record = {}
    for key, value in row.items():
        if key.startswith("_") or key in {"dimension", "behavior_type"}:
            continue
        if value == "" or value is None:
            if data.is_partial_annotation(row) and key in {
                "track_id",
                "subject_id",
                "posture",
                "predicate",
                "object_id",
                "object_class",
                "state",
            }:
                record[key] = None
            continue
        if key in NUMBERS:
            numeric = float(value)
            if not math.isfinite(numeric) or (NUMBERS[key] is int and not numeric.is_integer()):
                raise ValueError(f"无效数值：{key}={value}")
            value = NUMBERS[key](numeric)
        elif key in ARRAYS and isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                pass  # Preserve older free-text provenance rather than losing it.
            else:
                if isinstance(parsed, list):
                    value = parsed
        elif key == "label_definition":
            value = catalog.validate_definition(value)
        record[key] = value
    return record


def events(document: dict) -> list[dict]:
    result = []
    for key, dimension, fields in (
        ("postures", "posture", data.POSTURE_FIELDS),
        ("relations", "relation", data.RELATION_FIELDS),
    ):
        for record in document[key]:
            row = dict.fromkeys(fields, "")
            for name, value in record.items():
                if name == "label_definition":
                    row[name] = catalog.validate_definition(value)
                elif isinstance(value, (dict, list)):
                    row[name] = json.dumps(value, ensure_ascii=False)
                elif value is not None:
                    if name in {"start_sec", "end_sec"}:
                        row[name] = f"{float(value):.6f}"
                    else:
                        row[name] = str(value)
            row["dimension"] = dimension
            row["behavior_type"] = row[
                "posture" if dimension == "posture" else "predicate"
            ] or row.get("original_behavior", "")
            result.append(row)
    return result


def validate(document: dict) -> None:
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("不支持的统一标注 JSON 格式。")
    for key in ("postures", "relations", "legacy_behaviors", "manual_corrections"):
        values = document.get(key)
        if not isinstance(values, list) or any(not isinstance(v, dict) for v in values):
            raise ValueError(f"统一标注 JSON 的 {key} 必须是对象列表。")
    try:
        fps = float(document["fps"])
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("统一标注 JSON 的 FPS 无效。") from exc
    from annot_pipeline.legacy_annotations import validate_records

    validate_records(document["legacy_behaviors"], fps)
    ids = set()
    rows = events(document)
    catalog.embedded_definitions(rows)
    for row in rows:
        event_id = row.get("event_id")
        if not event_id or event_id in ids:
            raise ValueError("统一标注 JSON 存在空或重复事件 ID。")
        ids.add(event_id)
        partial = data.is_partial_annotation(row)
        custom = catalog.row_definition(row)
        if custom and not partial and row["dimension"] == "relation":
            data.validate_partial_structure(row)
        if partial:
            data.validate_partial_structure(row)
            if data.annotation_complete(row):
                raise ValueError("完整标注不应标记为待补充。")
        if not partial and not row.get("track_id"):
            raise ValueError("统一标注 JSON 缺少主体猪 ID。")
        if (
            not partial
            and row["dimension"] == "posture"
            and row["posture"] not in dict(data.POSTURES)
            and not custom
        ):
            raise ValueError("统一标注 JSON 的姿态无效。")
        if not partial and row["dimension"] == "relation":
            if (row["predicate"] not in data.BEHAVIOR_TARGET_CLASSES and not custom) or row[
                "state"
            ] not in dict(data.STATES):
                raise ValueError("统一标注 JSON 的关系或三态判断无效。")
            if row["subject_id"] != f"pig:{row['track_id']}" or (
                catalog.target_required(row) and not row["object_id"]
            ):
                raise ValueError("统一标注 JSON 的关系端点无效。")
            if not catalog.target_required(row) and (
                row.get("object_id") or row.get("object_class") != "none"
            ):
                raise ValueError("无需客体的行为不能包含目标实例。")
        try:
            first, last = int(row["start_frame"]), int(row["end_frame"])
            start, end = float(row["start_sec"]), float(row["end_sec"])
            if (
                first < 1
                or last < first
                or not all(map(math.isfinite, (start, end)))
                or not 0 <= start <= end
            ):
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise ValueError("统一标注 JSON 的时间区间无效。") from exc


def build(
    *,
    clip_id: str,
    camera_id: str,
    fps: float,
    frame_count: int,
    frames_directory: str,
    event_rows: list[dict],
    legacy_behaviors: list[dict],
    manual_corrections: list[dict] | None = None,
    template: dict | None = None,
) -> dict:
    unknown_dimensions = {r.get("dimension") for r in event_rows} - {"posture", "relation"}
    if unknown_dimensions:
        raise ValueError(f"无法保存未知标注维度：{unknown_dimensions}")
    document = deepcopy(template or {})
    document.update(
        schema_version=SCHEMA_VERSION,
        clip_id=clip_id,
        camera_id=camera_id,
        fps=float(fps),
        frame_count=frame_count,
        frames_directory=frames_directory,
        frame_index_base=1,
        time_origin="first_image",
        interval_end="inclusive",
        postures=[_record(r) for r in event_rows if r["dimension"] == "posture"],
        relations=[_record(r) for r in event_rows if r["dimension"] == "relation"],
        legacy_behaviors=deepcopy(legacy_behaviors),
    )
    if manual_corrections is not None:
        document["manual_corrections"] = deepcopy(manual_corrections)
    else:
        document.setdefault("manual_corrections", [])
    validate(document)
    return document


def read(path: Path) -> dict:
    with file_path(path).open(encoding="utf-8-sig") as handle:
        document = json.load(handle)
    validate(document)
    return document


def write(path: Path, document: dict) -> None:
    validate(document)
    # Serialize before touching the destination. Reject NaN, unsupported objects,
    # etc. instead of replacing an existing human annotation with partial data.
    payload = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    data.atomic_text(file_path(path), payload)


@retry_sharing_errors
def write_checked(path, document, previous, existed):
    # A sharing violation may happen during replace. Recheck the original
    # document on every attempt in case another writer used the interval.
    try:
        current = read(path)
    except FileNotFoundError:
        if existed:
            raise ValueError("标注文件已被其他程序移除，请重新载入。") from None
    else:
        if previous is None:
            raise ValueError("所选目录已有同名标注，请选择其他目录。")
        if current != previous:
            raise ValueError("标注文件已被其他程序修改，请重新载入后编辑，避免覆盖。")
    write(path, document)


@retry_sharing_errors
def load_clip(
    prefix: Path,
    *,
    camera_id="default",
    fps=25.0,
    frame_count=0,
    frames_directory="",
    require_existing=False,
) -> tuple[dict, bool]:
    source = {key: file_path(path) for key, path in paths(prefix).items()}
    try:
        document = read(source["annotations"])
    except FileNotFoundError:
        if require_existing:
            raise ValueError(
                f"找不到另存的标注 {source['annotations']}。请接回数据盘或从文件菜单恢复原目录。"
            ) from None
    else:
        if document.get("clip_id") != prefix.name:
            raise ValueError("统一标注 JSON 的片段 ID 与目录不一致。")
        return document, True
    metadata = {}
    if legacy_exists(source["meta"]):
        with source["meta"].open(encoding="utf-8-sig") as handle:
            metadata = json.load(handle)
        if not isinstance(metadata, dict):
            raise ValueError("旧标注元数据格式无效。")
    rows = data.load_events(source["posture"], "posture") + data.load_events(
        source["relation"], "relation"
    )
    fps_values = {float(r["fps"]) for r in rows if r.get("fps")}
    cameras = {r["camera_id"] for r in rows if r.get("camera_id")}
    fps = next(iter(fps_values)) if len(fps_values) == 1 else metadata.get("fps", fps)
    camera_id = next(iter(cameras)) if len(cameras) == 1 else metadata.get("camera_id", camera_id)
    corrections = []
    if legacy_exists(source["manual_corrections"]):
        with source["manual_corrections"].open(encoding="utf-8-sig") as handle:
            corrections = json.load(handle).get("corrections", [])
    return build(
        clip_id=prefix.name,
        camera_id=camera_id,
        fps=fps,
        frame_count=frame_count,
        frames_directory=frames_directory,
        event_rows=rows,
        legacy_behaviors=read_csv(source["legacy"]),
        manual_corrections=corrections,
    ), False


def write_merged_csv(path: Path, event_rows: list[dict], legacy_behaviors: list[dict]) -> None:
    rows = [dict(row) for row in event_rows] + [
        dict(row, dimension="legacy_behavior") for row in legacy_behaviors
    ]
    fields = list(
        dict.fromkeys(
            [
                "dimension",
                *data.POSTURE_FIELDS,
                *data.RELATION_FIELDS,
                "behavior_type",
                "zone_id",
                "zone_type",
                *(key for row in rows for key in row if not key.startswith("_")),
            ]
        )
    )
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(
        {
            key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
            for key, value in row.items()
        }
        for row in rows
    )
    data.atomic_text(path, output.getvalue())
