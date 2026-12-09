from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, List, Optional, Tuple

try:
    import numpy as np
    from sklearn.ensemble import IsolationForest

    SKLEARN_AVAILABLE = True
except ImportError:
    np = None
    IsolationForest = None
    SKLEARN_AVAILABLE = False


@dataclass
class AnomalyResult:
    is_anomaly: bool
    score: float
    method: str
    reason: str
    model_ready: bool
    samples_collected: int
    min_samples: int

    def to_dict(self) -> Dict[str, object]:
        return {
            "is_anomaly": self.is_anomaly,
            "score": round(self.score, 4),
            "method": self.method,
            "reason": self.reason,
            "model_ready": self.model_ready,
            "samples_collected": self.samples_collected,
            "min_samples": self.min_samples,
            "sklearn_available": SKLEARN_AVAILABLE,
        }


class AnomalyDetector:
    MAX_TEMP_STEP = 2.5
    Z_SCORE_THRESHOLD = 3.0

    def __init__(
        self,
        min_samples: int = 20,
        contamination: float = 0.05,
        window_size: int = 200,
        retrain_every: int = 5,
    ) -> None:
        self.min_samples = max(10, int(min_samples))
        self.contamination = float(contamination)
        self.window_size = window_size
        self.retrain_every = retrain_every
        self._baseline: Deque[Tuple[float, float]] = deque(maxlen=window_size)
        self._last_temp: Optional[float] = None
        self._model: Optional[object] = None
        self._samples_since_fit: int = 0

    def update_params(self, min_samples: int, contamination: float) -> None:
        changed = int(min_samples) != self.min_samples or abs(float(contamination) - self.contamination) > 1e-6
        self.min_samples = max(10, int(min_samples))
        self.contamination = float(contamination)
        if changed and len(self._baseline) >= self.min_samples and SKLEARN_AVAILABLE:
            self._fit_model()

    def seed_from_history(self, rows: List[Dict[str, object]]) -> None:
        prev: Optional[float] = None
        for r in rows:
            t = r.get("temperature")
            if t is None:
                continue
            tf = float(t)
            dt = tf - prev if prev is not None else 0.0
            prev = tf
            if not r.get("anomaly_flag"):
                self._baseline.append((tf, dt))
        self._last_temp = prev
        if SKLEARN_AVAILABLE and len(self._baseline) >= self.min_samples:
            self._fit_model()

    def _fit_model(self) -> None:
        if not SKLEARN_AVAILABLE or len(self._baseline) < self.min_samples:
            self._model = None
            return
        X = np.array(list(self._baseline), dtype=float)
        model = IsolationForest(
            n_estimators=60,
            contamination=self.contamination,
            random_state=42,
        )
        model.fit(X)
        self._model = model
        self._samples_since_fit = 0

    def _check_rate_of_change(self, dt: float) -> Optional[str]:
        if abs(dt) > self.MAX_TEMP_STEP:
            return f"lonjakan suhu {dt:+.2f}°C"
        return None

    def _check_zscore(self, temp: float) -> Tuple[bool, float, str]:
        if len(self._baseline) < 5:
            return False, 0.0, "Mengumpulkan baseline awal"
        temps = [row[0] for row in self._baseline]
        mean_t = sum(temps) / len(temps)
        std_t = math.sqrt(sum((x - mean_t) ** 2 for x in temps) / len(temps))
        std_t = max(std_t, 0.4)

        zt = abs(temp - mean_t) / std_t
        if zt > self.Z_SCORE_THRESHOLD:
            return True, round(zt, 3), f"Penyimpangan statistik (Z-suhu={zt:.2f})"
        return False, round(zt, 3), "Normal (statistik)"

    def evaluate(self, temp: float) -> AnomalyResult:
        dt = 0.0 if self._last_temp is None else temp - self._last_temp
        self._last_temp = temp

        roc_reason = self._check_rate_of_change(dt)
        if roc_reason:
            return AnomalyResult(
                is_anomaly=True,
                score=-1.0,
                method="Rate-of-Change" if self._model is None else "IsolationForest+RoC",
                reason=f"Anomali mendadak: {roc_reason}",
                model_ready=self._model is not None,
                samples_collected=len(self._baseline),
                min_samples=self.min_samples,
            )

        if SKLEARN_AVAILABLE and self._model is not None:
            feat = np.array([[temp, dt]], dtype=float)
            pred = int(self._model.predict(feat)[0])
            score = float(self._model.decision_function(feat)[0])
            is_anom = pred == -1

            if not is_anom:
                self._baseline.append((temp, dt))
                self._samples_since_fit += 1
                if self._samples_since_fit >= self.retrain_every:
                    self._fit_model()

            return AnomalyResult(
                is_anomaly=is_anom,
                score=score,
                method="IsolationForest",
                reason=(
                    f"Pola suhu tidak wajar (skor IF={score:.3f})"
                    if is_anom
                    else f"Normal (skor IF={score:.3f})"
                ),
                model_ready=True,
                samples_collected=len(self._baseline),
                min_samples=self.min_samples,
            )

        is_anom, z_score, reason = self._check_zscore(temp)
        if not is_anom:
            self._baseline.append((temp, dt))
            if SKLEARN_AVAILABLE and len(self._baseline) >= self.min_samples:
                self._fit_model()

        method = "Statistik (Warm-up IF)" if SKLEARN_AVAILABLE else "Statistik (Fallback Z-Score)"
        return AnomalyResult(
            is_anomaly=is_anom,
            score=z_score,
            method=method,
            reason=reason,
            model_ready=self._model is not None,
            samples_collected=len(self._baseline),
            min_samples=self.min_samples,
        )

    def get_status(self) -> Dict[str, object]:
        return {
            "sklearn_available": SKLEARN_AVAILABLE,
            "model_ready": self._model is not None,
            "samples_collected": len(self._baseline),
            "min_samples": self.min_samples,
            "active_engine": (
                "IsolationForest (scikit-learn)"
                if self._model is not None
                else (
                    f"Statistik Z-Score (Warm-up {len(self._baseline)}/{self.min_samples})"
                    if SKLEARN_AVAILABLE
                    else "Statistik Z-Score (sklearn tidak terpasang)"
                )
            ),
        }
