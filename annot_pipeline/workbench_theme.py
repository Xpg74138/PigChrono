"""Shared light-only desktop tokens, vector icons and readable controls."""

from __future__ import annotations

from hashlib import sha256

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

THEMES = {
    "light": {
        "base": "#e9edf2",
        "panel": "#f3f5f7",
        "input": "#ffffff",
        "raised": "#e3e8ef",
        "text": "#1b2430",
        "muted": "#536172",
        "line": "#d0d7e2",
        "edge": "#6b7788",
        "accent": "#005fcc",
        "danger": "#b91c1c",
        "success": "#166534",
        "action": "#2563eb",
        "action_hover": "#1d4ed8",
        "commit": "#15803d",
        "commit_hover": "#166534",
        "pending_bg": "#fff4cc",
        "pending_text": "#654600",
        "pending_edge": "#9a6700",
        "playhead": "#d71933",
        "playhead_edge": "#17202e",
        "playhead_halo": "#ffffff",
    },
}
CATEGORY_COLORS = {
    "lateral_lying": "#c084fc",  # bright purple
    "sternal_lying": "#6ee77d",  # bright green
    "dog_sitting": "#ffc04d",  # bright amber / orange
    "standing": "#60a5fa",  # bright blue
    "drinking_from": "#22d3ee",  # bright cyan
    "feeding_from": "#f472b6",  # bright pink
    "attacking": "#ff6b6b",  # bright coral red
    "sleeping": "#d8f05a",  # bright yellow-green
    "unknown": "#cbd5e1",  # light neutral; never imply standing for an unlabelled pig
}
CATEGORY_TEXT = "#14202e"  # Dark ink stays readable on every bright category swatch.
# Coarse historical labels are not silently promoted to a modern fine class.
LEGACY_CATEGORY_COLORS = {"lying": "#ddd6fe", "walking": "#bfdbfe"}
UNLABELLED_COLOR = "#f1f5f9"


def annotation_style(row):
    """One semantic colour/label mapping for timelines, chips and row swatches."""
    from annot_pipeline import annotations as data
    from annot_pipeline import label_catalog as catalog
    from annot_pipeline import legacy_annotations as legacy

    fields = row.get("_completion", row)
    dimension = fields.get("dimension")
    if dimension not in {"posture", "relation"}:
        dimension = None
    key = fields.get("posture" if dimension == "posture" else "predicate") if dimension else None
    original = row.get("original_behavior") or row.get("behavior_type") or ""
    if not key and dimension == "posture" and original in LEGACY_CATEGORY_COLORS:
        key = original
    label = data.LABELS.get(key, legacy.LABELS.get(original, data.LABELS.get(original, original)))
    if not key and original:
        label = "待填 · 原：" + label
    if not label:
        label = "姿态待填" if dimension == "posture" else "行为待填" if dimension else "类型待定"
    custom = catalog.row_definition(row)
    if custom:
        label = custom["name_zh"]
    return {
        "dimension": dimension,
        "key": key,
        "label": label.replace("（含走动）", ""),
        "color": custom["color"]
        if custom
        else CATEGORY_COLORS.get(key, LEGACY_CATEGORY_COLORS.get(key, UNLABELLED_COLOR)),
        "state": fields.get("state") if dimension == "relation" else None,
        "incomplete": row.get("_completion") is not None or data.is_partial_annotation(row),
    }


# Identity and category are deliberately separate visual channels. These first
# thirteen colours are assigned to pig IDs, never to the pig's current posture.
INSTANCE_COLORS = (
    "#ff6b6b",
    "#60a5fa",
    "#ffe066",
    "#c084fc",
    "#69db7c",
    "#ffad42",
    "#f783c7",
    "#63e6be",
    "#91a7ff",
    "#d8f05a",
    "#ee99f4",
    "#22d3ee",
    "#e7c89c",
)


