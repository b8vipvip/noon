import sqlite3
import os
import stat

import pytest
from sqlalchemy import MetaData, create_engine, event, select
from unittest.mock import MagicMock

from scripts.migrate_sqlite_to_postgres import (
    assert_empty_target, assert_source_foreign_keys_valid, assert_supported_source_objects,
    build_source_report, checksum_result, checksum_rows, copy_and_verify, inspect_postgresql_target,
    make_backup, normalize, normalize_reflected_types, sqlite_file_path, validate_write_authorization,
)


def test_postgres_target_write_requires_explicit_confirmation_and_change_reference():
    with pytest.raises(ValueError, match="--confirm-target-write"):
        validate_write_authorization(False, False, "CHG-2026-001")
    with pytest.raises(ValueError, match="--change-reference is required"):
        validate_write_authorization(False, True, None)
    with pytest.raises(ValueError, match="--change-reference is required"):
        validate_write_authorization(False, True, "   ")
    assert validate_write_authorization(True, False, None) is None
    assert validate_write_authorization(False, True, "  CHG-2026-001  ") == "CHG-2026-001"
    with pytest.raises(ValueError, match="200 printable characters"):
        validate_write_authorization(False, True, "x" * 201)
    with pytest.raises(ValueError, match="200 printable characters"):
        validate_write_authorization(False, True, "bad\nreference")


def test_checksum_is_stable_for_equivalent_rows():
    left = [{"id": 1, "name": "头巾", "price": "25.50"}]
    right = [{"price": "25.50", "name": "头巾", "id": 1}]
    assert checksum_rows(left) == checksum_rows(right)


def test_checksum_changes_when_data_changes():
    assert checksum_rows([{"id": 1}]) != checksum_rows([{"id": 2}])


def test_backup_preserves_source_and_contents(tmp_path):
    source = tmp_path / "source.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO sample VALUES (1, 'preserve-me')")
    connection.commit()
    connection.close()

    backup = make_backup(source, tmp_path / "backups")
    assert source.exists()
    assert backup.exists()
    copy = sqlite3.connect(backup)
    assert copy.execute("SELECT value FROM sample").fetchone()[0] == "preserve-me"
    copy.close()


def test_sqlite_file_path_rejects_memory_database():
    import pytest
    with pytest.raises(ValueError):
        sqlite_file_path("sqlite:///:memory:")


def test_normalize_datetime_and_bytes():
    from datetime import datetime, timezone
    assert normalize(b"ab") == {"__bytes_hex__": "6162"}
    assert normalize(datetime(2026, 1, 1, tzinfo=timezone.utc)).startswith("2026-01-01")



