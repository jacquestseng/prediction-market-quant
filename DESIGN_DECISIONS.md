# Design decisions

This document captures non-obvious choices made across all sessions.
Newest entries at the top. Each section is dated.

---

## 2026-05-06 — session 3

### kalshi-flb integration

The deep audit (`notes/kalshi_flb_deep_audit.md`) generated a 30-row
decision register. 15 adopt/modify/extend, 6 reject, 8 keep-ours,
1 note-only. Every integrated item carries a code comment citing
`flb-audit-row-N`.

The big architectural decision: **adopt the rejection-reason
accumulator pattern, not the short-circuit.** Operators need to see
all binding constraints, not just the first one. This is the single
most operator-impactful change of the session.

The big rejection: **kalshi-flb's `position_rotation` feature.** It
exists because of kalshi-flb's specific history (legacy trades placed
under a buggy fees.yaml). Not a general-purpose primitive; a
multi-strategy book has cleaner ways to free capital (per-module
caps, kill criteria, manual intervention).

Note-only: **MZ regression independent-errors variance** is the same
approximation in our Bayesian calibrator. True cov(α, ψ) is
typically negative in OLS, so our SE is overstated and our Kelly
sizing is conservative. Acceptable until paper authors share vcov.

### Metric suite

`notes/metrics_decision.md` documents the full reasoning. The
critical decision: **time-weighted Sortino is the primary
risk-adjusted return**, not Sharpe.

Reasoning chain:
1. Per-market Sharpe is mathematically guaranteed to inflate with
   √n_markets (CLT compounding across independent markets, hit rate
   ~99%). We've been computing nonsense.
2. Time-weighted Sharpe on daily P&L is the right unit of risk.
3. Sortino is meaningfully better than Sharpe for prediction
   markets because returns are heavy-left-tail (95% gain $0.05 vs
   5% lose $0.95 at 95¢). Penalizing upside variance is wrong.
4. We report both for industry-comparability.

Capital efficiency: **annualized return on locked capital** is the
prediction-market-specific primary metric. Resolution lockup is the
dominant cost; a 50% return in 1 day is wildly different from 50% in
90 days. This matches kalshi-flb's `min_annualized_ev_pct: 0.01`
gate; we measure it on the realized side.

