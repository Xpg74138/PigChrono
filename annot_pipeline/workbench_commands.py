"""Atomic annotation edits and bounded, per-clip document history."""

from __future__ import annotations

import json
import uuid
import zlib
from copy import deepcopy

from annot_pipeline import annotations as data
from annot_pipeline import legacy_annotations as legacy


class DocumentHistory:
    def __init__(self, limit=100, byte_limit=64 * 1024 * 1024):
        self.limit = limit
        self.byte_limit = byte_limit
        self.entries = []
        self.cursor = 0

    def clear(self):
        self.entries.clear()
        self.cursor = 0

    def record(self, before, after):
        if before == after:
            return
        del self.entries[self.cursor :]

        def pack(value):
            return zlib.compress(json.dumps(value, ensure_ascii=False).encode(), 1)

        self.entries.append((pack(before), pack(after)))
        while len(self.entries) > 1 and (
            len(self.entries) > self.limit
            or sum((len(a) + len(b) for a, b in self.entries)) > self.byte_limit
        ):
            self.entries.pop(0)
        self.cursor = len(self.entries)

    def peek(self, redo=False):
        index = self.cursor if redo else self.cursor - 1
        if not 0 <= index < len(self.entries):
            return None
        return json.loads(zlib.decompress(self.entries[index][1 if redo else 0]))


def editor_view(window, row=None):
    frame = window.frame_index + 1
    if row and row.get("_completion") is not None:
        return deepcopy(row)
    if row:
        subject = row.get("subject_id") or (
            f"pig:{row['track_id']}" if row.get("track_id") else None
        )
        return dict(
            deepcopy(row),
            _completion={
                "dimension": row["dimension"],
                "subject_id": subject,
                "posture": row.get("posture") or None,
                "predicate": row.get("predicate") or None,
                "object_id": row.get("object_id") or None,
                "state": row.get("state") or None,
                **(
                    {"label_definition": deepcopy(row["label_definition"])}
                    if row.get("label_definition")
                    else {}
                ),
            },
        )
    return dict(
        behavior_type="",
        start_frame=str(frame),
        end_frame=str(frame),
        fps=str(window.fps()),
        _completion={
            "dimension": getattr(window, "annotation_dimension", "posture") or "posture",
            "subject_id": f"pig:{window.selected_track_id}" if window.selected_track_id else None,
            "posture": None,
            "predicate": None,
            "object_id": None,
            "state": None,
        },
    )


def interval_error(fields):
    """Required for a new interval. A relation's target may still be unknown."""
    if not fields.get("subject_id"):
        return "请先选择主体猪只。"
    dimension = fields.get("dimension")
    key = {"posture": "posture", "relation": "predicate"}.get(dimension)
    if not key or not fields.get(key):
        return "请先选择姿态或行为标签。"
    if dimension == "relation" and fields.get("state") not in data.STATE_LABELS:
        return "请选择行为判断。"
    return ""


