# SQLite → PostgreSQL migration

This tool is deliberately non-destructive. It never deletes or edits the SQLite source and never changes the application's `DATABASE_URL`.

## Safety contract
- Requires a file-backed SQLite source and PostgreSQL target.
- Creates a SQLite online backup before reading source data.
- Refuses any target that already contains tables.
- Refuses SQLite sources containing views or triggers because this tool only migrates reflected tables and must not silently omit schema objects.
- Rejects SQLite foreign-key violations and tables without primary keys before target writes.
- Streams source and target table scans in bounded batches (1–5000 rows); memory use no longer scales with total row count.
- Reads from the completed SQLite online backup as a stable snapshot, not from the live database after backup creation.
- Verifies every copied table using row counts and deterministic SHA-256 checksums over primary-key-ordered rows.
- Preserves integer primary-key sequence counters.
- Does not switch the live API or stop services.
- A non-dry-run copy is blocked unless the operator supplies both `--confirm-target-write` and a non-empty `--change-reference`; the reference is recorded in the JSON migration report. `--dry-run` never requires write confirmation and never writes to PostgreSQL.
- A successful copy is not a cutover: stop API and Worker writes for the maintenance window, take a final backup, migrate to a fresh empty target, verify every table, then switch DATABASE_URL and restart. Keep SQLite and its backups unchanged until post-cutover checks pass.
- If verification fails, keep the API on SQLite and investigate; the source and backup remain available.

## Usage
Run on the server using the existing Python virtual environment:

```bash
cd /opt/noon-ops
# First run a non-writing preflight and inspect the JSON report.
sudo -u root .venv/bin/python backend/scripts/migrate_sqlite_to_postgres.py \
  --source 'sqlite:////var/lib/noon-ops/noon_ops.db' \
  --target 'postgresql+psycopg://noon_ops:REDACTED@127.0.0.1:5432/noon_ops' \
  --backup-dir /var/backups/noon-ops --dry-run

# Only after the maintenance window is approved and the target is confirmed empty:
sudo -u root .venv/bin/python backend/scripts/migrate_sqlite_to_postgres.py \
  --source 'sqlite:////var/lib/noon-ops/noon_ops.db' \
  --target 'postgresql+psycopg://noon_ops:REDACTED@127.0.0.1:5432/noon_ops' \
  --backup-dir /var/backups/noon-ops \
  --confirm-target-write --change-reference 'CHG-2026-0001'
```

Use `--dry-run` first. Supply credentials through a protected environment or secret manager in production; do not place real passwords in shell history. A successful copy still requires a separate maintenance-window cutover: stop API/worker writes, rerun migration to a fresh empty target or take a final delta strategy, compare the report, update `DATABASE_URL`, restart services, verify health and representative records, and retain SQLite for rollback. This script alone does not implement live dual-write or delta replication.
