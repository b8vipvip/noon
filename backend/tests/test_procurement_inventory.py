import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)

    def override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    from app import main
    monkeypatch.setattr(main.settings, "environment", "test")
    monkeypatch.setattr(main.settings, "admin_token", "ops-test-token")
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def auth():
    return {"Authorization": "Bearer ops-test-token"}


def setup_catalog(client):
    supplier = client.post("/api/v1/suppliers", headers=auth(), json={
        "name": "Guangzhou Cotton Textile Co", "country": "China"
    })
    assert supplier.status_code == 201, supplier.text
    product = client.post("/api/v1/products", headers=auth(), json={
        "sku": "SHEMAGH-RED-55", "name": "Royal cotton shemagh",
        "material": "100% cotton", "size": "55 inch", "color_or_pattern": "red-white"
    })
    assert product.status_code == 201, product.text
    return supplier.json()["id"], product.json()["id"]


def test_supplier_and_product_creation_are_authenticated(client):
    assert client.get("/api/v1/suppliers").status_code == 401
    supplier_id, product_id = setup_catalog(client)
    assert supplier_id > 0 and product_id > 0
    duplicate = client.post("/api/v1/products", headers=auth(), json={
        "sku": "SHEMAGH-RED-55", "name": "Duplicate product"
    })
    assert duplicate.status_code == 409


def test_purchase_order_requires_approval_and_receipt_updates_stock(client):
    supplier_id, product_id = setup_catalog(client)
    created = client.post("/api/v1/purchase-orders", headers=auth(), json={
        "order_no": "PO-2026-0001", "supplier_id": supplier_id, "currency": "CNY",
        "lines": [{"product_id": product_id, "quantity": 10, "unit_cost": "28.5000"}]
    })
    assert created.status_code == 201, created.text
    order = created.json()
    assert order["total_amount"] == "285.0000"
    line_id = order["lines"][0]["id"]

    denied = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
                         headers={**auth(), "Idempotency-Key": "receipt-before-approval"},
                         json={"lines": [{"purchase_order_line_id": line_id, "quantity": 3}]})
    assert denied.status_code == 409

    approved = client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=auth())
    assert approved.status_code == 200
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
                           headers={**auth(), "Idempotency-Key": "receipt-0001"},
                           json={"lines": [{"purchase_order_line_id": line_id, "quantity": 4}]})
    assert received.status_code == 200
    assert received.json()["status"] == "partially_received"
    assert received.json()["lines"][0]["received_quantity"] == 4

    duplicate = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
                            headers={**auth(), "Idempotency-Key": "receipt-0001"},
                            json={"lines": [{"purchase_order_line_id": line_id, "quantity": 4}]})
    assert duplicate.status_code == 200
    assert duplicate.json()["lines"][0]["received_quantity"] == 4

    stock = client.get("/api/v1/inventory", headers=auth()).json()
    assert stock[0]["on_hand"] == 4

    final_receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
                                headers={**auth(), "Idempotency-Key": "receipt-0002"},
                                json={"lines": [{"purchase_order_line_id": line_id, "quantity": 6}]})
    assert final_receipt.status_code == 200
    assert final_receipt.json()["status"] == "received"
    assert final_receipt.json()["lines"][0]["received_quantity"] == 10
    assert client.get("/api/v1/inventory", headers=auth()).json()[0]["on_hand"] == 10


