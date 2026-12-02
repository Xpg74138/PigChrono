import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPolygonF
from PySide6.QtWidgets import QApplication

from annot_pipeline import relation_visualization as visual


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def event(**changes):
    return dict(
        event_id="edge",
        dimension="relation",
        track_id="0",
        subject_id="pig:0",
        object_id="pig:2",
        predicate="attacking",
        state="present",
        confidence="high",
        review_status="needs_review",
        source="vlm_prelabel",
        start_frame="2",
        end_frame="4",
        observed_frames="[2, 4]",
        **changes,
    )


def test_frame_visibility_sparse_gaps_and_review_states():
    objects = [{"instance_id": "pig:0"}, {"instance_id": "pig:2"}]
    row = event()
    assert not visual.annotations_at_frame([row], objects, 1, 25)["relations"]
    assert visual.annotations_at_frame([row], objects, 2, 25)["relations"] == [row]
    assert not visual.annotations_at_frame([row], objects, 3, 25)["relations"]
    assert visual.annotations_at_frame([row], objects, 4, 25)["relations"] == [row]
    assert not visual.annotations_at_frame([row], objects, 5, 25)["relations"]
    confirmed = dict(row, review_status="confirmed")
    assert visual.annotations_at_frame([confirmed], objects, 3, 25)["relations"] == [confirmed]
    unresolved = visual.annotations_at_frame([row], objects[:1], 2, 25)
    assert unresolved["unresolved"] == [row] and not unresolved["relations"]
    assert not visual.annotations_at_frame([dict(row, review_status="rejected")], objects, 2, 25)[
        "relations"
    ]


def test_negative_unknown_and_unreviewed_never_become_confirmed_positive_edges():
    rows = [
        event(),
        dict(event(), event_id="unknown", state="unknown"),
        dict(event(), event_id="negative", state="absent"),
    ]
    assert visual.filter_relations(rows) == rows[:1]
    assert visual.filter_relations(rows, "not_absent") == rows[:2]
    assert visual.filter_relations(rows, "all") == rows
    assert not visual.filter_relations(rows, review="confirmed")
    assert not visual.filter_relations(rows, subject="pig:2")
    assert visual.edge_style(rows[0])[1] == Qt.DashLine
    assert visual.edge_style(rows[1])[1] == Qt.DotLine
    assert visual.edge_style(rows[2])[1] == Qt.DashDotLine
    assert visual.edge_style(dict(rows[0], review_status="confirmed"))[1] == Qt.SolidLine


def test_seg_anchor_uses_actual_mask_not_box_center():
    # The bounding-box center (45,45) is outside this L-shaped segmentation.
    polygon = [[0, 0], [90, 0], [90, 20], [20, 20], [20, 90], [0, 90]]
    obj = {"box": [0, 0, 90, 90], "polygons": [polygon]}
    anchor = visual.instance_anchor(obj)
    assert QPolygonF([QPointF(*p) for p in polygon]).containsPoint(anchor, Qt.OddEvenFill)
    obj["polygons"].insert(0, [[150, 150], [152, 150], [150, 152]])
    assert visual.instance_anchor(obj) == anchor  # Largest part, not arbitrary first part.


def test_all_edges_and_reciprocal_directions_render_with_separate_hit_targets(app):
    image = QImage(700, 400, QImage.Format_RGB32)
    image.fill(Qt.white)
    painter = QPainter(image)
    rows = [
        event(),
        dict(event(), event_id="inverse", track_id="2", subject_id="pig:2", object_id="pig:0"),
    ]
    hits = visual.draw_relation_edges(
        painter, rows, {"pig:0": QPointF(80, 200), "pig:2": QPointF(620, 200)}, QRectF(image.rect())
    )
    painter.end()
    assert {hit["event_id"] for hit in hits} == {"edge", "inverse"}
    assert hits[0]["path"].boundingRect() != hits[1]["path"].boundingRect()
    assert not hits[0]["label_rect"].intersects(hits[1]["label_rect"])
    assert all(QRectF(image.rect()).contains(hit["label_rect"]) for hit in hits)