def test_copy_and_verify_inserts_parent_tables_before_alphabetically_earlier_children(tmp_path):
    source = tmp_path / "source-with-fk.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("CREATE TABLE z_parent (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute(
        "CREATE TABLE a_child (id INTEGER PRIMARY KEY, parent_id INTEGER NOT NULL "
        "REFERENCES z_parent(id), value TEXT NOT NULL)"
    )
    connection.execute("INSERT INTO z_parent VALUES (1, 'parent')")
    connection.execute("INSERT INTO a_child VALUES (1, 1, 'child')")
    connection.commit()
    connection.close()

    source_engine = create_engine(f"sqlite:///{source}")
    metadata = MetaData()
    metadata.reflect(bind=source_engine)
    normalize_reflected_types(metadata)
    # The child sorts first lexically; migration must use FK dependency order.
    tables = list(metadata.sorted_tables)
    assert [table.name for table in tables] == ["z_parent", "a_child"]

    report = {"tables": build_source_report(tables, source_engine, batch_size=1)}

    target_engine = create_engine("sqlite:///:memory:")

    @event.listens_for(target_engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    assert_empty_target(target_engine)
    copy_and_verify(tables, source_engine, target_engine, batch_size=1, report=report)

    assert all(item["verified"] for item in report["tables"].values())
    with target_engine.connect() as connection:
        assert connection.execute(select(metadata.tables["a_child"].c.value)).scalar_one() == "child"

    source_engine.dispose()
    target_engine.dispose()


def test_empty_target_guard_rejects_existing_views_and_tables():
    target_engine = create_engine("sqlite:///:memory:")
    with target_engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE existing_table (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("CREATE VIEW existing_view AS SELECT id FROM existing_table")

    with pytest.raises(RuntimeError, match="Target database is not empty"):
        assert_empty_target(target_engine)

    target_engine.dispose()



def test_source_guard_rejects_views_and_triggers_that_would_not_be_migrated(tmp_path):
    source = tmp_path / "source-with-unsupported-objects.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("CREATE VIEW sample_view AS SELECT id, value FROM sample")
    connection.execute(
        "CREATE TRIGGER sample_trigger AFTER INSERT ON sample "
        "BEGIN UPDATE sample SET value = NEW.value WHERE id = NEW.id; END"
    )
    connection.commit()
    connection.close()

    source_engine = create_engine(f"sqlite:///{source}")
    with pytest.raises(RuntimeError, match="views/triggers not migrated") as error:
        assert_supported_source_objects(source_engine)
    assert "view:sample_view" in str(error.value)
    assert "trigger:sample_trigger" in str(error.value)
    source_engine.dispose()



def test_source_foreign_key_guard_rejects_orphaned_rows(tmp_path):
    source = tmp_path / "source-with-orphan.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    connection.execute(
        "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))"
    )
    # SQLite permits this when foreign_keys is off; PostgreSQL will not.
    connection.execute("INSERT INTO child VALUES (1, 999)")
    connection.commit()
    connection.close()

    source_engine = create_engine(f"sqlite:///{source}")
    with pytest.raises(RuntimeError, match="foreign-key violations"):
        assert_source_foreign_keys_valid(source_engine)
    source_engine.dispose()


def test_streamed_checksum_requires_primary_key(tmp_path):
    source = tmp_path / "source-without-pk.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE no_primary_key (value TEXT)")
    connection.execute("INSERT INTO no_primary_key VALUES ('row')")
    connection.commit()
    connection.close()

    source_engine = create_engine(f"sqlite:///{source}")
    metadata = MetaData()
    metadata.reflect(bind=source_engine)
    table = metadata.tables["no_primary_key"]
    with pytest.raises(RuntimeError, match="no primary key"):
        build_source_report([table], source_engine, batch_size=1)
    source_engine.dispose()



def test_audit_manifest_is_private_create_only_and_never_overwritten(tmp_path):
    import json
    import stat
    from scripts.migrate_sqlite_to_postgres import validate_report_path, write_report

    path = validate_report_path(tmp_path / "nested" / "audit.json")
    write_report(path, {"result": "preflight_ok_no_target_writes", "market": "KSA"})
    assert json.loads(path.read_text(encoding="utf-8"))["market"] == "KSA"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    original = path.read_bytes()
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        validate_report_path(path)
    with pytest.raises(FileExistsError):
        write_report(path, {"result": "different"})
    assert path.read_bytes() == original


def test_backup_sha256_is_streamed_and_matches_file_contents(tmp_path):
    import hashlib
    from scripts.migrate_sqlite_to_postgres import sha256_file

    path = tmp_path / "backup.sqlite3"
    payload = b"noon-migration-backup" * 8192
    path.write_bytes(payload)
    assert sha256_file(path, batch_size=97) == hashlib.sha256(payload).hexdigest()


def _mock_postgresql_target(encoding="UTF8", objects=None):
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    connection = MagicMock()
    engine.connect.return_value.__enter__.return_value = connection
    details = {
        "database_name": "noon_migration_test",
        "role_name": "migration_operator",
        "schema_name": "public",
        "server_version": "16.4",
        "server_version_num": "160004",
        "server_encoding": encoding,
        "timezone": "UTC",
        "transaction_isolation": "read committed",
        "transaction_read_only": "off",
        "schema_create_allowed": True,
    }
    first = MagicMock()
    first.mappings.return_value.one.return_value = details
    second = MagicMock()
    second.mappings.return_value.all.return_value = objects or []
    connection.execute.side_effect = [first, second]
    return engine


def test_postgresql_target_preflight_reports_safe_environment_facts():
    target = inspect_postgresql_target(_mock_postgresql_target())
    assert target["database_name"] == "noon_migration_test"
    assert target["schema_name"] == "public"
    assert target["server_encoding"] == "UTF8"
    assert target["server_version_num"] == "160004"
    assert target["timezone"] == "UTC"
    assert target["schema_create_allowed"] == "True"
    assert target["transaction_read_only"] == "off"


def test_postgresql_target_preflight_rejects_non_utf8_encoding():
    with pytest.raises(RuntimeError, match="must use UTF8"):
        inspect_postgresql_target(_mock_postgresql_target(encoding="LATIN1"))


def test_postgresql_target_preflight_rejects_objects_outside_default_schema():
    objects = [{"schema_name": "staging", "object_name": "existing_orders",
                "object_kind": "r"}]
    with pytest.raises(RuntimeError, match="objects in a user schema"):
        inspect_postgresql_target(_mock_postgresql_target(objects=objects))


def test_postgresql_target_preflight_rejects_missing_search_path_schema():
    target = _mock_postgresql_target()
    connection = target.connect.return_value.__enter__.return_value
    first = MagicMock()
    first.mappings.return_value.one.return_value = {
        "database_name": "noon_migration_test", "role_name": "migration_operator",
        "schema_name": None, "server_version": "16.4", "server_version_num": "160004",
        "server_encoding": "UTF8", "timezone": "UTC",
        "transaction_isolation": "read committed",
    }
    connection.execute.side_effect = [first, MagicMock()]
    with pytest.raises(RuntimeError, match="no active schema"):
        inspect_postgresql_target(target)


def test_backup_permissions_are_private_even_when_source_is_world_readable(tmp_path):
    source = tmp_path / "source-permissive.sqlite3"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO sample VALUES (1, 'supplier-private-data')")
    connection.commit()
    connection.close()
    os.chmod(source, 0o644)

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o777)
    os.chmod(backup_dir, 0o777)
    backup = make_backup(source, backup_dir)

    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(source.stat().st_mode) == 0o644
    connection = sqlite3.connect(backup)
    assert connection.execute("SELECT value FROM sample").fetchone()[0] == "supplier-private-data"
    connection.close()


