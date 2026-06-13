export const meta = {
  name: 'deep-project-audit',
  description: 'Full-project audit: thesis, build, ops, strategy, organization — find + adversarially verify',
  phases: [
    { title: 'Find', detail: '8 parallel read-only domain auditors' },
    { title: 'Verify', detail: 'adversarial verification of every CRITICAL/HIGH/MED finding + its suggested fix' },
  ],
}

const ROOT = String.raw`C:\dev\projects\prediction-market-quant`

const COMMON = `
You are auditing a LIVE real-money quant trading system (Kalshi prediction markets, FLB strategy live with ~$286, Polymarket.US paper). Project root: ${ROOT}.

HARD CONSTRAINTS — violating these risks real money:
- STRICTLY READ-ONLY. Do NOT edit/write any file. Do NOT start the runner/supervisor/dashboard. Do NOT place/cancel orders or call venue APIs.
- If you query the SQLite DB at ${ROOT}\\db\\pmq.sqlite, open it READ-ONLY (python: sqlite3.connect('file:C:/dev/projects/prediction-market-quant/db/pmq.sqlite?mode=ro', uri=True)). A prior audit subagent accidentally wrote phantom rows to this live DB — do not repeat that.
- The bot is currently DOWN (stopped 23:22 UTC today via SIGBREAK). Today is 2026-06-11.

Context you must internalize first: read ${ROOT}\\CLAUDE.md (the project constitution — six principles P1-P6, Section B project state, Section E risk rules, Section J protocol, and the changelog of audits 51-72). The system has been through 72 audits; do NOT re-report things the changelog already documents as fixed/deferred/by-design unless you have evidence the fix is wrong or regressed. Recent fixes to be especially aware of: audit-70 (risk_capital_base + in-memory exposure floor), audit-71 (startup drift tolerance + detached launcher), audit-72 (balance-feed poisoning fail-closed fixes, FLB clamps 60/400).

Report findings with: severity (CRITICAL = can lose/misaccount real money or take the bot down; HIGH = materially wrong behavior or operator-misleading; MED = real but bounded; LOW = hygiene/doc), exact file:line evidence (quote the code), a concrete suggested fix, and your confidence. Also report clean_areas you verified sound. Quality over quantity — a false CRITICAL wastes verification budget. Your final message is consumed by an orchestrator, not a human: return the structured output only.`

