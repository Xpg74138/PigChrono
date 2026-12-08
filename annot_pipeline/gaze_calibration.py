"""Local, point-balanced ridge calibration; independent of Qt and camera SDKs."""

from __future__ import annotations

import numpy as np


class RidgeCalibration:
    """Choose regularization using held-out calibration targets, not validation."""

    def __init__(self):
        self.has_calibrated = False
        self.details = {}
        self.model = None

    @staticmethod
    def _fit(features, labels, alpha):
        center = features.mean(axis=0)
        scale = np.maximum(features.std(axis=0), 1e-4)
        normalized = (features - center) / scale
        origin = labels.mean(axis=0)
        # At most three representatives per target: solve the small dual system,
        # rather than a 258-by-258 system for every cross-validation fold.
        kernel = normalized @ normalized.T
        dual = np.linalg.solve(kernel + alpha * np.eye(len(kernel)), labels - origin)
        return center, scale, normalized.T @ dual, origin

    @staticmethod
    def _predict(features, model):
        center, scale, coefficients, origin = model
        return ((features - center) / scale) @ coefficients + origin

    def calibrate(self, features, labels, ids):
        self.has_calibrated, self.model, self.details = False, None, {}
        features, labels, ids = (
            np.asarray(features, float),
            np.asarray(labels, float),
            np.asarray(ids),
        )
        if (
            features.ndim != 2
            or labels.shape != (len(features), 2)
            or ids.shape != (len(features),)
            or not np.isfinite(features).all()
            or not np.isfinite(labels).all()
        ):
            return False, float("inf"), None
        groups = np.unique(ids)
        if len(groups) < 5 or min(np.count_nonzero(ids == i) for i in groups) < 8:
            return False, float("inf"), None
        spread = np.maximum(features.std(axis=0), 1e-4)
        representatives, targets, group_ids, used, discarded = [], [], [], [], []
        for group in groups:
            part = features[ids == group]
            distance = np.sqrt(np.mean(((part - np.median(part, axis=0)) / spread) ** 2, axis=1))
            middle = np.median(distance)
            mad = np.median(np.abs(distance - middle))
            keep = distance <= middle + max(4 * mad, 0.05)
            if keep.sum() < 8:
                return False, float("inf"), None
            clean = part[keep]
            used.append(int(len(clean)))
            discarded.append(int(len(part) - len(clean)))
            # Equal target weights and temporal bins limit unequal dwell times.
            for chunk in np.array_split(clean, 3):
                representatives.append(chunk.mean(axis=0))
                targets.append(np.median(labels[ids == group], axis=0))
                group_ids.append(group)
        x, y, groups_array = np.asarray(representatives), np.asarray(targets), np.asarray(group_ids)
        if float(np.max(x.std(axis=0))) < 1e-6:
            return False, float("inf"), None
        scores = []
        try:
            for alpha in (0.1, 1.0, 10.0, 30.0, 100.0, 300.0):
                errors = []
                for group in groups:
                    held = groups_array == group
                    model = self._fit(x[~held], y[~held], alpha)
                    errors.append(
                        float(
                            np.mean(np.linalg.norm(self._predict(x[held], model) - y[held], axis=1))
                        )
                    )
                scores.append((float(np.mean(errors)), alpha))
            cv_error, alpha = min(scores)
            self.model = self._fit(x, y, alpha)
            predictions = self._predict(features, self.model)
        except np.linalg.LinAlgError:
            return False, float("inf"), None
        self.has_calibrated = bool(np.isfinite(predictions).all())
        self.details = dict(
            algorithm="standardized-point-balanced-ridge",
            alpha=alpha,
            cv_error_normalized=cv_error,
            point_used_counts=used,
            point_discarded_counts=discarded,
            feature_count=int(features.shape[1]),
        )
        return (
            self.has_calibrated,
            float(np.mean(np.linalg.norm(predictions - labels, axis=1))),
            predictions,
        )

    def predict(self, features, estimated_coordinate=None):
        if not self.has_calibrated:
            return False, estimated_coordinate
        features = np.asarray(features, float).reshape(1, -1)
        if not np.isfinite(features).all():
            return False, None
        point = self._predict(features, self.model)[0]
        # Never clip predictions to screen bounds or pull them toward a target.
        return bool(np.isfinite(point).all()), point.tolist()

    def release(self):
        self.has_calibrated, self.model = False, None
