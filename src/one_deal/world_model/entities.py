"""Typed latent parameter beliefs with conjugate Bayesian updates and drift/forgetting."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field


@dataclass
class GaussianBelief:
    mean: float
    var: float
    n_obs: int = 0

    def __post_init__(self) -> None:
        self.var = max(1e-6, float(self.var))
        self.mean = float(self.mean)

    @property
    def std(self) -> float:
        return math.sqrt(self.var)

    def update(self, obs: float, obs_var: float) -> float:
        """Conjugate Gaussian update. Returns signed z-score of the surprise BEFORE update."""
        obs_var = max(1e-6, float(obs_var))
        pred_var = self.var + obs_var
        z = (obs - self.mean) / math.sqrt(pred_var)
        k = self.var / pred_var
        self.mean = self.mean + k * (obs - self.mean)
        self.var = max(1e-6, (1.0 - k) * self.var)
        self.n_obs += 1
        return z

    def update_lower_bound(self, bound: float, obs_var: float, shift_z: float = 0.8) -> float:
        """Approximate right-censored (Tobit-style) update when observation was censored from above (e.g., OOS).

        If bound >= mean - 0.5*std, pushes mean upward gently without collapsing variance.
        """
        obs_var = max(1e-6, float(obs_var))
        pred_std = math.sqrt(self.var + obs_var)
        z = (bound - self.mean) / pred_std
        if bound >= self.mean - 0.5 * self.std:
            eff_obs = max(bound, self.mean + shift_z * self.std)
            # Milder precision weight because exact demand is unobserved
            self.update(eff_obs, obs_var * 1.6)
        return z

    def apply_drift(self, process_var: float) -> None:
        """Increase variance to model non-stationary regime drift / forgetting."""
        self.var = min(10.0, self.var + max(0.0, float(process_var)))

    def to_dict(self) -> dict:
        return {"mean": round(self.mean, 5), "var": round(self.var, 6), "n_obs": self.n_obs}

    @classmethod
    def from_dict(cls, d: dict) -> "GaussianBelief":
        return cls(mean=float(d["mean"]), var=float(d["var"]), n_obs=int(d.get("n_obs", 0)))


@dataclass
class CategoricalBelief:
    probs: dict[str, float]
    n_obs: int = 0

    def __post_init__(self) -> None:
        self._normalize()

    def _normalize(self) -> None:
        tot = sum(max(1e-12, float(v)) for v in self.probs.values())
        self.probs = {k: max(1e-12, float(v)) / tot for k, v in self.probs.items()}

    def update_likelihood(self, likelihoods: dict[str, float]) -> None:
        for k in list(self.probs):
            lk = max(1e-6, float(likelihoods.get(k, 1.0)))
            self.probs[k] *= lk
        self._normalize()
        self.n_obs += 1

    def apply_drift(self, mix: float) -> None:
        """Mix toward uniform prior to forget stale categorical lock-in."""
        mix = min(1.0, max(0.0, float(mix)))
        u = 1.0 / max(1, len(self.probs))
        for k in list(self.probs):
            self.probs[k] = (1.0 - mix) * self.probs[k] + mix * u
        self._normalize()

    def map_label(self) -> str:
        return max(self.probs, key=lambda k: self.probs[k])

    def entropy(self) -> float:
        return -sum(p * math.log(max(1e-12, p)) for p in self.probs.values())

    def to_dict(self) -> dict:
        return {"probs": {k: round(v, 5) for k, v in self.probs.items()}, "n_obs": self.n_obs}

    @classmethod
    def from_dict(cls, d: dict) -> "CategoricalBelief":
        return cls(probs={k: float(v) for k, v in d["probs"].items()}, n_obs=int(d.get("n_obs", 0)))


@dataclass
class BeliefStore:
    """Compact, typed, serializable symbolic world-model state."""

    env: str
    products: dict[str, dict[str, GaussianBelief]] = field(default_factory=dict)
    brands: dict[str, dict] = field(default_factory=dict)
    segments: dict[str, dict[str, GaussianBelief]] = field(default_factory=dict)
    stores: dict[str, dict[str, GaussianBelief]] = field(default_factory=dict)
    regime: dict[str, GaussianBelief] = field(default_factory=dict)
    categoricals: dict[str, CategoricalBelief] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    def ensure_gaussian(self, bucket: str, entity: str, metric: str,
                        default_mean: float, default_var: float) -> GaussianBelief:
        d = getattr(self, bucket)
        ent = d.setdefault(entity, {})
        if metric not in ent:
            ent[metric] = GaussianBelief(default_mean, default_var)
        return ent[metric]

    def ensure_regime(self, metric: str, default_mean: float, default_var: float) -> GaussianBelief:
        if metric not in self.regime:
            self.regime[metric] = GaussianBelief(default_mean, default_var)
        return self.regime[metric]

    def apply_global_drift(self, process_var: float, cat_mix: float = 0.25) -> None:
        for b in (self.products, self.segments, self.stores):
            for ent in b.values():
                for g in ent.values():
                    g.apply_drift(process_var)
        for g in self.regime.values():
            g.apply_drift(process_var)
        for c in self.categoricals.values():
            c.apply_drift(cat_mix)

    def to_dict(self) -> dict:
        def _ser_nested(d):
            return {ek: {mk: mv.to_dict() for mk, mv in ev.items()} for ek, ev in sorted(d.items())}

        return {
            "env": self.env,
            "products": _ser_nested(self.products),
            "brands": dict(sorted(self.brands.items())),
            "segments": _ser_nested(self.segments),
            "stores": _ser_nested(self.stores),
            "regime": {k: v.to_dict() for k, v in sorted(self.regime.items())},
            "categoricals": {k: v.to_dict() for k, v in sorted(self.categoricals.items())},
            "meta": dict(self.meta),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"))

    @classmethod
    def from_dict(cls, d: dict) -> "BeliefStore":
        def _deser_nested(raw):
            return {ek: {mk: GaussianBelief.from_dict(mv) for mk, mv in ev.items()} for ek, ev in raw.items()}

        return cls(
            env=d["env"],
            products=_deser_nested(d.get("products", {})),
            brands=dict(d.get("brands", {})),
            segments=_deser_nested(d.get("segments", {})),
            stores=_deser_nested(d.get("stores", {})),
            regime={k: GaussianBelief.from_dict(v) for k, v in d.get("regime", {}).items()},
            categoricals={k: CategoricalBelief.from_dict(v) for k, v in d.get("categoricals", {}).items()},
            meta=dict(d.get("meta", {})),
        )

    @classmethod
    def from_json(cls, raw: str) -> "BeliefStore":
        return cls.from_dict(json.loads(raw))

    def byte_size(self) -> int:
        return len(self.to_json().encode("utf-8"))
