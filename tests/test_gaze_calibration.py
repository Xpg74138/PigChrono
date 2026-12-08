import numpy as np
import pytest

from annot_pipeline.gaze_calibration import RidgeCalibration
from annot_pipeline.gaze_data import CALIBRATION_POINTS, VALIDATION_POINTS


def calibration_data(outliers=False):
    rng = np.random.default_rng(73)
    projection = rng.normal(size=(2, 258))
    labels = np.repeat(np.asarray(CALIBRATION_POINTS), 30, axis=0)
    features = labels @ projection + rng.normal(scale=0.005, size=(len(labels), 258))
    if outliers:
        features[::15] += 20
    return features, labels, np.repeat(np.arange(13), 30), projection


def test_ridge_generalizes_to_unused_targets_and_records_point_cross_validation():
    features, labels, ids, projection = calibration_data(outliers=True)
    calibration = RidgeCalibration()
    ok, error, _ = calibration.calibrate(features, labels, ids)
    assert ok and np.isfinite(error)
    predictions = np.asarray(
        [calibration.predict(np.asarray(point) @ projection)[1] for point in VALIDATION_POINTS]
    )
    assert np.max(np.linalg.norm(predictions - VALIDATION_POINTS, axis=1)) < 0.02
    assert calibration.details["cv_error_normalized"] < 0.03
    assert sum(calibration.details["point_discarded_counts"]) >= 26
    assert calibration.details["feature_count"] == 258


def test_ridge_does_not_clip_outside_screen_predictions():
    features, labels, ids, projection = calibration_data()
    calibration = RidgeCalibration()
    assert calibration.calibrate(features, labels, ids)[0]
    ok, point = calibration.predict(np.asarray([1.4, -0.4]) @ projection)
    assert ok and point[0] > 1 and point[1] < 0
    assert calibration.predict(np.full(258, np.nan)) == (False, None)


@pytest.mark.parametrize(
    "problem", ["missing_point_samples", "nonfinite", "collapsed", "wrong_shape"]
)
def test_ridge_rejects_bad_calibration_without_previous_model_reuse(problem):
    features, labels, ids, _ = calibration_data()
    calibration = RidgeCalibration()
    assert calibration.calibrate(features, labels, ids)[0]
    if problem == "missing_point_samples":
        keep = (ids != 0) | (np.arange(len(ids)) < 3)
        features, labels, ids = features[keep], labels[keep], ids[keep]
    elif problem == "nonfinite":
        features[0, 0] = np.nan
    elif problem == "collapsed":
        features[:] = 1
    else:
        labels = labels[:, :1]
    assert not calibration.calibrate(features, labels, ids)[0]
    assert not calibration.has_calibrated


def test_ridge_equalizes_targets_despite_different_dwell_times():
    features, labels, ids, projection = calibration_data()
    calibration = RidgeCalibration()
    assert calibration.calibrate(features, labels, ids)[0]
    expected = calibration.predict(np.asarray([0.4, 0.7]) @ projection)[1]
    oversampled = np.r_[np.arange(len(ids)), np.tile(np.flatnonzero(ids == 0), 10)]
    other = RidgeCalibration()
    assert other.calibrate(features[oversampled], labels[oversampled], ids[oversampled])[0]
    assert (
        np.linalg.norm(np.asarray(other.predict(np.asarray([0.4, 0.7]) @ projection)[1]) - expected)
        < 0.01
    )


def test_selection_prefers_raw_affine_when_other_features_are_nuisance_noise():
    rng = np.random.default_rng(25)
    labels = np.repeat(np.asarray(CALIBRATION_POINTS), 36, axis=0)
    features = rng.normal(size=(len(labels), 258))
    features[:, :2] = labels * [1.4, 0.7] + [0.2, -0.1] + rng.normal(scale=0.002, size=labels.shape)
    calibration = RidgeCalibration()
    assert calibration.calibrate(
        features, labels, np.repeat(np.arange(13), 36), screen_size=(1536, 960)
    )[0]
    assert calibration.details["mapping"] == "raw-affine"
    assert calibration.details["fitted_feature_count"] == 2
    assert {score["mapping"] for score in calibration.details["candidate_scores"]} == {
        "raw-affine",
        "feature-ridge",
    }
    assert calibration.details["selection_metric"].startswith("held-calibration-target")
    assert calibration.predict([1, 2]) == (False, None)


def test_selection_keeps_feature_mapping_when_raw_model_coordinates_collapse():
    features, labels, ids, projection = calibration_data()
    features[:, :2] = 0
    projection[:, :2] = 0
    calibration = RidgeCalibration()
    assert calibration.calibrate(features, labels, ids)[0]
    assert calibration.details["mapping"] == "feature-ridge"
    for point in VALIDATION_POINTS:
        assert (
            np.linalg.norm(
                np.asarray(calibration.predict(np.asarray(point) @ projection)[1]) - point
            )
            < 0.02
        )
