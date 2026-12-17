"""Read-only visualization of grounded, directed annotations (never inferred edges)."""

from __future__ import annotations

import json
import math
from collections import defaultdict

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import QWidget

from annot_pipeline import annotations as data
from annot_pipeline import label_catalog as catalog
from annot_pipeline import legacy_annotations as legacy
from annot_pipeline.workbench_theme import CATEGORY_COLORS, CATEGORY_TEXT, annotation_style

PREDICATE_COLORS = {key: CATEGORY_COLORS[key] for key, _ in data.PREDICATES}
CONFIDENCE_LABELS = {"high": "高置信", "medium": "中置信", "low": "低置信"}
CLASS_LABELS = {"pig": "猪", "drinker": "饮水器", "feeder": "食槽"}


def object_name(obj: dict) -> str:
    name = (obj.get("target_definition") or {}).get(
        "name_zh", CLASS_LABELS.get(obj["label"], obj["label"])
    )
    return f"{name} {obj['instance_id'].split(':', 1)[-1]}"


def review_label(row: dict) -> str:
    # Display imported status metadata without importing an inference pipeline.
    notes = row.get("notes", "")
    if row.get("review_status") == "needs_review":
        if "运动规则待复核：" in notes:
            return "运动规则待复核"
        if notes.startswith("时序待复核："):
            return "时序待复核"
    return "待复核" if row.get("review_status") == "needs_review" else "已确认"


def annotations_at_frame(events: list[dict], objects: list[dict], frame: int, fps: float) -> dict:
    """Use saved events, exact inclusive frames and actual visible instance identities."""
    visible = {obj["instance_id"] for obj in objects}
    result = {"relations": [], "postures": [], "unresolved": []}
    for event in events:
        if event.get("review_status") not in {"confirmed", "needs_review"}:
            continue
        start = int(event.get("start_frame") or round(float(event["start_sec"]) * fps) + 1)
        end = int(event.get("end_frame") or round(float(event["end_sec"]) * fps) + 1)
        if not start <= frame <= end:
            continue
        # Do not paint an unobserved gap in imported/sparse VLM prelabels.
        if event.get("source") == "vlm_prelabel" and event.get("review_status") == "needs_review":
            observed = event.get("observed_frames")
            if observed and frame not in {int(f) for f in json.loads(observed)}:
                continue
        subject = event.get("subject_id") or f"pig:{event['track_id']}"
        activity = event["dimension"] == "relation" and not catalog.target_required(event)
        if subject not in visible or (
            event["dimension"] == "relation"
            and not activity
            and event.get("object_id") not in visible
        ):
            result["unresolved"].append(event)
            continue
        if activity:
            result.setdefault("activities", []).append(event)
        else:
            result["relations" if event["dimension"] == "relation" else "postures"].append(event)
    rank = {"high": 0, "medium": 1, "low": 2}
    result["relations"].sort(key=lambda row: (rank.get(row.get("confidence"), 3), row["event_id"]))
    return result


def filter_relations(
    rows: list[dict], state: str = "present", review: str = "all", subject: str = ""
) -> list[dict]:
    return [
        row
        for row in rows
        if (
            state == "all"
            or row.get("state") == state
            or (state == "not_absent" and row.get("state") != "absent")
        )
        and (review == "all" or row.get("review_status") == review)
        and (not subject or row.get("subject_id") == subject)
    ]


def instance_anchor(obj: dict) -> QPointF:
    """Anchor to the largest SEG part, including concave masks, rather than its box."""
    parts = obj.get("polygons") or ([obj["polygon"]] if obj.get("polygon") else [])
    valid = [part for part in parts if len(part) >= 3]
    if valid:

        def area(part):
            return sum(
                a[0] * b[1] - b[0] * a[1] for a, b in zip(part, part[1:] + part[:1], strict=True)
            )

        part = max(valid, key=lambda part: abs(area(part)))
        signed = area(part)
        polygon = QPolygonF([QPointF(*point) for point in part])
        if abs(signed) > 1e-8:
            centroid = QPointF(
                sum(
                    (a[0] + b[0]) * (a[0] * b[1] - b[0] * a[1])
                    for a, b in zip(part, part[1:] + part[:1], strict=True)
                )
                / (3 * signed),
                sum(
                    (a[1] + b[1]) * (a[0] * b[1] - b[0] * a[1])
                    for a, b in zip(part, part[1:] + part[:1], strict=True)
                )
                / (3 * signed),
            )
            if polygon.containsPoint(centroid, Qt.OddEvenFill):
                return centroid
        bounds = polygon.boundingRect()
        candidates = [
            QPointF(
                bounds.left() + bounds.width() * x / 10, bounds.top() + bounds.height() * y / 10
            )
            for x in range(1, 10)
            for y in range(1, 10)
        ]
        candidates = [point for point in candidates if polygon.containsPoint(point, Qt.OddEvenFill)]
        if candidates:
            center = bounds.center()
            return min(candidates, key=lambda p: (p - center).manhattanLength())
        return QPointF(*part[0])
    x1, y1, x2, y2 = obj["box"]
    return QPointF((x1 + x2) / 2, (y1 + y2) / 2)