const DOMAINS = [
  {
    key: 'risk-money-path',
    prompt: `${COMMON}

DOMAIN: live money path — risk + execution + sizing.
Audit src/core/risk_manager.py, src/core/execution.py, the sizing/cap paths in src/live/runner.py (_max_contracts_under_caps, _handle_quote_request, evaluate flow), src/core/sizing.py, kill-switch + daily-loss paths, and the audit-70/72 fixes for residual holes (risk_capital_base, _apply_inmemory_exposure_floor, dynamic_bankroll fail-closed, FLB absolute clamps 60/400, enforce_caps skip-on-unknown-balance).

ALSO root-cause this LIVE INCIDENT (top priority): reconcile fired CRITICAL today: KXATPMATCH-26JUN11MEDBOO-BOO Kalshi=-50 vs bot=-37 (delta -13). This is the audit-72 breach market. At 22:49 UTC a REST backfill recovered only 1 fill and the delta-13 persisted. Investigate (read-only) the fills/orders tables for this ticker, the reconcile _backfill_missing_fills logic, and logs/supervisor.out.log around 21:50-23:00 UTC. Why are 13 contracts of fills missing from the local DB, why didn't backfill ingest them, and is exposure/cap accounting therefore understating? Is the same gap possible on other tickers?

Key questions: can any order reach a venue exceeding caps under any feed/DB failure ordering post-audit-72? Are the fail-closed paths actually closed (grep for remaining silent excepts / fabricated defaults on the balance, exposure, position paths)? Is the per-venue envelope coherent?`,
  },
  {
    key: 'data-venue-layer',
    prompt: `${COMMON}

DOMAIN: venue clients + market data + reconcile.
Audit src/core/venues/kalshi.py, src/core/venues/polymarket.py, src/data/kalshi_ws.py, src/core/reconcile.py, the settlements ingest pipeline, and the runner's watchlist/universe discovery (_build_watchlist, series probes). Check: WS sequence-gap/resync correctness after the audit-67-followup-4 fixes; fill-event handling and trade_id dedup end-to-end (WS + REST backfill + the REST action/side normalization from audit-23.18); subscription lifecycle (incremental subscribe, chunking, position-held tickers staying subscribed); reconcile drift logic incl. the audit-69c/71 severity splits and rounding tolerance; settlement ingest correctness; rate-limit handling; auth/signing correctness vs research/kalshi_docs (grep the docs mirror before asserting any Kalshi fact).

Pay special attention to whether the WS user_fills path can silently drop fills (today a REST poll backfilled a fill missing from WS, and a delta-13 position drift on KXATPMATCH-26JUN11MEDBOO-BOO persisted even after backfill).`,
  },
  {
    key: 'persistence-analytics',
    prompt: `${COMMON}

DOMAIN: persistence + money math + analytics.
Audit src/core/db.py (schema, migrations, WAL handling, retry paths), src/core/db_rollup.py, src/core/pnl.py (the single source of truth realised_pnl_per_fill), src/core/metrics.py + metrics_io, src/core/analytics.py, src/core/kill_criteria.py, src/core/positions.py, src/core/fees.py, src/core/bayesian_calibration.py. Verify: P&L sign/fee conventions on YES/NO buy/sell; settlement attribution; the allowlist ticker_filter threading in kill criteria; mode-scoping of every aggregate; fee math vs research/kalshi_docs/kalshi_fee_formula.md; that no aggregate double-counts or mixes paper/live; index/PK integrity (uq_fills_trade_id partial index, daily_pnl_kill_switch per-venue PK); anything that could make the operator's dashboard disagree with the auto-disable logic.`,
  },
  {
    key: 'strategy-thesis',
    prompt: `${COMMON}

DOMAIN: strategy code vs research thesis.
Audit src/strategies/flb_residual.py + flb_config.py against the Bürgi favorite-longshot thesis (canonical form: always BUY the favorite; band [0.75,0.97]; allowlist = research-backed binary universe; denylist wins), src/strategies/flb_underconfident.py (the Le band-extension paper module), src/core/signal_aggregator.py, src/core/bayesian_calibration.py edge math, the registry/manifest wiring, and the disabled modules' parking state (weather_ensemble, sports_model, lip_mm — confirm they genuinely cannot trade).

SPECIFIC: STATE.md today shows flb_underconfident at 149 fills, 45.7% hit rate, 30d Sortino -7.86, ann ret -59461% — and it has NO kill-criteria entry (distance '—'). Assess: is its thesis (politics favorites 0.55-0.75 under-priced per Le) empirically falsified at this n? Is it correctly excluded from real money? Should it be parked/killed, and why does no kill criterion cover it? Query the DB read-only for its settled fill stats (per-market, not per-fill; CLV per contract).
Also: FLB is racing to n>=100 settled on the clean allowlist for the prove-or-bury verdict — compute current n (settled fills + distinct markets, allowlisted only, venue=kalshi, mode=live), CLV/ct, win rate, weekly trend, and per-series breakdown flagging any series gone negative (the KXTRUMPMENTION-class watch).`,
  },
  {
    key: 'operations-cli',
    prompt: `${COMMON}

DOMAIN: operations — CLI, supervisor, startup, lifecycle.
Audit src/cli.py, src/live/supervisor.py, src/live/startup_repair.py, src/core/singleton_lock.py, src/live/state_writer.py, the alert/push paths, scripts/*.ps1 (run-supervisor, start-bot, install-autostart, profile.ps1), OPERATIONS.md accuracy.

LIVE INCIDENT to design against (happened today, recurring class): the bot was started at 23:18 UTC (apparently via foreground 'pmq start' or an interactive shell) and died at 23:22 when the shell closed (SIGBREAK). This footgun has now bitten multiple times (audit-71 documented it). Evaluate: should 'pmq start' default to detached (Start-Process of run-supervisor.ps1) with a --foreground opt-in? Is there any reason foreground is the right default for a production money bot? Also: STATE.md freezes showing '✅ All systems normal / running' when the supervisor dies (it's the writer) — assess how the operator is supposed to detect a dead bot (pmq status? dashboard?) and whether a staleness banner should be embedded in STATE.md at write time or the dashboard. Check whether the autostart scheduled task was ever adopted (audit-71 said the operator must run install-autostart.ps1 elevated — verify current task state via schtasks query read-only).

Also audit: stop/restart paths (tree-kill, lockfile reclaim), log rotation/size (supervisor.out.log is 5.6MB + a 22MB .1), prune-logs, db-compact guards, alert throttling, push notification path.`,
  },
  {
    key: 'organization-streamlining',
    prompt: `${COMMON}

DOMAIN: organization, streamlining, information accuracy.
Sweep for: (a) dead code — orphaned modules/functions/imports, .pyc orphans, unused config constants, dead CLI commands, dashboard routes nothing links to; (b) doc drift — CLAUDE.md Section B/E/J claims vs actual code (test count, LOC, module states, cap values, stale 'per-ticker cap 12' style relics), OPERATIONS.md, docs/, ROADMAP, README; (c) notes/ hygiene — superseded notes that should move to notes/archive/; (d) requirements.txt vs actual imports; (e) repo layout vs the C:\\dev workspace conventions (CLAUDE.md at C:\\dev level); (f) duplicate/contradictory information across CLAUDE.md, memory files, STATE.md, decisions.md; (g) test-file organization. 

The bar: a professional quant shop's repo. Identify the 10-20 highest-value cleanups, each with concrete evidence. Do NOT propose refactors of the live FLB money path for clarity-only benefit (the project explicitly defers those). Note the standing deferrals in the changelog (dashboard atomization DONE in audit-68; check what deferred items from audits 65-72 remain open and whether they're now worth doing or should be formally dropped).`,
  },
  {
    key: 'strategic-lucrativity',
    prompt: `${COMMON}

DOMAIN: strategy/thesis-level review — where the money is.
This is an ANALYSIS task, not a code audit. Read: CLAUDE.md Sections A/B/I/J, notes/decisions.md, notes/NEXT_STEPS_2026-06-05.md if present, notes/flb_recalibration_plan_2026-06-07.md, the memory-relevant notes in notes/, research/README.md. Query the live DB READ-ONLY for the current empirical picture: FLB settled live performance on the clean allowlist (n, P&L, CLV/ct, per-series, weekly trend), balance trajectory (heartbeats table kalshi balance over time — note audit-72: ignore poisoned 0 rows), realized cost of the 3 cap-breach incidents, paper modules' accrual (flb_underconfident, FLB-on-PM fills + CLV).

Deliver a strategic verdict: (1) Is the FLB prove-or-bury race on track — projected date to n>=100 clean settled at current throughput, and is the edge holding or decaying? (2) Rank the open strategic options by expected $ value given a ~$286 bankroll: race FLB / raise bankroll / PM-live promotion path / re-enable a parked module / build something new / relax sizing at n>=100. (3) Identify anything the project is spending effort on that has negative expected value and should stop. (4) The operator's stated goals: lucrativity + a streamlined clean build. Name the single biggest gap between current state and those goals. Be quantitative wherever the DB allows.`,
  },
  {
    key: 'tests-quality',
    prompt: `${COMMON}

DOMAIN: test suite quality.
Audit tests/ (~22k LOC, ~1098 tests): (a) do the audit-70/71/72 regression tests actually pin the incident scenarios (read tests/test_audit_72_cap_basis.py and the audit-70/71 tests critically — would they catch a regression, or do they over-mock?); (b) coverage gaps on the money path — name specific untested branches in risk_manager/execution/runner sizing (read the code, don't run coverage tools); (c) conftest isolation soundness (DB redirect, settings cache reset, _clean_volatile_tables, _DASH_CACHE) — any remaining global-state leak class; (d) over-mocked tests that assert mock wiring rather than behavior; (e) fragile patterns (time-dependent, order-dependent, network-touching); (f) any test asserting wrong behavior (encoding a bug as expected). Prioritize: which 5-10 new tests would most reduce real-money risk? Do NOT run the full suite (the orchestrator already is); you may run single test files if needed (they redirect the DB via conftest).`,
  },
]

