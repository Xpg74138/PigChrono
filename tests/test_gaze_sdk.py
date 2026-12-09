"""The desktop adapter delegates algorithms; these fakes never open a camera."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from annot_pipeline.gaze_sdk import ALGORITHM, OfficialCalibration


@pytest.fixture
def sdk(monkeypatch):
    class Config:
        cali_mode = 13
        camera_position = (17.15, -0.68)
        screen_physical_size = None
        eye_blink_threshold = 10
        cali_click_mode = False
        lissajous_frame_latency = 4
        lissajous_duration = 24.0
        lissajous_freq_x = 1 / 12
        lissajous_freq_y = 1 / 8

    class Controller:
        def __init__(self, **kwargs):
            self.arguments = kwargs
            self.cali_mode = SimpleNamespace(value=kwargs["cali_mode"])
            self.x, self.y, self.progress = 0.4, 0.6, 44
            self._current_index, self._n_frame_added, self._n_frame_need_collect = 2, 20, 45
            self._prepare_time, self._wait_time = 1.5, 0.5
            self.eye_blink_threshold = kwargs["eye_blink_threshold"]
            self.feature_vectors = [[[1, 2, 3], [4, 5, 6]], [[7, 8, 9], [10, 11, 12]]]
            self.label_vectors = [[[0.1, 0.2]] * 2, [[0.8, 0.9]] * 2]
            self.feature_ids = [[[0]] * 2, [[1]] * 2]
            self.converted = []

        def new_session(self):
            self.calibrating = True

        def add_cali_feature(self, **kwargs):
            self.received = kwargs

        def set_calibration_results(self, *values):
            self.results = values

        def convert_to_pixel(self, xy):
            self.converted.append(xy)
            return [xy[axis] * self.arguments["screen_size"][axis] for axis in (0, 1)]

    class Model:
        def __init__(self, model_save_path):
            self.path = model_save_path
            self.has_calibrated = False

        def calibrate(self, features, labels, ids):
            self.inputs = features, labels, ids
            self.has_calibrated = True
            return True, 0.01, labels.copy()

        def predict(self, features, raw):
            self.predicted_from = features, raw
            return self.has_calibrated, [0.3, 0.7]

        def release(self):
            pass

    class Filter:
        def filter_values(self, pixels):
            self.received = pixels
            return [pixels[0] + 10, pixels[1] - 20]

    for name, module in {
        "gazefollower.calibration": SimpleNamespace(
            CalibrationController=Controller, SVRCalibration=Model
        ),
        "gazefollower.filter": SimpleNamespace(HeuristicFilter=Filter),
        "gazefollower.misc": SimpleNamespace(DefaultConfig=Config),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    calibration = OfficialCalibration()
    yield calibration
    calibration.release()


def test_begin_uses_sdk_defaults_and_new_session_without_overriding_sampling(sdk):
    sdk.begin(13, [1536, 960])
    args = sdk.controller.arguments
    assert args["cali_mode"] == 13
    assert args["physical_screen_size"] is None and not args["cali_click_mode"]
    assert args["eye_blink_threshold"] == 10
    assert args["screen_size"].tolist() == [1536, 960]
    assert sdk.controller.calibrating and not sdk.has_calibrated
    assert sdk.controller._n_frame_need_collect == 45


def test_add_passes_identical_gaze_and_face_objects_to_sdk_without_own_quality_gates(sdk):
    sdk.begin(9, [1000, 800])
    gaze, face = object(), object()
    sdk.add(gaze, face)
    assert sdk.controller.received == dict(gaze_info=gaze, face_info=face)
    assert sdk.state()["xy"] == [0.4, 0.6] and sdk.state()["accepted"] == 20


def test_fit_keeps_every_frame_feature_dimension_label_and_id(sdk):
    sdk.begin(13, [1920, 1080])
    features = np.asarray(sdk.controller.feature_vectors).reshape(4, 3)
    result = sdk.fit()
    received, labels, ids = sdk.model.inputs
    np.testing.assert_array_equal(received, features)
    np.testing.assert_array_equal(labels, [[0.1, 0.2]] * 2 + [[0.8, 0.9]] * 2)
    np.testing.assert_array_equal(ids, [[0], [0], [1], [1]])
    assert result["algorithm"] == ALGORITHM and result["point_counts"] == [2, 2]
    assert sdk.controller.cali_model_fitted


@pytest.mark.parametrize("screen_size", [[1536, 960], [1920, 1080], [3840, 2160]])
def test_prediction_is_official_svr_then_conversion_then_filter_then_single_normalization(
    sdk, screen_size
):
    sdk.begin(13, screen_size)
    sdk.fit()
    gaze = SimpleNamespace(features=[1, 2, 3], raw_gaze_coordinates=[9, 8])
    result = sdk.predict(gaze)
    assert sdk.model.predicted_from == (gaze.features, gaze.raw_gaze_coordinates)
    assert sdk.controller.converted == [[0.3, 0.7]]
    np.testing.assert_allclose(sdk.filter.received, np.array(screen_size) * [0.3, 0.7])
    np.testing.assert_allclose(
        result["screen_norm_xy"], [0.3 + 10 / screen_size[0], 0.7 - 20 / screen_size[1]]
    )
    assert gaze.calibrated_gaze_coordinates == result["calibrated_screen_logical_xy"]
    assert gaze.filtered_gaze_coordinates == result["filtered_screen_logical_xy"]


def test_abort_never_falls_back_to_raw_and_recalibration_resets_filter(sdk):
    sdk.begin(13, [1920, 1080])
    sdk.fit()
    old_filter = sdk.filter
    sdk.abort()
    assert not sdk.has_calibrated and not sdk.controller.calibrating
    assert sdk.predict(SimpleNamespace(features=[1], raw_gaze_coordinates=[0, 0])) is None
    sdk.begin(9, [1536, 960])
    assert sdk.filter is not old_filter and not sdk.has_calibrated


def test_model_uses_owned_temporary_directory_not_stale_home_models(sdk):
    from pathlib import Path

    path = Path(sdk.model.path)
    assert path.is_dir() and path.name.startswith("pigchrono-gaze-")
    sdk.release()
    assert not path.exists()