def edge_style(row: dict) -> tuple[QColor, Qt.PenStyle]:
    custom = catalog.row_definition(row)
    color = QColor(
        row.get("_display_color")
        or (custom["color"] if custom else CATEGORY_COLORS.get(row.get("predicate"), "#64748b"))
    )
    if row.get("state") == "absent":
        return color, Qt.DashDotLine
    if row.get("state") == "unknown":
        return color, Qt.DotLine
    return color, Qt.DashLine if row.get("review_status") == "needs_review" else Qt.SolidLine


def draw_chip(
    painter: QPainter, text: str, rect: QRectF, color: QColor, *, solid: bool = False
) -> None:
    painter.setPen(QPen(color, 1.3))
    painter.setBrush(color if solid else QColor(15, 23, 42, 232))
    painter.drawRoundedRect(rect, 5, 5)
    painter.setPen(QColor(CATEGORY_TEXT if solid else "#ffffff"))
    painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignCenter, text)
    painter.setBrush(Qt.NoBrush)


def draw_relation_edges(
    painter: QPainter,
    rows: list[dict],
    anchors: dict[str, QPointF],
    bounds: QRectF,
    selected: str = "",
    compact: bool = False,
    node_padding: float = 0,
    medium_font: bool = False,
) -> list[dict]:
    """Draw every filtered edge; separate reciprocal edges and stagger label chips."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setClipRect(bounds)
    font = painter.font()
    font.setPointSize(9)
    font.setWeight(QFont.Medium if medium_font else QFont.Bold)
    painter.setFont(font)
    metrics = QFontMetricsF(font, painter.device())
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(sorted((row["subject_id"], row["object_id"])))].append(row)
    hits, occupied = [], []
    for pair, group in groups.items():
        if pair[0] not in anchors or pair[1] not in anchors:
            continue
        canonical = anchors[pair[1]] - anchors[pair[0]]
        length = math.hypot(canonical.x(), canonical.y())
        normal = (
            QPointF(-canonical.y() / length, canonical.x() / length)
            if length > 1
            else QPointF(0, 1)
        )
        for rank, row in enumerate(group):
            a, b = QPointF(anchors[row["subject_id"]]), QPointF(anchors[row["object_id"]])
            direction = b - a
            distance = math.hypot(direction.x(), direction.y())
            if distance < 1:
                a += QPointF(-6, 0)
                b += QPointF(6, 0)
            elif node_padding:
                unit = direction / distance
                padding = min(node_padding, distance / 3)
                a += unit * padding
                b -= unit * padding
            offset = (rank - (len(group) - 1) / 2) * 48
            control = (a + b) / 2 + normal * offset
            path = QPainterPath(a)
            path.quadTo(control, b)
            color, style = edge_style(row)
            width = 4 if row["event_id"] == selected else 2.5
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(15, 23, 42, 200), width + 2, style, Qt.RoundCap))
            painter.drawPath(path)
            painter.setPen(QPen(color, width, style, Qt.RoundCap))
            painter.drawPath(path)
            tangent = b - path.pointAtPercent(0.94)
            angle = math.atan2(tangent.y(), tangent.x())
            tip = QPolygonF(
                [
                    b,
                    b - QPointF(12 * math.cos(angle - 0.42), 12 * math.sin(angle - 0.42)),
                    b - QPointF(12 * math.cos(angle + 0.42), 12 * math.sin(angle + 0.42)),
                ]
            )
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPolygon(tip)
            text = catalog.label_name(row) or data.LABELS.get(row["predicate"], row["predicate"])
            if not compact:
                text += (
                    f" · {CONFIDENCE_LABELS.get(row.get('confidence'), '置信未知')}"
                    f" · {review_label(row)}"
                )
            if row.get("state") != "present":
                text += f" · {data.STATE_LABELS.get(row.get('state'), '判断未知')}"
            chip_width = min(metrics.horizontalAdvance(text) + 16, max(24, bounds.width() - 8))
            chip_height = metrics.height() + 10
            candidates = []
            for t in (0.45, 0.65, 0.25, 0.8):
                point = path.pointAtPercent(t)
                for shift in (0, -chip_height - 4, chip_height + 4):
                    left = max(
                        bounds.left() + 4,
                        min(point.x() - chip_width / 2, bounds.right() - chip_width - 4),
                    )
                    top = max(
                        bounds.top() + 4,
                        min(point.y() - chip_height / 2 + shift, bounds.bottom() - chip_height - 4),
                    )
                    rect = QRectF(left, top, chip_width, chip_height)
                    candidates.append(rect)
            rect = min(
                candidates,
                key=lambda r: sum(
                    r.intersected(other).width() * r.intersected(other).height()
                    for other in occupied
                ),
            )
            occupied.append(rect)
            draw_chip(
                painter,
                metrics.elidedText(text, Qt.ElideRight, chip_width - 12),
                rect,
                color,
                solid=row.get("_solid_chip", False),
            )
            stroker = QPainterPathStroker()
            stroker.setWidth(12)
            hits.append(
                {
                    "event_id": row["event_id"],
                    "label_rect": rect,
                    "path": stroker.createStroke(path),
                }
            )
    painter.restore()
    return hits


def draw_instance_labels(
    painter: QPainter,
    objects: list[dict],
    postures: list[dict],
    anchors: dict,
    bounds: QRectF,
    show_postures: bool = True,
    color_lookup=None,
) -> None:
    painter.save()
    font = painter.font()
    font.setPointSize(9)
    painter.setFont(font)
    metrics = QFontMetricsF(font, painter.device())
    by_subject = {f"pig:{row['track_id']}": row for row in postures}
    for obj in objects:
        anchor = anchors[obj["instance_id"]]
        text = object_name(obj)
        row = by_subject.get(obj["instance_id"])
        if row and show_postures and color_lookup is None:
            text += f" · {annotation_style(row)['label']} · {review_label(row)}"
        width = min(metrics.horizontalAdvance(text) + 14, bounds.width() - 8)
        left = max(bounds.left() + 4, min(anchor.x() + 8, bounds.right() - width - 4))
        top = max(bounds.top() + 4, min(anchor.y() + 8, bounds.bottom() - metrics.height() - 14))
        draw_chip(
            painter,
            metrics.elidedText(text, Qt.ElideRight, width - 12),
            QRectF(left, top, width, metrics.height() + 8),
            QColor(
                color_lookup(obj)
                if color_lookup
                else ("#38bdf8" if obj["label"] == "pig" else "#fbbf24")
            ),
            solid=color_lookup is not None,
        )
    painter.restore()


def draw_posture_badges(painter, rows, anchors, bounds):
    """Category badges are distinct from pig-ID-coloured identity chips/SEG."""
    painter.save()
    metrics = QFontMetricsF(painter.font(), painter.device())
    result, ranks = [], defaultdict(int)
    for row in rows:
        subject = f"pig:{row['track_id']}"
        if subject not in anchors:
            continue
        style = annotation_style(row)
        text = style["label"] + (" ○待复核" if row.get("review_status") == "needs_review" else " ✓")
        if row.get("dimension") == "relation":
            text = "行为 · " + text
            if row.get("state") != "present":
                text += " · " + data.STATE_LABELS.get(row.get("state"), "判断未知")
        anchor = anchors[subject]
        width = min(metrics.horizontalAdvance(text) + 14, max(24, bounds.width() - 8))
        height = metrics.height() + 8
        left = max(bounds.left() + 4, min(anchor.x() + 8, bounds.right() - width - 4))
        top = max(
            bounds.top() + 4,
            min(anchor.y() + 42 + ranks[subject] * (height + 3), bounds.bottom() - height - 4),
        )
        ranks[subject] += 1
        rect = QRectF(left, top, width, height)
        draw_chip(painter, text, rect, QColor(style["color"]), solid=True)
        result.append(dict(rect=rect, color=style["color"], key=style["key"], subject_id=subject))
    painter.restore()
    return result


def draw_legacy_labels(painter, rows, anchors, bounds, *, posture_subjects=()) -> list[dict]:
    """Keep old labels visible at known subjects, without inventing a target edge."""
    hits, ranks = [], defaultdict(int)
    ranks.update({subject: 1 for subject in posture_subjects})
    painter.save()
    font = painter.font()
    font.setPointSize(9)
    painter.setFont(font)
    metrics = QFontMetricsF(font, painter.device())
    for row in rows:
        subject = row.get("subject_id")
        if subject not in anchors:
            continue
        text = ("旧：" if row["dimension"] == "legacy_behavior" else "") + legacy.label(row)
        fields = row["_completion"]
        if fields.get("dimension") == "relation" and not fields.get("object_id"):
            text += " · 目标待补充"
        elif fields.get("dimension") == "posture" and not fields.get("posture"):
            text += " · 姿态待补充"
        else:
            text += " · 待补充字段"
        anchor = anchors[subject]
        height = metrics.height() + 8
        width = min(metrics.horizontalAdvance(text) + 14, max(24, bounds.width() - 8))
        left = max(bounds.left() + 4, min(anchor.x() + 8, bounds.right() - width - 4))
        top = max(
            bounds.top() + 4,
            min(anchor.y() + 42 + ranks[subject] * (height + 4), bounds.bottom() - height - 4),
        )
        rect = QRectF(left, top, width, height)
        style = annotation_style(row)
        if style["dimension"] == "relation" and style["state"] != "present":
            text += " · " + data.STATE_LABELS.get(style["state"], "判断待填")
        draw_chip(
            painter,
            metrics.elidedText(text, Qt.ElideRight, width - 12),
            rect,
            QColor(style["color"]),
            solid=True,
        )
        hits.append({"label_rect": rect, "path": QPainterPath(), "event_id": row["event_id"]})
        ranks[subject] += 1
    painter.restore()
    return hits


class SceneGraphWidget(QWidget):
    """Small node-edge view of the exact same annotations as the image overlay."""

    eventClicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.objects, self.rows, self.hits = [], [], []
        self.selected = ""
        self.color_lookup = None
        self.setMinimumHeight(220)
        self.setMaximumHeight(300)

    def set_graph(self, objects: list[dict], rows: list[dict], selected: str) -> None:
        self.objects, self.rows, self.selected = objects, rows, selected
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#f8fafc"))
        ids = {row[key] for row in self.rows for key in ("subject_id", "object_id")}
        objects = [obj for obj in self.objects if obj["instance_id"] in ids]
        self.hits = []
        if not objects:
            painter.setPen(QColor("#64748b"))
            painter.drawText(
                self.rect().adjusted(12, 12, -12, -12),
                Qt.AlignCenter | Qt.TextWordWrap,
                "暂无完整关系连线\n缺少主体或目标的旧标注可在表格中补充",
            )
            return
        anchors = {}
        for i, obj in enumerate(objects):
            angle = -math.pi / 2 + 2 * math.pi * i / len(objects)
            anchors[obj["instance_id"]] = QPointF(
                self.width() / 2 + (self.width() / 2 - 56) * math.cos(angle),
                self.height() / 2 + (self.height() / 2 - 32) * math.sin(angle),
            )
        self.hits = draw_relation_edges(
            painter,
            self.rows,
            anchors,
            QRectF(self.rect()),
            self.selected,
            compact=True,
            node_padding=35,
        )
        for obj in objects:
            point = anchors[obj["instance_id"]]
            rect = QRectF(point.x() - 43, point.y() - 15, 86, 30)
            draw_chip(
                painter,
                object_name(obj),
                rect,
                QColor(
                    self.color_lookup(obj)
                    if self.color_lookup
                    else ("#38bdf8" if obj["label"] == "pig" else "#fbbf24")
                ),
                solid=self.color_lookup is not None,
            )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        for hit in reversed(self.hits):
            if hit["label_rect"].contains(event.position()) or hit["path"].contains(
                event.position()
            ):
                self.eventClicked.emit(hit["event_id"])
                return