class InstancePalette:
    """Stable per-clip identities; reserve colours even while pigs are hidden."""

    def __init__(self):
        self.assigned = {}

    @staticmethod
    def key(track_id):
        value = str(track_id).removeprefix("pig:")
        return str(int(value)) if value.isdecimal() else value

    def register(self, track_ids):
        # Sorting makes a newly loaded frame independent of SEG/list order.
        keys = {self.key(track_id) for track_id in track_ids}
        for key in sorted(keys, key=lambda s: (0, int(s)) if s.isdecimal() else (1, s)):
            self.color(key)

    def color(self, track_id):
        key = self.key(track_id)
        if key in self.assigned:
            return self.assigned[key]
        preferred = (
            int(key) - 1
            if key.isdecimal()
            else int.from_bytes(sha256(key.encode()).digest()[:4], "big")
        ) % len(INSTANCE_COLORS)
        used = set(self.assigned.values())
        for offset in range(len(INSTANCE_COLORS)):
            color = INSTANCE_COLORS[(preferred + offset) % len(INSTANCE_COLORS)]
            if color not in used:
                self.assigned[key] = color
                return color
        # Unexpected clips with >13 IDs should still open without recycling the
        # first thirteen colours or changing previously assigned identities.
        index = len(self.assigned)
        while True:
            color = QColor.fromHsv((index * 137) % 360, 100 + index // 360 % 30, 255).name()
            if color not in used:
                self.assigned[key] = color
                return color
            index += 1


def color_swatch(color: str) -> QIcon:
    pixmap = QPixmap(14, 14)
    pixmap.fill(QColor(color))
    painter = QPainter(pixmap)
    painter.setPen(QColor(CATEGORY_TEXT))
    painter.drawRect(0, 0, 13, 13)
    painter.end()
    return QIcon(pixmap)


PATHS = {
    "folder": '<path d="M3 6h6l2 2h10v12H3z"/><path d="M3 6V4h6l2 2"/>',
    "select": '<path d="m5 3 14 10-7 1-3 7z"/>',
    "hand": '<path d="M7 13V6h3V3h3v3h3v2h3v8l-4 5H9l-6-7 2-2 4 4"/>',
    "polygon": (
        '<path d="m5 5 14 2-3 13L4 16z"/>'
        '<path d="M3 3h4v4H3zM17 5h4v4h-4zM14 18h4v4h-4zM2 14h4v4H2z"/>'
    ),
    "undo": '<path d="m8 5-5 5 5 5M3 10h10a7 7 0 0 1 0 14"/>',
    "redo": '<path d="m16 5 5 5-5 5M21 10H11a7 7 0 0 0 0 14"/>',
    "save": '<path d="M4 3h13l4 4v14H3V3zM7 3v6h10V3M7 21v-8h10v8"/>',
    "focus": '<path d="M8 3H3v5M16 3h5v5M3 16v5h5M16 21h5v-5"/>',
    "queue": '<path d="M9 5h12M9 12h12M9 19h12"/><path d="M3 4h2v2H3zM3 11h2v2H3zM3 18h2v2H3z"/>',
    "objects": '<circle cx="8" cy="8" r="4"/><circle cx="17" cy="17" r="4"/><path d="m11 11 3 3"/>',
    "graph": (
        '<circle cx="4" cy="12" r="3"/><circle cx="19" cy="5" r="3"/>'
        '<circle cx="19" cy="19" r="3"/><path d="m7 11 9-5M7 13l9 5"/>'
    ),
    "help": '<circle cx="12" cy="12" r="10"/><path d="M9 8a3 3 0 0 1 6 0c0 3-3 2-3 5m0 3v1"/>',
    "left": '<path d="m15 4-8 8 8 8"/>',
    "right": '<path d="m9 4 8 8-8 8"/>',
    "play": '<path d="m7 3 14 9-14 9z"/>',
    "pause": '<path d="M7 3v18M17 3v18"/>',
    "range_start": '<path d="M5 3v18M5 4h13l-3 4 3 4H5"/>',
    "export": '<path d="M4 14v7h16v-7M12 16V2m-5 5 5-5 5 5"/>',
}


def icon(name: str, color: str = "#536172") -> QIcon:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round">'
        f"{PATHS.get(name, PATHS['objects'])}</svg>"
    )
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    result = QIcon()
    for size in (20, 40, 60):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        result.addPixmap(pixmap)
    return result


