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
from sqlalchemy.sql.sqltypes import LargeBinary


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
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{source.stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3"
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(str(backup))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    shutil.copystat(source, backup)
    return backup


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
        metadata.reflect(bind=source_engine)
        tables = [metadata.tables[name] for name in sorted(metadata.tables)]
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

        target_inspector = inspect(target_engine)
        existing = set(target_inspector.get_table_names())
        if existing:
            raise SystemExit(
                "Target database is not empty; refusing to overwrite: "
                + ", ".join(sorted(existing))
            )

        if args.dry_run:
            report["result"] = "preflight_ok_no_target_writes"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        with target_engine.begin() as dst:
            # PostgreSQL DDL is transactional: schema creation and data copy
            # roll back together if any insert fails.
            metadata.create_all(bind=dst)
            for table in tables:
                rows = source_data[table.name]
                for offset in range(0, len(rows), args.batch_size):
                    dst.execute(table.insert(), rows[offset:offset + args.batch_size])

            # Preserve integer primary-key counters after explicit ID inserts.
            if target_engine.dialect.name == "postgresql":
                for table in tables:
                    pk = list(table.primary_key.columns)
                    if len(pk) == 1 and str(pk[0].type).upper().startswith("INTEGER"):
                        dst.execute(text(
                            "SELECT setval(pg_get_serial_sequence(:table_name, :column_name), "
                            "COALESCE((SELECT MAX(" + pk[0].name + ") FROM " +
                            target_engine.dialect.identifier_preparer.quote(table.name) +
                            "), 1), EXISTS(SELECT 1 FROM " +
                            target_engine.dialect.identifier_preparer.quote(table.name) + "))"
                        ), {"table_name": table.name, "column_name": pk[0].name})

        with target_engine.connect() as dst:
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

        report["result"] = "copied_and_verified_source_preserved"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        source_engine.dispose()
        target_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
