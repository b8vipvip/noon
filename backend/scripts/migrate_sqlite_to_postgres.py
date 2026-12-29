#!/usr/bin/env python3
"""One-way, non-destructive SQLite -> PostgreSQL migration helper.

The source SQLite file is never modified or deleted. Target must be empty.
The application DATABASE_URL is not changed by this script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import MetaData, create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.sql.sqltypes import DateTime, LargeBinary


def normalize(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {"__bytes_hex__": value.hex()}
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def checksum_rows(rows: list[dict[str, Any]]) -> str:
    """Hash canonical row values independent of database return order."""
    encoded_rows = [
        json.dumps(normalize(row), ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
        for row in rows
    ]
    digest = hashlib.sha256()
    for encoded in sorted(encoded_rows):
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def ordered_table_select(table):
    """Return a deterministic, streamable table scan; fail closed without a primary key."""
    primary_key = list(table.primary_key.columns)
    if not primary_key:
        raise RuntimeError(f"Table {table.name} has no primary key; cannot verify a stable streamed copy")
    return select(table).order_by(*primary_key)


def checksum_result(result, batch_size: int) -> tuple[int, str]:
    """Hash rows incrementally in primary-key order without retaining the table in memory."""
    digest = hashlib.sha256()
    count = 0
    mappings = result.mappings()
    while True:
        batch = mappings.fetchmany(batch_size)
        if not batch:
            break
        for row in batch:
            encoded = json.dumps(
                normalize(dict(row)), ensure_ascii=False, sort_keys=True,
                separators=(",", ":")
            ).encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
            count += 1
    return count, digest.hexdigest()


def build_source_report(tables, source_engine, batch_size: int) -> dict[str, dict[str, Any]]:
    report = {}
    with source_engine.connect() as source:
        for table in tables:
            count, digest = checksum_result(
                source.execute(ordered_table_select(table)), batch_size
            )
            report[table.name] = {"source_rows": count, "source_sha256": digest}
    return report


def sqlite_file_path(url: str) -> Path:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite" or parsed.database in (None, "", ":memory:"):
        raise ValueError("SOURCE_DATABASE_URL must point to a file-backed SQLite database")
    return Path(parsed.database).expanduser().resolve()


def sha256_file(path: Path, batch_size: int = 1024 * 1024) -> str:
    """Hash a file incrementally without loading the backup into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(batch_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def validate_report_path(path: Path) -> Path:
    """Reserve a new report destination without allowing accidental overwrite."""
    resolved = path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if resolved.exists():
        raise FileExistsError(f"Report file already exists; refusing to overwrite: {resolved}")
    probe = resolved.parent / (resolved.name + ".write-test")
    descriptor = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    probe.unlink()
    return resolved


def write_report(path: Path, report: dict[str, Any]) -> None:
    """Create an owner-readable audit manifest once; never replace an existing report."""
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise


def make_backup(source: Path, backup_dir: Path) -> Path:
    """Create a collision-safe online backup and verify SQLite integrity."""
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Database backups contain credentials, supplier data, and operational
    # records. Tighten even pre-existing backup directories before writing.
    os.chmod(backup_dir, 0o700)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = backup_dir / f"{source.stem}-{stamp}.sqlite3"
    # Exclusive creation prevents same-second/concurrent runs from silently
    # replacing a previous recovery point.
    with backup.open("xb"):
        pass
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(str(backup))
    try:
        src.backup(dst)
        integrity = dst.execute("PRAGMA quick_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise RuntimeError(f"SQLite backup integrity check failed: {integrity!r}")
    except Exception:
        dst.close()
        src.close()
        backup.unlink(missing_ok=True)
        raise
    else:
        dst.close()
        src.close()
    # copystat preserves timestamps but also copies the source mode. Do not
    # inherit a permissive SQLite mode onto a portable backup artifact.
    shutil.copystat(source, backup)
    os.chmod(backup, 0o600)
    return backup


def assert_source_foreign_keys_valid(source_engine) -> None:
    """Reject orphaned rows before creating any PostgreSQL objects."""
    with source_engine.connect() as connection:
        violations = connection.execute(text("PRAGMA foreign_key_check")).fetchmany(10)
    if violations:
        details = "; ".join(
            f"table={row[0]}, rowid={row[1]}, parent={row[2]}, fk={row[3]}"
            for row in violations
        )
        raise RuntimeError("SQLite source has foreign-key violations: " + details)


def assert_supported_source_objects(source_engine) -> None:
    """Fail closed when SQLite objects outside reflected tables would be omitted."""
    with source_engine.connect() as connection:
        unsupported = connection.execute(text(
            "SELECT type, name FROM sqlite_master "
            "WHERE type IN ('view', 'trigger') AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type, name"
        )).all()
    if unsupported:
        labels = ", ".join(f"{kind}:{name}" for kind, name in unsupported)
        raise RuntimeError(
            "Source contains SQLite views/triggers not migrated by this tool: " + labels
        )


def inspect_postgresql_target(target_engine) -> dict[str, Any]:
    """Capture safe PostgreSQL target facts and reject objects in every user schema."""
    if target_engine.dialect.name != "postgresql":
        raise RuntimeError("Target environment inspection requires PostgreSQL")
    with target_engine.connect() as connection:
        details = dict(connection.execute(text("""
            SELECT current_database() AS database_name,
                   current_user AS role_name,
                   current_schema() AS schema_name,
                   current_setting('server_version') AS server_version,
                   current_setting('server_version_num') AS server_version_num,
                   current_setting('server_encoding') AS server_encoding,
                   current_setting('TimeZone') AS timezone,
                   current_setting('transaction_isolation') AS transaction_isolation,
                   current_setting('transaction_read_only') AS transaction_read_only,
                   has_schema_privilege(current_user, current_schema(), 'CREATE') AS schema_create_allowed
        """)).mappings().one())
        objects = connection.execute(text("""
            SELECT n.nspname AS schema_name, c.relname AS object_name,
                   c.relkind AS object_kind
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND n.nspname NOT LIKE 'pg_toast%'
              AND n.nspname NOT LIKE 'pg_temp_%'
              AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
            ORDER BY n.nspname, c.relname
            LIMIT 20
        """)).mappings().all()
    if str(details.get("server_encoding", "")).upper() != "UTF8":
        raise RuntimeError(
            "PostgreSQL target must use UTF8 encoding for multilingual Noon product data"
        )
    if not details.get("schema_name"):
        raise RuntimeError("PostgreSQL target has no active schema in search_path")
    if str(details.get("transaction_read_only", "")).lower() == "on":
        raise RuntimeError("PostgreSQL target session is read-only; migration writes are disabled")
    if not details.get("schema_create_allowed"):
        raise RuntimeError(
            "PostgreSQL migration role lacks CREATE privilege on the active target schema"
        )
    if objects:
        labels = ", ".join(
            f"{row['schema_name']}.{row['object_name']} (kind={row['object_kind']})"
            for row in objects
        )
        raise RuntimeError(
            "PostgreSQL target contains objects in a user schema; refusing migration: "
            + labels
        )
    # Only non-secret server/database facts are written to the audit manifest.
    return {key: str(value) if value is not None else None
            for key, value in details.items()}


def assert_empty_target(target_engine) -> None:
    """Refuse targets containing tables or views; never merge into unknown state."""
    inspector = inspect(target_engine)
    existing = set(inspector.get_table_names()) | set(inspector.get_view_names())
    get_materialized = getattr(inspector, "get_materialized_view_names", None)
    if callable(get_materialized):
        try:
            existing.update(get_materialized())
        except NotImplementedError:
            # Some SQLAlchemy dialects expose the inspector method but do not
            # implement materialized views (for example SQLite).
            pass
    get_sequences = getattr(inspector, "get_sequence_names", None)
    if callable(get_sequences):
        try:
            existing.update(get_sequences())
        except NotImplementedError:
            # Sequence inspection is not implemented by every dialect.
            pass
    if existing:
        raise RuntimeError(
            "Target database is not empty; refusing to overwrite: "
            + ", ".join(sorted(existing))
        )


def normalize_reflected_types(metadata: MetaData) -> None:
    """Replace SQLite-only reflected types with portable SQLAlchemy types."""
    for table in metadata.tables.values():
        for column in table.columns:
            module = column.type.__class__.__module__
            if isinstance(column.type, LargeBinary):
                column.type = LargeBinary()
            elif isinstance(column.type, DateTime):
                column.type = DateTime(timezone=bool(getattr(column.type, "timezone", False)))
            elif module.startswith("sqlalchemy.dialects.sqlite"):
                column.type = column.type.as_generic()

def copy_and_verify(tables, source_engine, target_engine, batch_size, report) -> None:
    """Stream rows in bounded batches; verify counts and hashes before target commit."""
    with target_engine.begin() as dst:
        metadata = tables[0].metadata if tables else MetaData()
        metadata.create_all(bind=dst)
        with source_engine.connect() as src:
            for table in tables:
                source_rows = src.execute(ordered_table_select(table)).mappings()
                while True:
                    batch = source_rows.fetchmany(batch_size)
                    if not batch:
                        break
                    dst.execute(table.insert(), [dict(row) for row in batch])

        # Preserve integer primary-key counters after explicit ID inserts.
        if target_engine.dialect.name == "postgresql":
            preparer = target_engine.dialect.identifier_preparer
            for table in tables:
                pk = list(table.primary_key.columns)
                if len(pk) == 1 and str(pk[0].type).upper().startswith("INTEGER"):
                    table_name = preparer.quote(table.name)
                    column_name = preparer.quote(pk[0].name)
                    dst.execute(text(
                        "SELECT setval(pg_get_serial_sequence(:table_name, :column_name), "
                        "COALESCE((SELECT MAX(" + column_name + ") FROM " + table_name +
                        "), 1), EXISTS(SELECT 1 FROM " + table_name + "))"
                    ), {"table_name": table.name, "column_name": pk[0].name})

        # Verification occurs before COMMIT. Any mismatch rolls back the
        # PostgreSQL schema and inserted rows, leaving the target retryable.
        for table in tables:
            target_rows, actual_hash = checksum_result(
                dst.execute(ordered_table_select(table)), batch_size
            )
            expected = report["tables"][table.name]
            expected["target_rows"] = target_rows
            expected["target_sha256"] = actual_hash
            expected["verified"] = (
                target_rows == expected["source_rows"]
                and actual_hash == expected["source_sha256"]
            )
            if not expected["verified"]:
                raise RuntimeError(f"Verification failed for table {table.name}")


def validate_write_authorization(
    dry_run: bool, confirm_target_write: bool, change_reference: str | None
) -> str | None:
    """Require an explicit operator acknowledgement and traceable change reference for target writes."""
    if dry_run:
        return None
    if not confirm_target_write:
        raise ValueError(
            "Refusing PostgreSQL writes: pass --confirm-target-write after the maintenance window is approved"
        )
    reference = (change_reference or "").strip()
    if not reference:
        raise ValueError(
            "Refusing PostgreSQL writes: --change-reference is required for an auditable cutover"
        )
    if len(reference) > 200 or any(ord(char) < 32 for char in reference):
        raise ValueError("--change-reference must be at most 200 printable characters")
    return reference


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="SQLite SQLAlchemy URL")
    parser.add_argument("--target", required=True, help="PostgreSQL SQLAlchemy URL")
    parser.add_argument("--backup-dir", default="./backups")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--report-file", help="Write a private, create-only JSON audit manifest (never overwrites an existing file)")
    parser.add_argument("--dry-run", action="store_true", help="Create and verify a backup/report without writing to PostgreSQL")
    parser.add_argument("--confirm-target-write", action="store_true",
                        help="Explicitly authorize writes to the empty PostgreSQL target")
    parser.add_argument("--change-reference", help="Required change/ticket reference for target writes")
    args = parser.parse_args()

    if not args.target.startswith(("postgresql://", "postgresql+psycopg://")):
        raise SystemExit("Target must be PostgreSQL")
    if args.batch_size < 1 or args.batch_size > 5000:
        raise SystemExit("batch-size must be between 1 and 5000")

    try:
        change_reference = validate_write_authorization(
            args.dry_run, args.confirm_target_write, args.change_reference
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    report_path = validate_report_path(Path(args.report_file)) if args.report_file else None

    source_path = sqlite_file_path(args.source)
    if not source_path.is_file():
        raise SystemExit(f"SQLite source file not found: {source_path}")

    backup = make_backup(source_path, Path(args.backup_dir))
    # Read from the completed online backup, not the live SQLite file. This
    # makes every table part of one stable snapshot even if the application
    # resumes writes after the backup has finished.
    source_engine = create_engine(f"sqlite:///{backup}", pool_pre_ping=True)
    target_engine = create_engine(args.target, pool_pre_ping=True)
    metadata = MetaData()
    try:
        assert_source_foreign_keys_valid(source_engine)
        assert_supported_source_objects(source_engine)
        metadata.reflect(bind=source_engine)
        normalize_reflected_types(metadata)
        # Respect foreign-key dependencies when inserting into PostgreSQL.
        # Lexical table-name order can put child rows before their parents.
        tables = list(metadata.sorted_tables)
        report: dict[str, Any] = {
            "source": "sqlite",
            "target": "postgresql",
            "backup": str(backup),
            "backup_bytes": backup.stat().st_size,
            "backup_sha256": sha256_file(backup),
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "dry_run": args.dry_run,
            "change_reference": change_reference,
            "tables": build_source_report(tables, source_engine, args.batch_size),
        }

        try:
            target_environment = inspect_postgresql_target(target_engine)
            assert_empty_target(target_engine)
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc
        report["target_environment"] = target_environment

        if args.dry_run:
            report["result"] = "preflight_ok_no_target_writes"
            if report_path is not None:
                write_report(report_path, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        copy_and_verify(tables, source_engine, target_engine, args.batch_size, report)
        report["result"] = "copied_and_verified_source_preserved"
        if report_path is not None:
            write_report(report_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        source_engine.dispose()
        target_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
