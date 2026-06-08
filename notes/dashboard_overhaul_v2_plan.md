# Dashboard Overhaul v2 — performance, perception & a real visual makeover (2026-06-07)

> **EXECUTED 2026-06-08** (branch `dashboard-overhaul-v2`). Plus two strategy
> bugfixes found during verification: sports-premise pre-game contamination
> (was scoring pre-game sharp vs post-game mid → false MARKET_EFFICIENT) and
> the PM `/v1/order-book` 404 log-spam (httpx quieted to WARNING).
> - **P1 perf** — DASHBOARD-only TTL memo (`_dash_list_positions`/`_dash_memoize`):
>   list_positions ran 6×/render; per-poll cold render **/overview ~2.0s→0.56s
>   standalone, ~1.0s live** (was 5–30s under write-burst contention), /positions
>   ~0.5s, /risk ~0.1s. The headline "loads too slowly" complaint, fixed.
> - **P2 marks** — 6 pure-SVG/CSS microcharts (`_pnl_sparkbar`, `_split_bar`/
>   `_share_bar`, `_outcome_strip`, `_gate_meter`, `_edge_bullet`).
> - **P3 cull** — killed the FLB CLV scatter (→ honest per-fill outcome strip),
>   the Sortino-vs-broken-backtest false comparison, and all 6 share doughnuts
>   (→ split bars). ~18 Chart.js canvases removed.
> - **P4 Edge** — per-series CLV **bullet column** (shared scale, zero-line).
> - **P5 makeover** — ATLAS-DENSE token re-skin (graphite + ONE indigo accent +
>   hairline elevation + global tabular-nums + paper-grey/live-red); killed the
>   header backdrop-blur, surface gradients, body wash, and all infinite
>   @keyframes (the costly idle paint).
> - **P6 polish** — value-change flash (only moved numbers pulse; page is still).
> - **Audit** — full suite **1042 green**, **29/29 routes 200-OK** live.
> - **Deferred (optional, not blocking the 3 asks):** P7 ⌘K command palette +
>   density pass; P8 dedicated read-only WAL connection + runner-side
>   sweep-transaction chunking (P1 already removed most contention exposure).

Status: **EXECUTED** (see the banner above). This SUPERSEDES and goes far beyond the
IA-rework plan (`dashboard_ia_rework_plan_2026-06-07.md`, executed). That
plan fixed *information architecture* (16→9 tabs, merges, a Pulse command
center). It did **not** fix three things the operator now explicitly calls
out:

