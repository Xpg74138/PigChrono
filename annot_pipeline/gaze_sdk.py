"""Transport adapter for the pinned, unmodified GazeFollower Python components.

Only the isolated gaze process imports this module. Sampling, point order,
regression, pixel conversion and filtering belong to the SDK, not the Qt UI.
"""

from __future__ import annotations

import math
from tempfile import TemporaryDirectory

SDK_REVISION = "68b89c87aa4bd789158127718184cf3a6a425d33"
ALGORITHM = "official-python-svr"


class OfficialCalibration:
    def __init__(self):
        from gazefollower.calibration import SVRCalibration
        from gazefollower.filter import HeuristicFilter
        from gazefollower.misc import DefaultConfig

        self.config = DefaultConfig()
        # Never silently reuse another application's/person's saved model.
        self.directory = TemporaryDirectory(prefix="pigchrono-gaze-")
        self.model = SVRCalibration(model_save_path=self.directory.name)
        self.filter = HeuristicFilter()
        self.controller = None

    @property
    def has_calibrated(self):
        return self.model.has_calibrated

    def begin(self, point_count, screen_size):
        import numpy as np
        from gazefollower.calibration import CalibrationController
        from gazefollower.filter import HeuristicFilter

        if point_count not in (9, 13):
            raise ValueError("不支持的校准点数。")
        if len(screen_size) != 2 or any(not math.isfinite(v) or v <= 0 for v in screen_size):
            raise ValueError("无效的显示器尺寸。")
        config = self.config
        config.cali_mode = point_count
        config.screen_size = np.asarray(screen_size)
        self.model.has_calibrated = False
        self.filter = HeuristicFilter()
        self.controller = CalibrationController(
            cali_mode=config.cali_mode,
            camera_pos=config.camera_position,
            screen_size=config.screen_size,
            physical_screen_size=config.screen_physical_size,
            eye_blink_threshold=config.eye_blink_threshold,
            cali_click_mode=config.cali_click_mode,
            lissajous_frame_latency=config.lissajous_frame_latency,
            lissajous_duration=config.lissajous_duration,
            lissajous_freq_x=config.lissajous_freq_x,
            lissajous_freq_y=config.lissajous_freq_y,
        )
        self.controller.new_session()

    def state(self):
        controller = self.controller
        return dict(
            type="calibration_state",
            xy=[float(controller.x), float(controller.y)],
            index=controller._current_index,
            point_count=controller.cali_mode.value,
            accepted=controller._n_frame_added,
            required=controller._n_frame_need_collect,
            progress=controller.progress,
            collecting=controller.calibrating,
        )

    def add(self, gaze, face):
        self.controller.add_cali_feature(gaze_info=gaze, face_info=face)

    def fit(self):
        import numpy as np

        controller = self.controller
        # Same flattening as GazeFollower.process_frame(CALIBRATING). No sample
        # balancing, feature standardization, selection or validation fitting.
        features = np.array(controller.feature_vectors)
        labels = np.array(controller.label_vectors)
        ids = np.array(controller.feature_ids)
        features = features.reshape(-1, features.shape[-1])
        labels = labels.reshape(-1, labels.shape[-1])
        ids = ids.reshape(-1, ids.shape[-1])
        ok, error, predictions = self.model.calibrate(features, labels, ids)
        controller.set_calibration_results(ok, error, labels, predictions)
        controller.cali_model_fitted = True
        return dict(
            type="calibrated",
            ok=bool(ok),
            algorithm=ALGORITHM,
            sdk_revision=SDK_REVISION,
            point_counts=[len(group) for group in controller.feature_vectors],
            training_error_normalized=float(error) if math.isfinite(error) else None,
            targets=[
                dict(index=index, xy=list(map(float, group[0])))
                for index, group in enumerate(controller.label_vectors)
                if group
            ],
            details=dict(
                mapping=ALGORITHM,
                feature_dimensions=int(features.shape[1]),
                click_mode=self.config.cali_click_mode,
                prepare_seconds=controller._prepare_time,
                post_collect_seconds=controller._wait_time,
                frames_per_point=controller._n_frame_need_collect,
                eye_blink_threshold=controller.eye_blink_threshold,
                screen_size_logical=list(map(float, self.config.screen_size)),
                physical_screen_size=self.config.screen_physical_size,
                gaze_filter="HeuristicFilter",
            ),
        )

    def predict(self, gaze):
        ok, result = self.model.predict(gaze.features, gaze.raw_gaze_coordinates)
        if not ok:
            return None
        pixels = self.controller.convert_to_pixel(result)
        filtered = self.filter.filter_values(pixels)
        gaze.calibrated_gaze_coordinates = pixels
        gaze.filtered_gaze_coordinates = filtered
        # SDK screen_size uses the selected monitor's Qt logical pixels. Divide
        # exactly once; the GUI alone adds the monitor's virtual-desktop origin.
        return dict(
            calibrated_screen_logical_xy=list(map(float, pixels)),
            filtered_screen_logical_xy=list(map(float, filtered)),
            screen_norm_xy=[
                float(filtered[axis] / self.config.screen_size[axis]) for axis in (0, 1)
            ],
        )

    def abort(self):
        if self.controller is not None:
            self.controller.calibrating = False
        self.model.has_calibrated = False

    def release(self):
        self.model.release()
        self.directory.cleanup()
