# Dashboard — comprehensive information-architecture rework plan (2026-06-07)

> **EXECUTED 2026-06-07** (branch `dashboard-ia-rework`, 7 committed phases).
> - **P1** shared components — `_kpi_strip`, `_stat` (delta+spark), `_verdict_pill`,
>   `_mode_venue_chip`, `_cap_bar`, `_data_table` (sortable/filterable/expandable),
>   delegated `_table_interactions_script`. Filter bar already existed; extended to
>   the new routes.
> - **P2** nav 16→9 (`_NAV_ITEMS`) + 4 merges via zero-touch `_extract_main`
>   composition (`pages/merged.py`): Edge=perf+analyze+edge, Strategies=strategies+
>   gates, Flow=fills+funnel, Ops=system+alerts+logs. Legacy routes kept as
>   drilldowns/aliases. +consistency tests.
> - **P3** Pulse command center — `_pulse_verdict` (GO/WATCH/STOP) + safety/edge
>   strips leading Overview.
> - **P4** curated Edge — headline strip + per-series small-multiple tiles + premise;
>   Performance/Attribution forensics LAZY-load on expand (9.5s→0.15s).
> - **P5** Positions — `_data_table` (client sort + filter) + expandable partial-fill
>   ladder (batched single query).
> - **P6** Markets FLB universe-coverage strip/tiles (in-memory, no extra scan).
>   Strategies/Flow/Ops got their dense pass via the P2 merges; Risk/Venues already
>   purpose-built.
> - **P7** soft-refresh now preserves open `<details>` / table sort / expanded rows
>   across the 5s swap (`captureUIState`/`restoreUIState`).
> - **P8** full suite 1041 green · 29/29 routes 200-OK live.
>
> **Known perf finding (NOT a regression, runner-side):** dashboard reads on
> fills/positions/metrics pages intermittently block 10–25s during the runner's
> ~30-min universe-sweep write bursts (large SQLite write-lock holds); fast in
> steady state. Durable fix = smaller sweep write transactions in the runner
> (live-path; deferred). The 88 MB WAL was a red herring (truncate didn't change
> read latency). New components (`_kpi_strip`/`_stat`/`_cap_bar`/`_verdict_pill`/
> `_data_table`) are available for the deeper per-tab curation of Risk/Venues/
> Strategies/Flow/Ops bodies if pursued later.

Status: EXECUTED (see the banner above) — and itself later SUPERSEDED by
`notes/dashboard_overhaul_v2_plan.md` (perf + chart cull + ATLAS-DENSE visual
system). Supersedes the ad-hoc reskin work in
commits 1c6a662…bd047b0. Those commits delivered the *foundation* (per-tab
split, consistent data, slate theme, themed charts, fast tabs). This plan
is the *information-architecture* rework on top of that foundation:
deciding what each page is FOR, what number/chart goes where, what to cut,
what to add, and what becomes interactive.

## 0. On "can you use claude design / skills?"

Yes — there is a real `frontend-design` plugin skill
(`…/plugins/frontend-design/skills/frontend-design/SKILL.md`). It guides
distinctive, production-grade *visual* craft (typography, colour, motion,
composition). I applied its principles in the slate/density/chart pass.
Honest scope: that skill upgrades the VISUAL layer; it does NOT design
information architecture or fix data correctness. The reason the first
reskin underwhelmed is that the dashboard's real problems were IA + data
consistency + perf, which a visual skill can't solve. This plan addresses
those; the skill is used for the component/visual layer within it.

## 1. Governing principles (from the design research brief + diagnosed problems)

1. **One source of truth per metric.** (Partly done: CLV/gate/paper now
   consistent.) Extend: every number that appears on ≥2 tabs is computed by
   ONE helper with ONE scope. No tab may show a different value for what the
   operator reads as the same thing.
2. **Command-center Overview.** The landing page answers "is it safe, is it
   working, is the edge real" on ONE screen, no scroll for the core state.
   Everything else is a drilldown.
3. **Progressive disclosure.** Headline KPI → expandable detail → dedicated
   tab. Don't show every breakdown by default.
4. **Density via grouping, not boxes.** Related numbers cluster under one
   thin-ruled heading; reserve the card treatment for genuinely separable
   modules. Kill the "everything is an equal-weight bordered box" look.
5. **Right visual for each metric:** single number (+delta) for current
   state; sparkline for in-row trend; full chart ONLY where you read values
   off axes (1–3 per screen); small-multiples for same-metric-across-N.
6. **Interactivity is first-class:** global time-range + mode + venue
   filters that persist; sortable/filterable tables; expandable rows;
   hover detail; sparklines in cells; "drill from any number to its fills."
7. **Fast-feeling:** KPI-first paint, lazy/skeleton charts, `chart.update
   ('none')` on the poll tick (don't re-render the whole page server-side
   every 5s — incremental region swaps only).
8. **Mode/venue separation is visual AND correct everywhere** (paper never
   shown as live; K vs PM always distinguishable).

