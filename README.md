# 15m ES ORB Trading Bot

Automated 15-minute Opening Range Breakout bot for ES futures, built against the Tradovate
API. Ships with a dry-run mode that runs the full decision pipeline (range building, entry,
stop, breakeven, partial take-profit, SMA trailing) against replayed or synthetic bar data
and logs every decision it *would* have made - **no order is ever sent to a broker in
dry-run mode.**

## Strategy

* **Opening range**: high/low of the first 15 minutes of the session (09:30-09:45 ET by
  default).
* **Range filter**: only trades if the range is between 10 and 32 points (both
  configurable). Anything outside that band is skipped for the day.
* **Entries**: two opposite stop orders armed at the range boundaries plus an offset
  (default 2 ticks / 0.5pt). Whichever side breaks out first fills; the other is cancelled.
* **Initial stop**: opposite side of the range minus/plus an offset (default 2 ticks).
* **Breakeven**: at +1R, the stop moves to entry + 1 tick (long) / entry - 1 tick (short) -
  a hair beyond true breakeven so a stop-out is never a loss.
* **Partial take-profit**: at +1.5R, 90% of the position is closed (both ratios
  configurable).
* **Trail**: the remaining 10% trails a 9-period SMA on the 1-min chart, hard-capped at
  +2R regardless of where the SMA is.
* **Small-size rule**: if 10% of the position would round to 0 contracts (e.g. 2-5
  full-size ES contracts), the whole position closes at the take-profit level instead of
  splitting - there's nothing left to trail.

All of the above are risk parameters, editable at runtime from the web dashboard (or by
editing `config/risk_params.yaml` directly) - see `src/orb_bot/config.py:RiskParams` for the
full list and defaults.

## Project layout

```
src/orb_bot/
  config.py          Settings (env, static) + RiskParams (hot-editable, YAML-persisted)
  strategy/
    models.py         Bar / OpeningRange / Trade dataclasses
    orb.py             The ORB state machine - pure, bar-driven, unit-tested
    sizing.py          Position sizing ($ or % risk -> contract qty)
    decisions.py       Decision record emitted by the strategy for every action
  broker/
    base.py            Broker interface
    simulator.py        Dry-run broker: logs decisions, places nothing
    tradovate.py         Live Tradovate REST order execution (NOT YET VALIDATED - see below)
  data/
    feed.py            MarketDataFeed interface
    replay_feed.py       Replays a CSV of 1-min OHLC bars (default dry-run feed)
    synthetic_feed.py    Synthetic random-walk bars, for pipeline smoke tests
    tradovate_feed.py    Live Tradovate market-data websocket -> 1-min bars (NOT YET VALIDATED)
  engine/bot.py       Orchestrator: feed -> strategy -> broker/storage/notifier, pause/resume/flatten
  storage/db.py       SQLite trade log + win-rate/profit-factor stats
  telegram/bot.py     Telegram alerts + /status /pause /resume /flatten
  api/server.py       FastAPI REST API + static/index.html dashboard
  main.py             Wires everything together and runs it
tests/                 pytest unit + integration tests
data_samples/          Sample 1-min ES CSV for a demo dry run
deploy/                Dockerfile, docker-compose, systemd unit, deployment notes
config/risk_params.yaml  Persisted, hot-editable risk parameters
```

## Quick start (dry run)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # defaults are dry_run + the bundled sample CSV
export PYTHONPATH=src
python -m orb_bot.main
```

Then open `http://localhost:8000` for the dashboard, or watch the console log - every
`range_built` / `armed` / `entry_filled` / `stop_moved` / `partial_exit` / `trade_closed`
decision is logged and written to `data/orb_bot.db`.

Run the tests:

```bash
pytest tests/ -q
```

### Feed sources for dry run

Set `FEED_SOURCE` in `.env`:

* `replay` (or `auto` with `REPLAY_CSV_PATH` present) - replays a CSV of 1-min OHLC bars.
  `data_samples/ES_1min_sample.csv` is a bundled 5-session example that exercises the range
  filter, a full breakeven -> partial -> SMA-trail winning trade, and a stop-out, so you can
  see the whole decision tree without waiting for the real market. Point `REPLAY_CSV_PATH`
  at real historical 1-min ES data for a realistic dry run.
* `synthetic` - generates an indefinite random-walk session stream, useful for smoke-testing
  the whole pipeline (engine, Telegram, dashboard, trade log) without any data file.

## Web dashboard

`http://<host>:8000` (FastAPI + a single-page vanilla JS dashboard, no build step) shows:

* Live status: mode (dry run/live), paused state, broker connection, day state, open
  position.
* Performance: win rate, profit factor, net PnL, average R, gross profit/loss.
* Risk parameters: every knob in `RiskParams` (entry/stop offsets, range filter, breakeven,
  partial TP %, trail on/off + SMA period + max R, risk $/%, max contracts, ...) - edit and
  hit Save to apply immediately (persisted to `config/risk_params.yaml`).
* Trade log: recent trades with entry/stop/qty/exit reason/PnL.
* Pause / Resume / **Emergency Flatten** buttons.

Mutating endpoints (`POST /api/params`, `/api/pause`, `/api/resume`, `/api/flatten`) require
an `X-Api-Token` header matching `API_AUTH_TOKEN` in `.env`. The dashboard prompts for it
once and caches it in `localStorage`. See `deploy/README.md` for guidance on restricting
network access to the dashboard on a public VM.

## Telegram control

Set `TELEGRAM_BOT_TOKEN` (from @BotFather) and `TELEGRAM_CHAT_ID` in `.env`. The bot then:

* Pushes alerts on entries, stop moves, partial exits, trade closes, and skipped days.
* Responds to `/status`, `/pause`, `/resume`, `/flatten` (requires `/flatten_confirm` within
  30s), `/help` - only from the configured chat id.

## Going live

`ORB_MODE=live` switches to `TradovateBroker` + the live Tradovate market-data feed. Both
are implemented against Tradovate's documented REST/WebSocket API shapes but **have not
been exercised against a real account**. Before ever setting `ORB_MODE=live`:

1. Dry-run against real historical/live-replayed data and review the trade log + Telegram
   alerts for sane behavior.
2. Set `TRADOVATE_ENV=demo`, fill in credentials, flip to `ORB_MODE=live` against the demo
   account, and run a full session watching the Tradovate web/desktop trader alongside the
   bot's dashboard and logs.
3. Only then consider `TRADOVATE_ENV=live` with real capital, starting at minimum size.

See the module docstrings in `broker/tradovate.py` and `data/tradovate_feed.py` for the
specific order-management and aggregation approach and their current limitations.

## Deployment

See `deploy/README.md` for running as an always-on systemd service or via Docker Compose on
a cloud VM.
