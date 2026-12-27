#!/usr/bin/env python3
"""One-way, non-destructive SQLite -> PostgreSQL migration helper.

The source SQLite file is never modified or deleted. Target must be empty.
The application DATABASE_URL is not changed by this script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from datetime import date, datetime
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


def sqlite_file_path(url: str) -> Path:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite" or parsed.database in (None, "", ":memory:"):
        raise ValueError("SOURCE_DATABASE_URL must point to a file-backed SQLite database")
    return Path(parsed.database).expanduser().resolve()


def make_backup(source: Path, backup_dir: Path) -> Path:
    """Create a collision-safe online backup and verify SQLite integrity."""
    backup_dir.mkdir(parents=True, exist_ok=True)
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
    shutil.copystat(source, backup)
    return backup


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

def copy_and_verify(tables, source_data, target_engine, batch_size, report) -> None:
    """Create schema, copy rows and verify checksums in one target transaction."""
    with target_engine.begin() as dst:
        metadata = tables[0].metadata if tables else MetaData()
        metadata.create_all(bind=dst)
        for table in tables:
            rows = source_data[table.name]
            for offset in range(0, len(rows), batch_size):
                dst.execute(table.insert(), rows[offset:offset + batch_size])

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

        # Verification occurs before COMMIT. Any mismatch raises and rolls back
        # both PostgreSQL DDL and inserted rows, leaving the target retryable.
        for table in tables:
            rows = [dict(row) for row in dst.execute(select(table)).mappings().all()]
            expected = report["tables"][table.name]
            actual_hash = checksum_rows(rows)
            expected["target_rows"] = len(rows)
            expected["target_sha256"] = actual_hash
            expected["verified"] = (
                len(rows) == expected["source_rows"]
                and actual_hash == expected["source_sha256"]
            )
            if not expected["verified"]:
                raise RuntimeError(f"Verification failed for table {table.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="SQLite SQLAlchemy URL")
    parser.add_argument("--target", required=True, help="PostgreSQL SQLAlchemy URL")
    parser.add_argument("--backup-dir", default="./backups")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.target.startswith(("postgresql://", "postgresql+psycopg://")):
        raise SystemExit("Target must be PostgreSQL")
    if args.batch_size < 1 or args.batch_size > 5000:
        raise SystemExit("batch-size must be between 1 and 5000")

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
        assert_supported_source_objects(source_engine)
        metadata.reflect(bind=source_engine)
        normalize_reflected_types(metadata)
        # Respect foreign-key dependencies when inserting into PostgreSQL.
        # Lexical table-name order can put child rows before their parents.
        tables = list(metadata.sorted_tables)
        source_data: dict[str, list[dict[str, Any]]] = {}
        report: dict[str, Any] = {
            "source": "sqlite",
            "target": "postgresql",
            "backup": str(backup),
            "dry_run": args.dry_run,
            "tables": {},
        }

        with source_engine.connect() as src:
            for table in tables:
                rows = [dict(row) for row in src.execute(select(table)).mappings().all()]
                source_data[table.name] = rows
                report["tables"][table.name] = {
                    "source_rows": len(rows),
                    "source_sha256": checksum_rows(rows),
                }

        try:
            assert_empty_target(target_engine)
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc

        if args.dry_run:
            report["result"] = "preflight_ok_no_target_writes"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        copy_and_verify(tables, source_data, target_engine, args.batch_size, report)
        report["result"] = "copied_and_verified_source_preserved"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        source_engine.dispose()
        target_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