1. **Pages load too slowly.**
2. **Several graphs are useless** (the FLB CLV graph named specifically).
3. **It needs a real cosmetic makeover** (it looks like "a competent dark
   dashboard," not a $100M product).

This plan is built from: (a) a CPU profile of the actual render hot-spots,
(b) a deep-research pass on trading-dashboard perf + data-viz + design
systems (sources cited inline), and (c) **three independent senior-designer
explorations** — a density-first "terminal" direction, a premium-fintech
"Atlas" direction, and a data-viz-first "Read the Shape" direction — judged
and synthesized below. It is deliberately larger and more opinionated than
anything prior.

---

## 0. The synthesis decision (3 explored directions → 1)

Three directions were explored in depth. They **converged hard** on the
substance and diverged only on one taste dial.

| | **TERMINAL** (density) | **ATLAS** (premium) | **READ-THE-SHAPE** (data-viz) |
|---|---|---|---|
| Best at | density · speed-of-read · paint cost | perceived quality · craft | instant comprehension · killing clutter |
| Type | mono-everywhere, 11.5px | Geist + mono, 12.5px, tabular discipline | (agnostic) |
| Elevation | flat 1px rules, radius 0 | hairline + 1px catchlight, radius 10 | (agnostic) |
| Charts | ~3 canvases, rest sparklines | ~2-3 canvases, gradient discipline | ~2 canvases + 6 SVG/CSS microcharts |
| Signature | keyboard-first, fixed registers | value-change flash, ⌘K palette, focus halos | shared-scale small-multiples, bullets |

**Where all three agreed (→ HIGH-CONFIDENCE, do these):**
- **Kill the decorative charts.** Doughnuts (exposure/positions/fills/alerts
  share), the per-fill **CLV scatter**, the **Sortino live-vs-backtest** and
  **ann-return-backtest** charts (the backtest leg is structurally broken per
  this project's own docs — plotting real vs broken *manufactures a false
  comparison*). ~20 canvases → ~2-3.
- **Tabular figures everywhere**, semantic color reserved for P&L/risk ONLY,
  **paper = neutral grey / live = the only warm chrome** (P6.d win).
- **Elevation via hairlines, not shadows**; kill per-surface gradients, the
  `backdrop-filter: blur` header, and all infinite `@keyframes` (pulse dot,
  live bar) — these are the biggest paint-cost items and they repaint every 5s.
- **Sparklines/bullets/small-multiples over canvases** (Tufte: word-sized,
  5–100× the resolution of a conventional chart, embeddable inline —
  edwardtufte.com; Few: bullet graphs replace gauges, linear reads faster than
  radial, encode measure+target+ranges in one glyph — perceptualedge.com).
- **Decouple data computation from page render** (the perf fix — see Part I).

**The one real dial (needs operator confirmation):**
**Density-terminal vs premium-breathing.** TERMINAL packs ~38 rows/screen in
mono at 11.5px; ATLAS gives ~30 rows at 12.5px with more air and more polish.

> **RECOMMENDED SYNTHESIS — "ATLAS-DENSE":** adopt **ATLAS's visual system**
> (graphite ramp, single indigo accent, hairline elevation, tabular type,
> motion discipline, value-change flash, ⌘K palette, focus craft) — that IS
> the cosmetic makeover — but tune it to **TERMINAL's density** (fixed
> non-reflowing register grids, mono-forward numerics, ~30-34 rows/screen,
> paint-cost treated as a design constraint) and wire **READ-THE-SHAPE's
> chart audit + 6-mark microchart vocabulary** (which kills the useless
> graphs AND removes ~18 Chart.js canvases, a real perf win). Premium look,
> terminal density, honest charts.

Everything below specifies ATLAS-DENSE concretely.

---

## Part I — PERFORMANCE ARCHITECTURE ("loads too slowly")

### I.0 What's actually slow (measured, not guessed)

A `cProfile` of three `/overview` renders (cwd, live DB):

```
6.05s / 3 renders  _page_now
 4.59s  positions.list_positions   ← called 18× (6× PER RENDER), ~1.4s tottime
 2.05s  sqlite execute             ← ~59 queries PER RENDER
 1.79s  _pulse_banner              ← my IA-plan addition; RECOMPUTES equity/clv/today
 0.64s  _equity_components / _bankroll_dynamic_usd
 0.55s  compute_metrics (pandas) / per_module_risk_metrics
```

Plus, on the **live server** (vs 0.15s standalone), pages spike to 10–25s
**intermittently** — correlated with the runner's ~30-min universe-sweep
write bursts holding the SQLite write lock during one large transaction.

So there are **four** distinct perf problems, in priority order:

1. **Redundant recomputation.** `list_positions()` (the dominant cost) runs
   ~6× per render with **no request-level cache**; `_pulse_banner` re-derives
   equity/CLV/today that the page already computes. → fixable now, biggest win.
2. **Synchronous data-in-render.** The page shell can't paint until ~59
   queries + pandas finish. → decouple via async data endpoints.
3. **~18 Chart.js canvases** torn down + re-init every 5s soft-refresh.
   → kill most charts (Part II) + `update('none')` the survivors.
4. **Write-burst read contention** + **expensive idle CSS** (blur, gradients,
   infinite animations repainting every 5s).

### I.1 Per-request memoization (do first — ~3× win, low risk)

A tiny TTL/request cache on the canonical-but-expensive reads so the 6 calls
within one render hit the cache after the first, and the 5s poll recomputes
once:

