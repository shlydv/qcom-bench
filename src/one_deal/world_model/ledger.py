"""Surprise-only episodic ledger with running RMSE and regime-shift detection."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class SurpriseEvent:
    episode: int
    step: int
    entity: str
    metric: str
    predicted: float
    actual: float
    z_score: float
    action_taken: str = ""


class SurpriseLedger:
    """Stores ONLY high-surprise observations (|z_score| >= threshold) for compressive learning."""

    def __init__(self, threshold: float = 1.5, max_events: int = 40):
        self.threshold = float(threshold)
        self.max_events = int(max_events)
        self.events: list[SurpriseEvent] = []
        self.total_predictions = 0
        self.sum_sq_err = 0.0
        self.recent_abs_z: list[float] = []
        self.regime_shifts_detected = 0

    def record(self, episode: int, step: int, entity: str, metric: str,
               predicted: float, actual: float, z_score: float, action_taken: str = "") -> bool:
        """Record a prediction outcome. Returns True iff it crossed the surprise threshold."""
        self.total_predictions += 1
        err = actual - predicted
        # Normalize relative error when scale varies across products/stores
        rel_err = err / max(1.0, abs(predicted))
        self.sum_sq_err += rel_err * rel_err
        self.recent_abs_z.append(abs(z_score))
        if len(self.recent_abs_z) > 12:
            self.recent_abs_z.pop(0)
        if abs(z_score) >= self.threshold:
            self.events.append(SurpriseEvent(
                episode=episode,
                step=step,
                entity=entity,
                metric=metric,
                predicted=round(predicted, 3),
                actual=round(actual, 3),
                z_score=round(z_score, 3),
                action_taken=action_taken,
            ))
            if len(self.events) > self.max_events:
                self.events.pop(0)
            return True
        return False

    def detect_regime_shift(self, window: int = 6, mean_z_threshold: float = 1.75) -> bool:
        """Trigger forgetting/re-adaptation when recent predictions repeatedly surprise."""
        if len(self.recent_abs_z) < window:
            return False
        tail = self.recent_abs_z[-window:]
        if (sum(tail) / len(tail)) >= mean_z_threshold:
            self.regime_shifts_detected += 1
            self.recent_abs_z.clear()
            return True
        return False

    @property
    def rmse(self) -> float:
        if self.total_predictions == 0:
            return 0.0
        return math.sqrt(self.sum_sq_err / self.total_predictions)

    @property
    def surprise_rate(self) -> float:
        if self.total_predictions == 0:
            return 0.0
        return len(self.events) / self.total_predictions

    def to_jsonl(self) -> str:
        return "\n".join(json.dumps(asdict(e), separators=(",", ":")) for e in self.events)

    def to_list(self) -> list[dict]:
        return [asdict(e) for e in self.events]

    def byte_size(self) -> int:
        return len(self.to_jsonl().encode("utf-8"))