def test_receipt_cannot_exceed_ordered_quantity(client):
    supplier_id, product_id = setup_catalog(client)
    order = client.post("/api/v1/purchase-orders", headers=auth(), json={
        "order_no": "PO-OVER-RECEIPT", "supplier_id": supplier_id,
        "lines": [{"product_id": product_id, "quantity": 2, "unit_cost": "5"}]
    }).json()
    client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=auth())
    result = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
                         headers={**auth(), "Idempotency-Key": "receipt-too-many"},
                         json={"lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 3}]})
    assert result.status_code == 409
    assert client.get("/api/v1/inventory", headers=auth()).json()[0]["on_hand"] == 0


def test_receipt_requires_idempotency_key(client):
    supplier_id, product_id = setup_catalog(client)
    order = client.post("/api/v1/purchase-orders", headers=auth(), json={
        "order_no": "PO-RECEIPT-KEY", "supplier_id": supplier_id,
        "lines": [{"product_id": product_id, "quantity": 2, "unit_cost": "5"}]
    }).json()
    client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=auth())
    result = client.post(f"/api/v1/purchase-orders/{order['id']}/receive", headers=auth(),
                         json={"lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 1}]})
    assert result.status_code == 422



def test_inventory_adjustment_requires_approval_and_writes_ledger(client):
    _, product_id = setup_catalog(client)
    created = client.post("/api/v1/inventory/adjustments", headers=auth(), json={
        "adjustment_no": "ADJ-OPENING-01", "product_id": product_id,
        "quantity_delta": 8, "reason": "Opening stock count"
    })
    assert created.status_code == 201, created.text
    adjustment = created.json()
    assert adjustment["status"] == "draft"
    assert client.get("/api/v1/inventory", headers=auth()).json()[0]["on_hand"] == 0

    approved = client.post(f"/api/v1/inventory/adjustments/{adjustment['id']}/approve", headers=auth())
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert client.get("/api/v1/inventory", headers=auth()).json()[0]["on_hand"] == 8

    duplicate = client.post(f"/api/v1/inventory/adjustments/{adjustment['id']}/approve", headers=auth())
    assert duplicate.status_code == 409
    movements = client.get("/api/v1/inventory", headers=auth()).json()
    assert movements[0]["on_hand"] == 8


def test_inventory_adjustment_cannot_reduce_stock_below_zero(client):
    _, product_id = setup_catalog(client)
    created = client.post("/api/v1/inventory/adjustments", headers=auth(), json={
        "adjustment_no": "ADJ-NEGATIVE-01", "product_id": product_id,
        "quantity_delta": -1, "reason": "Damaged stock"
    })
    assert created.status_code == 201
    adjustment_id = created.json()["id"]
    denied = client.post(f"/api/v1/inventory/adjustments/{adjustment_id}/approve", headers=auth())
    assert denied.status_code == 409
    assert client.get("/api/v1/inventory/adjustments", headers=auth()).json()[0]["status"] == "draft"
    assert client.get("/api/v1/inventory", headers=auth()).json()[0]["on_hand"] == 0



def test_inventory_adjustment_can_only_be_cancelled_before_approval(client):
    _, product_id = setup_catalog(client)
    created = client.post("/api/v1/inventory/adjustments", headers=auth(), json={
        "adjustment_no": "ADJ-CANCEL-01", "product_id": product_id,
        "quantity_delta": 5, "reason": "Count correction"
    })
    adjustment_id = created.json()["id"]
    cancelled = client.post(f"/api/v1/inventory/adjustments/{adjustment_id}/cancel", headers=auth())
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(f"/api/v1/inventory/adjustments/{adjustment_id}/approve", headers=auth()).status_code == 409
    assert client.get("/api/v1/inventory", headers=auth()).json()[0]["on_hand"] == 0


def test_inventory_movement_history_is_authenticated_and_cursor_paginated(client):
    _, product_id = setup_catalog(client)
    assert client.get("/api/v1/inventory/movements").status_code == 401
    for index in range(3):
        created = client.post("/api/v1/inventory/adjustments", headers=auth(), json={
            "adjustment_no": f"ADJ-HISTORY-{index}", "product_id": product_id,
            "quantity_delta": 1, "reason": "Opening count"
        })
        assert created.status_code == 201
        assert client.post(f"/api/v1/inventory/adjustments/{created.json()['id']}/approve", headers=auth()).status_code == 200
    first = client.get("/api/v1/inventory/movements?limit=2", headers=auth())
    assert first.status_code == 200
    page = first.json()
    assert len(page["items"]) == 2 and page["next_before_id"] is not None
    second = client.get(f"/api/v1/inventory/movements?limit=2&before_id={page['next_before_id']}", headers=auth())
    assert second.status_code == 200
    assert len(second.json()["items"]) == 1
    assert set(x["id"] for x in page["items"]).isdisjoint(x["id"] for x in second.json()["items"])
    filtered = client.get(f"/api/v1/inventory/movements?product_id={product_id}", headers=auth())
    assert len(filtered.json()["items"]) == 3
