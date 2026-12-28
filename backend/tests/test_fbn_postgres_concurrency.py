"""PostgreSQL integration tests: force competing FBN transactions to reach the same lock."""
import csv
import io
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.main import (
    FbnInboundPlanTransition, FbnProcurementSourceCreate, FbnWarehouseSnapshotCreate,
    create_fbn_procurement_sources, create_fbn_warehouse_snapshot,
    export_fbn_procurement_traceability_csv, transition_fbn_inbound_plan,
)
from app.models import (
    FbnGrnReconciliationLine, FbnInboundPlan, FbnInboundPlanLine,
    FbnInboundPlanProcurementSource, FbnWarehouseSnapshot, InventoryMovement, Product,
    PurchaseOrder, PurchaseOrderLine, Supplier,
)


@pytest.fixture
def postgres_db():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is required for PostgreSQL concurrency tests")
    schema = "fbn_race_" + uuid4().hex
    admin = create_engine(url)
    try:
        with admin.begin() as conn:
            conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        scoped = make_url(url).update_query_dict({
            "options": f"-csearch_path={schema} -cstatement_timeout=15000"
        })
        engine = create_engine(scoped, isolation_level="READ COMMITTED")
        try:
            Base.metadata.create_all(engine)
            yield engine, sessionmaker(bind=engine, autoflush=False)
        finally:
            engine.dispose()
    finally:
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()


@pytest.fixture
def seed(postgres_db):
    _, sessions = postgres_db
    with sessions.begin() as db:
        product = Product(sku="RACE-SKU", name="Test SKU", pbarcode="RACE-BAR",
                          length_cm=10, width_cm=10, height_cm=1, weight_kg=1)
        supplier = Supplier(name="Test supplier")
        db.add_all([product, supplier])
        db.flush()
        db.add(InventoryMovement(
            product_id=product.id, quantity_delta=6, movement_type="purchase_receipt",
            reference_type="purchase_order", idempotency_key="race-stock"
        ))
        po_ids = []
        plan_ids = []
        for i in range(2):
            po = PurchaseOrder(order_no=f"RACE-PO-{i}", supplier_id=supplier.id,
                               status="received")
            plan = FbnInboundPlan(plan_no=f"RACE-PLAN-{i}", country="sa")
            db.add_all([po, plan])
            db.flush()
            po_line = PurchaseOrderLine(purchase_order_id=po.id, product_id=product.id,
                                        quantity=6, received_quantity=6, unit_cost=1)
            plan_line = FbnInboundPlanLine(plan_id=plan.id, product_id=product.id, quantity=4)
            db.add_all([po_line, plan_line])
            db.flush()
            po_ids.append(po_line.id)
            plan_ids.append((plan.id, plan_line.id))
    return plan_ids, po_ids


def race(postgres_db, table, calls):
    engine, sessions = postgres_db
    barrier = Barrier(2, timeout=10)
    mutex = Lock()
    arrivals = []

    def before_execute(conn, cursor, statement, parameters, context, executemany):
        if "FOR UPDATE" in statement.upper() and f"FROM {table} " in statement.replace("\n", " "):
            with mutex:
                arrivals.append(statement)
            barrier.wait()

    def run(call):
        with sessions() as db:
            try:
                return 200, call(db)
            except HTTPException as exc:
                db.rollback()
                return exc.status_code, exc.detail

    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run, call) for call in calls]
            results = [future.result(timeout=25) for future in futures]
        assert len(arrivals) == 2, "both requests must reach the row lock"
        return results
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)


def link(plan, po_line_id, ref, quantity):
    plan_id, plan_line_id = plan
    body = FbnProcurementSourceCreate(source_ref=ref, lines=[{
        "inbound_plan_line_id": plan_line_id,
        "purchase_order_line_id": po_line_id,
        "quantity": quantity,
    }])
    return lambda db: create_fbn_procurement_sources(plan_id, body, Response(), db)


def mappings(postgres_db):
    _, sessions = postgres_db
    with sessions() as db:
        return db.scalar(select(func.count(FbnInboundPlanProcurementSource.id))), db.scalar(
            select(func.coalesce(func.sum(FbnInboundPlanProcurementSource.quantity), 0))
        )


def test_simultaneous_exact_source_retry_replays_existing_batch(postgres_db, seed):
    plans, po = seed
    call = link(plans[0], po[0], "SAME-REF", 4)
    results = race(postgres_db, "fbn_inbound_plan_lines", [call, call])
    assert [status for status, _ in results] == [200, 200]
    assert sorted(body["already_recorded"] for _, body in results) == [False, True]
    assert mappings(postgres_db) == (1, 4)


def test_simultaneous_changed_source_ref_cannot_append_disjoint_po_lines(postgres_db, seed):
    plans, po = seed
    results = race(postgres_db, "fbn_inbound_plan_lines", [
        link(plans[0], po[0], "SAME-REF", 2),
        link(plans[0], po[1], "SAME-REF", 2),
    ])
    assert sorted(status for status, _ in results) == [200, 409]
    error = next(body for status, body in results if status == 409)
    assert error["code"] == "FBN_PROCUREMENT_SOURCE_CONFLICT"
    assert mappings(postgres_db) == (1, 2)


def test_two_plans_cannot_overmap_one_received_po_line(postgres_db, seed):
    plans, po = seed
    results = race(postgres_db, "purchase_order_lines", [
        link(plans[0], po[0], "FIRST-REF", 4),
        link(plans[1], po[0], "SECOND-REF", 4),
    ])
    assert sorted(status for status, _ in results) == [200, 409]
    error = next(body for status, body in results if status == 409)
    assert error["code"] == "FBN_PROCUREMENT_SOURCE_EXCEEDS_RECEIVED_QUANTITY"
    assert mappings(postgres_db) == (1, 4)