- Add `shared._request_cached(fn)` — a thread-local memo keyed on args,
  cleared at the top of each HTTP request (`_Handler.do_GET`), OR a 2s
  `time`-bucketed cache (the soft-refresh is 5s, so a 2s TTL recomputes once
  per poll). Wrap `list_positions`, `_bankroll_dynamic_usd`,
  `_equity_components`, `_clv_summary`, `_gate_progress`,
  `_reconciliation_drift_summary`.
- Make `_pulse_banner` accept the page's already-computed values instead of
  re-deriving them (thread `clv`, `today_pnl`, `equity`, `gate` in).

Expected: `/overview` ~2s → ~0.6s standalone; fewer queries → less lock
exposure under contention. **This alone substantially answers the complaint.**

### I.2 Async data endpoints + skeleton paint (the architecture shift)

Stop computing data inside the HTML render. Split every page into:

- **Shell** — nav, layout, KPI/table **skeletons** (greyed placeholder rows),
  served instantly (<50ms, no heavy queries).
- **Data** — JSON endpoints (`/api/<page>?mode=…`) that return the numbers;
  the client fetches them and fills the skeletons. Slow queries no longer
  block first paint; the operator sees structure immediately (skeleton/
  optimistic-UI pattern).

The current soft-refresh already does a full-page fetch+swap; evolve it into:
shell once → JSON poll every 5s → patch only changed values. This is the
htmx `hx-swap-oob` idea (one response updates many independent DOM regions
without a full re-render — htmx.org) implemented in the existing vanilla JS.

### I.3 Targeted region updates + Chart.js discipline

- **Patch values, don't reswap regions.** On each poll, diff new JSON vs the
  rendered DOM; update only changed cells (and flash them — Part III.4).
  Eliminates the "whole page reloads every 5s" jank.
- **`chart.update('none')`** for the surviving charts — mutate the dataset in
  place with **no animation** (chartjs.org/docs performance + updates): the
  recommended pattern for frequently-refreshing charts. Today every canvas
  re-instantiates on swap; instead keep the `Chart` instance and feed it data.
- **Skip-if-unchanged**: hash each chart's dataset; if unchanged since last
  poll, don't touch it.
- **Lazy per-tab init**: only build a tab's charts when it's the active tab
  (already partially done via `_lazy_collapsible`; generalize).

### I.4 SQLite read-path under write bursts

- **Dedicated read-only WAL connection** for the dashboard
  (`PRAGMA query_only=1`, WAL): in WAL, a writer appending to the WAL does
  **not** block readers (sqlite.org/wal) — so the dashboard *should* read
  through bursts. The current intermittent stalls suggest a read is
  occasionally waiting on a checkpoint or a write-lock upgrade; ensure the
  dashboard NEVER takes a write lock on the render path (`busy_timeout` does
  NOT prevent SQLITE_BUSY on a read→write upgrade; use `BEGIN IMMEDIATE` only
  where a write is unavoidable — tenthousandmeters.com). Verify
  `wal_autocheckpoint` and consider the runner doing periodic
  `wal_checkpoint(TRUNCATE)` off the hot path.
- **Runner-side (out of this dashboard scope, flagged):** the durable fix for
  the bursts is **smaller universe-sweep write transactions** (chunk the batch
  so the write lock is held in short bursts, not one long hold). Touches the
  live path — a separate, careful change.

### I.5 Kill idle paint cost (free, immediate)

Remove from `_CUSTOM_CSS`/`_layout`: `backdrop-filter: blur(16px)` on the
sticky header (the single most expensive repaint, every 5s), all per-surface
`linear-gradient` fills + `border-radius` clipping on data-dense regions, the
radial body wash, and every infinite `@keyframes` (pulse dot, live bar,
refresh fill). Replace "alive" signaling with a single 600ms ping **on a
successful poll only**. This is both a makeover (Part III) and a perf fix.

---

## Part II — CHART AUDIT + MICROCHART VOCABULARY ("useless graphs")

### II.1 Chart-by-chart verdict (ruthless)

