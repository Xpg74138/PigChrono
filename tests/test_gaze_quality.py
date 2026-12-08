from types import SimpleNamespace

import numpy as np
import pytest

from annot_pipeline.gaze_quality import GazeQuality


def scene():
    image = np.random.default_rng(12).integers(50, 210, (480, 640, 3), dtype=np.uint8)
    landmarks = np.zeros((478, 3))
    for index, point in {
        33: (230, 190),
        133: (290, 190),
        362: (350, 190),
        263: (410, 190),
        1: (320, 245),
        468: (260, 195),
        473: (380, 195),
    }.items():
        landmarks[index, :2] = point
    face = SimpleNamespace(
        status=True,
        face_rect=[200, 100, 240, 240],
        face_landmarks=landmarks,
        left_rect=[230, 180, 60, 30],
        right_rect=[350, 180, 60, 30],
    )
    return image, face


def stable(quality, image, face, *, start=0, establish=True):
    for index in range(7):
        result = quality.evaluate(
            image, face, start + index * 100_000_000, establish_reference=establish
        )
    return result


def test_stable_head_and_eyes_establish_reference_without_target_coordinates():
    quality = GazeQuality()
    image, face = scene()
    first = quality.evaluate(image, face, 0, establish_reference=True)
    assert first["issues"] == ["stabilizing"] and quality.reference is None
    result = stable(quality, image, face)
    assert result["calibration_usable"] and not result["issues"]
    assert quality.reference is not None
    assert result["metrics"]["eye_sharpness"] > 12
    assert result["metrics"]["face_height_ratio"] == 0.5


@pytest.mark.parametrize("brightness,reason", [(0, "image_dark"), (255, "image_overexposed")])
def test_bad_lighting_and_blur_are_rejected(brightness, reason):
    image, face = scene()
    image[:] = brightness
    result = GazeQuality().evaluate(image, face, 0)
    assert reason in result["issues"] and "image_blurred" in result["issues"]
    assert not result["calibration_usable"]


def test_face_size_and_crop_are_quality_gates():
    image, face = scene()
    face.face_rect[3] = 40
    face.left_rect[0] = -2
    result = GazeQuality().evaluate(image, face, 0)
    assert "face_too_small" in result["issues"] and "eye_out_of_frame" in result["issues"]


def test_head_movement_and_post_calibration_drift_do_not_rebase_reference():
    image, face = scene()
    quality = GazeQuality()
    assert stable(quality, image, face)["calibration_usable"]
    reference = quality.reference.copy()
    face.face_rect[0] += 60
    result = quality.evaluate(image, face, 650_000_000)
    assert "head_moving" in result["issues"] and "head_changed" in result["issues"]
    result = stable(quality, image, face, start=2_000_000_000, establish=False)
    assert "head_changed" in result["issues"]
    np.testing.assert_array_equal(reference, quality.reference)
    face.face_rect[0] -= 60
    assert not stable(quality, image, face, start=4_000_000_000)["issues"]
    quality.reset_reference()
    assert quality.reference is None and not quality.history


def test_turning_head_changes_nose_geometry_even_without_box_translation():
    image, face = scene()
    quality = GazeQuality()
    stable(quality, image, face)
    face.face_landmarks[1, 0] += 40
    result = stable(quality, image, face, start=2_000_000_000, establish=False)
    assert "head_changed" in result["issues"]


def test_moving_eyes_only_gate_calibration_not_validation_accuracy():
    image, face = scene()
    quality = GazeQuality()
    stable(quality, image, face)
    face.face_landmarks[468, 0] += 12
    result = quality.evaluate(image, face, 650_000_000)
    assert not result["issues"] and not result["calibration_usable"]
    assert not result["metrics"]["fixation_stable"]


def test_missing_or_corrupt_landmarks_never_reuse_history():
    image, face = scene()
    quality = GazeQuality()
    stable(quality, image, face)
    face.face_landmarks[1, 0] = np.nan
    assert quality.evaluate(image, face, 700_000_000)["issues"] == ["landmarks_missing"]
    assert not quality.history
    face.status = False
    assert quality.evaluate(image, face, 800_000_000)["issues"] == ["face_missing"]
