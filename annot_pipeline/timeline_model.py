"""Read-only, subject-centred temporal views; no annotation inference or writes."""

from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline.workbench_theme import annotation_style


def union_ranges(ranges):
    result = []
    for first, last in sorted(ranges):
        if result and first <= result[-1][1] + 1:
            result[-1] = result[-1][0], max(last, result[-1][1])
        else:
            result.append((first, last))
    return result


def build_subject_timeline(rows, subject, fps, total):
    groups = {"posture": [], "relation": []}
    untyped, judgments = [], []
    for row in rows:
        if not subject or str(row.get("track_id", "")) != str(subject):
            continue
        first, last = max(1, int(row["start_frame"])), min(total, int(row["end_frame"]))
        if first > last:
            continue
        style = annotation_style(row)
        duration = (last - first + 1) / fps
        label = style["label"]
        if style["dimension"] == "relation":
            state = style["state"]
            if state != "present":
                label += " · " + data.STATE_LABELS.get(state, "判断待填")
        details = [
            f"猪 {subject} · {label}",
            f"#{first}–{last} · {(first - 1) / fps:.3f}–{(last - 1) / fps:.3f}s",
            f"持续 {duration:.3f}s · {last - first + 1}帧（首尾均包含）",
        ]
        fields = row.get("_completion", row)
        if style["dimension"] == "relation":
            details.append(
                "目标："
                + (
                    fields.get("object_id")
                    or ("待补充" if catalog.target_required(fields) else "无需客体")
                )
            )
        if style["incomplete"]:
            details.append("△ 待补充字段；不会猜测原标签的细分类别")
        if row.get("review_status") == "needs_review":
            details.append("○ 待复核")
        segment = dict(
            style,
            event_id=row["event_id"],
            first=first,
            last=last,
            duration=duration,
            text=f"{label} {duration:.3f}s",
            label=label,
            tooltip="\n".join(details),
            row=row,
        )
        if style["dimension"] == "relation" and style["state"] != "present":
            # Negative/uncertain candidate judgments are not occurring behaviours.
            # Retain them for inspection, but never put them on the activity lane.
            judgments.append(segment)
        elif style["dimension"] in groups:
            groups[style["dimension"]].append(segment)
        else:
            untyped.append(segment)
    gaps, totals, conflicts = {}, {}, {}
    for dimension, entries in groups.items():
        entries.sort(key=lambda s: (s["first"], s["last"], s["event_id"]))
        groups[dimension] = exclusive_segments(entries, dimension, fps)
        conflicts[dimension] = [s for s in groups[dimension] if s.get("conflict")]
        covered = union_ranges([(s["first"], s["last"]) for s in entries])
        gaps[dimension], cursor = [], 1
        for first, last in covered:
            if cursor < first:
                gaps[dimension].append((cursor, first - 1))
            cursor = last + 1
        if cursor <= total:
            gaps[dimension].append((cursor, total))
        totals[dimension] = {}
        for s in groups[dimension]:
            if s.get("conflict"):
                continue  # Contradictory spans are not valid class-duration evidence.
            cell = (s["key"], s["state"])
            totals[dimension].setdefault(cell, []).append((s["first"], s["last"]))
        totals[dimension] = {
            cell: sum(b - a + 1 for a, b in union_ranges(intervals)) / fps
            for cell, intervals in totals[dimension].items()
        }
    return dict(
        groups=groups,
        gaps=gaps,
        row_counts={"posture": 1, "relation": 1},
        totals=totals,
        conflicts=conflicts,
        untyped=untyped,
        judgments=judgments,
    )


def exclusive_segments(entries, dimension, fps):
    """Sweep saved intervals into one lane; never choose a winner or edit data."""
    changes = {}
    for index, segment in enumerate(entries):
        changes.setdefault(segment["first"], []).append((index, True))
        changes.setdefault(segment["last"] + 1, []).append((index, False))
    boundaries, active, spans = sorted(changes), set(), []
    for first, stop in zip(boundaries, boundaries[1:], strict=False):
        for index, entering in changes[first]:
            if entering:
                active.add(index)
            else:
                active.discard(index)
        if not active:
            continue
        indices = tuple(sorted(active))
        if spans and spans[-1][2] == indices and spans[-1][1] + 1 == first:
            spans[-1] = spans[-1][0], stop - 1, indices
        else:
            spans.append((first, stop - 1, indices))
    result = []
    for first, last, indices in spans:
        duration = (last - first + 1) / fps
        sources = [entries[i] for i in indices]
        if len(sources) == 1:
            source = sources[0]
            clipped = (first, last) != (source["first"], source["last"])
            result.append(
                dict(
                    source,
                    first=first,
                    last=last,
                    duration=duration,
                    text=f"{source['label']} {duration:.3f}s",
                    slot=0,
                    clipped=clipped,
                    tooltip=source["tooltip"]
                    + (
                        f"\n此处为无冲突部分 #{first}–{last}；点击编辑原整段，边界在属性栏修改。"
                        if clipped
                        else ""
                    ),
                )
            )
        else:
            title = "姿态" if dimension == "posture" else "发生行为"
            result.append(
                dict(
                    dimension=dimension,
                    key=None,
                    state=None,
                    color="#e2e8f0",
                    label="⚠ 冲突待处理",
                    text=f"⚠ 冲突待处理 {duration:.3f}s",
                    first=first,
                    last=last,
                    duration=duration,
                    slot=0,
                    event_id=f"conflict:{dimension}:{first}:{last}",
                    row={},
                    conflict=True,
                    sources=sources,
                    tooltip=f"⚠ 同一猪的{title}存在重叠标注\n"
                    f"冲突范围 #{first}–{last} · {duration:.3f}s\n"
                    + "\n".join(s["tooltip"] for s in sources)
                    + "\n点击选择原标注，调整起止帧或删除整段；不会自动覆盖人工记录。",
                )
            )
    return result


def current_subject_summary(model, frame):
    parts = []
    for dimension, title in (("posture", "姿态"), ("relation", "行为")):
        active = [s for s in model["groups"][dimension] if s["first"] <= frame <= s["last"]]
        parts.append(title + "：" + (" / ".join(s["text"] for s in active) if active else "未标注"))
    if model["untyped"]:
        parts.append(f"另有{len(model['untyped'])}条类型待定")
    return " | ".join(parts)
