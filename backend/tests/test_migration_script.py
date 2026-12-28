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

    source_path = tmp_path / "rollback-source.sqlite3"
    source_connection = sqlite3.connect(source_path)
    source_connection.execute(
        "CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
    )
    source_connection.execute("INSERT INTO records VALUES (1, 'original')")
    source_connection.commit()
    source_connection.close()
    source = create_engine(f"sqlite:///{source_path}")
    metadata = MetaData()
    metadata.reflect(bind=source)
    table = metadata.tables["records"]
    target = create_engine(f"sqlite:///{tmp_path / 'rollback-target.sqlite3'}")
    # Python's sqlite3 legacy transaction mode does not begin on DDL by
    # default. Explicit BEGIN makes SQLite model PostgreSQL's transactional
    # DDL behavior for this rollback regression.
    event.listen(target, "begin", lambda connection: connection.exec_driver_sql("BEGIN"))
    report = {"tables": {"records": {
        "source_rows": 1, "source_sha256": checksum_rows([{"id": 1, "value": "expected"}])
    }}}
    try:
        with pytest.raises(RuntimeError, match="Verification failed"):
            copy_and_verify([table], source, target, 100, report)
        assert inspect(target).get_table_names() == []
    finally:
        source.dispose()
        target.dispose()

@pytest.fixture
def postgres_target_url():
    import os
    import uuid
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    base_url = os.getenv("TEST_POSTGRES_URL")
    if not base_url:
        pytest.skip("TEST_POSTGRES_URL is not configured")
    schema = "migration_ci_" + uuid.uuid4().hex[:16]
    admin = create_engine(base_url, pool_pre_ping=True)
    with admin.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    scoped_url = make_url(base_url).update_query_dict({"options": f"-csearch_path={schema}"})
    try:
        yield scoped_url.render_as_string(hide_password=False)
    finally:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()


def test_full_sqlite_to_postgres_migration_preserves_rows_and_advances_sequence(
    tmp_path, monkeypatch, capsys, postgres_target_url
):
    import json
    import sys

    source = tmp_path / "source.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute(
        "CREATE TABLE sample (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL, payload BLOB, created_at DATETIME NOT NULL)"
    )
    connection.executemany(
        "INSERT INTO sample(value, payload, created_at) VALUES (?, ?, ?)",
        [("one", b"first", "2026-12-25 10:00:00"), ("two", b"second", "2026-12-26 10:00:00")],
    )
    connection.commit()
    connection.close()

    monkeypatch.setattr(sys, "argv", [
        "migrate_sqlite_to_postgres", "--source", f"sqlite:///{source}",
        "--target", postgres_target_url, "--backup-dir", str(tmp_path / "backups"),
        "--confirm-target-write", "--change-reference", "TEST-MIGRATION-001",
    ])
    from scripts.migrate_sqlite_to_postgres import main
    assert main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["result"] == "copied_and_verified_source_preserved"
    assert report["change_reference"] == "TEST-MIGRATION-001"
    assert report["tables"]["sample"]["verified"] is True
    assert report["tables"]["sample"]["source_rows"] == 2

    from sqlalchemy import create_engine, text
    target = create_engine(postgres_target_url, pool_pre_ping=True)
    try:
        with target.begin() as connection:
            rows = connection.execute(text("SELECT id, value, payload, created_at FROM sample ORDER BY id")).all()
            assert [(row.id, row.value, bytes(row.payload), row.created_at.isoformat()) for row in rows] == [
                (1, "one", b"first", "2026-12-25T10:00:00"),
                (2, "two", b"second", "2026-12-26T10:00:00"),
            ]
            next_id = connection.execute(
                text("INSERT INTO sample(value, payload, created_at) VALUES ('three', :payload, '2026-12-27 10:00:00') RETURNING id"),
                {"payload": b"third"},
            ).scalar_one()
            assert next_id == 3
    finally:
        target.dispose()

    source_connection = sqlite3.connect(source)
    try:
        assert source_connection.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 2
    finally:
        source_connection.close()


def test_postgres_transaction_rolls_back_schema_and_rows_on_checksum_mismatch(
    tmp_path, postgres_target_url
):
    from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, inspect
    from scripts.migrate_sqlite_to_postgres import checksum_rows, copy_and_verify

    source_path = tmp_path / "postgres-rollback-source.sqlite3"
    source_connection = sqlite3.connect(source_path)
    source_connection.execute(
        "CREATE TABLE rollback_records (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
    )
    source_connection.execute("INSERT INTO rollback_records VALUES (1, 'actual')")
    source_connection.commit()
    source_connection.close()
    source = create_engine(f"sqlite:///{source_path}")
    metadata = MetaData()
    metadata.reflect(bind=source)
    table = metadata.tables["rollback_records"]
    target = create_engine(postgres_target_url, pool_pre_ping=True)
    report = {"tables": {"rollback_records": {
        "source_rows": 1, "source_sha256": checksum_rows([{"id": 1, "value": "expected"}])
    }}}
    try:
        with pytest.raises(RuntimeError, match="Verification failed"):
            copy_and_verify([table], source, target, 100, report)
        assert "rollback_records" not in inspect(target).get_table_names()
    finally:
        source.dispose()
        target.dispose()

def test_sqlite_reflected_blob_and_datetime_types_are_portable_to_postgres(tmp_path):
    from sqlalchemy import DateTime, LargeBinary, MetaData, create_engine
    from sqlalchemy.schema import CreateTable
    from scripts.migrate_sqlite_to_postgres import normalize_reflected_types

    source = tmp_path / "types.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE typed_values (id INTEGER PRIMARY KEY, payload BLOB, created_at DATETIME)")
    connection.close()
    engine = create_engine(f"sqlite:///{source}")
    metadata = MetaData()
    try:
        metadata.reflect(bind=engine)
        normalize_reflected_types(metadata)
        columns = metadata.tables["typed_values"].c
        assert isinstance(columns.payload.type, LargeBinary)
        assert isinstance(columns.created_at.type, DateTime)
        from sqlalchemy.dialects import postgresql
        ddl = str(CreateTable(metadata.tables["typed_values"]).compile(dialect=postgresql.dialect())).upper()
        assert "BYTEA" in ddl
        assert " BLOB" not in ddl
        assert "TIMESTAMP" in ddl
        assert "DATETIME" not in ddl
    finally:
        engine.dispose()

def test_postgres_target_preflight_rejects_standalone_sequences(postgres_target_url):
    from sqlalchemy import create_engine
    from scripts.migrate_sqlite_to_postgres import assert_empty_target

    target = create_engine(postgres_target_url, pool_pre_ping=True)
    try:
        with target.begin() as connection:
            connection.exec_driver_sql("CREATE SEQUENCE migration_preflight_guard_sequence")
        with pytest.raises(RuntimeError, match="migration_preflight_guard_sequence"):
            assert_empty_target(target)
    finally:
        with target.begin() as connection:
            connection.exec_driver_sql("DROP SEQUENCE IF EXISTS migration_preflight_guard_sequence")
        target.dispose()