| Current chart | Verdict | Replace with |
|---|---|---|
| **FLB CLV scatter** (`clv-scatter`) | **KILL** | prove-or-bury cumulative + per-series bullets + weekly horizon (II.3) |
| **Sortino · live vs backtest** | **KILL** | one live-Sortino cell in Edge header (backtest leg is broken → false comparison) |
| **Ann-return on locked cap · backtest** | **KILL** | live ann-return **bullet** vs the 1%/5% gate bands |
| **Cumulative P&L · {module} · 30d** | **→ sparkline** | inline `_spark` in the module's row |
| **Cumulative P&L (aggregate)** | **KEEP** (the one curve that earns a canvas) | direct end-label + drawdown shade, no legend |
| **P&L attribution · stacked daily** | **→ small-multiples** | one shared-axis sparkbar per module (stacked bars force mental subtraction) |
| **FLB days-to-settlement histogram** | **→ compact strip** | 5-bucket sparkbar in Edge header (keep small, never full canvas) |
| **Daily realized P&L · 14d** | **→ sparkbar** | diverging green/red bars off a zero baseline |
| **Kalshi cash · 7d** | **→ sparkline** | inline beside the cash KPI |
| **Exposure share · category (doughnut)** | **KILL** | `_cap_bar` per category (doughnut shows proportion; operator needs *distance-to-cap*) |
| **Positions by venue (doughnut)** | **KILL** | one 100%-split bar or two labeled numbers |
| **Fills by venue/module share (doughnuts)** | **KILL** | a share micro-bar in the strategies table |
| **Fill cadence per hour** | **→ sparkbar** | 24-bar sparkbar in Ops header |
| **Pipeline volume 72h** | **→ horizon** | banded horizon (dense throughput in 1/3 height) |
| **WS uptime ~100 hb** | **→ uptime strip** | 1px-per-sample green/red ticks (see the *gaps*) |
| **Alert severity 30d (doughnut)** | **KILL** | count chips + a daily severity sparkbar (see *when*, not just how many) |
| **Weekly-CLV sparkline** | **KEEP + PROMOTE** | the one already-correct mark; headline it with a fitted slope + n-counter |

Net: **~20 canvases → ~2** (aggregate equity + adverse-selection scatter),
plus ~6 reusable pure-SVG/CSS microcharts. This is simultaneously the
"kill useless graphs" fix AND a major perf win (no per-5s canvas churn).

### II.2 Why the FLB CLV graph is useless — and its replacement

The CLV scatter plots `x = fill price`, `y = settlement payout (0|1)`. With
binary settlement, **every point collapses onto y=0 or y=1** — 90% of the
canvas is empty, the points overplot at n=74, and **"the edge" is
`mean(payout − price)`, which a scatter literally cannot show**. The one
number that matters (+$0.14/ct) is nowhere on it, and it has no time axis so
it can't show the decay it exists to monitor. The operator is right.

**Replace with three honest marks** (Edge tab, II below):
1. **Prove-or-bury cumulative** — x = settled-fill index 0→100, y = cumulative
   realised $, with a faint break-even reference and a vertical marker at
   n=74 (now) and n=100 (the prove milestone). Answers *"is the edge holding
   as n grows, how close to proven."* (This is the ONE new canvas worth it.)
2. **Per-series edge bullet column** — one bullet per series, shared x
   centered on $0/ct; bar = CLV/ct, tick = CI-lower (`edge_lo`, already
   computed), band = win-rate. **Zero is a vertical line down the column** →
   losing series poke left of it, unmissable in one scan.
3. **Weekly CLV horizon/sparkline** with the fitted decay slope — *see* the
   trend, don't read it.

### II.3 The 6-mark microchart vocabulary (shared, pure SVG/CSS)

Extend `shared.py` (which already has `_spark_html`, `_cap_bar`). Same mark =
same meaning on every tab. All are static markup → **soft-refresh-safe and
zero Chart.js cost**:

1. **`_edge_bullet`** — per-series CLV vs $0 + CI-lower tick + win-rate band.
2. **`_pnl_sparkbar`** — N signed values, green/red off a zero baseline
   (daily P&L, per-module contribution, fill cadence, alert counts). The most
   reused mark.