def commit_editor(window):
    editor = window.inline_editor
    if not window.frames:
        raise ValueError("请先打开片段。")
    if window.pending_start:
        raise ValueError("请先结束区间、停止任务并等待当前写入完成。")
    original = editor.row
    fields = editor.fields()
    if not original.get("event_id") and (error := interval_error(fields)):
        raise ValueError(error)
    first, last = editor.bounds()
    whole = editor.scope.currentData() == "segment"
    saved = window.event_row(original.get("event_id", ""))
    original_fields = editor_view(window, saved or original)["_completion"]
    if original.get("event_id") and original_fields.get("dimension") == fields["dimension"]:
        for key in ("posture", "predicate", "state"):
            if original_fields.get(key) and not fields.get(key):
                raise ValueError("标签和行为判断不能清空。要移除标注，请选中区间按 Delete。")
    notes = editor.notes.toPlainText().strip()
    if (
        original.get("event_id")
        and whole
        and (
            fields == original_fields
            or (original.get("dimension") == "legacy_behavior" and fields.get("dimension") is None)
        )
    ):
        return resize_annotation(window, original, first, last, fields=fields, notes=notes)
    candidate = legacy.candidate(
        original,
        fields,
        first,
        last,
        fps=window.fps(),
        clip_id=window.current_clip_id(),
        camera_id=window.camera_id_value,
        notes=notes,
    )
    candidate["source"] = "manual_correction" if original.get("event_id") else "manual"
    size = window.frame_image_size(window.frame_index)
    facilities = window.facilities_at_frame(first, size.width(), size.height())
    pig_ids = set(window.track_summary) | {r.track_id for r in window.visible_tracks()}
    data.validate_event(candidate, pig_ids, facilities, window.duration_seconds())
    complete, partial = (list(window.events), list(window.partial_events))
    old = deepcopy(window.legacy_events)
    event_id = original.get("event_id")
    if original.get("dimension") == "legacy_behavior":
        index = original["_legacy_index"]
        if not 0 <= index < len(old) or legacy.identity(old[index]) != original["_legacy_identity"]:
            raise ValueError("原标注已变化，请重新选中。")
        bounds = (
            (int(original["start_frame"]), int(original["end_frame"])) if whole else (first, last)
        )
        old = legacy.supplement(
            old, original, fields, *bounds, linked_event_id=candidate["event_id"]
        )
    elif event_id:
        actual = next((r for r in complete + partial if r["event_id"] == event_id), None)
        if actual is None:
            raise ValueError("原标注已变化，请重新选中。")
        remaining = [] if whole else legacy.remaining_parts(actual, first, last, window.fps())
        complete = [r for r in complete if r["event_id"] != event_id]
        partial = [r for r in partial if r["event_id"] != event_id]
        (partial if data.is_partial_annotation(actual) else complete).extend(remaining)
    remaining_legacy = [
        dict(r, clip_id=window.current_clip_id())
        for r in legacy.views(old, window.fps(), len(window.frames))
    ]
    if data.overlap_conflict(candidate, complete + partial + remaining_legacy):
        raise ValueError("与已有标注区间冲突，请选中对应条目修改，不会覆盖其他人工标签。")
    if original.get("event_id") and whole:
        check_resize_conflicts(window, original, first, last, fields=fields)
    (partial if data.is_partial_annotation(candidate) else complete).append(candidate)
    corrections = window.correction_log
    if event_id:
        corrections = corrections + [
            {
                "frame": first,
                "scope": editor.scope.currentData(),
                "before": {k: v for k, v in original.items() if not k.startswith("_")},
                "after": dict(candidate),
            }
        ]
    window.commit_annotation_state(
        complete, partial_events=partial, legacy_events=old, corrections=corrections
    )
    window.active_event_id = candidate["event_id"]
    window.selected_track_id = candidate.get("track_id") or ""
    window.locked_fps = window.fps()
    return candidate


def check_resize_conflicts(window, row, first, last, *, fields=None):
    """Only newly covered frames may collide; old overlaps must still be trimmable."""
    if not 1 <= first <= last <= len(window.frames):
        raise ValueError("起止帧必须在当前片段内，且起始帧不晚于终止帧。")
    start, end = (int(row["start_frame"]), int(row["end_frame"]))
    added = [(first, start - 1), (end + 1, last)]
    fields = fields if fields is not None else editor_view(window, row)["_completion"]
    subject = fields.get("subject_id")
    if not subject:
        return
    for other in window.events + window.partial_rows() + window.legacy_rows():
        if other["event_id"] == row["event_id"]:
            continue
        cell = editor_view(window, other)["_completion"]
        if cell.get("subject_id") != subject or cell.get("dimension") != fields.get("dimension"):
            continue
        dimension = fields.get("dimension")
        if dimension is not None and (not data.exclusive_slot(fields, cell)):
            continue
        if dimension is None and other.get("behavior_type") != row.get("behavior_type"):
            continue
        a, b = (int(other["start_frame"]), int(other["end_frame"]))
        if any((x <= y and x <= b and (y >= a) for x, y in added)):
            raise ValueError(f"新增范围与另一条标注 #{a}–{b} 冲突；未覆盖或移动其他区间。")


