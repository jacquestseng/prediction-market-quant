# backups/

**Auto-generated daily DB + logs snapshots.** Written by `backups/backup.py::run_backup`,
called from the supervisor's daily housekeeping block
(`src/live/supervisor.py::_run_daily_snapshot_block`). Idempotent per day.

- Layout: `backups/<YYYY-MM-DD>/db/` (sqlite snapshot) + `backups/<YYYY-MM-DD>/logs/`.
- **Retention: 30 days** (`KEEP_DAYS` in `backup.py`); older dated dirs are pruned automatically.
- **Restore:** copy `backups/<date>/db/pmq.sqlite` back to `db/pmq.sqlite` while the
  bot is STOPPED (`pmq stop-all` first so the DB is unlocked).

This is an ON-MACHINE safety net only. It does NOT protect against disk loss —
the repo has no off-machine git remote (see ROADMAP §0). Keep `backups/` in
`.gitignore` (snapshots are runtime artifacts, not source).