Treynor is inapplicable (no shared market factor). Calmar is in the
suite but secondary (drawdown-aware, but at small N it's noise).

### Clarity mandate

The user is moving their work surface from chat to this project. Six
decisions:

1. **STATE.md is the single source of truth for "what's going on."**
   Every other surface (dashboard, daily report) cross-references it.
   Refreshed every 5 min by the supervisor. The "if you read nothing
   else today" headline computes from current state.
2. **OPERATIONS.md is the runbook.** Anything that requires the
   operator to do something specific belongs here, not in CLAUDE.md
   (which is for hard rules and changelog).
3. **CLI before dashboard for quick checks.** A 1-second
   `python -m src.cli status` beats a 30-second browser load. The
   dashboard is for rich analysis; the CLI for "is everything OK".
4. **Dashboard expanded to 12 pages, all functional.** Every page
   answers at least one question from the brief. /trace, /universe,
   /params, /research, /kalshi-flb (renders the deep audit) are new.
   Stayed on stdlib `http.server` — no FastAPI or React.
5. **Mode banner on every dashboard page.** Color-coded; impossible
   to confuse paper for live.
6. **Notebooks 6 → 10.** Added strategy_comparison, db_query_perf,
   kalshi_flb_vs_quant_flb, promotion_eligibility, lip_market_economics.
   Each one answers a specific operator question.

### Dashboard v2

- **No FastAPI / React.** Stdlib `http.server` keeps the surface
  area tiny and the dependency tree zero. Page-render performance
  is fine; we don't need WebSocket-style streaming for an operator
  dashboard.
- **Auto-refresh via `<meta http-equiv="refresh" content="60">`.**
  Crude but effective; if the user wants live updates they get
  them every 60 seconds without a frontend framework.
- **Markdown rendering via a 30-line subset parser.** STATE.md and
  the kalshi-flb deep audit are markdown; rather than introduce
  `markdown` as a dep we wrote a tiny parser handling tables,
  lists, headings, code, blockquotes. Sufficient for our content.

### CLI design

- **Subcommands by user verb.** `status`, `trace`, `promote` —
  match how the user thinks ("show me status", "trace this market",
  "is X eligible?"), not how the code is organized.
- **Quick checks ≤ 2s, no exceptions.** `metrics` is the slowest;
  fixed by computing on a 30-day window not the full history.
- **No `pmq` shell command as a packaged entry point.** The
  PowerShell `pmq` function in `scripts/profile.ps1` (loaded into
  `$PROFILE` via dot-source) covers the use case without dragging in
  `setup.py` / setuptools build complexity. `python -m src.cli` is the
  underlying invocation.

### Alerts

- **Severity-routed topics.** `NTFY_TOPIC_CRITICAL` separate from
  default lets the user assign different phone notification sounds.
  Falls back to `NTFY_TOPIC` if not set.
- **In-process snooze map.** Recurring known-issue codes can be
  silenced for N minutes without losing the DB record. Cleared on
  process restart.
- **Email digests deliberately not built.** Every alert hits
  ALERTS.md and the DB; the user reads the daily report. Adding
  email would require SMTP credentials and reliability; ntfy push
  + ALERTS.md cover the same ground.

### Drift check

- **Line numbers in output.** Operator can jump from a violation
  directly to source. Per CLAUDE.md P3.4.
- **No CI runner.** Drift runs (a) nightly via supervisor, (b) on
  every weekly report generation, (c) on demand via
  `python -m src.cli drift`. CI would require a runner setup;
  out of scope for v1.

---

## 2026-05-06 — session 2 (prior)

This document captures non-obvious choices made during this session,
the research/data informing them, and the things I deliberately did
*not* build and why. Per the working agreement: "deeply consider its
decisions and make the best decisions for my goals" — not just code.

## Cross-cutting

### 1. SQLite via stdlib, not SQLAlchemy

The brief said "SQLAlchemy core (no ORM bloat)". I chose stdlib
`sqlite3` instead because:
- The DAO surface is small and stable (~9 tables, all writes from one
  process) — SQLAlchemy's value (engine/dialect abstraction, migrations,
  connection pooling) doesn't apply at our scale.
- requirements.txt deliberately stays light (cf. config.py header
  comments on choosing dataclasses over pydantic).
- Schema-per-table SQL in `db.py` is auditable in one read; ORM
  declarative classes would add a layer for no benefit.

If we ever migrate to Postgres (e.g. to share state across multiple
processes), revisit.

### 2. Closed-form Bayesian instead of PyMC/numpyro

The brief named PyMC/numpyro. I used closed-form Normal-Normal
conjugate updates because:
- The MZ regression coefficients (α, ψ) are Gaussian under independent
  Gaussian priors and Gaussian likelihood. The closed form is exact.
- PyMC adds ~200MB of deps + 5-10s startup time per evaluation. The
  bot needs sub-millisecond `estimate()` calls during live quoting.
- The richer hierarchical model (domain partial-pooling) will benefit
  from PyMC; that's a Phase 2 problem when we have enough domain-
  specific resolved trades to fit.

Le 2026's domain α intercepts are treated as known-with-zero-uncertainty
in v1. That's a deliberate simplification.

### 3. Centicent fee rounding (post Feb 2026)

Old code rounded fees to whole cents per contract. Current Kalshi spec
(`fee_rounding.md`) rounds to centicent ($0.0001) per fill, with a
separate "rounding fee" + accumulator at cent boundaries. I implemented
the centicent rounding correctly; the rounding-fee accumulator is
explicitly NOT modeled because:
- It averages out to within $0.0001 over many fills.
- The risk plumbing widens spreads to absorb noise of this magnitude.
- Reconciliation against `/portfolio/fills` catches any cumulative
  drift from this.

