import sqlite3

from scripts.migrate_sqlite_to_postgres import checksum_rows, make_backup, normalize, sqlite_file_path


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
