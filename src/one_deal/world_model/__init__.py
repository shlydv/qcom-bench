"""Compressive Symbolic World-Model architecture for QCom-Bench v2.

Four coupled layers (zero weight fine-tuning, zero raw-transcript bloat):
  1. entities.py   — Typed Bayesian latent beliefs with uncertainty (Gaussian & Categorical).
  2. ledger.py     — Surprise-only episodic ledger (logs only |z| >= threshold events).
  3. invariants.py — Executable safety & economic guardrails.
  4. agents.py     — Strictly public-observation agents using Bayesian updates + internal rollouts.
"""

from .agents import (
    world_model_demand,
    world_model_season,
    world_model_styles,
    world_model_warehouse,
)
from .entities import BeliefStore, CategoricalBelief, GaussianBelief
from .invariants import InvariantGuard
from .ledger import SurpriseEvent, SurpriseLedger

__all__ = [
    "BeliefStore",
    "CategoricalBelief",
    "GaussianBelief",
    "InvariantGuard",
    "SurpriseEvent",
    "SurpriseLedger",
    "world_model_demand",
    "world_model_season",
    "world_model_styles",
    "world_model_warehouse",
]