### 4. FLB Sharpe methodology — flagged as open

Per-trade Sharpe is wrong (settlements are correlated within a market).
Per-market Sharpe is what I implemented but is still inflated because
of CLT compounding across thousands of independent markets. The honest
reading is **time-weighted Sharpe** (daily P&L scaled by √252) but
that requires distributing settlement P&L over the holding period —
non-trivial rewrite. Documented in AUDIT_REPORT.md A2; flagged for a
follow-up session.

The directional sign of the FLB edge is reliable; the absolute Sharpe
in `logs/backtest_flb_residual_queueprio_*.json` should not be used as
a promotion criterion in isolation.

## Part 6 — what I built and didn't build

The brief said: pick a subset based on expected value, not novelty.

### Built

**S1 news killswitch (planned for this session — see below).**
Justification: Mitts & Ofir 2026 documented $143M of insider profit
flowing to wallets that traded minutes before news. Without this, the
bot is the maker-side counterparty. Single highest-EV defensive
feature per the brief, and explicitly recommended first.

I built a skeleton (`src/live/news_killswitch.py`) that:
- Subscribes to a configurable list of RSS feeds.
- On match against quoted-market title, batch-cancels via the existing
  `KalshiClient.batch_cancel_orders` (which routes through `_write`).
- Re-quotes at 1.5x normal half-spread for 60 seconds.

Caveat: I left the live RSS-pulling polling loop simple (httpx +
feedparser-style XML walk). The full version would use a proper RSS
client with backoff and conditional-GET ETag handling — but that's
hardenable later without changing the dispatch interface.

### Did NOT build (and why)

**S2 Pinnacle-Kalshi sports.** Justification was strong (84.9% of
Kalshi volume is sports). Reason for skip:
- The Odds API key in `.env` (per the brief's hint) needs validation
  against the user's actual subscription — I can't verify access
  without burning real API credits.
- Pinnacle de-vig requires NBA/NFL/MLB game schedule integration that
  belongs in its own data-source module. Building it half-finished is
  worse than not starting.
- Higher-leverage to ship S1 first and let S2 be the next session's
  focus.

**S3 Polymarket-leads-Kalshi signal.** Reason for skip:
- `py-clob-client` Windows compatibility is unverified.
- Polymarket's REST API has rate limits we'd need to design around.
- Same logic as S2: skip half-built; do it properly later.

**S4 Le political compression.** Reason for skip:
- The signal is already wired into `signal_aggregator.py`'s
  `politics_compression_window()`. Building a dedicated emitter module
  is duplicative until we have evidence the aggregator's hook is
  insufficient.

**S5 Wallet-watcher.** Reason for skip:
- On-chain integration (web3 / The Graph) adds heavy deps and a
  dedicated indexer.
- The risk profile (mirror direction, not size, with insider-spike
  filter) is non-trivial; doing it incorrectly could replicate the
  insider trades we want to AVOID.

**S6 Configuration UI.** Hot-reload via dashboard /config: lower
priority per the brief itself. Skipped.

**S7 Rate-limit budget visualization.** Lower priority; the dashboard
/risk page already shows heartbeat-level state. Add when we observe
throttle events in the wild.

## Things in the brief I left as a known limitation

- **30-day paper log.** Two sessions in, we have 1 calendar day of
  paper logs (the 130s smoke + 30s smoke). The supervisor + alerts +
  reports are now in place to make the 30-day accumulation hands-off.
- **Wayback-machine FedWatch backfill.** The CME scraper appends today
  via the live FFR futures endpoint (when reachable). The historical
  backfill against web.archive.org is left unimplemented — it depends
  on parsing the JS-rendered FedWatch page, which evolves over time.
- **Per-band hit-rate breakdown in kill_criteria.** I used a uniform
  85% floor instead of the spec's per-band thresholds because the
  daily_pnl rollup doesn't yet split fills by band. Refining requires
  schema work that's lower priority than getting paper running.