def test_two_plans_cannot_reserve_same_local_units(postgres_db, seed):
    plans, _ = seed
    body = FbnInboundPlanTransition(status="ready_for_seller_lab")

    def ready(plan_id):
        return lambda db: transition_fbn_inbound_plan(plan_id, body, db)

    results = race(postgres_db, "products", [ready(plans[0][0]), ready(plans[1][0])])
    assert sorted(status for status, _ in results) == [200, 409]
    error = next(body for status, body in results if status == 409)
    assert error["code"] == "FBN_PLAN_NOT_READY"
    _, sessions = postgres_db
    with sessions() as db:
        states = list(db.scalars(select(FbnInboundPlan.status)))
        assert sorted(states) == ["draft", "ready_for_seller_lab"]



def test_procurement_traceability_reports_grn_once_per_plan_line(postgres_db, seed):
    plans, po_line_ids = seed
    plan_id, plan_line_id = plans[0]
    _, sessions = postgres_db
    with sessions.begin() as db:
        po_lines = [db.get(PurchaseOrderLine, line_id) for line_id in po_line_ids]
        for index, po_line in enumerate(po_lines):
            db.add(FbnInboundPlanProcurementSource(
                plan_id=plan_id, plan_line_id=plan_line_id,
                purchase_order_id=po_line.purchase_order_id,
                purchase_order_line_id=po_line.id,
                source_ref=f"TRACE-{index}", quantity=2
            ))
        db.add(FbnGrnReconciliationLine(
            plan_id=plan_id, product_id=po_lines[0].product_id,
            planned_quantity=4, accepted_quantity=3,
            rejected_quantity=1, unidentified_quantity=0
        ))
    with sessions() as db:
        response = export_fbn_procurement_traceability_csv(db=db)
    rows = list(csv.DictReader(io.StringIO(response.body.decode("utf-8-sig"))))
    line_rows = [row for row in rows if row["fbn_plan_line_id"] == str(plan_line_id)]
    summary = [row for row in line_rows if row["row_type"] == "plan_line_summary"]
    sources = [row for row in line_rows if row["row_type"] == "procurement_source"]
    assert len(summary) == 1
    assert len(sources) == 2
    assert summary[0]["grn_accepted_quantity"] == "3"
    assert summary[0]["grn_rejected_quantity"] == "1"
    assert all(row["grn_accepted_quantity"] == "" for row in sources)
    assert all(row["grn_rejected_quantity"] == "" for row in sources)
    assert sum(int(row["mapped_source_quantity"]) for row in sources) == 4

def test_concurrent_warehouse_snapshots_serialize_latest_timestamp_per_market(postgres_db, seed):
    from datetime import datetime, timezone
    from fastapi import Response

    _, sessions = postgres_db
    with sessions() as db:
        product_id = db.scalar(select(Product.id).where(Product.sku == "RACE-SKU"))
    bodies = [
        FbnWarehouseSnapshotCreate(
            snapshot_ref="RACE-SNAPSHOT-OLDER", country="sa",
            as_of=datetime(2026, 12, 27, 10, tzinfo=timezone.utc),
            source_ref="seller-lab-export-older",
            lines=[{"product_id": product_id, "on_hand_quantity": 10}]
        ),
        FbnWarehouseSnapshotCreate(
            snapshot_ref="RACE-SNAPSHOT-NEWER", country="sa",
            as_of=datetime(2026, 12, 28, 10, tzinfo=timezone.utc),
            source_ref="seller-lab-export-newer",
            lines=[{"product_id": product_id, "on_hand_quantity": 9}]
        ),
    ]
    barrier = Barrier(2, timeout=10)
    mutex = Lock()
    arrivals = []

    def before_execute(conn, cursor, statement, parameters, context, executemany):
        if "PG_ADVISORY_XACT_LOCK" in statement.upper():
            with mutex:
                arrivals.append(statement)
            barrier.wait()

    def run(body):
        with sessions() as db:
            response = Response(status_code=201)
            try:
                result = create_fbn_warehouse_snapshot(body, response, db)
                return response.status_code, result
            except HTTPException as exc:
                db.rollback()
                return exc.status_code, exc.detail

    engine, _ = postgres_db
    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(run, bodies))
        assert len(arrivals) == 2, "both imports must serialize through the market advisory lock"
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)

    statuses = sorted(status for status, _ in results)
    assert statuses in ([201, 201], [201, 409])
    if 409 in statuses:
        conflict = next(body for status, body in results if status == 409)
        assert conflict["code"] == "FBN_SNAPSHOT_MUST_BE_NEWER"

    with sessions() as db:
        snapshots = list(db.scalars(select(FbnWarehouseSnapshot).where(
            FbnWarehouseSnapshot.country == "sa",
            FbnWarehouseSnapshot.snapshot_ref.in_([
                "RACE-SNAPSHOT-OLDER", "RACE-SNAPSHOT-NEWER"
            ])
        ).order_by(FbnWarehouseSnapshot.as_of, FbnWarehouseSnapshot.id)))
        assert snapshots
        if len(snapshots) == 2:
            assert snapshots[0].snapshot_ref == "RACE-SNAPSHOT-OLDER"
            assert snapshots[1].snapshot_ref == "RACE-SNAPSHOT-NEWER"
            assert snapshots[0].created_at <= snapshots[1].created_at
