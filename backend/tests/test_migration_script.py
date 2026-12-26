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
