# Deploying to a cloud VM

Two supported paths - pick one. Both keep the bot in `ORB_MODE=dry_run` until you
deliberately flip it.

## Option A: systemd (bare VM, e.g. a small Ubuntu droplet/EC2 instance)

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin orbbot
sudo mkdir -p /opt/15m-ORB-Bot /var/log/orb-bot
sudo chown orbbot:orbbot /opt/15m-ORB-Bot /var/log/orb-bot

sudo -u orbbot git clone <your-fork-url> /opt/15m-ORB-Bot
cd /opt/15m-ORB-Bot
sudo -u orbbot python3 -m venv .venv
sudo -u orbbot .venv/bin/pip install -r requirements.txt
sudo -u orbbot cp .env.example .env
sudo -u orbbot nano .env   # fill in Telegram token/chat id, risk mode, etc.

sudo cp deploy/orb-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now orb-bot
sudo systemctl status orb-bot
journalctl -u orb-bot -f
```

To update: `git pull`, `.venv/bin/pip install -r requirements.txt`, `systemctl restart orb-bot`.

## Option B: Docker Compose

```bash
git clone <your-fork-url> 15m-ORB-Bot && cd 15m-ORB-Bot
cp .env.example .env && nano .env
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml logs -f
```

`config/risk_params.yaml` and the `data/` directory (trade log SQLite DB) are bind/volume
mounted so they survive container rebuilds.

## Firewall / access

The web dashboard binds `API_HOST:API_PORT` (default `0.0.0.0:8000`). On a public cloud VM,
restrict inbound access to port 8000 to your own IP (security group / ufw), or put it behind
a reverse proxy with TLS + basic auth, or only expose it over a WireGuard/Tailscale VPN.
`API_AUTH_TOKEN` protects every mutating endpoint (parameter changes, pause/resume/flatten)
but is not a substitute for network-level access control - treat it as a second factor, not
the only one.

## Going live

1. Run in `ORB_MODE=dry_run` for at least one full multi-day cycle and review the trade log
   and Telegram alerts for sane behavior against real market data (see `FEED_SOURCE` options
   in `.env.example` - point `REPLAY_CSV_PATH` at exported historical 1-min ES bars for a
   realistic dry run, or use the synthetic feed for a pure pipeline smoke test).
2. Set `TRADOVATE_ENV=demo`, fill in the Tradovate credentials, and switch `ORB_MODE=live`
   against the **demo** account. Verify order placement, stop moves, partial exits, and
   `/flatten` all behave correctly in the Tradovate web/desktop trader.
3. Only then consider `TRADOVATE_ENV=live` with real capital, starting at minimum size.