def stylesheet(mode: str = "light") -> str:
    t = THEMES[mode]
    return f"""
    QWidget {{ background: {t["panel"]}; color: {t["text"]}; font-size: 13px; }}
    QMainWindow, QWidget#canvasWorkspace {{ background: {t["base"]}; }}
    QLabel {{ background: transparent; border: none; }}
    QLabel[muted="true"] {{ color: {t["muted"]}; }}
    QFrame {{ border: none; border-radius: 0; }}
    QFrame#workbenchTop {{ border-bottom: 1px solid {t["line"]}; }}
    QFrame#navigationRail, QFrame#inspector {{ border-right: 1px solid {t["line"]}; }}
    QFrame#subjectContext {{ background: {t["input"]}; border: 1px solid {t["line"]};
      border-left: 5px solid {t["text"]}; }}
    QFrame#subjectContext[recent="true"] {{ background: #eef4ff;
      border-color: #9bb9df; }}
    QLabel#subjectIdentity {{ font-size: 22px; font-weight: 500; color: {t["text"]}; }}
    QFrame#annotationModeSwitch {{ background: transparent; }}
    QFrame#annotationModeSwitch QToolButton {{ background: {t["input"]};
      border: 1px solid {t["line"]}; padding: 1px 3px; }}
    QFrame#annotationModeSwitch QToolButton:checked {{
      color: white; background: {t["action"]}; border: 2px solid {t["action"]};
      font-size: 14px; font-weight: 700; }}
    QLabel#annotationModeSummary {{ background: #eaf2ff; color: #17365c;
      border-left: 3px solid {t["accent"]}; padding: 4px; font-size: 14px; }}
    QLabel#annotationEditingHint[editing="true"] {{ background: #fff4cc;
      color: #654600; border: 1px solid #9a6700; padding: 4px; font-weight: 500; }}
    QToolButton, QPushButton {{ color: {t["text"]}; border: 1px solid {t["line"]};
      background: {t["input"]}; padding: 3px 6px; min-height: 20px; border-radius: 3px; }}
    QToolButton {{ border-color: transparent; background: transparent; padding: 1px 3px; }}
    QToolButton:hover, QPushButton:hover {{ background: {t["raised"]}; }}
    QToolButton:checked, QPushButton:checked {{
      background: {t["raised"]}; border-color: {t["line"]}; }}
    QPushButton[role="primary"], QToolButton[role="primary"] {{
      background: {t["action"]}; border-color: {t["action"]}; color: white; font-weight: 700; }}
    QPushButton[role="primary"]:hover, QToolButton[role="primary"]:hover {{
      background: {t["action_hover"]}; color: white; }}
    QPushButton[role="commit"], QToolButton[role="commit"] {{
      background: {t["commit"]}; border: 2px solid {t["commit"]};
      color: white; font-weight: 700; }}
    QPushButton[role="commit"]:hover, QToolButton[role="commit"]:hover {{
      background: {t["commit_hover"]}; color: white; }}
    QToolButton[role="playback"] {{ background: #eaf2ff; color: #004a9f;
      border: 1px solid {t["accent"]}; font-weight: 700; }}
    QToolButton[role="playback"][playing="true"] {{ background: {t["action"]}; color: white; }}
    QToolButton[role="playback"]:hover {{ background: #dbeafe; color: #004a9f; }}
    QToolButton[role="playback"][playing="true"]:hover {{
      background: {t["action_hover"]}; color: white; }}
    QPushButton[role="danger"] {{ color: {t["danger"]}; border-color: #edc5ca; }}
    QPushButton[role="danger"]:hover {{ background: #fff1f2; }}
    QPushButton:disabled, QToolButton:disabled,
    QPushButton[role="primary"]:disabled, QToolButton[role="primary"]:disabled,
    QPushButton[role="commit"]:disabled, QToolButton[role="commit"]:disabled,
    QToolButton[role="playback"]:disabled, QPushButton[role="danger"]:disabled {{
      background: {t["raised"]};
      color: {t["muted"]}; border-color: {t["line"]}; }}
    QWidget#frameTransport {{ border-top: 1px solid {t["line"]}; }}
    QWidget#frameTransport QToolButton, QWidget#frameTransport QPushButton {{
      min-height: 0; padding: 2px 5px; }}
    QWidget#frameTransport QLineEdit, QWidget#frameTransport QSpinBox {{ padding: 2px 3px; }}
    QLabel#annotationModeSummary[workflow="pending"],
    QLabel#annotationModeSummary[workflow="dirty"] {{ background: {t["pending_bg"]};
      color: {t["pending_text"]}; border-left-color: {t["pending_edge"]}; font-weight: 700; }}
    QLabel#annotationModeSummary[workflow="error"] {{ background: #fff1f2;
      color: {t["danger"]}; border-left-color: {t["danger"]}; font-weight: 700; }}
    QLabel#saveIndicator {{ padding: 0px 4px; }}
    QLabel#saveIndicator[workflow="pending"], QLabel#saveIndicator[workflow="dirty"] {{
      background: {t["pending_bg"]}; color: {t["pending_text"]}; font-weight: 700; }}
    QLabel#saveIndicator[workflow="error"] {{ background: #fff1f2;
      color: {t["danger"]}; font-weight: 700; }}
    QLabel#saveIndicator[workflow="saved"] {{ color: {t["success"]}; font-weight: 700; }}
    QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {{
      background: {t["input"]}; color: {t["text"]}; border: 1px solid #b4bfce;
      border-radius: 2px; padding: 3px; selection-background-color: #2563eb; selection-color: white;
    }}
    QComboBox {{ min-height: 22px; }}
    QComboBox#activeAnnotationLabel {{ font-size: 14px; font-weight: 700;
      border: 2px solid {t["accent"]}; }}
    QComboBox QAbstractItemView {{ background: {t["input"]}; color: {t["text"]};
      selection-background-color: {t["raised"]}; }}
    QAbstractItemView {{ background: {t["input"]}; alternate-background-color: {t["panel"]};
      color: {t["text"]}; border: none; outline: none; }}
    QAbstractItemView::item {{ min-height: 26px; padding: 1px 4px; }}
    QAbstractItemView::item:selected {{ background: {t["raised"]}; color: {t["text"]};
      border-left: 2px solid {t["accent"]}; }}
    QHeaderView::section {{ background: {t["panel"]}; color: {t["muted"]}; border: none;
      border-bottom: 1px solid {t["line"]}; padding: 4px; }}
    QToolButton[keyboardFocus="true"]:focus, QPushButton[keyboardFocus="true"]:focus,
    QLineEdit:focus, QComboBox:focus,
    QTextEdit:focus, QAbstractItemView:focus {{ border: 2px solid {t["accent"]}; }}
    QPushButton[role="primary"][keyboardFocus="true"]:focus,
    QToolButton[role="primary"][keyboardFocus="true"]:focus,
    QPushButton[role="commit"][keyboardFocus="true"]:focus,
    QToolButton[role="commit"][keyboardFocus="true"]:focus,
    QToolButton[role="playback"][playing="true"][keyboardFocus="true"]:focus {{
      border: 2px solid white; }}
    QFrame#annotationModeSwitch QToolButton:checked[keyboardFocus="true"]:focus {{
      border: 2px solid white; }}
    QTabWidget::pane {{ border: none; }}
    QTabBar::tab {{ padding: 6px 10px; background: {t["panel"]};
      border-bottom: 2px solid transparent; }}
    QTabBar::tab:selected {{ border-bottom-color: {t["accent"]}; background: {t["raised"]}; }}
    QMenu {{ background: {t["input"]}; border: 1px solid {t["edge"]}; padding: 3px; }}
    QMenu::item {{ padding: 6px 20px; }}
    QMenu::item:selected {{ background: {t["raised"]}; }}
    QScrollArea {{ border: none; }}
    QScrollBar:vertical {{ background: {t["panel"]}; width: 9px; }}
    QScrollBar::handle:vertical {{ background: {t["edge"]}; min-height: 25px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QToolTip {{ color: {t["text"]}; background: {t["input"]};
      border: 1px solid {t["edge"]}; padding: 5px; }}
    """


def apply_palette(widget, mode: str = "light") -> None:
    t = THEMES[mode]
    palette = widget.palette()
    for role, color in (
        (QPalette.Window, t["panel"]),
        (QPalette.Base, t["input"]),
        (QPalette.Text, t["text"]),
        (QPalette.WindowText, t["text"]),
        (QPalette.Button, t["panel"]),
        (QPalette.ButtonText, t["text"]),
        (QPalette.PlaceholderText, t["muted"]),
        (QPalette.Highlight, "#2563eb"),
        (QPalette.HighlightedText, "#ffffff"),
    ):
        palette.setColor(role, QColor(color))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor(t["muted"]))
    palette.setColor(QPalette.Disabled, QPalette.Button, QColor(t["raised"]))
    widget.setPalette(palette)
    font = QFont("Noto Sans CJK SC")
    font.setFamilies(["Noto Sans CJK SC", "Noto Sans SC", "Microsoft YaHei", "DejaVu Sans"])
    font.setPixelSize(13)
    font.setWeight(QFont.Normal)
    widget.setFont(font)
    widget.setStyleSheet(stylesheet(mode))