## 2. Nav / IA restructure (16 routes → 9 primary + drilldowns)

The current 4-bucket nav has overlap: Performance + Analyze + Edge all show
edge/CLV; Fills + Funnel are one flow; Promotion + Strategies are one
lifecycle. Proposed primary nav (operator-question-first):

| Tab | Operator question | Absorbs (current) |
|---|---|---|
| **Pulse** (Overview) | "is it safe + working + is the edge real, right now?" | overview |
| **Positions** | "what's my live book + MTM?" | positions |
| **Edge** | "is the edge real, holding, and where from?" | performance + analyze + edge (MERGED) |
| **Risk** | "am I within caps; is the kill-switch armed?" | risk |
| **Strategies** | "what's running, in what mode, and should it promote/die?" | strategies + promotion (MERGED) |
| **Venues** | "are K/PM + paper/live correctly separated?" | venues |
| **Flow** | "what filled / why didn't it?" | fills + funnel (MERGED) |
| **Markets** | "what universe is the bot seeing/quoting?" | markets |
| **Ops** | "is the process healthy; reconcile; logs; alerts?" | system + alerts + logs (MERGED) |

Drilldowns (off-nav, deep-linked): weather, backtests, lab, trace,
research, per-module performance drill, per-series edge drill.

This cuts 16 → 9 primary, eliminating the "which of Performance/Analyze/
Edge do I open?" confusion.

## 3. Per-page IA specification

### 3.1 PULSE (Overview) — the command center
**Cut:** the current sprawling overview (it tries to be everything).
**Above the fold (one screen, no scroll), three rows:**
- **Row 1 — safety strip (7 KPIs):** mode banner (red/bold per P6.d) ·
  supervisor/heartbeat age · dynamic equity (+today Δ) · open exposure vs
  per-module cap (mini bar) · kill-switch state · drift state · WS pulse.
- **Row 2 — edge strip (the "is the edge real" answer):** FLB CLV/ct
  (allowlisted, +$0.155) · prove-gate 82/100 progress bar · weekly CLV
  sparkline (trend) · market win-rate 29/31 · realised P&L today/WTD/MTD.
- **Row 3 — one hero chart + two compact panels:** equity curve (the only
  full chart) | open-positions mini-table (top 5 by MTM, link to Positions)
  | recent alerts (last 3, link to Ops).
**Interactivity:** mode/venue toggle in header re-scopes the whole page;
every KPI is a link to its drilldown. **No** per-module deep tables here.
**Add:** a single "STATUS: GO / WATCH / STOP" verdict pill synthesising
safety + edge + gate (the one thing to read if you read nothing else).

