#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import math
import os
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

from PIL import Image
from PySide6.QtCore import (
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    QSignalBlocker,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from annot_pipeline.clip_io import clip_directory, file_path, retry_sharing_errors
from annot_pipeline.config import load_config, resolve_project_path
from annot_pipeline.disk_io import run_disk_task
from annot_pipeline.facility_labels import facility_class

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
PLAYBACK_SPEEDS = (0.25, 0.5, 1.0, 1.5, 2.0, 4.0)
CSV_FIELDS = [
    "event_id",
    "clip_id",
    "clip_filename",
    "track_source_file",
    "track_id",
    "behavior_type",
    "zone_id",
    "zone_type",
    "start_sec",
    "end_sec",
    "confidence",
    "annotator",
    "camera_id",
    "notes",
]
EVENT_PALETTE = [
    "#2563eb",
    "#10b981",
    "#f59e0b",
    "#ef4444",
    "#8b5cf6",
    "#06b6d4",
    "#ec4899",
    "#84cc16",
]
BEHAVIORS = [
    ("feeding", "采食"),
    ("drinking", "饮水"),
    ("walking", "行走"),
    ("lying", "躺卧"),
    ("pass_by", "路过"),
    ("linger_no_behavior", "停留无目标行为"),
    ("uncertain", "不确定"),
]
CONFIDENCES = [("high", "高"), ("medium", "中"), ("low", "低")]
BEHAVIOR_LABELS = dict(BEHAVIORS)
CONFIDENCE_LABELS = dict(CONFIDENCES)


@dataclass
class TrackRow:
    frame: int
    track_id: str
    x: float
    y: float
    w: float
    h: float
    points: list[list[float]] | None = None
    polygons: list[list[list[float]]] | None = None


@dataclass
class DisplayGeometry:
    x: float
    y: float
    width: float
    height: float
    scale_x: float
    scale_y: float


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def write_csv_rows(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in CSV_FIELDS})


