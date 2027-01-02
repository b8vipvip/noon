import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

from app.main import (ensure_supplier_qualification_columns, ensure_supplier_rfq_quote_columns, ensure_task_claimed_at_column,
                      ensure_task_claim_token_index)


def test_sqlite_additive_claimed_at_migration_uses_datetime(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.sqlite3'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY)")
        ensure_task_claimed_at_column(connection)
        column = next(
            item for item in inspect(connection).get_columns("tasks")
            if item["name"] == "claimed_at"
        )
        assert str(column["type"]).upper() == "DATETIME"
        # Re-running the additive migration is safe.
        ensure_task_claimed_at_column(connection)
    engine.dispose()


def test_postgres_additive_claimed_at_migration_uses_timestamptz():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is required for PostgreSQL migration test")
    schema = "claimed_at_migration_" + uuid4().hex
    admin = create_engine(url)
    try:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
        engine = create_engine(scoped_url)
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY)")
                ensure_task_claimed_at_column(connection)
                column = next(
                    item for item in inspect(connection).get_columns("tasks")
                    if item["name"] == "claimed_at"
                )
                assert column["type"].timezone is True
                ensure_task_claimed_at_column(connection)
        finally:
            engine.dispose()
    finally:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()


def test_sqlite_additive_claim_token_index_is_created_idempotently(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-claim-token.sqlite3'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, claim_token VARCHAR(32))")
        ensure_task_claim_token_index(connection)
        indexes = {item["name"] for item in inspect(connection).get_indexes("tasks")}
        assert "ix_tasks_claim_token" in indexes
        ensure_task_claim_token_index(connection)
        indexes_after_retry = {item["name"] for item in inspect(connection).get_indexes("tasks")}
        assert indexes_after_retry == indexes
    engine.dispose()


def test_postgres_additive_claim_token_index_is_created_idempotently():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is required for PostgreSQL index migration test")
    schema = "claim_token_index_" + uuid4().hex
    admin = create_engine(url)
    try:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
        engine = create_engine(scoped_url)
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql("CREATE TABLE tasks (id INTEGER PRIMARY KEY, claim_token VARCHAR(32))")
                ensure_task_claim_token_index(connection)
                indexes = {item["name"] for item in inspect(connection).get_indexes("tasks")}
                assert "ix_tasks_claim_token" in indexes
                ensure_task_claim_token_index(connection)
                indexes_after_retry = {item["name"] for item in inspect(connection).get_indexes("tasks")}
                assert indexes_after_retry == indexes
        finally:
            engine.dispose()
    finally:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()


def test_sqlite_supplier_qualification_migration_defaults_existing_rows_to_lead_only(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-suppliers.sqlite3'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE suppliers (id INTEGER PRIMARY KEY, name VARCHAR(180))")
        connection.exec_driver_sql("INSERT INTO suppliers (id, name) VALUES (1, 'Legacy supplier')")
        ensure_supplier_qualification_columns(connection)
        row = connection.exec_driver_sql(
            "SELECT qualification_status, qualification_evidence_json, qualified_at FROM suppliers WHERE id=1"
        ).one()
        assert row[0] == "lead_only"
        assert row[1] == "{}"
        assert row[2] is None
        ensure_supplier_qualification_columns(connection)
    engine.dispose()



def test_sqlite_supplier_rfq_quote_additive_migration_is_idempotent_and_preserves_data(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-rfq-quotes.sqlite3'}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE supplier_rfqs (id INTEGER PRIMARY KEY, rfq_no VARCHAR(64), notes TEXT)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE supplier_quotes (id INTEGER PRIMARY KEY, quote_no VARCHAR(64), notes VARCHAR(1000))"
        )
        connection.exec_driver_sql(
            "INSERT INTO supplier_rfqs (id, rfq_no, notes) VALUES (1, 'RFQ-LEGACY-1', 'keep this')"
        )
        connection.exec_driver_sql(
            "INSERT INTO supplier_quotes (id, quote_no, notes) VALUES (1, 'QUOTE-LEGACY-1', 'keep quote')"
        )
        ensure_supplier_rfq_quote_columns(connection)
        rfq = connection.exec_driver_sql(
            "SELECT rfq_no, notes, attachment_refs_json, last_followup_at FROM supplier_rfqs WHERE id=1"
        ).one()
        quote = connection.exec_driver_sql(
            "SELECT quote_no, notes, fiber_composition, test_report_refs_json, rfq_id FROM supplier_quotes WHERE id=1"
        ).one()
        assert rfq == ("RFQ-LEGACY-1", "keep this", "[]", None)
        assert quote == ("QUOTE-LEGACY-1", "keep quote", None, "[]", None)
        quote_columns = {c["name"] for c in inspect(connection).get_columns("supplier_quotes")}
        assert "rfq_id" in quote_columns
        assert "ix_supplier_quotes_rfq_id" in {i["name"] for i in inspect(connection).get_indexes("supplier_quotes")}
        before_rfq = {c["name"] for c in inspect(connection).get_columns("supplier_rfqs")}
        before_quote = {c["name"] for c in inspect(connection).get_columns("supplier_quotes")}
        ensure_supplier_rfq_quote_columns(connection)
        assert {c["name"] for c in inspect(connection).get_columns("supplier_rfqs")} == before_rfq
        assert {c["name"] for c in inspect(connection).get_columns("supplier_quotes")} == before_quote
    engine.dispose()


def test_postgres_supplier_rfq_quote_additive_migration_is_idempotent():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is required for PostgreSQL migration test")
    schema = "rfq_quote_migration_" + uuid4().hex
    admin = create_engine(url)
    try:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
        engine = create_engine(scoped_url)
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE supplier_rfqs (id INTEGER PRIMARY KEY, rfq_no VARCHAR(64), notes TEXT)"
                )
                connection.exec_driver_sql(
                    "CREATE TABLE supplier_quotes (id INTEGER PRIMARY KEY, quote_no VARCHAR(64), notes VARCHAR(1000))"
                )
                ensure_supplier_rfq_quote_columns(connection)
                rfq_columns = {c["name"]: c["type"] for c in inspect(connection).get_columns("supplier_rfqs")}
                assert rfq_columns["last_followup_at"].timezone is True
                ensure_supplier_rfq_quote_columns(connection)
        finally:
            engine.dispose()
    finally:
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()
