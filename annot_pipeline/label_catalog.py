"""Portable, validated custom ethograms; never mutate the built-in vocabulary."""

from __future__ import annotations

import colorsys
import hashlib
import json
import re
from pathlib import Path

RESERVED = {
    "lateral_lying",
    "sternal_lying",
    "dog_sitting",
    "standing",
    "unknown",
    "drinking_from",
    "feeding_from",
    "attacking",
    "walking",
    "lying",
    "feeding",
    "drinking",
    "linger_no_behavior",
    "present",
    "absent",
    "none",
    "null",
}
TARGETS = {"none": "无需客体（个体行为）", "pig": "另一头猪", "feeder": "食槽", "drinker": "饮水器"}
SCHEMA = "pig-label-catalog/1.0"


def builtin_definitions(*, include_activities=True):
    from annot_pipeline.annotations import ACTIVITY_DEFINITIONS, BEHAVIOR_TARGET_CLASSES
    from annot_pipeline.label_definitions import POSTURE_DEFINITIONS, RELATION_DEFINITIONS

    entries_by_dimension = [("posture", POSTURE_DEFINITIONS), ("relation", RELATION_DEFINITIONS)]
    if include_activities:
        entries_by_dimension.append(("relation", ACTIVITY_DEFINITIONS))

    return [
        dict(
            key=key,
            dimension=dimension,
            name_zh=item["name"],
            name_en=item.get("name_en", key.replace("_", " ").title()),
            definition=item["definition"],
            target_class=BEHAVIOR_TARGET_CLASSES.get(key, "none"),
        )
        for dimension, entries in entries_by_dimension
        for key, item in entries.items()
    ]


def english_key(name):
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def category_color(key):
    hue = int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") % 360 / 360
    return "#" + "".join(f"{round(c * 255):02x}" for c in colorsys.hsv_to_rgb(hue, 0.46, 1.0))


def _identity(value):
    if not isinstance(value, dict):
        raise ValueError("标签或目标类型定义必须是对象。")
    result = {}
    for key, title, maximum in (
        ("key", "英文标识", 64),
        ("name_zh", "中文名称", 40),
        ("name_en", "英文名称", 80),
        ("definition", "定义/判定标准", 4000),
    ):
        text = value.get(key)
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > maximum:
            raise ValueError(f"请填写{title}，最多 {maximum} 字符。")
        result[key] = text.strip()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", result["key"]):
        raise ValueError("英文标识须以小写字母开头，只含小写字母、数字和下划线。")
    if not re.search(r"[\u3400-\u9fff]", result["name_zh"]):
        raise ValueError("中文名称中须包含中文。")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _'()/-]*", result["name_en"]):
        raise ValueError("英文名称须以英文字母开头，使用英文、数字、空格或常用英文分隔符。")
    return result


def validate_target(value):
    from annot_pipeline.facility_labels import FACILITY_CLASSES

    item = _identity(value)
    reserved = set(FACILITY_CLASSES) | set(TARGETS) | {"pigs", "piglet", "swine", "猪", "猪只"}
    if (
        item["key"] in reserved
        or english_key(item["name_en"]) in reserved
        or item["name_zh"] in reserved | set(TARGETS.values())
    ):
        raise ValueError("目标类型不能与内置类别或猪只类别重复。")
    return item