@retry_sharing_errors
def read_json(path: Path) -> Any:
    try:
        with file_path(path).open("r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def bbox_from_points(points: list[list[float]]) -> tuple[float, float, float, float] | None:
    if not isinstance(points, list) or not points:
        return None
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
    except (TypeError, ValueError, IndexError):
        return None
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def parse_frame_annotation_json(
    path: Path, frame_number: int, pig_labels: list[str] | None = None
) -> list[TrackRow]:
    return parse_frame_shapes(read_json(path), frame_number, pig_labels)


def parse_frame_shapes(payload, frame_number, pig_labels):
    if not isinstance(payload, dict):
        return []
    rectangles: dict[str, tuple[float, float, float, float]] = {}
    fallbacks: dict[str, tuple[float, float, float, float]] = {}
    polygons: dict[str, list[list[list[float]]]] = {}
    accepted = {
        label.strip().casefold()
        for label in (
            pig_labels
            if pig_labels is not None
            else ["pig", "pigs", "swine", "猪", "猪只", "piglet"]
        )
    }
    for shape in payload.get("shapes", []):
        if not isinstance(shape, dict):
            continue
        # Facilities must never be interpreted as pig tracks. Preserve ID zero.
        if str(shape.get("label", "pig")).strip().casefold() not in accepted:
            continue
        track_id_raw = next(
            (shape[k] for k in ("group_id", "id", "track_id") if shape.get(k) is not None), None
        )
        track_id = str(track_id_raw).strip() if track_id_raw is not None else ""
        if not track_id:
            continue
        bbox = bbox_from_points(shape.get("points", []))
        if not bbox:
            continue
        if not all(math.isfinite(v) for v in bbox) or bbox[2] <= 0 or bbox[3] <= 0:
            continue
        shape_type = shape.get("shape_type")
        if shape_type == "rectangle":
            rectangles[track_id] = bbox
        elif shape_type == "polygon" and len(shape["points"]) >= 3:
            polygons.setdefault(track_id, []).append(shape["points"])
            joined = [point for part in polygons[track_id] for point in part]
            fallbacks[track_id] = bbox_from_points(joined)
        elif track_id not in fallbacks:
            fallbacks[track_id] = bbox

    rows: list[TrackRow] = []
    for track_id in sorted(set(rectangles) | set(fallbacks), key=lambda item: (len(item), item)):
        x, y, w, h = rectangles.get(track_id) or fallbacks[track_id]
        parts = polygons.get(track_id, [])
        polygon = parts[0] if parts else None
        rows.append(
            TrackRow(
                frame=frame_number,
                track_id=track_id,
                x=x,
                y=y,
                w=w,
                h=h,
                points=polygon,
                polygons=parts,
            )
        )
    return rows


@dataclass
class FrameAnnotation:
    tracks: list[TrackRow]
    facilities: list[dict]
    labels: list[str]


def read_frame_annotation(image, number, pig_labels):
    path = image.with_suffix(".json")
    try:
        payload = read_json(path) or {}
        if not isinstance(payload, dict) or not isinstance(payload.get("shapes", []), list):
            raise ValueError("SEG 格式无效。")
        tracks = parse_frame_shapes(payload, number, pig_labels)
        shapes = [s for s in payload.get("shapes", []) if isinstance(s, dict)]
        return FrameAnnotation(
            tracks,
            [s for s in shapes if facility_class(s)],
            [] if tracks else sorted({str(s.get("label")) for s in shapes}),
        )
    except (ValueError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError(f"{path.name}：{exc}") from exc


def _images(directory):
    with os.scandir(file_path(directory)) as entries:
        for entry in entries:
            if os.path.splitext(entry.name)[1].lower() in IMAGE_SUFFIXES and entry.is_file():
                yield directory / entry.name


def find_frame_dir(selected_dir: Path) -> Path | None:
    if next(_images(selected_dir), None):
        return selected_dir
    candidate = None
    for child in selected_dir.iterdir():
        try:
            has_images = child.is_dir() and next(_images(child), None)
        except PermissionError:
            # Drive roots can contain protected sibling directories.
            continue
        if has_images:
            if candidate is not None:
                return None
            candidate = child
    return candidate


def open_frames(raw, pig_labels):
    root = clip_directory(Path(raw).expanduser())
    frame_dir = find_frame_dir(root)
    if not frame_dir:
        raise ValueError("请打开包含帧图片的目录，或仅含一个片段的上一级目录。")
    directory = root if frame_dir == root else clip_directory(frame_dir)
    images = sorted(_images(directory))
    if not images or not directory.name:
        raise ValueError("请选择包含帧图片的片段子目录。")
    return (
        root,
        directory,
        images,
        read_qimage(images[0]),
        read_frame_annotation(images[0], 1, pig_labels),
    )


def collect_clip_manifest_rows(workspace_root: Path) -> list[dict[str, str]]:
    manifests = []
    root_manifest = workspace_root / "clip_export_manifest.csv"
    if root_manifest.exists():
        manifests.append(root_manifest)
    manifests.extend(
        sorted(path for path in workspace_root.glob("*/clip_export_manifest.csv") if path.is_file())
    )
    rows: list[dict[str, str]] = []
    for manifest_path in manifests:
        for row in read_csv_rows(manifest_path):
            row = dict(row)
            row["workspace_dir"] = str(manifest_path.parent.resolve())
            rows.append(row)
    return rows


def format_time(seconds: float | str) -> str:
    return f"{float(seconds):.3f}"


def event_id_for(row: dict[str, str]) -> str:
    return "__".join(
        [
            row.get("clip_id", "clip"),
            row.get("track_id", "track"),
            row.get("behavior_type", "behavior"),
            str(round(float(row.get("start_sec", 0)) * 1000)),
            str(round(float(row.get("end_sec", 0)) * 1000)),
        ]
    )


def color_for_track(track_id: str) -> str:
    digits = "".join(ch for ch in str(track_id) if ch.isdigit())
    numeric = int(digits or "1")
    hue = (numeric * 47) % 360
    return f"#{int(255 * abs((hue % 120) - 60) / 60):02x}a832"


def selected_track_color() -> QColor:
    return QColor("#2563eb")


def soften_color(hex_color: str, ratio: float = 0.84) -> QColor:
    color = QColor(hex_color)
    red = int(color.red() + (255 - color.red()) * ratio)
    green = int(color.green() + (255 - color.green()) * ratio)
    blue = int(color.blue() + (255 - color.blue()) * ratio)
    return QColor(red, green, blue)


@retry_sharing_errors
def read_qimage(path: Path, preview_edge: int = 0) -> tuple[QImage, QSize]:
    # Native decoding owns its image buffer and avoids PIL's RGB/bytes/copy
    # round trip. Do not auto-rotate: SEG coordinates refer to source pixels.
    reader = QImageReader(str(path))
    reader.setAutoTransform(False)
    source_size = reader.size()
    if preview_edge and max(source_size.width(), source_size.height()) > preview_edge:
        reader.setScaledSize(source_size.scaled(preview_edge, preview_edge, Qt.KeepAspectRatio))
    image = reader.read()
    if not image.isNull():
        return image, source_size if source_size.isValid() else image.size()
    # Keep formats whose optional Qt codec is unavailable (e.g. some TIFFs).
    with Image.open(file_path(path)).convert("RGB") as image:
        width, height = image.size
        raw = image.tobytes("raw", "RGB")
    return QImage(raw, width, height, width * 3, QImage.Format_RGB888).copy(), QSize(width, height)


def load_qimage(path: Path) -> QImage:
    return read_qimage(path)[0]


class ImagePrefetchSignals(QObject):
    loaded = Signal(int, int, QImage, int, int, object)
    failed = Signal(int, int, str)


class ImagePrefetchWorker(QRunnable):
    def __init__(
        self,
        generation: int,
        frame_index: int,
        image_path: Path,
        *,
        preview: bool = False,
        include_annotation=True,
        pig_labels=None,
    ) -> None:
        super().__init__()
        self.generation = generation
        self.frame_index = frame_index
        self.image_path = image_path
        self.preview = preview
        self.include_annotation = include_annotation
        self.pig_labels = pig_labels
        self.signals = ImagePrefetchSignals()

    def run(self) -> None:
        try:
            image, size = read_qimage(self.image_path, 1280 if self.preview else 0)
            annotation = (
                read_frame_annotation(self.image_path, self.frame_index + 1, self.pig_labels)
                if self.include_annotation
                else None
            )
        except Exception as exc:  # pragma: no cover - defensive path
            self.signals.failed.emit(self.generation, self.frame_index, str(exc))
            return
        self.signals.loaded.emit(
            self.generation, self.frame_index, image, size.width(), size.height(), annotation
        )


class CanvasWidget(QWidget):
    trackClicked = Signal(str)

    def __init__(self, window: BehaviorAnnotatorWindow) -> None:
        super().__init__()
        self.window = window
        self.setMinimumSize(760, 560)
        self.setAutoFillBackground(True)
        self.setObjectName("canvasStage")

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#f3f7fb"))
        if not self.window.frames:
            return
        pixmap, geometry = self.window.get_scaled_pixmap(self.width(), self.height())
        if pixmap.isNull():
            return
        self.window.display_geometry = geometry
        painter.drawPixmap(int(geometry.x), int(geometry.y), pixmap)
        self.window.paint_zones(painter)
        self.window.paint_tracks(painter)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        relation_hit = getattr(self.window, "relation_at_position", None)
        if relation_hit and (event_id := relation_hit(event.position())):
            self.window.activate_visual_relation(event_id)
            return
        track_id = self.window.track_at_position(event.position().x(), event.position().y())
        if track_id:
            self.trackClicked.emit(track_id)


class TimelineWidget(QWidget):
    seekRequested = Signal(float)
    eventSelected = Signal(str)
    pendingDragged = Signal(float)
    eventDragged = Signal(str, str, float)
    dragFinished = Signal()

    def __init__(self, window: BehaviorAnnotatorWindow) -> None:
        super().__init__()
        self.window = window
        self.setMinimumHeight(160)
        self.dragging: dict[str, Any] | None = None
        self.regions: list[dict[str, Any]] = []
        self.setObjectName("timelineStage")

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        self.regions = []
        if not self.window.frames:
            return

        left, right = 22, max(22, self.width() - 22)
        lane_y = {"posture": 58, "relation": 118}
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QPen(QColor("#e2e8f0"), 1))
        tick_count = max(2, min(9, int(self.window.duration_seconds() // 2) + 2))
        for idx in range(tick_count):
            ratio = idx / (tick_count - 1)
            tick_x = left + ratio * (right - left)
            painter.drawLine(QPointF(tick_x, 44), QPointF(tick_x, 130))
            seconds = ratio * self.window.duration_seconds()
            painter.setPen(QColor("#64748b"))
            painter.drawText(
                QRectF(tick_x - 28, 140, 56, 16), Qt.AlignCenter, self.window.short_time(seconds)
            )
            painter.setPen(QPen(QColor("#e2e8f0"), 1))
        base_pen = QPen(QColor("#cbd5e1"), 10)
        base_pen.setCapStyle(Qt.RoundCap)
        for dimension, bar_y in lane_y.items():
            painter.setPen(base_pen)
            painter.drawLine(left, bar_y, right, bar_y)
            painter.setPen(QColor("#475569"))
            painter.drawText(
                QPointF(left, bar_y - 36), "姿态" if dimension == "posture" else "关系"
            )

        rows = self.window.selected_track_events()
        color_map = {
            row["event_id"]: QColor(EVENT_PALETTE[index % len(EVENT_PALETTE)])
            for index, row in enumerate(rows)
        }
        for row in rows:
            dimension = (
                row.get("_completion", {}).get("dimension")
                if row.get("dimension") in {"legacy_behavior", "partial_annotation"}
                else row.get("dimension")
            )
            bar_y = lane_y.get(dimension, 118)
            color = color_map[row["event_id"]]
            start_frame = round(float(row["start_sec"]) * self.window.fps()) + 1
            end_frame = round(float(row["end_sec"]) * self.window.fps()) + 1
            x1 = self.window.frame_to_x(start_frame, left, right)
            x2 = self.window.frame_to_x(end_frame, left, right)
            active = row["event_id"] == self.window.active_event_id
            if active:
                painter.setPen(Qt.NoPen)
                painter.setBrush(soften_color(color.name(), 0.88))
                painter.drawRoundedRect(
                    QRectF(min(x1, x2) - 8, bar_y - 30, abs(x2 - x1) + 16, 24), 10, 10
                )
            pen = QPen(color, 10 if active else 8)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(x1, bar_y), QPointF(x2, bar_y))
            self.regions.append(
                {
                    "type": "segment",
                    "event_id": row["event_id"],
                    "rect": QRectF(min(x1, x2) - 6, bar_y - 10, abs(x2 - x1) + 12, 20),
                }
            )
            self._draw_pin(painter, x1, color, row["event_id"], "start", active, bar_y)
            self._draw_pin(painter, x2, color, row["event_id"], "end", active, bar_y)

        pending = self.window.pending_start
        if pending and pending["track_id"] == self.window.selected_track_id:
            x = self.window.frame_to_x(
                round(float(pending["start_sec"]) * self.window.fps()) + 1, left, right
            )
            self._draw_pin(
                painter,
                x,
                QColor("#f59e0b"),
                "",
                "pending",
                False,
                lane_y.get(pending.get("dimension"), 118),
            )

        current_x = self.window.frame_to_x(self.window.frame_index + 1, left, right)
        painter.setPen(QPen(QColor("#0f172a"), 1))
        painter.drawLine(QPointF(current_x, 16), QPointF(current_x, 136))
        painter.setPen(QColor("#0f172a"))
        painter.drawText(
            QRectF(current_x - 36, 0, 72, 16),
            Qt.AlignCenter,
            self.window.short_time(self.window.current_time()),
        )

    def _draw_pin(
        self,
        painter: QPainter,
        x: float,
        color: QColor,
        event_id: str,
        kind: str,
        active: bool,
        bar_y: int = 58,
    ) -> None:
        radius = 6 if active else 5
        painter.setPen(QPen(color, 2 if active else 1.6))
        painter.drawLine(QPointF(x, bar_y - 30), QPointF(x, bar_y - 8))
        painter.setBrush(color)
        painter.drawEllipse(QPointF(x, bar_y - 38), radius, radius)
        self.regions.append(
            {
                "type": "pin",
                "event_id": event_id,
                "kind": kind,
                "rect": QRectF(x - 10, bar_y - 50, 20, 46),
            }
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        x = event.position().x()
        y = event.position().y()
        for region in reversed(self.regions):
            if region["rect"].contains(x, y):
                if region["type"] == "segment":
                    self.eventSelected.emit(region["event_id"])
                    return
                if region["type"] == "pin":
                    self.dragging = {"kind": region["kind"], "event_id": region["event_id"]}
                    if region["event_id"]:
                        self.eventSelected.emit(region["event_id"])
                    return
        self.seekRequested.emit(self.window.x_to_seconds(x, 22, max(22, self.width() - 22)))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self.dragging:
            return
        seconds = self.window.x_to_seconds(event.position().x(), 22, max(22, self.width() - 22))
        if self.dragging["kind"] == "pending":
            self.pendingDragged.emit(seconds)
        else:
            self.eventDragged.emit(self.dragging["event_id"], self.dragging["kind"], seconds)

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        self.dragging = None
        self.dragFinished.emit()


class BehaviorAnnotatorWindow(QMainWindow):
    scan_completed = Signal(int, object, str)

    def __init__(self, config_path: str, initial_dir: str | None = None) -> None:
        super().__init__()
        self.setWindowTitle("行为标注工具")
        self.resize(1760, 1020)
        self.setMinimumSize(1480, 900)

        self.config = load_config(config_path)
        self.workspace_root = resolve_project_path(
            self.config, self.config.get("workspace_dir", "workspace")
        ).resolve()
        self.clip_manifest_rows = collect_clip_manifest_rows(self.workspace_root)
        zones_path = resolve_project_path(
            self.config, self.config.get("zones_file", "configs/zones.json")
        ).resolve()
        self.zones = read_json(zones_path) if zones_path.exists() else None

        self.frame_dir: Path | None = None
        self.selected_root_dir: Path | None = None
        self.frames: list[Path] = []
        self.frame_index = 0
        self.tracks_by_frame: dict[int, list[TrackRow]] = {}
        self.track_summary: dict[str, dict[str, Any]] = {}
        self.track_items: dict[str, QTreeWidgetItem] = {}
        self.frame_annotations: dict[int, FrameAnnotation] = {}
        self.pig_labels = self.config.get("annotation", {}).get("pig_labels")
        self.scan_busy = False
        self.scan_completed.connect(self.apply_scan_results)
        self.visible_tracks_cache_frame = -1
        self.visible_tracks_cache: list[TrackRow] = []
        self.last_visible_track_ids: set[str] = set()
        self.last_selected_track_id = ""
        self.output_path: Path | None = None
        self.current_manifest_row: dict[str, str] | None = None
        self.events: list[dict[str, str]] = []
        self.event_by_id: dict[str, dict[str, str]] = {}
        self.events_by_track: dict[str, list[dict[str, str]]] = {}
        self.selected_track_id = ""
        self.active_event_id = ""
        self.editing_event_id = ""
        self.pending_start: dict[str, Any] | None = None
        self.camera_id_value = "default"
        self.zone_id_value = ""
        self.zone_type_value = ""
        self.display_geometry: DisplayGeometry | None = None
        self.base_pixmap_cache: OrderedDict[int, QPixmap] = OrderedDict()
        self.frame_image_sizes: dict[int, QSize] = {}
        self.preview_pixmap_frames: set[int] = set()
        self.scaled_pixmap_cache: OrderedDict[
            tuple[int, int, int, bool], tuple[QPixmap, DisplayGeometry]
        ] = OrderedDict()
        self.image_thread_pool = QThreadPool(self)
        self.image_thread_pool.setMaxThreadCount(2)
        self.prefetch_generation = 0
        self.pending_image_tasks: set[int] = set()
        self.failed_image_tasks: dict[int, str] = {}
        self.annotation_scan_timer = QTimer(self)
        self.annotation_scan_timer.timeout.connect(self.scan_annotation_chunk)
        self.annotation_scan_next_index = 1
        self.play_timer = QTimer(self)
        self.play_timer.setTimerType(Qt.PreciseTimer)
        self.play_timer.timeout.connect(self.play_tick)
        self.playback_speed = 1.0
        self._playback_started_at = None
        self._playback_anchor_frame = 0
        self._playback_last_frame = 0
        self.syncing_ui = False
        self.timeline_drag_dirty = False

        self.build_ui()
        self.build_menu()
        self.build_shortcuts()
        self.apply_styles()
        if initial_dir:
            self.path_input.setText(initial_dir)
            self.load_selected_dir()

    def build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(8)

        toolbar = QFrame()
        toolbar.setObjectName("toolbarCard")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(8, 8, 8, 8)
        toolbar_layout.setSpacing(8)
        self.open_button = QPushButton("打开片段")
        self.open_button.setProperty("role", "primary")
        self.open_button.clicked.connect(self.choose_and_load_dir)
        toolbar_layout.addWidget(self.open_button)
        path_label = QLabel("片段目录")
        path_label.setObjectName("fieldLabel")
        toolbar_layout.addWidget(path_label)
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("选择 X-AnyLabeling 导出的片段目录或上一级目录")
        toolbar_layout.addWidget(self.path_input, 1)
        self.reload_button = QPushButton("重新加载")
        self.reload_button.clicked.connect(self.load_selected_dir)
        toolbar_layout.addWidget(self.reload_button)
        fps_label = QLabel("FPS")
        fps_label.setObjectName("fieldLabel")
        toolbar_layout.addWidget(fps_label)
        self.fps_input = QLineEdit("25")
        self.fps_input.setFixedWidth(52)
        toolbar_layout.addWidget(self.fps_input)
        root_layout.addWidget(toolbar)

        summary = QFrame()
        summary.setObjectName("summaryCard")
        summary_layout = QHBoxLayout(summary)
        summary_layout.setContentsMargins(12, 8, 12, 8)
        summary_layout.addStretch(1)
        self.frame_counter_label = QLabel("0 / 0")
        self.frame_counter_label.setAlignment(Qt.AlignCenter)
        self.frame_counter_label.setMinimumWidth(180)
        self.frame_counter_label.setObjectName("counterChip")
        summary_layout.addWidget(self.frame_counter_label)
        summary_layout.addStretch(1)
        root_layout.addWidget(summary)

        splitter = QSplitter(Qt.Horizontal)
        root_layout.addWidget(splitter, 1)

        left_panel = self.build_left_panel()
        center_panel = self.build_center_panel()
        right_panel = self.build_right_panel()
        right_panel.setMaximumWidth(380)
        splitter.addWidget(left_panel)
        splitter.addWidget(center_panel)
        splitter.addWidget(right_panel)
        splitter.setSizes([270, 1130, 300])
        status_bar = QFrame()
        status_bar.setObjectName("statusBar")
        status_layout = QHBoxLayout(status_bar)
        status_layout.setContentsMargins(12, 8, 12, 8)
        status_layout.setSpacing(12)
        self.status_label = QLabel("请选择片段目录开始标注。")
        self.status_label.setObjectName("statusText")
        status_layout.addWidget(self.status_label, 1)
        root_layout.addWidget(status_bar)

    def build_left_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("columnPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(10)

        track_card = QFrame()
        track_card.setObjectName("sectionCard")
        track_layout = QVBoxLayout(track_card)
        track_layout.setContentsMargins(10, 10, 10, 10)
        track_layout.setSpacing(8)
        header = QLabel("轨迹")
        header.setObjectName("panelTitle")
        track_layout.addWidget(header)
        filter_row = QHBoxLayout()
        self.track_filter_input = QLineEdit()
        self.track_filter_input.setPlaceholderText("筛选 track_id")
        filter_row.addWidget(self.track_filter_input, 1)
        filter_button = QPushButton("筛选")
        filter_button.clicked.connect(self.apply_track_filter)
        filter_row.addWidget(filter_button)
        clear_button = QPushButton("清空")
        clear_button.clicked.connect(self.clear_track_filter)
        filter_row.addWidget(clear_button)
        track_layout.addLayout(filter_row)

        self.track_tree = QTreeWidget()
        self.track_tree.setHeaderLabels(["轨迹 / 帧数", "可见区间", "状态"])
        self.track_tree.itemSelectionChanged.connect(self.on_track_selection_changed)
        self.track_tree.setRootIsDecorated(False)
        self.track_tree.setAlternatingRowColors(True)
        self.track_tree.setUniformRowHeights(True)
        self.track_tree.setSelectionMode(QTreeWidget.SingleSelection)
        self.track_tree.header().setStretchLastSection(False)
        self.track_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.track_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.track_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        track_layout.addWidget(self.track_tree, 1)
        layout.addWidget(track_card, 1)
        return panel

    def build_center_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("columnPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(10)
        self.canvas = CanvasWidget(self)
        self.canvas.trackClicked.connect(self.select_track)
        layout.addWidget(self.canvas, 1)
        self.timeline = TimelineWidget(self)
        self.timeline.seekRequested.connect(self.seek_seconds)
        self.timeline.eventSelected.connect(self.activate_event)
        self.timeline.pendingDragged.connect(self.drag_pending)
        self.timeline.eventDragged.connect(self.drag_event_boundary)
        self.timeline.dragFinished.connect(self.finish_timeline_drag)
        layout.addWidget(self.timeline)
        return panel

    def build_right_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("columnPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(10)

        status_card = QFrame()
        status_card.setObjectName("sectionCard")
        status_card_layout = QVBoxLayout(status_card)
        status_card_layout.setContentsMargins(8, 8, 8, 8)
        status_card_layout.setSpacing(8)
        status_title = QLabel("当前状态")
        status_title.setObjectName("panelTitle")
        status_card_layout.addWidget(status_title)
        status_form = QWidget()
        status_layout = QFormLayout(status_form)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setLabelAlignment(Qt.AlignLeft)
        status_layout.setHorizontalSpacing(6)
        status_layout.setVerticalSpacing(6)
        self.selected_track_value = QLabel("")
        self.selected_track_value.setObjectName("valueChip")
        self.current_time_value = QLabel("0.000")
        self.current_time_value.setObjectName("valueChip")
        self.pending_label = QLabel("当前没有待结束事件。")
        self.pending_label.setObjectName("pendingText")
        self.pending_label.setWordWrap(True)
        status_layout.addRow("轨迹", self.selected_track_value)
        status_layout.addRow("时间", self.current_time_value)
        status_layout.addRow("待结束", self.pending_label)
        status_card_layout.addWidget(status_form)
        layout.addWidget(status_card)

        form_card = QFrame()
        form_card.setObjectName("sectionCard")
        form_card_layout = QVBoxLayout(form_card)
        form_card_layout.setContentsMargins(8, 8, 8, 8)
        form_card_layout.setSpacing(8)
        form_title = QLabel("行为编辑")
        form_title.setObjectName("panelTitle")
        form_card_layout.addWidget(form_title)
        form_body = QWidget()
        form_layout = QFormLayout(form_body)
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setLabelAlignment(Qt.AlignLeft)
        form_layout.setHorizontalSpacing(8)
        form_layout.setVerticalSpacing(6)
        self.behavior_combo = QComboBox()
        for key, label in BEHAVIORS:
            self.behavior_combo.addItem(label, key)
        self.behavior_combo.setMaximumWidth(140)
        self.confidence_combo = QComboBox()
        for key, label in CONFIDENCES:
            self.confidence_combo.addItem(label, key)
        self.confidence_combo.setMaximumWidth(110)
        self.annotator_input = QLineEdit()
        self.annotator_input.setMaximumWidth(140)
        self.notes_input = QTextEdit()
        self.notes_input.setMaximumHeight(72)
        compact_row = QHBoxLayout()
        behavior_label = QLabel("行为")
        behavior_label.setObjectName("fieldLabel")
        compact_row.addWidget(behavior_label)
        compact_row.addWidget(self.behavior_combo)
        confidence_label = QLabel("置信度")
        confidence_label.setObjectName("fieldLabel")
        compact_row.addWidget(confidence_label)
        compact_row.addWidget(self.confidence_combo)
        annotator_label = QLabel("标注人")
        annotator_label.setObjectName("fieldLabel")
        compact_row.addWidget(annotator_label)
        compact_row.addWidget(self.annotator_input)
        compact_row.addStretch(1)
        compact_wrap = QWidget()
        compact_wrap.setLayout(compact_row)
        form_layout.addRow(compact_wrap)
        form_layout.addRow("备注", self.notes_input)
        buttons_row = QHBoxLayout()
        self.start_button = QPushButton("标记开始")
        self.start_button.setProperty("role", "primary")
        self.start_button.clicked.connect(self.mark_start)
        self.end_button = QPushButton("标记结束")
        self.end_button.setProperty("role", "success")
        self.end_button.clicked.connect(self.mark_end)
        self.clear_button = QPushButton("清除待结束")
        self.clear_button.clicked.connect(self.clear_pending)
        self.jump_button = QPushButton("跳到待结束起点")
        self.jump_button.clicked.connect(self.jump_to_pending)
        buttons_row.addWidget(self.start_button)
        buttons_row.addWidget(self.end_button)
        buttons_row.addWidget(self.clear_button)
        buttons_row.addWidget(self.jump_button)
        form_layout.addRow(buttons_row)
        form_card_layout.addWidget(form_body)
        layout.addWidget(form_card)

        scope_row = QHBoxLayout()
        self.only_selected_events_check = QCheckBox("仅显示当前轨迹事件")
        self.only_selected_events_check.setChecked(True)
        self.only_selected_events_check.toggled.connect(self.render_event_list)
        scope_row.addWidget(self.only_selected_events_check)
        scope_row.addStretch(1)
        scope_wrap = QWidget()
        scope_wrap.setLayout(scope_row)
        layout.addWidget(scope_wrap)

        event_card = QFrame()
        event_card.setObjectName("sectionCard")
        event_layout = QVBoxLayout(event_card)
        event_layout.setContentsMargins(8, 8, 8, 8)
        title = QLabel("已保存事件")
        title.setObjectName("panelTitle")
        event_layout.addWidget(title)
        self.event_tree = QTreeWidget()
        self.event_tree.setHeaderLabels(["行为", "轨迹", "开始", "结束", "置信度"])
        self.event_tree.setRootIsDecorated(False)
        self.event_tree.setAlternatingRowColors(True)
        self.event_tree.setUniformRowHeights(True)
        self.event_tree.setSelectionMode(QTreeWidget.SingleSelection)
        self.event_tree.header().setStretchLastSection(False)
        self.event_tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.event_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.event_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.event_tree.header().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.event_tree.header().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.event_tree.itemSelectionChanged.connect(self.on_event_selection_changed)
        event_layout.addWidget(self.event_tree, 1)
        event_buttons = QHBoxLayout()
        jump_button = QPushButton("跳转")
        jump_button.clicked.connect(self.jump_selected_event)
        edit_button = QPushButton("载入编辑")
        edit_button.clicked.connect(self.edit_selected_event)
        delete_button = QPushButton("删除")
        delete_button.clicked.connect(self.delete_selected_event)
        event_buttons.addWidget(jump_button)
        event_buttons.addWidget(edit_button)
        event_buttons.addWidget(delete_button)
        event_layout.addLayout(event_buttons)
        layout.addWidget(event_card, 1)
        return panel

    def apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background: #edf2f7;
                color: #0f172a;
                font-size: 13px;
            }
            QMenuBar {
                background: #f8fafc;
                border-bottom: 1px solid #dbe3ef;
            }
            QMenuBar::item {
                background: transparent;
                padding: 6px 10px;
                border-radius: 6px;
            }
            QMenuBar::item:selected { background: #e2e8f0; }
            QMenu {
                background: #ffffff;
                border: 1px solid #dbe3ef;
                padding: 6px;
            }
            QMenu::item {
                padding: 7px 20px;
                border-radius: 6px;
            }
            QMenu::item:selected { background: #dbeafe; }
            QFrame#toolbarCard, QFrame#summaryCard, QFrame#sectionCard, QFrame#columnPanel {
                background: #ffffff;
                border: 1px solid #dbe3ef;
                border-radius: 14px;
            }
            QFrame#toolbarCard {
                background: #f8fbff;
                border-color: #d7e4f2;
            }
            QFrame#summaryCard {
                background: #f3f8ff;
                border-color: #d2e3f8;
            }
            QFrame#columnPanel {
                background: #f8fbff;
                border: 1px solid #d7e3ef;
                border-radius: 16px;
            }
            QFrame#sectionCard {
                border-color: #cfdbe8;
            }
            QLineEdit, QTextEdit, QComboBox, QTreeWidget {
                background: #ffffff;
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 5px 6px;
                selection-background-color: #bfdbfe;
            }
            QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QTreeWidget:focus {
                border: 1px solid #60a5fa;
            }
            QPushButton {
                background: #f8fafc;
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 6px 10px;
                color: #0f172a;
                font-weight: 500;
            }
            QPushButton:hover { background: #eef2ff; border-color: #93c5fd; }
            QPushButton[role="primary"] {
                background: #2563eb;
                color: white;
                border: 1px solid #2563eb;
                font-weight: 700;
            }
            QPushButton[role="primary"]:hover { background: #1d4ed8; }
            QPushButton[role="success"] {
                background: #16a34a;
                color: white;
                border: 1px solid #16a34a;
                font-weight: 700;
            }
            QPushButton[role="success"]:hover { background: #15803d; }
            QLabel#panelTitle {
                font-size: 15px;
                font-weight: 700;
                color: #1e293b;
                padding-bottom: 6px;
                border-bottom: 1px solid #e2e8f0;
            }
            QLabel#mutedText, QLabel#fieldLabel {
                color: #64748b;
                font-size: 12px;
                font-weight: 600;
            }
            QLabel#counterChip {
                background: #eff6ff;
                color: #1d4ed8;
                border: 1px solid #bfdbfe;
                border-radius: 999px;
                padding: 7px 14px;
                font-size: 17px;
                font-weight: 700;
            }
            QLabel#valueChip, QLabel#metricValue {
                background: #f8fafc;
                color: #0f172a;
                border: 1px solid #dbe3ef;
                border-radius: 999px;
                padding: 3px 8px;
                font-weight: 700;
            }
            QLabel#valueChip[active="true"] {
                background: #dbeafe;
                color: #1d4ed8;
                border: 1px solid #93c5fd;
                padding: 4px 10px;
            }
            QLabel#pendingText {
                color: #7c2d12;
                background: #fff7ed;
                border: 1px solid #fed7aa;
                border-radius: 8px;
                padding: 6px;
            }
            QFrame#statusBar {
                background: #f8fafc;
                border: 1px solid #d7e3ef;
                border-radius: 12px;
            }
            QLabel#statusText {
                color: #475569;
                padding: 2px 4px;
            }
            QTreeWidget {
                background: #ffffff;
                alternate-background-color: #f8fafc;
            }
            QHeaderView::section {
                background: #f8fafc;
                color: #475569;
                border: none;
                border-bottom: 1px solid #e2e8f0;
                padding: 6px;
                font-weight: 700;
            }
            QTreeWidget::item:selected {
                background: #dbeafe;
                color: #0f172a;
            }
            QSplitter::handle {
                background: transparent;
            }
            QSplitter::handle:horizontal {
                width: 10px;
                margin: 10px 0;
                border-radius: 5px;
                background: #d6e2ee;
            }
            QSplitter::handle:horizontal:hover {
                background: #bfd2e4;
            }
            QWidget#canvasStage, QWidget#timelineStage {
                background: #ffffff;
                border: 1px solid #ccd9e6;
                border-radius: 14px;
            }
            """
        )

    def build_menu(self) -> None:
        file_menu = self.menuBar().addMenu("文件")
        open_action = QAction("打开片段目录", self)
        open_action.triggered.connect(self.choose_and_load_dir)
        file_menu.addAction(open_action)
        reload_action = QAction("重新加载当前片段", self)
        reload_action.triggered.connect(self.load_selected_dir)
        file_menu.addAction(reload_action)
        file_menu.addSeparator()
        export_action = QAction("导出 CSV", self)
        export_action.triggered.connect(self.export_current_csv)
        file_menu.addAction(export_action)
        file_menu.addSeparator()
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        playback_menu = self.menuBar().addMenu("播放")
        prev_action = QAction("上一帧", self)
        prev_action.triggered.connect(lambda: self.step_frame(-1))
        playback_menu.addAction(prev_action)
        next_action = QAction("下一帧", self)
        next_action.triggered.connect(lambda: self.step_frame(1))
        playback_menu.addAction(next_action)
        play_action = QAction("播放 / 暂停", self)
        play_action.triggered.connect(self.toggle_playback)
        playback_menu.addAction(play_action)
        speed_menu = playback_menu.addMenu("倍速")
        self.playback_speed_actions = QActionGroup(self)
        for rate in PLAYBACK_SPEEDS:
            action = speed_menu.addAction(f"{rate:g}×")
            action.setCheckable(True)
            action.setChecked(rate == self.playback_speed)
            action.setData(rate)
            action.triggered.connect(
                lambda _checked=False, value=rate: self.set_playback_speed(value)
            )
            self.playback_speed_actions.addAction(action)

        help_menu = self.menuBar().addMenu("帮助")
        shortcuts_action = QAction("快捷键", self)
        shortcuts_action.triggered.connect(self.show_shortcuts)
        help_menu.addAction(shortcuts_action)

    def build_shortcuts(self) -> None:
        QAction(self, shortcut=QKeySequence(Qt.Key_Left), triggered=lambda: self.step_frame(-1))
        self.addAction(
            QAction(self, shortcut=QKeySequence(Qt.Key_Left), triggered=lambda: self.step_frame(-1))
        )
        self.addAction(
            QAction(self, shortcut=QKeySequence(Qt.Key_Right), triggered=lambda: self.step_frame(1))
        )
        self.addAction(
            QAction(self, shortcut=QKeySequence(Qt.Key_Space), triggered=self.toggle_playback)
        )
        self.addAction(QAction(self, shortcut=QKeySequence("["), triggered=self.mark_start))
        self.addAction(QAction(self, shortcut=QKeySequence("]"), triggered=self.mark_end))
        self.addAction(
            QAction(self, shortcut=QKeySequence(Qt.Key_Backspace), triggered=self.clear_pending)
        )

    def show_shortcuts(self) -> None:
        QMessageBox.information(
            self,
            "快捷键",
            "← / →：切帧\nSpace：播放或暂停\n[：标记开始\n]：标记结束\nBackspace：清除待结束",
        )

    def fps(self) -> float:
        try:
            return max(1e-6, float(self.fps_input.text().strip()))
        except Exception:
            return 25.0

    def current_time(self) -> float:
        return self.frame_index / self.fps()

    def duration_seconds(self) -> float:
        if not self.frames:
            return 0.0
        return max(0.0, (len(self.frames) - 1) / self.fps())

    def short_time(self, seconds: float) -> str:
        seconds = max(0.0, float(seconds))
        if seconds >= 60:
            minutes = int(seconds // 60)
            remain = int(seconds % 60)
            return f"{minutes:02d}:{remain:02d}"
        return f"{seconds:.1f}s"

    def choose_and_load_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "选择片段目录", "", QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks
        )
        if path:
            self.path_input.setText(path)
            self.load_selected_dir()

    def load_selected_dir(self) -> None:
        scanning = self.annotation_scan_timer.isActive()
        self.annotation_scan_timer.stop()
        self.play_timer.stop()
        self._playback_started_at = None
        self.reset_prefetch_queue()
        raw = self.path_input.text().strip()
        if not raw:
            self.set_status("请先输入或选择目录。")
            if scanning:
                self.annotation_scan_timer.start(40)
            return
        try:
            root, directory, images, (image, size), annotation = run_disk_task(
                self, "正在读取帧目录和首帧…", open_frames, raw, self.pig_labels
            )
        except (ValueError, OSError, RuntimeError) as exc:
            self.set_status(f"打开片段失败：{exc}")
            if scanning:
                self.annotation_scan_timer.start(40)
            return
        self.selected_root_dir = root
        self.frame_dir = directory
        self.frames = images
        self.frame_index = 0
        self.tracks_by_frame = {}
        self.track_summary = {}
        self.track_items = {}
        self.frame_annotations.clear()
        self.scan_busy = False
        self.visible_tracks_cache_frame = -1
        self.visible_tracks_cache = []
        self.last_visible_track_ids = set()
        self.last_selected_track_id = ""
        self.base_pixmap_cache.clear()
        self.frame_image_sizes.clear()
        self.preview_pixmap_frames.clear()
        self.scaled_pixmap_cache.clear()
        self.annotation_scan_next_index = 2
        self.selected_track_id = ""
        self.active_event_id = ""
        self.editing_event_id = ""
        self.pending_start = None
        self.notes_input.clear()
        self.cache_base_pixmap(0, QPixmap.fromImage(image), size)
        self.cache_annotation(1, annotation)

        clip_id = self.current_clip_id()
        self.current_manifest_row = self.match_manifest_row(clip_id)
        self.apply_manifest_defaults()
        self.load_events()
        self.rebuild_event_indices()
        self.update_labels()
        self.render_track_list()
        self.render_event_list()
        self.canvas.update()
        self.timeline.update()
        self.set_status("加载实例中…")
        self.prefetch_frames(0, radius=2)
        self.annotation_scan_timer.start(40)

    def scan_annotation_chunk(self) -> None:
        if not self.frames:
            self.annotation_scan_timer.stop()
            return
        if self.play_timer.isActive() or self.scan_busy:
            return
        start = self.annotation_scan_next_index
        stop = min(start + 20, len(self.frames) + 1)
        pending = [
            (n, self.frames[n - 1]) for n in range(start, stop) if n not in self.frame_annotations
        ]
        generation = self.prefetch_generation
        if not pending:
            self.apply_scan_results(generation, [], "")
            return
        self.scan_busy = True
        labels = self.pig_labels

        def scan():
            results, error = [], ""
            for n, image in pending:
                try:
                    results.append((n, read_frame_annotation(image, n, labels)))
                except (OSError, ValueError) as exc:
                    error = str(exc)
            self.scan_completed.emit(generation, results, error)

        self.image_thread_pool.start(scan, -1)

    def apply_scan_results(self, generation, results, error):
        if generation != self.prefetch_generation:
            return
        self.scan_busy = False
        for n, annotation in results:
            self.cache_annotation(n, annotation)
        start = self.annotation_scan_next_index
        self.annotation_scan_next_index = min(start + 20, len(self.frames) + 1)
        touched = {
            row.track_id
            for n in range(start, self.annotation_scan_next_index)
            for row in self.tracks_by_frame.get(n, [])
        }
        if touched and not self.play_timer.isActive():
            self.render_track_list(incremental=True, track_ids=touched)
        if self.annotation_scan_next_index > len(self.frames):
            self.annotation_scan_timer.stop()
            self.set_status(f"已加载 {len(self.frames)} 帧")
        else:
            self.set_status(f"加载实例 {self.annotation_scan_next_index - 1}/{len(self.frames)}")
        if error:
            self.set_status("部分分割读取失败：" + error)

    def current_clip_id(self) -> str:
        return self.frame_dir.name if self.frame_dir else ""

    def match_manifest_row(self, clip_id: str) -> dict[str, str] | None:
        for row in self.clip_manifest_rows:
            if row.get("clip_id") == clip_id:
                return row
        return None

    def apply_manifest_defaults(self) -> None:
        if not self.current_manifest_row:
            self.camera_id_value = "default"
            self.zone_id_value = ""
            self.zone_type_value = ""
            return
        self.camera_id_value = self.current_manifest_row.get("camera_id") or "default"
        self.zone_id_value = self.current_manifest_row.get("zone_id") or ""
        self.zone_type_value = self.current_manifest_row.get("zone_type") or ""

    def cache_annotation(self, frame_number, annotation):
        if frame_number in self.frame_annotations:
            return
        self.frame_annotations[frame_number] = annotation
        if frame_number in self.tracks_by_frame:
            return
        self.tracks_by_frame[frame_number] = annotation.tracks
        for row in annotation.tracks:
            item = self.track_summary.setdefault(
                row.track_id,
                dict(
                    track_id=row.track_id,
                    frame_count=0,
                    first_frame=frame_number,
                    last_frame=frame_number,
                ),
            )
            item["frame_count"] += 1
            item["first_frame"] = min(item["first_frame"], frame_number)
            item["last_frame"] = max(item["last_frame"], frame_number)

    def parse_frame_if_needed(self, frame_number: int) -> list[TrackRow]:
        if not 1 <= frame_number <= len(self.frames):
            return []
        if frame_number not in self.frame_annotations:
            annotation = read_frame_annotation(
                self.frames[frame_number - 1], frame_number, self.pig_labels
            )
            self.cache_annotation(frame_number, annotation)
        return self.tracks_by_frame[frame_number]

    def rebuild_event_indices(self) -> None:
        self.events.sort(
            key=lambda item: (
                float(item.get("start_sec", 0)),
                item.get("track_id", ""),
                item.get("event_id", ""),
            )
        )
        self.event_by_id = {}
        self.events_by_track = {}
        for row in self.events:
            self.event_by_id[row["event_id"]] = row
            self.events_by_track.setdefault(row.get("track_id", ""), []).append(row)

    def visible_tracks(self) -> list[TrackRow]:
        if self.visible_tracks_cache_frame != self.frame_index:
            self.visible_tracks_cache = self.parse_frame_if_needed(self.frame_index + 1)
            self.visible_tracks_cache_frame = self.frame_index
        return self.visible_tracks_cache

    def selected_track_events(self) -> list[dict[str, str]]:
        if not self.selected_track_id:
            return []
        return self.events_by_track.get(self.selected_track_id, [])

    def track_matches_filter(self, track_id: str) -> bool:
        query = self.track_filter_input.text().strip().lower()
        return not query or query in track_id.lower()

    def apply_track_filter(self) -> None:
        self.render_track_list()

    def clear_track_filter(self) -> None:
        self.track_filter_input.clear()
        self.render_track_list()

    def render_track_list(
        self, incremental: bool = False, track_ids: set[str] | None = None
    ) -> None:
        self.syncing_ui = True
        blocker = QSignalBlocker(self.track_tree)
        self.track_tree.setUpdatesEnabled(False)
        visible = {row.track_id for row in self.visible_tracks()}
        if not incremental:
            self.track_tree.clear()
            self.track_items = {}
            candidates = set(self.track_summary.keys())
        else:
            candidates = track_ids or set()
        for track_id in sorted(candidates, key=lambda item: (len(item), item)):
            if track_id not in self.track_summary:
                continue
            if not self.track_matches_filter(track_id):
                item = self.track_items.get(track_id)
                if item is not None:
                    self.track_tree.takeTopLevelItem(self.track_tree.indexOfTopLevelItem(item))
                    self.track_items.pop(track_id, None)
                continue
            info = self.track_summary[track_id]
            state = (
                "已选中"
                if track_id == self.selected_track_id
                else "可见"
                if track_id in visible
                else "离屏"
            )
            values = [
                f"{track_id} / {info['frame_count']}",
                f"{format_time((info['first_frame'] - 1) / self.fps())}-"
                f"{format_time((info['last_frame'] - 1) / self.fps())}",
                state,
            ]
            item = self.track_items.get(track_id)
            if item is None:
                item = QTreeWidgetItem(values)
                item.setData(0, Qt.UserRole, track_id)
                self.track_tree.addTopLevelItem(item)
                self.track_items[track_id] = item
            else:
                for column, value in enumerate(values):
                    item.setText(column, value)
            track_color = QColor(color_for_track(track_id))
            item.setForeground(0, track_color)
            item.setToolTip(0, f"轨迹 {track_id}")
            item.setToolTip(1, values[1])
            item.setToolTip(2, f"{track_id} 当前状态：{state}")
            base_font = item.font(0)
            base_font.setBold(track_id == self.selected_track_id)
            for column in range(3):
                item.setFont(column, base_font)
            if track_id == self.selected_track_id:
                item.setSelected(True)
                accent = soften_color(selected_track_color().name(), 0.80)
                for column in range(3):
                    item.setBackground(column, accent)
                    item.setForeground(column, QColor("#0f172a") if column else QColor("#1d4ed8"))
            elif track_id in visible:
                bg = soften_color("#94a3b8", 0.92)
                for column in range(3):
                    item.setBackground(column, bg)
                item.setForeground(0, track_color)
                item.setForeground(1, QColor("#475569"))
                item.setForeground(2, QColor("#475569"))
            else:
                for column in range(3):
                    item.setBackground(column, QColor("#ffffff"))
                item.setForeground(0, track_color)
                item.setForeground(1, QColor("#94a3b8"))
                item.setForeground(2, QColor("#94a3b8"))
        self.update_track_visibility_states(force_all=not incremental)
        self.track_tree.setUpdatesEnabled(True)
        del blocker
        self.syncing_ui = False

    def update_track_visibility_states(self, force_all: bool = False) -> None:
        self.syncing_ui = True
        blocker = QSignalBlocker(self.track_tree)
        visible = {row.track_id for row in self.visible_tracks()}
        if force_all:
            impacted_track_ids = set(self.track_items.keys())
        else:
            impacted_track_ids = visible | self.last_visible_track_ids
            if self.selected_track_id:
                impacted_track_ids.add(self.selected_track_id)
            if self.last_selected_track_id:
                impacted_track_ids.add(self.last_selected_track_id)
        for track_id in impacted_track_ids:
            item = self.track_items.get(track_id)
            if item is None:
                continue
            info = self.track_summary.get(track_id)
            if not info:
                continue
            state = (
                "已选中"
                if track_id == self.selected_track_id
                else "可见"
                if track_id in visible
                else "离屏"
            )
            item.setText(2, state)
            font = item.font(0)
            font.setBold(track_id == self.selected_track_id)
            track_color = QColor(color_for_track(track_id))
            if track_id == self.selected_track_id:
                color = soften_color(selected_track_color().name(), 0.80)
            elif track_id in visible:
                color = soften_color("#94a3b8", 0.92)
            else:
                color = QColor("#ffffff")
            for column in range(3):
                item.setBackground(column, color)
                item.setFont(column, font)
            if track_id == self.selected_track_id:
                item.setForeground(0, QColor("#1d4ed8"))
                item.setForeground(1, QColor("#0f172a"))
                item.setForeground(2, QColor("#1d4ed8"))
            elif track_id in visible:
                item.setForeground(0, track_color)
                item.setForeground(1, QColor("#475569"))
                item.setForeground(2, QColor("#475569"))
            else:
                item.setForeground(0, track_color)
                item.setForeground(1, QColor("#94a3b8"))
                item.setForeground(2, QColor("#94a3b8"))
            item.setSelected(track_id == self.selected_track_id)
        self.last_visible_track_ids = visible
        self.last_selected_track_id = self.selected_track_id
        del blocker
        self.syncing_ui = False

    def render_event_list(self) -> None:
        self.syncing_ui = True
        blocker = QSignalBlocker(self.event_tree)
        self.event_tree.setUpdatesEnabled(False)
        self.event_tree.clear()
        rows = self.events
        if self.only_selected_events_check.isChecked() and self.selected_track_id:
            rows = self.selected_track_events()
        else:
            rows = sorted(self.events, key=lambda item: float(item.get("start_sec", 0)))
        for index, row in enumerate(rows):
            item = QTreeWidgetItem(
                [
                    BEHAVIOR_LABELS.get(row.get("behavior_type", ""), row.get("behavior_type", "")),
                    row.get("track_id", ""),
                    row.get("start_sec", ""),
                    row.get("end_sec", ""),
                    CONFIDENCE_LABELS.get(row.get("confidence", ""), row.get("confidence", "")),
                ]
            )
            item.setData(0, Qt.UserRole, row["event_id"])
            accent = QColor(EVENT_PALETTE[index % len(EVENT_PALETTE)])
            color = soften_color(EVENT_PALETTE[index % len(EVENT_PALETTE)])
            for column in range(5):
                item.setBackground(column, color)
            item.setForeground(0, accent)
            item.setToolTip(0, row.get("notes", "") or row.get("behavior_type", ""))
            item.setToolTip(1, f"轨迹 {row.get('track_id', '')}")
            item.setToolTip(2, f"{row.get('start_sec', '')} ~ {row.get('end_sec', '')}")
            self.event_tree.addTopLevelItem(item)
            if row["event_id"] == self.active_event_id:
                item.setSelected(True)
        self.event_tree.setUpdatesEnabled(True)
        del blocker
        self.syncing_ui = False

    def event_row(self, event_id: str) -> dict[str, str] | None:
        return self.event_by_id.get(event_id)

    def sync_track_tree_selection(self) -> None:
        if not self.selected_track_id:
            return
        blocker = QSignalBlocker(self.track_tree)
        target_item = self.track_items.get(self.selected_track_id)
        for item in self.track_items.values():
            item.setSelected(item is target_item)
        if target_item is not None:
            self.track_tree.setCurrentItem(target_item)
        del blocker

    def sync_event_tree_selection(self) -> None:
        blocker = QSignalBlocker(self.event_tree)
        for index in range(self.event_tree.topLevelItemCount()):
            item = self.event_tree.topLevelItem(index)
            selected = item.data(0, Qt.UserRole) == self.active_event_id
            item.setSelected(selected)
            if selected:
                self.event_tree.setCurrentItem(item)
        del blocker

    def on_track_selection_changed(self) -> None:
        if self.syncing_ui:
            return
        item = self.track_tree.currentItem()
        if not item:
            return
        track_id = item.data(0, Qt.UserRole)
        if not track_id:
            return
        self.select_track(track_id)

    def select_track(self, track_id: str) -> None:
        if self.selected_track_id == track_id and not self.active_event_id:
            return
        self.selected_track_id = track_id
        self.active_event_id = ""
        self.update_labels()
        self.update_track_visibility_states()
        self.sync_track_tree_selection()
        self.render_event_list()
        self.sync_event_tree_selection()
        self.canvas.update()
        self.timeline.update()

    def on_event_selection_changed(self) -> None:
        if self.syncing_ui:
            return
        item = self.event_tree.currentItem()
        if not item:
            return
        event_id = item.data(0, Qt.UserRole)
        if not event_id:
            return
        self.activate_event(event_id)

    def activate_event(self, event_id: str) -> None:
        if self.active_event_id == event_id:
            return
        self.active_event_id = event_id
        row = self.event_row(event_id)
        if row:
            self.selected_track_id = row["track_id"]
        self.update_labels()
        self.update_track_visibility_states()
        self.sync_track_tree_selection()
        self.render_event_list()
        self.sync_event_tree_selection()
        self.canvas.update()
        self.timeline.update()

    def jump_selected_event(self) -> None:
        row = self.event_row(self.active_event_id)
        if not row:
            return
        self.selected_track_id = row["track_id"]
        self.seek_seconds(float(row["start_sec"]))

    def edit_selected_event(self) -> None:
        row = self.event_row(self.active_event_id)
        if not row:
            return
        self.selected_track_id = row["track_id"]
        self.editing_event_id = row["event_id"]
        self.pending_start = {
            "track_id": row["track_id"],
            "behavior_type": row["behavior_type"],
            "start_sec": float(row["start_sec"]),
            "confidence": row.get("confidence", "high"),
            "notes": row.get("notes", ""),
        }
        self.set_behavior(row["behavior_type"])
        self.set_confidence(row.get("confidence", "high"))
        self.zone_id_value = row.get("zone_id", "")
        self.zone_type_value = row.get("zone_type", "")
        self.camera_id_value = row.get("camera_id", self.camera_id_value or "default")
        self.notes_input.setPlainText(row.get("notes", ""))
        self.seek_seconds(float(row["end_sec"]))
        self.update_labels()
        self.render_track_list()
        self.render_event_list()
        self.timeline.update()
        self.set_status(f"正在编辑事件 {row['event_id']}")

    def delete_selected_event(self) -> None:
        row = self.event_row(self.active_event_id)
        if not row:
            return
        self.events = [event for event in self.events if event["event_id"] != row["event_id"]]
        self.rebuild_event_indices()
        if self.editing_event_id == row["event_id"]:
            self.editing_event_id = ""
            self.pending_start = None
        self.active_event_id = ""
        self.autosave()
        self.update_labels()
        self.render_event_list()
        self.timeline.update()

    def get_behavior(self) -> str:
        return self.behavior_combo.currentData()

    def set_behavior(self, behavior: str) -> None:
        index = self.behavior_combo.findData(behavior)
        if index >= 0:
            self.behavior_combo.setCurrentIndex(index)

    def get_confidence(self) -> str:
        return self.confidence_combo.currentData()

    def set_confidence(self, confidence: str) -> None:
        index = self.confidence_combo.findData(confidence)
        if index >= 0:
            self.confidence_combo.setCurrentIndex(index)

    def update_labels(self) -> None:
        total = len(self.frames)
        current = self.frame_index + 1 if total else 0
        self.frame_counter_label.setText(f"{current} / {total}")
        current_time = format_time(self.current_time())
        self.current_time_value.setText(current_time)
        self.selected_track_value.setText(self.selected_track_id)
        self.selected_track_value.setProperty("active", bool(self.selected_track_id))
        self.selected_track_value.style().unpolish(self.selected_track_value)
        self.selected_track_value.style().polish(self.selected_track_value)
        self.selected_track_value.update()
        if self.pending_start:
            self.pending_label.setText(
                f"轨迹 {self.pending_start['track_id']} · {self.pending_start['behavior_type']} · "
                f"起点 {format_time(self.pending_start['start_sec'])}s"
            )
        else:
            self.pending_label.setText("当前没有待结束事件。")
        has_pending = self.pending_start is not None
        self.start_button.setEnabled(not has_pending)
        self.end_button.setEnabled(has_pending)
        self.clear_button.setEnabled(has_pending)
        self.jump_button.setEnabled(has_pending)

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def seek_seconds(self, seconds: float) -> None:
        if not self.frames:
            return
        target = max(0, min(len(self.frames) - 1, round(seconds * self.fps())))
        if target == self.frame_index:
            return
        playing = self.play_timer.isActive()
        if playing:
            self.play_timer.stop()
            self.reset_prefetch_queue()
        path = self.frames[target]
        need_image = target not in self.base_pixmap_cache or target in self.preview_pixmap_frames
        need_seg = target + 1 not in self.frame_annotations
        decoded = None
        if need_image or need_seg:
            labels = self.pig_labels

            def read_target():
                return (
                    read_qimage(path) if need_image else None,
                    read_frame_annotation(path, target + 1, labels) if need_seg else None,
                )

            try:
                decoded, annotation = run_disk_task(self, f"读取第 {target + 1} 帧…", read_target)
            except (ValueError, OSError) as exc:
                self.set_status(f"切帧失败：{exc}")
                return
            if annotation is not None:
                self.cache_annotation(target + 1, annotation)
        self.frame_index = target
        if decoded:
            self.cache_base_pixmap(target, QPixmap.fromImage(decoded[0]), decoded[1])
        if playing:
            self.reset_playback_clock()
            self.play_timer.start(self.playback_interval_ms())
            self.prefetch_playback_frames(target)
        self.prefetch_frames(self.frame_index, radius=1)
        self.update_labels()
        self.update_track_visibility_states()
        self.canvas.update()
        self.timeline.update()

    def step_frame(self, delta: int) -> None:
        if not self.frames:
            return
        self.seek_seconds((self.frame_index + delta) / self.fps())

    def toggle_playback(self) -> None:
        if self.play_timer.isActive():
            self.play_timer.stop()
            self._playback_started_at = None
            return
        if not self.frames:
            return
        self.get_base_pixmap(self.frame_index)
        self.reset_prefetch_queue()
        self.reset_playback_clock()
        self.play_timer.start(self.playback_interval_ms())
        self.prefetch_playback_frames(self.frame_index)

    def playback_display_step(self) -> int:
        # Bound redraw/decode load to <=60 Hz without slowing source time.
        return max(1, math.ceil(self.fps() * self.playback_speed / 60))

    def playback_interval_ms(self) -> int:
        return max(
            1, round(1000 * self.playback_display_step() / (self.fps() * self.playback_speed))
        )

    def reset_playback_clock(self) -> None:
        self._playback_started_at = monotonic()
        self._playback_anchor_frame = self.frame_index
        self._playback_last_frame = self.frame_index

    def set_playback_speed(self, rate: float) -> None:
        try:
            rate = float(rate)
        except (ValueError, TypeError) as exc:
            raise ValueError("无效播放倍速。") from exc
        if rate not in PLAYBACK_SPEEDS:
            raise ValueError("无效播放倍速。")
        self.playback_speed = rate
        if self.play_timer.isActive():
            self.reset_prefetch_queue()
            self.reset_playback_clock()
            self.play_timer.start(self.playback_interval_ms())
            self.prefetch_playback_frames(self.frame_index)
        if hasattr(self, "playback_speed_actions"):
            for action in self.playback_speed_actions.actions():
                action.setChecked(action.data() == rate)

    def change_playback_speed(self, delta: int) -> None:
        index = PLAYBACK_SPEEDS.index(self.playback_speed)
        self.set_playback_speed(
            PLAYBACK_SPEEDS[max(0, min(len(PLAYBACK_SPEEDS) - 1, index + delta))]
        )

    def play_tick(self) -> None:
        if not self.frames or self.frame_index >= len(self.frames) - 1:
            self.play_timer.stop()
            self._playback_started_at = None
            self.refresh_playback_frame(force=True)
            return
        if self._playback_started_at is None or self.frame_index != self._playback_last_frame:
            self.reset_playback_clock()
        # Source time advances independently of display/decode rate. frame_index
        # remains the latest *ready* frame, so interval endpoints never point to
        # an image that is still loading in the background.
        elapsed = max(0, monotonic() - self._playback_started_at)
        source_fps = self.fps()
        if not math.isfinite(source_fps):
            self.play_timer.stop()
            self._playback_started_at = None
            self.set_status("播放已暂停：FPS 无效。")
            self.refresh_playback_frame(force=True)
            return
        due = self._playback_anchor_frame + math.floor(
            elapsed * source_fps * self.playback_speed + 1e-7
        )
        due = min(len(self.frames) - 1, due)
        self.prefetch_playback_frames(due)
        failed = next((i for i in self.failed_image_tasks if self.frame_index < i <= due), None)
        if failed is not None:
            self.play_timer.stop()
            self._playback_started_at = None
            self.set_status(
                f"播放已暂停：第 {failed + 1} 帧图片读取失败：{self.failed_image_tasks[failed]}"
            )
            self.refresh_playback_frame(force=True)
            return
        ready = [i for i in self.base_pixmap_cache if self.frame_index < i <= due]
        if not ready:
            return
        self.frame_index = max(ready)
        self._playback_last_frame = self.frame_index
        if self.frame_index == len(self.frames) - 1:
            self.play_timer.stop()
            self._playback_started_at = None
        self.refresh_playback_frame()

    def refresh_playback_frame(self, *, force: bool = False) -> None:
        self.update_labels()
        self.update_track_visibility_states()
        self.canvas.update()
        self.timeline.update()

    def get_base_pixmap(self, frame_index: int) -> QPixmap:
        cached = self.base_pixmap_cache.get(frame_index)
        if cached is not None and frame_index not in self.preview_pixmap_frames:
            self.base_pixmap_cache.move_to_end(frame_index)
            return cached
        qimage = load_qimage(self.frames[frame_index])
        pixmap = QPixmap.fromImage(qimage)
        return self.cache_base_pixmap(frame_index, pixmap)

    def get_display_pixmap(self, frame_index: int) -> QPixmap:
        cached = self.base_pixmap_cache.get(frame_index)
        if cached is not None:
            self.base_pixmap_cache.move_to_end(frame_index)
            return cached
        if not self.play_timer.isActive():
            return self.get_base_pixmap(frame_index)
        self.enqueue_prefetch(frame_index, priority=10)
        return QPixmap()

    def frame_image_size(self, frame_index: int) -> QSize:
        size = self.frame_image_sizes.get(frame_index)
        if size is None:
            reader = QImageReader(str(self.frames[frame_index]))
            reader.setAutoTransform(False)
            size = reader.size()
            if not size.isValid():
                size = self.get_base_pixmap(frame_index).size()
            self.frame_image_sizes[frame_index] = size
        return size

    def cache_base_pixmap(
        self, frame_index: int, pixmap: QPixmap, source_size: QSize | None = None
    ) -> QPixmap:
        size = source_size if source_size is not None else pixmap.size()
        self.frame_image_sizes[frame_index] = size
        if size != pixmap.size():
            self.preview_pixmap_frames.add(frame_index)
        else:
            self.preview_pixmap_frames.discard(frame_index)
        self.base_pixmap_cache[frame_index] = pixmap
        self.base_pixmap_cache.move_to_end(frame_index)

        # A bounded pixel cache; protect the displayed frame when a
        # burst of worker results arrives before the next paint event.
        def cache_bytes():
            return sum(
                p.width() * p.height() * max(1, p.depth() // 8)
                for p in self.base_pixmap_cache.values()
            )

        while len(self.base_pixmap_cache) > 1 and (
            len(self.base_pixmap_cache) > 24 or cache_bytes() > 256 * 1024 * 1024
        ):
            dropped_index = next(i for i in self.base_pixmap_cache if i != self.frame_index)
            self.base_pixmap_cache.pop(dropped_index)
            self.preview_pixmap_frames.discard(dropped_index)
            stale_keys = [key for key in self.scaled_pixmap_cache if key[0] == dropped_index]
            for key in stale_keys:
                self.scaled_pixmap_cache.pop(key, None)
        return pixmap

    def get_scaled_pixmap(self, width: int, height: int) -> tuple[QPixmap, DisplayGeometry]:
        playing = self.play_timer.isActive()
        key = (self.frame_index, width, height, playing)
        cached = self.scaled_pixmap_cache.get(key)
        if cached is not None:
            self.scaled_pixmap_cache.move_to_end(key)
            return cached
        pixmap = self.get_display_pixmap(self.frame_index)
        if pixmap.isNull():
            return QPixmap(), DisplayGeometry(0, 0, 0, 0, 1.0, 1.0)
        source = self.frame_image_size(self.frame_index)
        scale = min(width / source.width(), height / source.height())
        display_width = max(1, int(source.width() * scale))
        display_height = max(1, int(source.height() * scale))
        offset_x = (width - display_width) / 2
        offset_y = (height - display_height) / 2
        transform_mode = Qt.FastTransformation if playing else Qt.SmoothTransformation
        scaled = pixmap.scaled(display_width, display_height, Qt.KeepAspectRatio, transform_mode)
        geometry = DisplayGeometry(
            x=offset_x,
            y=offset_y,
            width=display_width,
            height=display_height,
            scale_x=display_width / source.width(),
            scale_y=display_height / source.height(),
        )
        self.scaled_pixmap_cache[key] = (scaled, geometry)
        while len(self.scaled_pixmap_cache) > 64:
            self.scaled_pixmap_cache.popitem(last=False)
        return scaled, geometry

    def paint_zones(self, painter: QPainter) -> None:
        if not self.zones or not self.display_geometry:
            return
        camera_id = self.camera_id_value or "default"
        cameras = self.zones.get("cameras", {}) or {}
        camera = cameras.get(camera_id) or cameras.get("default") or {}
        for zone in camera.get("zones", []):
            polygon = zone.get("polygon") or []
            if not polygon:
                continue
            color = QColor("#f59e0b" if zone.get("zone_type") == "feeding" else "#0ea5e9")
            painter.setPen(QPen(color, 2))
            points = [
                QPointF(
                    self.display_geometry.x + float(point[0]) * self.display_geometry.scale_x,
                    self.display_geometry.y + float(point[1]) * self.display_geometry.scale_y,
                )
                for point in polygon
            ]
            for index in range(len(points)):
                painter.drawLine(points[index], points[(index + 1) % len(points)])
            painter.drawText(points[0] + QPointF(6, 14), zone.get("zone_id", ""))

    def paint_tracks(self, painter: QPainter) -> None:
        if not self.display_geometry:
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        font = painter.font()
        font.setPointSize(10)
        font.setBold(True)
        painter.setFont(font)
        has_selected = bool(self.selected_track_id)
        rows = sorted(self.visible_tracks(), key=lambda row: row.track_id == self.selected_track_id)
        for row in rows:
            x1 = self.display_geometry.x + row.x * self.display_geometry.scale_x
            y1 = self.display_geometry.y + row.y * self.display_geometry.scale_y
            x2 = x1 + row.w * self.display_geometry.scale_x
            y2 = y1 + row.h * self.display_geometry.scale_y
            is_selected = row.track_id == self.selected_track_id
            color = selected_track_color() if is_selected else QColor(color_for_track(row.track_id))
            if row.polygons or row.points:
                # Segmented instances use their actual contours; keep only an ID chip.
                label_rect = QRectF(x1, max(0, y1 - 24), 78, 22)
                painter.fillRect(label_rect, color)
                painter.setPen(QColor("#ffffff"))
                painter.drawText(
                    label_rect.adjusted(6, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, row.track_id
                )
                continue
            rect = QRectF(x1, y1, x2 - x1, y2 - y1)
            if is_selected:
                glow = QColor(color)
                glow.setAlpha(70)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(glow, 8))
                painter.drawRect(rect.adjusted(-3, -3, 3, 3))
                fill = QColor(color)
                fill.setAlpha(28)
                painter.fillRect(rect, fill)
            elif has_selected:
                dim_fill = QColor(color)
                dim_fill.setAlpha(12)
                painter.fillRect(rect, dim_fill)
            pen_color = QColor(color)
            if not is_selected and has_selected:
                pen_color.setAlpha(120)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(pen_color, 4 if is_selected else 2))
            painter.drawRect(rect)
            label_rect = QRectF(
                x1, max(0, y1 - 24), 78 if is_selected else 72, 22 if is_selected else 20
            )
            painter.fillRect(label_rect, color)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(
                label_rect.adjusted(6, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, f"{row.track_id}"
            )
            if is_selected:
                handle_color = QColor("#ffffff")
                painter.setBrush(handle_color)
                painter.setPen(QPen(color, 1))
                handle_size = 6
                for px, py in (
                    (rect.left(), rect.top()),
                    (rect.right(), rect.top()),
                    (rect.left(), rect.bottom()),
                    (rect.right(), rect.bottom()),
                ):
                    painter.drawEllipse(QPointF(px, py), handle_size / 2, handle_size / 2)
                painter.setBrush(Qt.NoBrush)

    def track_at_position(self, x: float, y: float) -> str | None:
        if not self.display_geometry:
            return None
        for row in reversed(self.visible_tracks()):
            x1 = self.display_geometry.x + row.x * self.display_geometry.scale_x
            y1 = self.display_geometry.y + row.y * self.display_geometry.scale_y
            x2 = x1 + row.w * self.display_geometry.scale_x
            y2 = y1 + row.h * self.display_geometry.scale_y
            if x1 <= x <= x2 and y1 <= y <= y2:
                return row.track_id
        return None

    def frame_to_x(self, frame_number: int, left: float, right: float) -> float:
        total = max(1, len(self.frames))
        if total == 1:
            return left
        ratio = (max(1, min(total, frame_number)) - 1) / (total - 1)
        return left + ratio * (right - left)

    def x_to_frame(self, x: float, left: float, right: float) -> int:
        total = max(1, len(self.frames))
        if total == 1:
            return 1
        ratio = (x - left) / max(1.0, (right - left))
        ratio = max(0.0, min(1.0, ratio))
        return max(1, min(total, round(ratio * (total - 1)) + 1))

    def frame_to_seconds(self, frame_number: int) -> float:
        return (max(1, frame_number) - 1) / self.fps()

    def x_to_seconds(self, x: float, left: float, right: float) -> float:
        return self.frame_to_seconds(self.x_to_frame(x, left, right))

    def drag_pending(self, seconds: float) -> None:
        if not self.pending_start:
            return
        self.pending_start["start_sec"] = seconds
        self.update_labels()
        self.timeline.update()

    def drag_event_boundary(self, event_id: str, kind: str, seconds: float) -> None:
        row = self.event_row(event_id)
        if not row:
            return
        start = float(row["start_sec"])
        end = float(row["end_sec"])
        min_step = 1 / self.fps()
        candidate = dict(row)
        if kind == "start":
            candidate["start_sec"] = format_time(min(seconds, max(0.0, end - min_step)))
        else:
            candidate["end_sec"] = format_time(max(seconds, start + min_step))
        if self.has_overlap_conflict(candidate, exclude_event_id=row["event_id"]):
            return
        row.update(candidate)
        self.timeline_drag_dirty = True
        self.timeline.update()

    def finish_timeline_drag(self) -> None:
        if not self.timeline_drag_dirty:
            return
        self.timeline_drag_dirty = False
        self.rebuild_event_indices()
        self.autosave()
        self.render_event_list()

    def has_overlap_conflict(self, candidate: dict[str, str], exclude_event_id: str = "") -> bool:
        candidate_start = float(candidate["start_sec"])
        candidate_end = float(candidate["end_sec"])
        for row in self.events:
            if exclude_event_id and row["event_id"] == exclude_event_id:
                continue
            if row.get("track_id") != candidate.get("track_id"):
                continue
            if row.get("clip_id") != candidate.get("clip_id"):
                continue
            row_start = float(row["start_sec"])
            row_end = float(row["end_sec"])
            if candidate_start < row_end and candidate_end > row_start:
                return True
        return False

    def mark_start(self) -> None:
        if self.pending_start:
            self.set_status("请先结束当前事件，再开始新的事件。")
            return
        if not self.selected_track_id:
            self.set_status("请先选择一条轨迹。")
            return
        self.pending_start = {
            "track_id": self.selected_track_id,
            "behavior_type": self.get_behavior(),
            "start_sec": self.current_time(),
            "confidence": self.get_confidence(),
            "notes": self.notes_input.toPlainText().strip(),
        }
        self.editing_event_id = ""
        self.update_labels()
        self.timeline.update()
        self.set_status(f"已为轨迹 {self.selected_track_id} 标记开始时间。")

    def mark_end(self) -> None:
        if not self.pending_start:
            self.set_status("请先标记开始时间。")
            return
        if self.selected_track_id != self.pending_start["track_id"]:
            self.set_status("保存事件时请保持选中同一条轨迹。")
            return
        start = float(self.pending_start["start_sec"])
        end = self.current_time()
        if end <= start:
            self.set_status("结束时间必须晚于开始时间。")
            return
        row = {
            "event_id": "",
            "clip_id": self.current_clip_id(),
            "clip_filename": self.current_clip_id(),
            "track_source_file": f"{self.current_clip_id()}/*.json",
            "track_id": self.pending_start["track_id"],
            "behavior_type": self.pending_start["behavior_type"],
            "zone_id": self.zone_id_value,
            "zone_type": self.zone_type_value,
            "start_sec": format_time(start),
            "end_sec": format_time(end),
            "confidence": self.get_confidence(),
            "annotator": self.annotator_input.text().strip(),
            "camera_id": self.camera_id_value or "default",
            "notes": self.notes_input.toPlainText().strip() or self.pending_start.get("notes", ""),
        }
        row["event_id"] = event_id_for(row)
        if self.has_overlap_conflict(row, exclude_event_id=self.editing_event_id):
            self.set_status("该轨迹在这个时间范围内已经有其他行为标注。")
            return
        if self.editing_event_id:
            self.events = [
                event for event in self.events if event["event_id"] != self.editing_event_id
            ]
        self.events = [event for event in self.events if event["event_id"] != row["event_id"]]
        self.events.append(row)
        self.rebuild_event_indices()
        self.active_event_id = row["event_id"]
        self.editing_event_id = ""
        self.pending_start = None
        self.autosave()
        self.update_labels()
        self.render_event_list()
        self.timeline.update()
        self.set_status(f"已保存轨迹 {row['track_id']} 的 {row['behavior_type']} 事件。")

    def clear_pending(self) -> None:
        self.pending_start = None
        self.editing_event_id = ""
        self.update_labels()
        self.timeline.update()
        self.set_status("已清除待结束事件。")

    def jump_to_pending(self) -> None:
        if not self.pending_start:
            return
        self.selected_track_id = self.pending_start["track_id"]
        self.seek_seconds(float(self.pending_start["start_sec"]))

    def autosave(self) -> None:
        if not self.output_path:
            return
        write_csv_rows(self.output_path, self.events)

    def reset_prefetch_queue(self, *, keep_failures: bool = False) -> None:
        self.prefetch_generation += 1
        self.scan_busy = False
        self.image_thread_pool.clear()
        self.pending_image_tasks.clear()
        if not keep_failures:
            self.failed_image_tasks.clear()

    def prefetch_playback_frames(self, due: int) -> None:
        step = self.playback_display_step()
        # 0.3 s of look-ahead, capped at 12 previews. Priority goes to the
        # frame due now rather than a stale queue; the pixel cache is bounded.
        count = min(12, max(6, math.ceil(self.fps() * self.playback_speed * 0.3 / step)))
        # Keep a stable sampling grid. Timer jitter must not alternate odd/even
        # look-ahead queues at 4x and decode twice as many frames as we display.
        target = (
            self._playback_anchor_frame + max(0, (due - self._playback_anchor_frame) // step) * step
        )
        self.enqueue_prefetch(target, priority=10)
        if due == len(self.frames) - 1:
            self.enqueue_prefetch(due, priority=10)
        for offset in range(1, count + 1):
            self.enqueue_prefetch(target + offset * step)

    def enqueue_prefetch(self, frame_index: int, *, priority: int = 0) -> None:
        if not self.frames:
            return
        if frame_index < 0 or frame_index >= len(self.frames):
            return
        if frame_index in self.base_pixmap_cache or frame_index in self.pending_image_tasks:
            return
        if frame_index in self.failed_image_tasks:
            return
        if len(self.pending_image_tasks) >= 24:
            if priority <= 0:
                return
            # Slow disks must not accumulate an unbounded backlog of frames
            # that are already behind playback. Running stale jobs are ignored.
            self.reset_prefetch_queue(keep_failures=True)
        self.pending_image_tasks.add(frame_index)
        generation = self.prefetch_generation
        worker = ImagePrefetchWorker(
            generation,
            frame_index,
            self.frames[frame_index],
            preview=self.play_timer.isActive(),
            include_annotation=frame_index + 1 not in self.frame_annotations,
            pig_labels=self.pig_labels,
        )
        worker.signals.loaded.connect(self.on_prefetch_loaded)
        worker.signals.failed.connect(self.on_prefetch_failed)
        self.image_thread_pool.start(worker, priority)

    def on_prefetch_loaded(
        self,
        generation: int,
        frame_index: int,
        image: QImage,
        width: int = 0,
        height: int = 0,
        annotation=None,
    ) -> None:
        if generation != self.prefetch_generation:
            return
        self.pending_image_tasks.discard(frame_index)
        self.failed_image_tasks.pop(frame_index, None)
        if annotation is not None:
            self.cache_annotation(frame_index + 1, annotation)
        if frame_index in self.base_pixmap_cache:
            return
        pixmap = QPixmap.fromImage(image)
        size = QSize(width, height) if width and height else image.size()
        self.cache_base_pixmap(frame_index, pixmap, size)
        if frame_index == self.frame_index:
            self.canvas.update()

    def on_prefetch_failed(self, generation: int, frame_index: int, error: str) -> None:
        if generation != self.prefetch_generation:
            return
        self.pending_image_tasks.discard(frame_index)
        self.failed_image_tasks[frame_index] = error

    def prefetch_frames(self, center_index: int, radius: int = 1) -> None:
        if not self.frames:
            return
        start = max(0, center_index - 1)
        end = min(len(self.frames), center_index + radius + 1)
        for frame_index in range(start, end):
            self.enqueue_prefetch(frame_index)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.play_timer.stop()
        self.annotation_scan_timer.stop()
        self.reset_prefetch_queue()
        super().closeEvent(event)

    def export_current_csv(self) -> None:
        if not self.output_path:
            self.set_status("当前还没有可导出的标注。")
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "导出标注 CSV", str(self.output_path), "CSV files (*.csv)"
        )
        if not target:
            return
        write_csv_rows(Path(target), self.events)
        self.set_status("已导出 CSV。")