def test_postgresql_target_preflight_rejects_read_only_session():
    target = _mock_postgresql_target()
    connection = target.connect.return_value.__enter__.return_value
    first = MagicMock()
    details = {
        "database_name": "noon_migration_test", "role_name": "migration_operator",
        "schema_name": "public", "server_version": "16.4", "server_version_num": "160004",
        "server_encoding": "UTF8", "timezone": "UTC",
        "transaction_isolation": "read committed", "transaction_read_only": "on",
        "schema_create_allowed": True,
    }
    first.mappings.return_value.one.return_value = details
    connection.execute.side_effect = [first, MagicMock()]
    with pytest.raises(RuntimeError, match="session is read-only"):
        inspect_postgresql_target(target)


def test_postgresql_target_preflight_rejects_role_without_schema_create_privilege():
    target = _mock_postgresql_target()
    connection = target.connect.return_value.__enter__.return_value
    first = MagicMock()
    details = {
        "database_name": "noon_migration_test", "role_name": "migration_reader",
        "schema_name": "public", "server_version": "16.4", "server_version_num": "160004",
        "server_encoding": "UTF8", "timezone": "UTC",
        "transaction_isolation": "read committed", "transaction_read_only": "off",
        "schema_create_allowed": False,
    }
    first.mappings.return_value.one.return_value = details
    connection.execute.side_effect = [first, MagicMock()]
    with pytest.raises(RuntimeError, match="lacks CREATE privilege"):
        inspect_postgresql_target(target)
