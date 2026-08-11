from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from orb_bot.config import RiskParams, Settings
from orb_bot.engine.bot import TradingEngine
from orb_bot.storage.db import TradeStore

STATIC_DIR = Path(__file__).parent / "static"


def create_app(settings: Settings, engine: TradingEngine, store: TradeStore) -> FastAPI:
    app = FastAPI(title="15m ORB Bot")
    app.state.settings = settings
    app.state.engine = engine
    app.state.store = store

    def require_auth(x_api_token: str | None = Header(default=None)) -> None:
        if x_api_token != settings.api_auth_token:
            raise HTTPException(status_code=401, detail="invalid or missing X-Api-Token")

    @app.get("/api/status")
    def get_status():
        s = engine.status()
        return {
            "mode": s.mode,
            "running": s.running,
            "paused": s.paused,
            "connected": s.connected,
            "day_state": s.day_state,
            "symbol": s.symbol,
            "last_bar_ts": s.last_bar_ts.isoformat() if s.last_bar_ts else None,
            "trades_today": s.trades_today,
            "active_trade": s.active_trade,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "flatten_pending": s.flatten_pending,
            "errors": s.errors,
            "news": s.news,
        }

    @app.get("/api/params", response_model=RiskParams)
    def get_params():
        return engine.params

    @app.post("/api/params", response_model=RiskParams, dependencies=[Depends(require_auth)])
    def update_params(params: RiskParams):
        engine.update_params(params)
        return engine.params

    @app.post("/api/pause", dependencies=[Depends(require_auth)])
    def pause():
        engine.pause()
        return {"paused": True}

    @app.post("/api/resume", dependencies=[Depends(require_auth)])
    def resume():
        engine.resume()
        return {"paused": False}

    @app.post("/api/flatten", dependencies=[Depends(require_auth)])
    def flatten():
        engine.request_flatten()
        return {"flatten_requested": True}

    @app.get("/api/trades")
    def get_trades(limit: int = 100):
        return store.recent_trades(limit=limit)

    @app.get("/api/events")
    def get_events(limit: int = 200):
        return store.recent_events(limit=limit)

    @app.get("/api/stats")
    def get_stats():
        s = store.stats(mode=settings.orb_mode)
        return {
            "total_trades": s.total_trades,
            "wins": s.wins,
            "losses": s.losses,
            "scratches": s.scratches,
            "win_rate": round(s.win_rate, 2),
            "profit_factor": round(s.profit_factor, 3) if s.profit_factor is not None else None,
            "gross_profit": round(s.gross_profit, 2),
            "gross_loss": round(s.gross_loss, 2),
            "net_pnl": round(s.net_pnl, 2),
            "avg_r": round(s.avg_r, 3) if s.avg_r is not None else None,
        }

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        return FileResponse(str(STATIC_DIR / "index.html"))

    return app