def resize_annotation(window, row, first, last, *, fields=None, notes=None):
    """Replace the selected interval atomically; preview never mutates saved rows."""
    if window.pending_start:
        raise ValueError("请先结束区间并停止当前任务。")
    actual = window.event_row(row.get("event_id", ""))
    if actual is None or any(actual.get(k) != row.get(k) for k in ("start_frame", "end_frame")):
        raise ValueError("选中的标注已变化，请重新选中。")
    fields = fields if fields is not None else editor_view(window, row)["_completion"]
    check_resize_conflicts(window, row, first, last, fields=fields)
    notes = row.get("notes", "") if notes is None else notes
    complete, partial, old = (
        list(window.events),
        list(window.partial_events),
        deepcopy(window.legacy_events),
    )
    if row.get("dimension") == "legacy_behavior":
        index = row["_legacy_index"]
        if not 0 <= index < len(old) or legacy.identity(old[index]) != row["_legacy_identity"]:
            raise ValueError("原旧标注已变化，请重新选中。")
        if fields.get("dimension") is None:
            replacement = {k: v for k, v in old[index].items() if k != "supplements"}
            replacement.update(
                fields,
                event_id=uuid.uuid4().hex,
                notes=notes,
                track_id=(fields.get("subject_id") or "").removeprefix("pig:"),
                start_sec=f"{(first - 1) / window.fps():.6f}",
                end_sec=f"{(last - 1) / window.fps():.6f}",
                source="manual_correction",
            )
            old = legacy.supplement(
                old, row, fields, int(row["start_frame"]), int(row["end_frame"]), deleted=True
            )
            old.append(replacement)
            candidate = next(
                r
                for r in legacy.views(old, window.fps(), len(window.frames))
                if r["_legacy_identity"] == legacy.identity(replacement)
            )
        else:
            candidate = legacy.candidate(
                row,
                fields,
                first,
                last,
                fps=window.fps(),
                clip_id=window.current_clip_id(),
                camera_id=window.camera_id_value,
                notes=notes,
            )
            old = legacy.supplement(
                old,
                row,
                fields,
                int(row["start_frame"]),
                int(row["end_frame"]),
                linked_event_id=candidate["event_id"],
            )
            (partial if data.is_partial_annotation(candidate) else complete).append(candidate)
    else:
        candidate = deepcopy(
            next(r for r in complete + partial if r["event_id"] == row["event_id"])
        )
        candidate.update(
            start_frame=str(first),
            end_frame=str(last),
            start_sec=f"{(first - 1) / window.fps():.6f}",
            end_sec=f"{(last - 1) / window.fps():.6f}",
            notes=notes,
        )
        complete = [candidate if r["event_id"] == row["event_id"] else r for r in complete]
        partial = [candidate if r["event_id"] == row["event_id"] else r for r in partial]
    if candidate.get("dimension") != "legacy_behavior":
        candidate.update(source="manual_correction", review_status="confirmed")
    window.commit_annotation_state(
        complete,
        partial_events=partial,
        legacy_events=old,
        corrections=window.correction_log
        + [
            {
                "operation": "resize_interval",
                "before": {k: v for k, v in row.items() if not k.startswith("_")},
                "after": {k: v for k, v in candidate.items() if not k.startswith("_")},
            }
        ],
    )
    window.active_event_id = candidate["event_id"]
    return candidate


def delete_editor_range(window):
    if window.pending_start:
        raise ValueError("请先结束区间并停止当前任务。")
    editor = window.inline_editor
    row = editor.row
    if not row.get("event_id"):
        raise ValueError("请先选中要删除的标注。")
    if window.event_row(row["event_id"]) is None:
        raise ValueError("选中的标注已变化，请重新选中，不会删除其他条目。")
    first, last = (
        (int(row["start_frame"]), int(row["end_frame"]))
        if editor.scope.currentData() == "segment"
        else editor.bounds()
    )
    complete, partial, old = (
        list(window.events),
        list(window.partial_events),
        deepcopy(window.legacy_events),
    )
    if row["dimension"] == "legacy_behavior":
        index = row["_legacy_index"]
        if not 0 <= index < len(old) or legacy.identity(old[index]) != row["_legacy_identity"]:
            raise ValueError("原旧标注已变化，请重新选中，不会删除其他条目。")
        old = legacy.supplement(old, row, row["_completion"], first, last, deleted=True)
    else:
        actual = next((r for r in complete + partial if r["event_id"] == row["event_id"]), None)
        if actual is None:
            raise ValueError("标注已变化，请重新选中。")
        remaining = legacy.remaining_parts(actual, first, last, window.fps())
        complete = [r for r in complete if r["event_id"] != row["event_id"]]
        partial = [r for r in partial if r["event_id"] != row["event_id"]]
        (partial if data.is_partial_annotation(actual) else complete).extend(remaining)
    window.commit_annotation_state(complete, partial_events=partial, legacy_events=old)
    window.active_event_id = ""