3. **`_horizon`** — time series folded into 2-3 color bands; stackable as
   small-multiples (weekly CLV, pipeline 72h, drawdown).
4. **`_cap_bar`** (exists — canonize) — value-vs-marker; THE exposure mark.
   Kill every exposure doughnut. Use for per-event/category/module AND the
   **daily-loss kill-switch headroom** (the tail-risk governor — most
   important bullet on the dashboard).
5. **`_outcome_strip`** — one dot per settled fill in time order, green=win/
   red=loss, size ∝ contracts. The honest n=74 picture; the one fat red dot
   *is* the outlier you care about. Degrades gracefully at small n (unlike a
   doughnut/scatter that fake precision).
6. **`_gate_meter`** — segmented bar encoding the compound forward-test gate
   (n/threshold AND positive-CLV AND settlement-days) with the *failing leg*
   coloured, so you see which condition is blocking.

**Three perceptual rules enforced dashboard-wide:**
- **Shared scales for all small-multiples** (the current `_spark_html`
  auto-scales each spark independently → a $2 and a $48 module draw identical
  sparklines, a lie). A small-multiple group computes one scale across members.
- **Semantic color = P&L sign / risk state ONLY.** Series/venue/module use
  neutral + the single accent. Red anywhere always means "bad."
- **Direct labels + a reference mark on every quantitative chart** — end-label
  the line (no legend), draw the zero line / cap marker / CI tick / n=100
  target *in the mark*. (Doughnuts failed exactly here: proportion, no target.)

---

## Part III — VISUAL DESIGN SYSTEM ("a real cosmetic makeover")

ATLAS-DENSE. The governing rule: **the operator reads 40 numbers in 3
seconds** — every choice is justified against that, not "looks nice."

### III.1 Tokens

**Color — graphite ramp, one indigo accent, semantic P&L only.**
```
--bg-canvas:#0a0a0c  --bg-sunken:#0f0f12  --surface:#141417  --surface-2:#1a1a1f  --surface-3:#232329
--line:#232328  --line-strong:#313139                 /* hairlines — the most-used token */
--text:#ededf0  --text-2:#a1a1aa  --text-3:#6e6e78  --text-4:#45454e   /* neutral, WCAG-checked */
--accent:#6366f1  --accent-hi:#818cf8  --accent-wash:rgba(99,102,241,.10)  /* indigo, not sky — institutional */
--pos:#34d399  --neg:#f87171  --warn:#fbbf24  (+ 10% washes)   /* desaturated 1 stop: data, not alarm */
--kalshi:#60a5fa  --polymarket:#a78bfa  --paper:#a1a1aa(GREY)  --live:#f87171(only warm chrome)
```
Why it beats the current slate: one accent (indigo reads as Stripe/Linear,
not gamer-RGB), an **even neutral ramp** (surfaces separate by value not hue
= "calm"), P&L desaturated (neon green is fatiguing on a screen of numbers),
and **paper=grey/live=red** so live is the only saturated chrome — you can
never mistake the mode (P6.d).

**Type — Geist + JetBrains Mono (keep the pairing; fix the scale).**
```
Hero/verdict   28px/650/-0.02em tabular-mono   KPI 20px/600 tabular-mono
Section title  11px/600 +0.08em UPPER Geist     Table header 10.5px/550 UPPER mono
Body/cell      12.5px/450 (mono for numerics)   Caption 11px/450 --text-3
```
Rules: **`font-variant-numeric: tabular-nums` on EVERY number** (the single
biggest "premium" tell in a trading UI — columns never jitter on refresh);
weight does hierarchy, **never go above 650** (heavy 800 = "hobby bold");
fixed-advance numerics so columns align.

**Spacing/radius/elevation — hairlines, not shadows.**
```
space 4·8·12·16·24·32   radius 6(chip)·10(card)·14(hero)
.surface { background:var(--surface); border:1px solid var(--line);
           box-shadow: inset 0 1px 0 0 rgba(255,255,255,.025); }  /* a 1px catchlight = the "lift" */
.surface:hover { border-color:var(--line-strong); }              /* depth on intent, not at rest */
--shadow-pop: 0 12px 32px -12px rgba(0,0,0,.6);                  /* the ONLY drop shadow (popovers) */
```
Kill all surface gradients, dot glows, the radial wash, the animated live bar.

