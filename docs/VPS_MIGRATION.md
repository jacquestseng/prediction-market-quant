# Moving pmq to a Linux VPS (Chicago / Northern VA)

**Status: NOT migrated. This is the prep checklist.** Run through it
when you have a documented edge (e.g., FLB hit-rate >88% over n>=100
settled fills, or a new strategy that needs sub-100ms latency to
extract its alpha). Don't migrate prematurely — VPS cost is real and
the home Windows setup is fine for paper-mode strategy validation.

## Why migrate

The single biggest infra gap between your current setup and the
sub-millisecond MM tier on Kalshi/Polymarket is **network latency**.
Home internet round-trip to `api.elections.kalshi.com` runs
50–200ms. A Chicago colo or Northern VA VPS gets that under 5ms to
Kalshi's match engine, recovering most of Della Vedova's 30%
within-period execution component.

For most strategies in the pipeline this is **not yet a binding
constraint** — FLB and weather-ensemble both make the bulk of their
profit from edge-at-entry, not micro-latency. But once a high-frequency
maker strategy (LIP concentration, Yang longshot maker on PM at scale)
is producing fills, latency starts mattering.

## What's already portable

The Python codebase has been audit-49 hardened for cross-platform
operation:

- `src/live/supervisor.py` — already uses `sys.platform == "win32"`
  guards and falls through to Linux signal handlers and `os.kill`-based
  pid checks (`_pid_alive`).
- Every subprocess invocation uses `sys.executable`, not a hardcoded
  `venv/Scripts/python.exe` path.
- Database paths are relative (`db/pmq.sqlite`).
- All file paths use `pathlib.Path` or `os.path.join` — no `C:\\`
  literals in the source tree (verified by audit-49 grep).

## What needs swapping

| Windows | Linux equivalent | Status |
|---|---|---|
| `venv\Scripts\python.exe` | `venv/bin/python` | Auto — created by `python3 -m venv venv` on Linux |
| `scripts/profile.ps1` (pmq dispatcher) | `scripts/pmq` (bash) | **Already shipped** — install per the script header |
| `scripts/install-autostart.ps1` (Task Scheduler) | `scripts/pmq-supervisor.service` (systemd unit) | **Already shipped** — install per the unit header |
| `scripts/start_supervisor.vbs` (detached launcher) | systemd or `nohup` | Both via the bash dispatcher |
| `C:\dev\keys\.env.master` | `~/.keys/.env.master` | Update PATH in supervisor unit + shell rc |
| Windows Task Scheduler status query (`schtasks /Query`) | `systemctl status` | `pmq supervisor status` falls through cleanly |
| OneDrive remote-stop folder | Any synced folder (Dropbox, syncthing, plain SSH) | Operator choice |

## Migration checklist (run top-to-bottom)

### 0. Pick the VPS

| Provider | Region | Price/mo | Latency to Kalshi | Notes |
|---|---|---|---|---|
| QuantVPS | Chicago | $50–200 | ~1ms | Co-located near CME/Kalshi — matches MM tier |
| Hetzner | US-East (Ashburn) | $5–20 | ~5ms | Cheapest decent option |
| Vultr | NY/Chicago | $5–25 | ~5–10ms | Fast provisioning |
| AWS EC2 t4g.small (us-east-1) | Northern VA | $15 | ~5ms | Use if you want AWS ecosystem |
| Linode | Newark | $5–20 | ~10ms | Reliable, simple |

For paper-mode strategy validation, Hetzner / Vultr at $5–10/mo is
enough. Only upgrade to QuantVPS when an MM-tier strategy is live.

OS: **Debian 12** or **Ubuntu 24.04 LTS**. Both have Python 3.12+ in apt.

### 1. Provision + harden

```bash
# On a fresh VPS, as root:
adduser pmq && usermod -aG sudo pmq
ssh-copy-id pmq@vps    # from your laptop
# Disable root SSH + password auth in /etc/ssh/sshd_config:
#   PermitRootLogin no
#   PasswordAuthentication no
systemctl restart ssh

# Set timezone (the bot logs everything in UTC anyway, but reports
# show local — match what you read on the dashboard):
sudo timedatectl set-timezone America/Chicago

# Time sync (essential — Kalshi's RSA-PSS signing rejects requests
# >5s off):
sudo apt install systemd-timesyncd
sudo systemctl enable --now systemd-timesyncd
```

### 2. Install dependencies

```bash
sudo apt update && sudo apt install -y python3.12 python3.12-venv \
    git sqlite3 build-essential
```

### 3. Clone and set up

```bash
cd ~
git clone <your-private-git-remote>/prediction-market-quant.git
cd prediction-market-quant
python3.12 -m venv venv
venv/bin/pip install -r requirements.txt
```

### 4. Move credentials

```bash
mkdir -p ~/.keys
chmod 700 ~/.keys
scp laptop:'~/dev/keys/.env.master' ~/.keys/.env.master
scp laptop:'~/dev/keys/kalshi_*.pem' ~/.keys/
scp laptop:'~/dev/keys/polymarket_*.pem' ~/.keys/
chmod 600 ~/.keys/*

# Edit ~/.bashrc to source the master env on every shell:
cat >> ~/.bashrc <<'EOF'
# Load shared API keys (matches Windows $PROFILE behaviour)
if [ -f "$HOME/.keys/.env.master" ]; then
    set -a; . "$HOME/.keys/.env.master"; set +a
fi
EOF

# Update KALSHI_PRIVATE_KEY_PATH + POLYMARKET_API_SECRET_PATH in
# .env.master to the new Linux paths.
```