def validate_definition(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError("自定义标签定义不是有效 JSON。") from exc
    result = _identity(value)
    if result["key"] in RESERVED:
        raise ValueError("英文标识不能与内置标签重复。")
    if "revision" in value:
        revision = value["revision"]
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{32}", revision):
            raise ValueError("标签版本无效。")
        result["revision"] = revision
    from annot_pipeline.annotations import POSTURES, PREDICATES

    # Preserve previously saved custom Sleeping definitions when adding this
    # built-in activity. New additions use validate_new_definition below.
    builtin_names = {name for _key, name in POSTURES + PREDICATES}
    builtin_names.update(re.split(r"[（(]", name)[0] for name in list(builtin_names))
    if result["name_zh"] in builtin_names or any(
        result["name_zh"] == item["name_zh"]
        or result["name_en"].casefold() == item["name_en"].casefold()
        for item in builtin_definitions(include_activities=False)
    ):
        raise ValueError("中文或英文名称与内置标签重复。")
    if not isinstance(value.get("dimension"), str) or value["dimension"] not in {
        "posture",
        "relation",
    }:
        raise ValueError("请选择姿态或行为。")
    result["dimension"] = value["dimension"]
    target = value.get("target_class", "none")
    if not isinstance(target, str) or (result["dimension"] == "posture" and target != "none"):
        raise ValueError("标签目标类型无效。")
    if target not in TARGETS:
        spec = validate_target(value.get("target_definition"))
        if spec["key"] != target:
            raise ValueError("目标类型与定义不一致。")
        result["target_definition"] = spec
    result["target_class"] = target
    color = value.get("color") or category_color(result["key"])
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("标签颜色无效。")
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    luminance = sum(
        (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) * w
        for c, w in zip(channels, (0.2126, 0.7152, 0.0722), strict=True)
    )
    if (luminance + 0.05) / (0.014 + 0.05) < 4.5:
        raise ValueError("标签颜色过暗，须保证与深色文字至少 4.5:1 对比度。")
    result["color"] = color.lower()
    return result


def validate_new_definition(value):
    result = validate_definition(value)
    if any(
        result["key"] == item["key"]
        or result["name_zh"] == item["name_zh"]
        or result["name_en"].casefold() == item["name_en"].casefold()
        for item in builtin_definitions()
    ):
        raise ValueError("英文标识、中文或英文名称与内置标签重复。")
    return result


def merge_definitions(*collections):
    result = {}
    for collection in collections:
        if not isinstance(collection, list):
            raise ValueError("标签定义必须是列表。")
        for raw in collection:
            item = validate_definition(raw)
            previous = result.get(item["key"])
            if previous and previous != item:
                raise ValueError(f"标签 {item['key']} 存在不同定义；请核对项目标签库与标注文件。")
            if not previous and any(
                other["name_zh"] == item["name_zh"]
                or other["name_en"].casefold() == item["name_en"].casefold()
                for other in result.values()
            ):
                raise ValueError("中文或英文名称与已有自定义标签重复。")
            result[item["key"]] = item
    return list(result.values())


def row_definition(row):
    raw = row.get("label_definition")
    if not raw:
        return None
    item = validate_definition(raw)
    fields = row.get("_completion", row)
    dimension = fields.get("dimension")
    key = fields.get("posture") if dimension == "posture" else fields.get("predicate")
    if key != item["key"] or dimension != item["dimension"]:
        raise ValueError("标签值、标注类型与自定义定义不一致。")
    return item


def target_required(row):
    item = row_definition(row)
    if item:
        return item["dimension"] != "relation" or item["target_class"] != "none"
    from annot_pipeline.annotations import BEHAVIOR_TARGET_CLASSES

    fields = row.get("_completion", row)
    return (
        fields.get("dimension") != "relation"
        or BEHAVIOR_TARGET_CLASSES.get(fields.get("predicate")) != "none"
    )


def label_name(row):
    item = row_definition(row)
    return item["name_zh"] if item else ""


def embedded_definitions(rows):
    """Each revision has a single immutable definition in a portable clip."""
    versions, latest = {}, {}
    for row in rows:
        item = row_definition(row)
        if not item:
            continue
        version = (item["key"], item.get("revision"))
        if versions.setdefault(version, item) != item:
            raise ValueError(f"标签 {item['key']} 存在不同定义，请核对标注文件。")
        latest[item["key"]] = item
    return list(latest.values())


def library(labels, targets=(), removed=()):
    types = []
    for raw in targets:
        item = validate_target(raw)
        if any(
            t["key"] == item["key"]
            or t["name_zh"] == item["name_zh"]
            or t["name_en"].casefold() == item["name_en"].casefold()
            for t in types
        ):
            raise ValueError("目标类型标识、中文名或英文名重复。")
        types.append(item)
    definitions = merge_definitions(labels)
    for label in definitions:
        if label.get("target_definition") and label["target_definition"] not in types:
            raise ValueError(f"标签「{label['name_zh']}」仍引用该目标类型。")
    if not all(isinstance(key, str) for key in removed):
        raise ValueError("已移除标签列表无效。")
    return dict(
        schema_version=SCHEMA,
        labels=definitions,
        target_types=types,
        removed_labels=sorted(set(removed) - {d["key"] for d in definitions}),
    )


def read_library(path: Path):
    if not path.exists():
        return library([])
    with path.open(encoding="utf-8-sig") as handle:
        document = json.load(handle)
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA:
        raise ValueError("项目标签库格式无效，未改动原文件。")
    if not all(
        isinstance(document.get(key, []), list) for key in ("target_types", "removed_labels")
    ):
        raise ValueError("项目标签库格式无效，未改动原文件。")
    return library(
        document.get("labels"), document.get("target_types", []), document.get("removed_labels", [])
    )


def write_library(path: Path, document, *, expected):
    from annot_pipeline.annotations import atomic_json

    if read_library(path) != expected:
        raise ValueError("项目标签库已被其他窗口修改，请关闭并重新打开标签管理后再试。")
    atomic_json(path, document)


def read_catalog(path: Path):
    return read_library(path)["labels"]


def write_catalog(path: Path, definitions, *, expected):
    current = read_library(path)
    if current["labels"] != expected:
        raise ValueError("项目标签库已被其他窗口修改，请重新打开标签管理。")
    updated = library(definitions, current["target_types"], current["removed_labels"])
    write_library(path, updated, expected=current)
