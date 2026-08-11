from __future__ import annotations

import math

from orb_bot.config import RiskParams


def risk_amount_dollars(params: RiskParams) -> float:
    if params.risk_mode == "percent":
        return params.account_equity * (params.risk_percent / 100.0)
    return params.risk_dollars


def compute_qty(risk_points: float, params: RiskParams) -> int:
    """Contracts sized so that a full stop-out loses approximately the configured risk amount."""
    if risk_points <= 0:
        return 0
    dollars_per_contract = risk_points * params.point_value
    if dollars_per_contract <= 0:
        return 0
    qty = math.floor(risk_amount_dollars(params) / dollars_per_contract)
    return max(0, min(qty, params.max_contracts))