**Motion — two durations, two easings, animate only what communicates.**
```
--ease:cubic-bezier(.2,0,0,1)  --ease-spring:cubic-bezier(.34,1.56,.64,1)
--t-fast:120ms (hover/focus/chip)   --t-base:220ms (expand/value-flash/chart-draw)
```
Nothing pulses at rest. Respect `prefers-reduced-motion`.

### III.2 Density discipline (the TERMINAL graft)

- **Fixed, non-reflowing register grids.** Equity always top-left, daily-DD
  always bottom-right — in paper AND live. Mode changes values + a left
  signal-bar color, **never positions** (muscle-memory scanning only works if
  cells don't move; today the KPI grid reflows when a pill row appears).
- **Numbers right-aligned** in a strip so you scan the right edge; **value in
  `--text`, only the delta glyph in `--pos`/`--neg`** (recoloring whole
  numbers every refresh is noise).
- **Drop zebra striping** → hairline dividers + a flat hover fill (zebra +
  hover + accent-wash currently fight). Row height ~30px (ATLAS) / 20px
  (TERMINAL) per the chosen dial.

### III.3 Signature components

- **KPI / stat** — borderless inside one hairline-divided panel (a strip of
  stats reads as one object, not 6 floating cards). Label-above-value,
  tabular, delta glyph, optional 2px micro-bar for risk types.
- **Data row** — identity left (mono), P&L right (signed, real `−`,
  `--pos`/`--neg`), middle `--text-2`; expand → `--bg-sunken` detail with a
  2px accent left-edge.
- **Verdict hero (GO/WATCH/STOP)** — the most important pixel. `--r-lg` panel,
  **3px verdict-colored left rail** (not a washed fill), 28px word + a 10px
  status dot + a one-line *evidence* string ("FLB live · 70 settled · gate
  PASS · caps 14%"), faintest verdict-tinted radial behind the word only.
  STOP reveals `[Flatten] [Investigate]` chips.
- **One chip primitive** with variants (collapse `.pill`/`.tag-mini`/
  `.mv-chip`/`.health-beacon` → one): pill, 10.5px/600 mono, border in the
  semantic color @28% + text full + 10% wash, a 6px leading dot only for
  *state* chips. Live chip = the only warm one.
- **Status strip** — `●WS ●SUP ●REC ◐HB:9s ●KILL` — solid=good/hollow=down/
  half=stale (**shape carries state redundantly → colorblind-safe**), static,
  always in the same pixels.

### III.4 Three signature micro-interactions (Tailwind + vanilla JS)

1. **Value-change flash.** On each poll, diff new cell text vs `dataset.prev`;
   if changed, 220ms background flash (`--pos-wash` up / `--neg-wash` down)
   that fades — the number itself never recolors permanently. Bloomberg-cursor
   feel; ~15 lines; *also* fixes perceived slowness (page is still, only live
   values pulse, instead of the whole region reswapping).
2. **Refresh that breathes** — a small `● live · 4.2s` toast that pings once
   on a successful poll + a hairline 5s progress ring. No full reload.
3. **⌘K / `/` command palette** — `--surface-3` overlay + `--shadow-pop`,
   fuzzy-jump to any tab/ticker/action (`flatten`, `trace KX…`), arrow-nav.
   Plus universal `:focus-visible` double-ring halos. ~40 lines; the strongest
   "built by people who use a keyboard" craft signal, and it serves a power
   operator scanning fast. (Compose with the existing keyboard `g`-leader nav.)

---

## Part IV — IA refinement (build on the 9-tab Pulse)

Keep the 9 tabs. Re-render the **Pulse** command-center as the synthesis —
verdict hero → money strip → "is it safe / is the edge real" two-column →
quiet activity log, **one chart total** (FLB equity spark), everything above
the fold:

```
┌ ● GO   FLB live · 70 settled · +$0.158/ct · gate PASS · caps 14% · 0 crit ┐  ← verdict hero (3px green rail)
├ TODAY +$24.18 ▲ │ NET LIQ $452.07 │ OPEN RISK $61.40 ▰▰▰▱▱ 13.6% │ FILLS 7 ┤  ← fixed register strip
├ IS IT SAFE? ───────────────┬ IS THE EDGE REAL? ───────────────────────────┤
│ mode K●live PM●paper        │ FLB +$52.92 96% n=70   ▁▂▃▄▅▆▇█ equity 30d   │  ← the one canvas
│ kill ●armed buffer 91% ▰▰▰▰▰│ gate PASS  prove 70/100 ▰▰▰▰▰▰▰▱▱▱            │
│ caps evt14% mod19% (bullets)│ sports paper · premise ACCRUING               │
│ WS ●22k/60s  alerts 0 crit  │ weekly CLV ▁▃▅▇ (horizon, decaying −.003/wk) │
└ RECENT · 3 events … ────────┴──────────────────────────────────── view all→┘
```

---

## Part V — phased execution (each safe, committed, tested)

Perf wins front-loaded (they're the operator's #1 complaint and lowest risk):

1. **P1 — request memoization** (I.1): `_request_cached`, wrap the 6 hot
   helpers, de-duplicate `_pulse_banner`. *Target: /overview 2s→0.6s.* No
   visual change. Smoke + consistency tests pin equality.
2. **P2 — microchart vocabulary** (II.3): build the 6 SVG/CSS marks + extend
   `_spark_html` for shared scales. Pure additions, unit-test the SVG output.
3. **P3 — chart cull** (II.1): delete the doughnuts, CLV scatter, broken-
   backtest charts; swap demoted charts to sparklines/sparkbars. Removes ~18
   canvases (perf) + answers "useless graphs." Smoke test guards every route.
4. **P4 — Edge tab rebuilt around perception** (II.2): prove-or-bury
   cumulative + per-series bullet column + weekly horizon + outcome strip.
   The flagship "is the edge real" surface.
5. **P5 — visual system** (III): land the token swap (graphite/indigo/
   hairline/tabular/motion) + unify chip/KPI/verdict/table components. The
   makeover. Kill idle paint cost (I.5).
6. **P6 — async data endpoints + targeted patch + `chart.update('none')`**
   (I.2-I.3): shell+skeleton, `/api/<page>` JSON, value-patch + flash, charts
   mutate-in-place. The deeper perf architecture + value-change flash (III.4).
7. **P7 — command palette + focus craft + density pass** (III.2-III.4).
8. **P8 — read-only WAL connection + checkpoint hygiene** (I.4); flag the
   runner-side sweep-transaction chunking as a separate careful change.
9. **P9 — full suite + render sweep + consistency test + push.**

Front-loading P1+P3 delivers the two loudest complaints (speed + useless
charts) in the first two safe commits.

---

## VI. What this is NOT
- Not a framework rewrite (stays Python-served HTML + Tailwind + Chart.js; the
  async endpoints are vanilla `fetch`, no SPA).
- Not new trading behaviour (read-only dashboard; live-money path untouched).
  The one runner-adjacent item (sweep-transaction chunking) is explicitly
  carved out as separate.
- Not "more boxes" — the explicit goal is denser, faster, honest charts, and a
  premium-but-legible visual system.

## VII. Sources (deep-research, primary)
Chart.js performance + `update('none')` (chartjs.org/docs) · SQLite WAL
reader/writer concurrency + busy_timeout/BEGIN IMMEDIATE (sqlite.org/wal,
tenthousandmeters.com) · htmx `hx-swap-oob` multi-region updates (htmx.org) ·
Tufte sparklines — word-sized, 5–100× resolution, inline (edwardtufte.com) ·
Stephen Few bullet graphs — replace gauges, linear>radial, measure+target+
ranges (perceptualedge.com). (The deep-research run's "refuted" verdict was a
harness artifact — its verifier agents failed to emit structured output; the
extracted claims are from these authoritative primary sources.)
```
