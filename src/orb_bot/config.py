"""Runtime configuration: static env-based settings + hot-editable risk parameters."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
RISK_PARAMS_PATH = REPO_ROOT / "config" / "risk_params.yaml"


class Settings(BaseSettings):
    """Static settings sourced from environment / .env. Requires a process restart to change."""

    model_config = SettingsConfigDict(env_prefix="", env_file=".env", extra="ignore")

    orb_mode: Literal["dry_run", "live"] = Field(default="dry_run", alias="ORB_MODE")

    tradovate_username: str = Field(default="", alias="TRADOVATE_USERNAME")
    tradovate_password: str = Field(default="", alias="TRADOVATE_PASSWORD")
    tradovate_app_id: str = Field(default="15mORBBot", alias="TRADOVATE_APP_ID")
    tradovate_app_version: str = Field(default="1.0", alias="TRADOVATE_APP_VERSION")
    tradovate_cid: str = Field(default="", alias="TRADOVATE_CID")
    tradovate_sec: str = Field(default="", alias="TRADOVATE_SEC")
    tradovate_device_id: str = Field(default="", alias="TRADOVATE_DEVICE_ID")
    tradovate_env: Literal["demo", "live"] = Field(default="demo", alias="TRADOVATE_ENV")
    tradovate_account_id: str = Field(default="", alias="TRADOVATE_ACCOUNT_ID")

    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", alias="TELEGRAM_CHAT_ID")

    api_host: str = Field(default="0.0.0.0", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    api_auth_token: str = Field(default="change-me", alias="API_AUTH_TOKEN")

    replay_csv_path: str = Field(default="data_samples/ES_1min_sample.csv", alias="REPLAY_CSV_PATH")
    # dry_run only - "auto" replays REPLAY_CSV_PATH if present, else falls back to a
    # synthetic random-walk feed. Ignored in live mode (always uses the Tradovate feed).
    feed_source: Literal["auto", "replay", "synthetic"] = Field(default="auto", alias="FEED_SOURCE")
    synthetic_days: int = Field(default=5, alias="SYNTHETIC_DAYS")

    @property
    def is_dry_run(self) -> bool:
        return self.orb_mode == "dry_run"


class RiskParams(BaseModel):
    """Hot-editable strategy/risk parameters. Persisted to config/risk_params.yaml and
    adjustable at runtime from the web UI or Telegram without restarting the bot.
    """

    symbol: str = "ES"
    tick_size: float = 0.25
    point_value: float = 50.0  # $ per point for one contract (ES = 50, MES = 5)

    session_timezone: str = "America/New_York"
    session_open: str = "09:30"
    session_close: str = "16:00"
    opening_range_minutes: int = 15

    # Entry / stop placement, expressed in ticks past the range boundary.
    entry_offset_ticks: int = 2  # 2 ticks = 0.5pt on ES
    stop_offset_ticks: int = 2

    # Only take the trade if the opening range height (in points) falls in this band.
    range_min_points: float = 10.0
    range_max_points: float = 32.0

    # Breakeven management.
    breakeven_trigger_r: float = 1.0
    breakeven_buffer_ticks: int = 1  # stop parks this many ticks beyond true breakeven

    # Scale-out / trailing.
    partial_tp_r: float = 1.5
    partial_tp_pct: float = 0.90  # fraction of the position closed at partial_tp_r
    trail_enabled: bool = True
    trail_sma_period: int = 9
    trail_max_r: float = 2.0  # runner is force-closed if price reaches this multiple of R
    # If the trail leg would round down to 0 contracts, close the whole position here instead.
    full_tp_r: float = 1.5

    # Position sizing.
    risk_mode: Literal["dollars", "percent"] = "dollars"
    risk_dollars: float = 500.0
    risk_percent: float = 1.0
    account_equity: float = 50_000.0
    max_contracts: int = 20

    # Trading controls.
    max_trades_per_day: int = 1
    enabled: bool = True

    def trail_qty(self, total_qty: int) -> int:
        if not self.trail_enabled:
            return 0
        return round(total_qty * (1 - self.partial_tp_pct))


_lock = threading.Lock()


def load_risk_params() -> RiskParams:
    if RISK_PARAMS_PATH.exists():
        with open(RISK_PARAMS_PATH) as f:
            raw = yaml.safe_load(f) or {}
        return RiskParams(**raw)
    params = RiskParams()
    save_risk_params(params)
    return params


def save_risk_params(params: RiskParams) -> None:
    with _lock:
        RISK_PARAMS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(RISK_PARAMS_PATH, "w") as f:
            yaml.safe_dump(params.model_dump(), f, sort_keys=False)


settings = Settings()
