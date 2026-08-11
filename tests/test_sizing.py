from orb_bot.config import RiskParams
from orb_bot.strategy.sizing import compute_qty


def test_compute_qty_dollars_mode():
    p = RiskParams(risk_mode="dollars", risk_dollars=1000, point_value=50, max_contracts=20)
    assert compute_qty(risk_points=10, params=p) == 2  # 10pt * $50 = $500/contract -> 2 contracts


def test_compute_qty_percent_mode():
    p = RiskParams(risk_mode="percent", risk_percent=2, account_equity=50_000, point_value=50, max_contracts=20)
    # 2% of 50k = $1000 risk; 10pt stop * $50 = $500/contract -> 2 contracts
    assert compute_qty(risk_points=10, params=p) == 2


def test_compute_qty_caps_at_max_contracts():
    p = RiskParams(risk_mode="dollars", risk_dollars=1_000_000, point_value=50, max_contracts=5)
    assert compute_qty(risk_points=10, params=p) == 5


def test_compute_qty_zero_when_risk_too_small():
    p = RiskParams(risk_mode="dollars", risk_dollars=100, point_value=50, max_contracts=20)
    assert compute_qty(risk_points=10, params=p) == 0  # $500/contract > $100 risk budget


def test_compute_qty_zero_risk_points():
    p = RiskParams(risk_mode="dollars", risk_dollars=1000, point_value=50, max_contracts=20)
    assert compute_qty(risk_points=0, params=p) == 0