### 3.2 POSITIONS — the live book
**Keep** open / pending-settlement / closed sub-tabs but make the table
the star. **Each row:** venue·mode chip · ticker (→ trace) · side/direction
· size · avg entry · live mid · MTM $ and % (sign-coloured) · entry-EV ·
ann-EV · time-to-resolve · per-event-cap usage bar.
**Add (the sizing question made visible):** an expandable row showing the
PARTIAL-FILL ladder (each fill's qty/price/time) + the Kelly-vs-cap reason
the position is the size it is ("Kelly wanted 40, capped to 27 @ $0.83").
**Add:** column sort + a sparkline of the position's mid history in-row.
**Cut:** redundant columns that duplicate the account chip.
**Interactivity:** sort by any column; filter by venue/series/mode;
click-to-trace.

### 3.3 EDGE (merge Performance + Analyze + Edge)
The single "is the edge real" tab. Sections, top→bottom (progressive):
- **Headline:** CLV/ct (allowlisted) · net CLV · prove-gate · market
  win-rate · weekly-trend sparkline + slope verdict (STABLE/UP/DECAY).
- **Equity & cumulative-CLV chart** (one chart, mode-scoped).
- **Per-series small-multiples:** a grid of tiny CLV-by-week sparklines,
  one per series, shared axis — instantly see ATP↑ vs BOXING flat/neg.
- **Per-series table** (sortable): n, ct, net CLV, CLV/ct, win% — weak
  series flagged (BOXING) as exclusion candidates.
- **Risk-adjusted (collapsed by default):** Sortino/Sharpe/Calmar/ann-ret
  per module (allowlisted scope), with the small-n suppression already in.
- **Diagnostic breakdowns (collapsed):** per-Bürgi-band win rate, per-Le-
  domain, per-fee-type, per-TTC — the audit-23.16 analyze content, demoted
  to expandable detail (it's forensic, not daily).
- **Sports-model premise** (its own card; read BEFORE any sports CLV).
**Cut:** the duplicate CLV cards that currently differ across the 3 tabs;
the LIP shadow-rebate section (lip_mm disabled → move to Strategies drill).
**Interactivity:** time-range + mode + per-module selector; click a series
→ its fills; click a band → its markets.

### 3.4 RISK — caps + kill switch
**Keep** the exposure-cap bars (per-event/category/module) + cross-venue
lock. **Add above them:** the live kill-switch state per venue (armed /
tripped, today's realised vs the 10% daily-loss cap as a bar), and a
"closest-to-binding cap" callout. **Add:** a per-event concentration
heat-strip (which events carry the most collateral). **Make the cap bars
the hero** (they're the answer); demote the cross-venue lock to a panel.
**Interactivity:** hover a cap bar → the positions composing it.

### 3.5 STRATEGIES (merge Strategies + Promotion/Gates)
The module lifecycle tab. **Top:** module control center — one row per
module: name · enabled/disabled · effective mode (K·mode / PM·mode chip) ·
live/paper · capital · distance-to-kill · forward-test gate progress bar ·
promote/disable affordance (read-only status; CLI does the action).
**Below:** the selected module's dossier (research basis, config, current
params) + per-module risk metrics + the kill-criteria detail + decisions
log. **Cut:** the mode-blind stale `daily_pnl` table (replace with the
on-the-fly per-module P&L). **Interactivity:** select a module → its
dossier + gate detail + recent fills.

### 3.6 VENUES — keep (already the separation view) but tighten
Two venue cards (balance, mode, WS, positions split, gate) + mode-
separation summary + independence-guarantees table. **Add:** a paper-vs-
live AND K-vs-PM side-by-side P&L/exposure compare strip. **Cut:** nothing
major — this page is already purpose-built; just apply the dense system.

### 3.7 FLOW (merge Fills + Funnel)
"What filled, and why didn't the rest?" **Top:** recent fills table
(venue·mode, ticker→trace, side, qty, price, fee, partial-fill grouping).
**Below:** the funnel — risk-rejected orders by reason, "why no fills?"
diagnosis, per-cohort. **Interactivity:** filter fills by module/venue/
mode/series; click a rejection reason → the blocked orders.

### 3.8 MARKETS — universe + watchlist
**Keep** the live watchlist (now fast, 15-min window) + LIP + mappings +
discovery sub-tabs. **Add:** a universe-coverage summary (how many of the
allowlisted FLB series are currently visible/quoted vs dormant) — directly
answers "is FLB seeing its whole universe." **Cut/demote:** LIP tab to a
collapsed panel (lip_mm disabled). **Interactivity:** filter by venue/
series; click a market → its book + any position.

### 3.9 OPS (merge System + Alerts + Logs)
Process health, reconcile, heartbeats, alerts, live processes, session
logs, DB size. **Top:** a health grid (supervisor/runner/dashboard up,
WS, reconcile drift, DB size, last-prune). **Below:** alerts (last 24h by
severity) + reconcile detail + heartbeat history + process list.
**Add:** DB-size + prune status (the 938MB observation) with a one-click
"run pmq db-compact" hint. **Interactivity:** alert severity filter;
expandable reconcile rows.

## 4. Cross-cutting build items

- **Global filter bar** (time-range · mode · venue) that persists across
  tabs via cookie and re-scopes every page consistently.
- **Reusable components:** `kpi_strip()`, `stat(label,value,delta,spark)`,
  `data_table(sortable, filterable, expandable)`, `sparkline()`,
  `cap_bar()`, `verdict_pill()`, `mode_venue_chip()`, `mini_table()`.
  Build these once in shared so every page composes identically.
- **Charts:** the global Chart.defaults (done) + add cached area gradients,
  P&L sign-colouring, and HTML external tooltips; convert the per-module
  trend tiles to small-multiples.
- **Perf:** stop re-rendering the whole page every 5s. Split each page into
  a static shell + named live regions; the poll updates only the live
  regions (KPIs, mids, MTM) and calls `chart.update('none')` — no full
  HTML rebuild, no chart teardown. Lazy-init off-screen charts.
- **Consistency tests:** a test that renders every page and asserts the FLB
  CLV / gate / paper-total tokens are identical across tabs (lock the
  audit-just-fixed consistency so it can't regress).

## 5. Suggested execution order (each a safe, committed phase)

1. Shared reusable components (kpi_strip/stat/data_table/sparkline/verdict)
   + the global filter bar. (Foundation; no page-visible change yet.)
2. Nav restructure + the 4 merges (Edge, Strategies, Flow, Ops). Redirect
   old routes. Consistency test added.
3. Pulse (Overview) command-center rebuild + STATUS verdict.
4. Edge tab (the merge — the highest-value information surface).
5. Positions (partial-fill ladder + sizing-reason + sortable).
6. Risk, Strategies, Venues, Flow, Markets, Ops — apply the dense system +
   per-page spec.
7. Perf: live-region incremental refresh + lazy charts.
8. Audit (full suite + live sweep + consistency test) + push.

## 6. What this is NOT

- Not a framework rewrite (stays Python-served HTML + Tailwind + Chart.js).
- Not new trading behaviour (read-only dashboard; live-money path untouched).
- Not more "bigger boxes" — the explicit goal is denser, more useful, fewer
  but better-placed numbers.
