import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from scripts.migrate_sqlite_to_postgres import checksum_rows, make_backup, normalize, sqlite_file_path


def test_checksum_rows_is_independent_of_database_return_order():
    first = [
        {"id": 2, "amount": Decimal("12.3400"), "created": datetime(2026, 12, 26, tzinfo=timezone.utc)},
        {"id": 1, "amount": Decimal("0.1000"), "created": date(2026, 12, 25)},
    ]
    second = list(reversed(first))
    assert checksum_rows(first) == checksum_rows(second)


def test_checksum_rows_preserves_real_value_differences():
    original = [{"id": 1, "payload": b"abc"}]
    changed = [{"id": 1, "payload": b"abd"}]
    assert checksum_rows(original) != checksum_rows(changed)
    assert normalize({"payload": b"abc"}) == {"payload": {"__bytes_hex__": "616263"}}


def test_online_backup_contains_source_data_and_does_not_modify_source(tmp_path):
    source = tmp_path / "noon.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    connection.executemany("INSERT INTO sample(value) VALUES (?)", [("one",), ("two",)])
    connection.commit()
    connection.close()

    backup = make_backup(source, tmp_path / "backups")

    source_connection = sqlite3.connect(source)
    backup_connection = sqlite3.connect(backup)
    try:
        source_rows = source_connection.execute("SELECT id, value FROM sample ORDER BY id").fetchall()
        backup_rows = backup_connection.execute("SELECT id, value FROM sample ORDER BY id").fetchall()
    finally:
        source_connection.close()
        backup_connection.close()

    assert backup_rows == source_rows == [(1, "one"), (2, "two")]
    assert backup != source


def test_sqlite_file_path_rejects_memory_databases():
    with pytest.raises(ValueError, match="file-backed"):
        sqlite_file_path("sqlite:///:memory:")


def test_online_backup_names_are_unique_and_each_copy_passes_integrity_check(tmp_path):
    source = tmp_path / "repeat.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO sample VALUES (1, 'preserved')")
    connection.commit()
    connection.close()

    first = make_backup(source, tmp_path / "backups")
    second = make_backup(source, tmp_path / "backups")
    assert first != second
    for backup in (first, second):
        connection = sqlite3.connect(backup)
        try:
            assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert connection.execute("SELECT value FROM sample").fetchone()[0] == "preserved"
        finally:
            connection.close()


def test_target_preflight_rejects_tables_and_views(tmp_path):
    from sqlalchemy import create_engine
    from scripts.migrate_sqlite_to_postgres import assert_empty_target

    target = create_engine(f"sqlite:///{tmp_path / 'target.sqlite3'}")
    try:
        assert_empty_target(target)
        with target.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE existing_data (id INTEGER PRIMARY KEY)")
        with pytest.raises(RuntimeError, match="not empty"):
            assert_empty_target(target)
        with target.begin() as connection:
            connection.exec_driver_sql("DROP TABLE existing_data")
            connection.exec_driver_sql("CREATE TABLE view_source (id INTEGER)")
            connection.exec_driver_sql("CREATE VIEW existing_view AS SELECT id FROM view_source")
        with pytest.raises(RuntimeError, match="existing_view"):
            assert_empty_target(target)
    finally:
        target.dispose()


def test_copy_and_checksum_verification_failure_rolls_back_schema_and_rows(tmp_path):
    from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, event, inspect
    from scripts.migrate_sqlite_to_postgres import copy_and_verify

    metadata = MetaData()
    table = Table("records", metadata,
        Column("id", Integer, primary_key=True),
        Column("value", String, nullable=False))
    target = create_engine(f"sqlite:///{tmp_path / 'rollback-target.sqlite3'}")
    # Python's sqlite3 legacy transaction mode does not begin on DDL by
    # default. Explicit BEGIN makes SQLite model PostgreSQL's transactional
    # DDL behavior for this rollback regression.
    event.listen(target, "begin", lambda connection: connection.exec_driver_sql("BEGIN"))
    expected_rows = [{"id": 1, "value": "original"}]
    report = {"tables": {"records": {
        "source_rows": 1, "source_sha256": checksum_rows(expected_rows)
    }}}
    try:
        with pytest.raises(RuntimeError, match="Verification failed"):
            copy_and_verify([table], {"records": [{"id": 1, "value": "corrupted"}]},
                            target, 100, report)
        assert inspect(target).get_table_names() == []
    finally:
        target.dispose()