### 5. Project .env (mode switches only — no secrets)

```bash
cat > .env <<'EOF'
KALSHI_ENV=prod
KALSHI_MODE=paper
POLYMARKET_MODE=paper
EOF
# Promote to live only after readiness gate passes — see CLAUDE.md P6.
```

### 6. Install the pmq dispatcher

```bash
mkdir -p ~/.local/bin
cp scripts/pmq ~/.local/bin/pmq
chmod +x ~/.local/bin/pmq
# Ensure ~/.local/bin is in PATH; if not:
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc
which pmq    # should print ~/.local/bin/pmq
```

### 7. Verify paper-mode operation

```bash
pmq readiness               # should report READINESS: GO for paper
pmq start                   # backgrounded via nohup
sleep 30
pmq status                  # heartbeat + open positions
tail -f logs/supervisor.out.log
pmq stop
```

### 8. Install systemd for autostart (recommended)

```bash
mkdir -p ~/.config/systemd/user
cp scripts/pmq-supervisor.service ~/.config/systemd/user/
# Edit the unit: replace REPLACE_ME with your Linux username + project path
sed -i "s|/home/REPLACE_ME|$HOME|g" ~/.config/systemd/user/pmq-supervisor.service

systemctl --user daemon-reload
systemctl --user enable pmq-supervisor.service
systemctl --user start pmq-supervisor.service
loginctl enable-linger $USER    # keep running across logouts

# Status checks:
systemctl --user status pmq-supervisor
journalctl --user -u pmq-supervisor -f
```

### 9. Backups + alerts

```bash
# Daily DB backup at 04:00 UTC — adapt the existing backup script:
# (assumes backups/backup.py works on Linux; verify after migration)
( crontab -l 2>/dev/null; echo "0 4 * * * cd $HOME/prediction-market-quant && venv/bin/python backups/backup.py" ) | crontab -

# Alerts: PushNotification + alerts.py work cross-platform via the
# alert-push provider you've configured (set in .env.master).
```

### 10. Validate before flipping live

Run paper mode on the VPS for **at least 7 days**, compared
heartbeat-side-by-side with the laptop, to catch any timezone /
latency / Linux-specific bug before exposing real capital. Specifically
check:

- [ ] `pmq strategies` shows the expected roster, same modes as laptop
- [ ] `pmq readiness` returns GO
- [ ] No CRITICAL alerts overnight in the first 7 days
- [ ] Fill rate matches expectations (compare with home-internet
      baseline if FLB is running on both — VPS should fill MORE
      because of better queue position)
- [ ] Database doesn't grow faster than ~5MB/day (housekeeping
      VACUUM is running)
- [ ] Dashboard at `http://<vps>:8000` reachable; consider an SSH
      tunnel or Tailscale instead of opening the port
- [ ] Reconcile passes daily with no drift

### 11. Flip to live (per-venue)

```bash
# In .env (NOT .env.master):
KALSHI_MODE=live          # if Kalshi gate passes
# POLYMARKET_MODE=live    # only after PM forward-test gate passes

# Restart:
systemctl --user restart pmq-supervisor

# Confirm:
pmq readiness               # READINESS: GO with mode=live
pmq strategies              # FLB live, others paper/idle as expected
```

## Rollback plan

If anything goes wrong on Linux, fail back to the laptop in <5 minutes:

```bash
# On Linux VPS:
systemctl --user stop pmq-supervisor
# Manually cancel any resting orders via REST or Kalshi web UI

# On laptop:
pmq start
# Both venues have their own circuit breakers, so the worst case is
# resting orders left on the venue from VPS — manual cancel cleans up.
```

The DB is the single source of truth — both machines reading the same
SQLite file would be a problem, so **never run pmq on both machines
simultaneously**. Pick one host at a time.

## What you do NOT need to change

These are common premature optimisations — skip them unless an
observed metric says you need them:

- **Postgres** instead of SQLite — pmq's SQLite handles 25k+ fills,
  WAL mode handles concurrent reads, and migration is one-way painful.
  Only consider if you hit a real concurrent-write contention bug.
- **Docker** — adds an abstraction layer for marginal isolation gain.
  systemd + venv is simpler and easier to debug.
- **Reverse-proxy + TLS** for the dashboard — SSH tunnel
  (`ssh -L 8000:localhost:8000 vps`) is faster to set up and more
  secure. Only stand up nginx if you need remote access from devices
  you can't put a key on.
- **Distributed setup** (separate runner + dashboard hosts) — pmq is
  a single-process bot; splitting it is over-engineering for paper-
  to-small-live.

## Specific Windows-only references that survive on Linux

These compile/import without breaking but their code-path is dead on
Linux. Leave them alone — they're guarded by `sys.platform` checks:

- `src/live/supervisor.py` `_pid_alive()` — Windows `tasklist` branch
- `src/live/supervisor.py` SIGINT-only signal handler — Windows branch
- `src/cli.py` `schtasks /Query` — used by `pmq supervisor status`
  on Windows; Linux falls through to `systemctl --user status` if you
  later add a Linux-side autostart check (TODO if needed)

## When you've validated VPS migration

Open `ROADMAP.md` and mark the migration done so future Claude
sessions know the deployment target has moved.