const FINDINGS_SCHEMA = {
  type: 'object',
  properties: {
    summary: { type: 'string' },
    findings: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          severity: { enum: ['CRITICAL', 'HIGH', 'MED', 'LOW'] },
          title: { type: 'string' },
          file: { type: 'string' },
          evidence: { type: 'string' },
          suggested_fix: { type: 'string' },
          confidence: { enum: ['high', 'medium', 'low'] },
        },
        required: ['severity', 'title', 'file', 'evidence', 'suggested_fix', 'confidence'],
      },
    },
    clean_areas: { type: 'array', items: { type: 'string' } },
  },
  required: ['summary', 'findings', 'clean_areas'],
}

const VERDICT_SCHEMA = {
  type: 'object',
  properties: {
    isReal: { type: 'boolean' },
    adjusted_severity: { enum: ['CRITICAL', 'HIGH', 'MED', 'LOW', 'NOT_A_BUG'] },
    fix_is_correct: { type: 'boolean' },
    fix_notes: { type: 'string' },
    reasoning: { type: 'string' },
  },
  required: ['isReal', 'adjusted_severity', 'fix_is_correct', 'fix_notes', 'reasoning'],
}

const results = await pipeline(
  DOMAINS,
  (d) => agent(d.prompt, { label: `find:${d.key}`, phase: 'Find', schema: FINDINGS_SCHEMA }),
  (report, d) => {
    if (!report) return null
    const toVerify = report.findings.filter((f) => f.severity !== 'LOW')
    return parallel(
      toVerify.map((f) => () =>
        agent(
          `${COMMON}

You are an ADVERSARIAL VERIFIER. A domain auditor (domain: ${d.key}) reported this finding about the project at ${ROOT}. Your job: try to REFUTE it. Read the actual code/data (read-only) and determine (1) is the finding REAL (not already fixed, not by-design per the CLAUDE.md changelog, not a misreading)? (2) Is the claimed severity right? (3) Is the SUGGESTED FIX correct and safe — would applying it introduce a bug, break the FLB live path, or fight an existing mechanism? (A previous audit nearly applied a fix that would have introduced a double-count — scrutinize the fix as hard as the finding.) Default to isReal=false if you cannot reproduce the evidence.

FINDING:
severity: ${f.severity}
title: ${f.title}
file: ${f.file}
evidence: ${f.evidence}
suggested_fix: ${f.suggested_fix}`,
          { label: `verify:${f.title.slice(0, 50)}`, phase: 'Verify', schema: VERDICT_SCHEMA },
        ).then((v) => ({ domain: d.key, finding: f, verdict: v })),
      ),
    ).then((verified) => ({
      domain: d.key,
      summary: report.summary,
      clean_areas: report.clean_areas,
      low_findings: report.findings.filter((f) => f.severity === 'LOW'),
      verified: verified.filter(Boolean),
    }))
  },
)

const out = results.filter(Boolean)
log(`Audit complete: ${out.length}/8 domains reported`)
return out