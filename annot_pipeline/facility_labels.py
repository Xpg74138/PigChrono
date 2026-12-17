"""Read and propagate fixed facilities in native X-AnyLabeling frame JSONs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import uuid
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from annot_pipeline.annotations import atomic_json
from annot_pipeline.clip_io import clip_directory
from annot_pipeline.label_catalog import validate_target

FACILITY_CLASSES = {
    "feeder": "feeder",
    "feed_trough": "feeder",
    "feeding_trough": "feeder",
    "食槽": "feeder",
    "采食槽": "feeder",
    "饲槽": "feeder",
    "drinker": "drinker",
    "waterer": "drinker",
    "water_dispenser": "drinker",
    "drinking_fountain": "drinker",
    "饮水器": "drinker",
    "饮水槽": "drinker",
}


def facility_class(shape: dict) -> str | None:
    label = str(shape.get("label", "")).strip().casefold()
    if label in FACILITY_CLASSES:
        return FACILITY_CLASSES[label]
    attrs = shape.get("attributes")
    spec = attrs.get("target_definition") if isinstance(attrs, dict) else None
    if spec and shape.get("fixed_facility") and validate_target(spec)["key"] == label:
        return label
    return None


def instance_id(shape: dict) -> str:
    attrs = shape.get("attributes") or {}
    for value in (
        shape.get("facility_id"),
        attrs.get("facility_id"),
        shape.get("group_id"),
        shape.get("id"),
        shape.get("track_id"),
    ):
        if value is not None and str(value).strip():
            return str(value).strip().removeprefix("facility:")
    return ""


def _segments_intersect(a: list, b: list, c: list, d: list) -> bool:
    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def on_segment(p, q, r):
        return min(p[0], q[0]) - 1e-8 <= r[0] <= max(p[0], q[0]) + 1e-8 and (
            min(p[1], q[1]) - 1e-8 <= r[1] <= max(p[1], q[1]) + 1e-8
        )

    x, y, z, w = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
    return (x * y < 0 and z * w < 0) or any(
        (abs(value) < 1e-8 and on_segment(p, q, r))
        for value, p, q, r in ((x, a, b, c), (y, a, b, d), (z, c, d, a), (w, c, d, b))
    )


def normalized_segmentation(facility: dict) -> dict:
    """Require actual polygon vertices; any auxiliary box is derived from the mask."""
    result = deepcopy(facility)
    parts = result.get("polygons") or ([result["polygon"]] if result.get("polygon") else [])
    if not parts:
        raise ValueError("缺少 SEG 多边形；请在首帧沿真实设施边界勾画分割轮廓。")
    try:
        width, height = float(result["image_width"]), float(result["image_height"])
        if not all(math.isfinite(v) and v > 0 for v in (width, height)):
            raise ValueError("参考图尺寸无效。")
        cleaned = []
        for part in parts:
            coords = [[float(p[0]), float(p[1])] for p in part if len(p) == 2]
            if len(coords) != len(part):
                raise ValueError("分割点格式无效。")
            if len(coords) > 1 and coords[0] == coords[-1]:
                coords.pop()
            if len(coords) < 3 or len({tuple(p) for p in coords}) != len(coords):
                raise ValueError("分割轮廓至少需要 3 个不重复的顶点。")
            if not all(
                math.isfinite(x) and math.isfinite(y) and 0 <= x <= width and 0 <= y <= height
                for x, y in coords
            ):
                raise ValueError("分割轮廓超出图像或包含无效坐标。")
            area = (
                abs(
                    sum(
                        coords[i][0] * coords[(i + 1) % len(coords)][1]
                        - coords[(i + 1) % len(coords)][0] * coords[i][1]
                        for i in range(len(coords))
                    )
                )
                / 2
            )
            if area < 1e-6:
                raise ValueError("分割轮廓面积为零，请重新勾画。")
            for i in range(len(coords)):
                for j in range(i + 1, len(coords)):
                    if j == i + 1 or (i == 0 and j == len(coords) - 1):
                        continue
                    if _segments_intersect(
                        coords[i],
                        coords[(i + 1) % len(coords)],
                        coords[j],
                        coords[(j + 1) % len(coords)],
                    ):
                        raise ValueError("分割轮廓存在交叉或重叠边，请调整顶点。")
            cleaned.append(coords)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("分割点或参考图尺寸格式无效。") from exc
    joined = [point for part in cleaned for point in part]
    result.update(
        polygon=cleaned[0],
        polygons=cleaned,
        box=[
            min(p[0] for p in joined),
            min(p[1] for p in joined),
            max(p[0] for p in joined),
            max(p[1] for p in joined),
        ],
        needs_segmentation=False,
    )
    return result


def read_facilities(payload: dict, width: int, height: int, camera_id: str) -> list[dict]:
    """Facility IDs are independent of pig group IDs; preserve polygon geometries."""
    found: dict[str, dict] = {}
    counts: dict[str, int] = {}
    for shape_index, shape in enumerate(payload.get("shapes", [])):
        if not isinstance(shape, dict) or not (category := facility_class(shape)):
            continue
        attrs = shape.get("attributes") or {}
        camera = shape.get("camera_id", attrs.get("camera_id"))
        if camera and camera != camera_id:
            continue
        points = shape.get("points")
        try:
            coords = [[float(p[0]), float(p[1])] for p in points]
        except (TypeError, ValueError, IndexError):
            continue
        if len(coords) < 2 or not all(math.isfinite(v) for p in coords for v in p):
            continue
        xs, ys = [p[0] for p in coords], [p[1] for p in coords]
        box = [min(xs), min(ys), max(xs), max(ys)]
        if not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
            continue
        counts[category] = counts.get(category, 0) + 1
        name = instance_id(shape) or f"{category}_{counts[category]}"
        if name in found and found[name]["class"] != category:
            raise ValueError(f"设施 ID {name} 同时用于不同类别，请先修正首帧设施 ID。")
        facility = found.setdefault(
            name,
            {
                "instance_id": name,
                "class": category,
                "box": box,
                "image_width": width,
                "image_height": height,
                "confirmed": True,
                "group_id": shape.get("group_id"),
                "geometry_source": "frame_annotation",
            },
        )
        facility.setdefault("source_shape_indices", []).append(shape_index)
        if category not in FACILITY_CLASSES:
            facility["target_definition"] = validate_target(attrs["target_definition"])
        if shape.get("shape_type") == "rectangle":
            facility["box"] = box
        elif shape.get("shape_type") == "polygon" and len(coords) >= 3:
            parts = facility.setdefault("polygons", [])
            parts.append(coords)
            facility["polygon"] = parts[0]
            joined = [point for part in parts for point in part]
            facility["box"] = [
                min(p[0] for p in joined),
                min(p[1] for p in joined),
                max(p[0] for p in joined),
                max(p[1] for p in joined),
            ]
    result = []
    for facility in found.values():
        try:
            result.append(normalized_segmentation(facility))
        except ValueError as exc:
            result.append(
                dict(
                    facility, confirmed=False, needs_segmentation=True, segmentation_error=str(exc)
                )
            )
    return result


def validate_templates(facilities: list[dict]) -> list[dict]:
    confirmed = [deepcopy(f) for f in facilities if f.get("confirmed")]
    if not confirmed:
        raise ValueError("尚无已确认设施；请先在首帧标注食槽或饮水器。")
    names = set()
    for f in confirmed:
        name = str(f.get("instance_id", "")).strip()
        if not name or ":" in name or name in names:
            raise ValueError("设施类别或实例 ID 无效 / 重复。")
        if f.get("class") not in {"feeder", "drinker"}:
            if validate_target(f.get("target_definition"))["key"] != f.get("class"):
                raise ValueError("设施类别与目标定义不匹配。")
        f["instance_id"] = name
        names.add(name)
        try:
            f.update(normalized_segmentation(f))
        except ValueError as exc:
            raise ValueError(f"设施 {name}：{exc}") from exc
    return confirmed


def _shapes(template: dict, group_id: int, camera_id: str, base: dict | None) -> list[dict]:
    parts = template["polygons"]
    result = []
    for points in parts:
        shape = deepcopy(base or {})
        shape.pop("bbox", None)
        shape.pop("box", None)
        shape.update(
            label=template["class"],
            points=points,
            shape_type="polygon",
            group_id=group_id,
            facility_id=template["instance_id"],
            camera_id=camera_id,
            fixed_facility=True,
        )
        shape["flags"] = dict(shape.get("flags") or {}, fixed_facility=True)
        shape["attributes"] = dict(
            shape.get("attributes") or {},
            facility_id=template["instance_id"],
            camera_id=camera_id,
            fixed_facility=True,
        )
        shape.setdefault("description", "")
        if template.get("target_definition"):
            shape["attributes"]["target_definition"] = template["target_definition"]
        shape.setdefault("difficult", False)
        result.append(shape)
    return result


def _atomic_bytes(path: Path, raw: bytes) -> None:
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, prefix=".pigchrono-", delete=False
        ) as fh:
            name = fh.name
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            os.chmod(name, path.stat().st_mode & 0o777)
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


@dataclass
class PropagationResult:
    total: int
    changed: int
    created: int
    backup_dir: Path | None


def propagate_facilities(
    images: list[Path],
    facilities: list[dict],
    camera_id: str,
    progress: Callable[[int, int], None] | None = None,
    *,
    removed: frozenset[tuple[str, str]] = frozenset(),
) -> PropagationResult:
    """Preflight the entire clip, back up exact bytes, then atomically update each JSON.

    Original pig shapes, masks, attributes, imageData and unrelated metadata are preserved.
    Repeating the same synchronization is a no-op. Original JSONs can be recovered from
    the manifest/backup; on a write error, changed files are rolled back when unchanged
    by another writer. No files outside the explicit image list are considered.
    """
    templates = validate_templates(facilities) if facilities or not removed else []
    if not images:
        raise ValueError("没有可同步的帧。")
    directory = clip_directory(images[0].parent)
    if len({p.stem for p in images}) != len(images) or any(
        p.parent != images[0].parent for p in images
    ):
        raise ValueError("帧列表存在重名或跨目录，无法确定对应 JSON。")
    snapshots = []
    used_ids = set()
    candidates: dict[str, set[int]] = {}
    version = None
    for image in images:
        target = image.with_suffix(".json")
        if target.is_symlink():
            raise ValueError(f"{target.name} 是符号链接，请使用独立 JSON 文件后再同步。")
        with Image.open(image) as source:
            width, height = source.size
        for f in templates:
            if (f["image_width"], f["image_height"]) != (width, height):
                raise ValueError(
                    f"{image.name} 的尺寸与首帧设施不同；固定设施只能在同机位同尺寸帧中扩展。"
                )
        raw = target.read_bytes() if target.exists() else None
        try:
            payload = (
                json.loads(raw.decode("utf-8-sig"))
                if raw is not None
                else {
                    "flags": {},
                    "shapes": [],
                    "imagePath": image.name,
                    "imageData": None,
                    "imageWidth": width,
                    "imageHeight": height,
                }
            )
        except (ValueError, UnicodeError) as exc:
            raise ValueError(f"{target.name} 不是有效 JSON，未修改任何标注。") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("shapes"), list):
            raise ValueError(f"{target.name} 缺少有效 shapes 数组，未修改任何标注。")
        if (
            payload.get("imageWidth", width) != width
            or payload.get("imageHeight", height) != height
        ):
            raise ValueError(f"{target.name} 中的图像尺寸与图片不符，未修改任何标注。")
        version = version or payload.get("version")
        resolved = {
            index: f["instance_id"]
            for f in read_facilities(payload, width, height, camera_id)
            for index in f["source_shape_indices"]
        }
        for index, shape in enumerate(payload["shapes"]):
            if not isinstance(shape, dict):
                continue
            attrs = shape.get("attributes") or {}
            shape_camera = shape.get("camera_id", attrs.get("camera_id"))
            if facility_class(shape) and shape_camera and shape_camera != camera_id:
                raise ValueError(
                    f"{target.name} 含其他机位 {shape_camera} 的设施，不能跨机位同步。"
                )
            group = shape.get("group_id")
            if isinstance(group, str) and group.strip().isdigit():
                group = int(group)
            if type(group) is int:
                name = resolved.get(index, instance_id(shape))
                if facility_class(shape) and name in {f["instance_id"] for f in templates}:
                    candidates.setdefault(name, set()).add(group)
                else:
                    used_ids.add(group)
        snapshots.append((target, raw, payload, resolved))
    groups = {}
    for f in templates:
        preferred = candidates.get(f["instance_id"], set())
        group = next(iter(preferred)) if len(preferred) == 1 else f.get("group_id")
        if type(group) is not int or group in used_ids:
            digest = hashlib.sha256(f"{camera_id}:{f['instance_id']}".encode()).hexdigest()
            group = 1_000_000_000 + int(digest[:8], 16) % 1_000_000_000
            while group in used_ids:
                group += 1
        groups[f["instance_id"]] = group
        used_ids.add(group)
    plans = []
    template_ids = {f["instance_id"] for f in templates}
    for target, raw, original, resolved in snapshots:
        payload = deepcopy(original)
        preserved, bases = [], {}
        for index, shape in enumerate(payload["shapes"]):
            if not isinstance(shape, dict) or not facility_class(shape):
                preserved.append(shape)
                continue
            name = resolved.get(index, instance_id(shape))
            if (name, facility_class(shape)) in removed:
                continue
            if name in template_ids:
                template = next(f for f in templates if f["instance_id"] == name)
                if facility_class(shape) != template["class"]:
                    raise ValueError(f"{target.name} 中设施 {name} 的类别冲突，未修改任何标注。")
                bases[name] = shape
            else:
                preserved.append(shape)
        for f in templates:
            preserved.extend(
                _shapes(f, groups[f["instance_id"]], camera_id, bases.get(f["instance_id"]))
            )
        payload["shapes"] = preserved
        if raw is None and not templates:
            continue
        if raw is None and version:
            payload["version"] = version
        if payload != original:
            updated = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode()
            plans.append((target, raw, updated))
    if not plans:
        return PropagationResult(len(images), 0, 0, None)
    backup = directory.parent / f"{directory.name}__facility_backups" / uuid.uuid4().hex[:12]
    backup.mkdir(parents=True)
    manifest = {"status": "prepared", "camera_id": camera_id, "facilities": templates, "files": []}
    manifest["removed"] = sorted(removed)
    for target, raw, updated in plans:
        saved = backup / target.name
        if raw is not None:
            _atomic_bytes(saved, raw)
        manifest["files"].append(
            {
                "path": str(target.resolve()),
                "backup": str(saved.resolve()) if raw is not None else None,
                "original_sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None,
                "updated_sha256": hashlib.sha256(updated).hexdigest(),
            }
        )
    atomic_json(backup / "manifest.json", manifest)
    written = []
    try:
        for i, (target, raw, updated) in enumerate(plans, 1):
            current = target.read_bytes() if target.exists() else None
            if current != raw:
                raise ValueError(f"{target.name} 同步期间被其他程序修改，已停止同步。")
            _atomic_bytes(target, updated)
            written.append((target, raw, updated))
            if progress:
                progress(i, len(plans))
        manifest["status"] = "completed"
        atomic_json(backup / "manifest.json", manifest)
    except Exception as exc:
        conflicts = []
        for target, raw, updated in reversed(written):
            try:
                if target.read_bytes() != updated:
                    conflicts.append(target.name)
                elif raw is None:
                    target.unlink()
                else:
                    _atomic_bytes(target, raw)
            except OSError:
                conflicts.append(target.name)
        manifest.update(status="failed", error=str(exc), rollback_conflicts=conflicts)
        atomic_json(backup / "manifest.json", manifest)
        raise ValueError(f"设施同步失败：{exc}；原文件备份：{backup}") from exc
    return PropagationResult(
        len(images), len(plans), sum(raw is None for _, raw, _ in plans), backup
    )
