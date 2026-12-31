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


def approve_supplier(client, supplier_id):
    response = client.post(f"/api/v1/suppliers/{supplier_id}/qualification", headers=auth(), json={
        "qualification_status": "approved",
        "evidence": {
            "business_registration_ref": "DOC:business-registration",
            "vat_or_tax_registration_ref": "DOC:tax-registration",
            "formal_quote_ref": "DOC:formal-quote",
            "sample_approval_ref": "DOC:sample-approval",
            "product_spec_ref": "DOC:product-spec",
            "origin_evidence_ref": "DOC:origin-evidence"
        }
    })
    assert response.status_code == 200, response.text


def setup_catalog(client):
    supplier = client.post("/api/v1/suppliers", headers=auth(), json={
        "name": "Guangzhou Cotton Textile Co", "country": "China"
    })
    assert supplier.status_code == 201, supplier.text
    qualification = client.post(f"/api/v1/suppliers/{supplier.json()['id']}/qualification", headers=auth(), json={
        "qualification_status": "approved",
        "evidence": {
            "business_registration_ref": "DOC:business-registration",
            "vat_or_tax_registration_ref": "DOC:tax-registration",
            "formal_quote_ref": "DOC:formal-quote",
            "sample_approval_ref": "DOC:sample-approval",
            "product_spec_ref": "DOC:product-spec",
            "origin_evidence_ref": "DOC:origin-evidence"
        }
    })
    assert qualification.status_code == 200, qualification.text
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


def test_unqualified_supplier_cannot_approve_purchase_order_and_requires_evidence(client):
    supplier_id, product_id = setup_catalog(client)
    # A second supplier is deliberately left as a lead-only record.
    supplier = client.post("/api/v1/suppliers", headers=auth(), json={
        "name": "Unqualified supplier lead", "country": "China", "notes": "LEAD_ONLY"
    })
    assert supplier.status_code == 201
    lead_id = supplier.json()["id"]
    assert supplier.json()["qualification_status"] == "lead_only"
    created = client.post("/api/v1/purchase-orders", headers=auth(), json={
        "order_no": "PO-LEAD-BLOCKED", "supplier_id": lead_id,
        "lines": [{"product_id": product_id, "quantity": 10, "unit_cost": "20"}]
    })
    assert created.status_code == 201
    blocked = client.post(f"/api/v1/purchase-orders/{created.json()['id']}/approve", headers=auth())
    assert blocked.status_code == 409
    incomplete = client.post(f"/api/v1/suppliers/{lead_id}/qualification", headers=auth(), json={
        "qualification_status": "approved",
        "evidence": {"business_registration_ref": "doc:business"}
    })
    assert incomplete.status_code == 422

    # Non-empty free text and malformed URLs must not satisfy the evidence gate.
    fake_evidence = {
        "business_registration_ref": "looks good",
        "vat_or_tax_registration_ref": "https://",
        "formal_quote_ref": "unknown",
        "sample_approval_ref": "to be provided",
        "product_spec_ref": "https://example.com/spec",
        "origin_evidence_ref": "DOC:origin-evidence",
    }
    invalid = client.post(f"/api/v1/suppliers/{lead_id}/qualification", headers=auth(), json={
        "qualification_status": "approved", "evidence": fake_evidence
    })
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["invalid_evidence"] == [
        "营业主体登记证明", "税务登记/VAT 证明"
    ]
    assert invalid.json()["detail"]["missing_evidence"] == [
        "正式报价文件", "样品验收记录"
    ]

    evidence = {
        "business_registration_ref": "doc:business",
        "vat_or_tax_registration_ref": "doc:tax",
        "formal_quote_ref": "doc:quote",
        "sample_approval_ref": "doc:sample",
        "product_spec_ref": "doc:spec",
        "origin_evidence_ref": "doc:origin"
    }
    approved_supplier = client.post(f"/api/v1/suppliers/{lead_id}/qualification", headers=auth(), json={
        "qualification_status": "approved", "evidence": evidence, "notes": "All required evidence verified"
    })
    assert approved_supplier.status_code == 200
    assert approved_supplier.json()["qualification_status"] == "approved"
    assert approved_supplier.json()["qualified_at"] is not None
    approved_order = client.post(f"/api/v1/purchase-orders/{created.json()['id']}/approve", headers=auth())
    assert approved_order.status_code == 200
    assert approved_order.json()["status"] == "approved"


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

def test_purchase_order_multi_line_receipt_updates_each_sku_and_retries_idempotently(client):
    supplier_id, first_product_id = setup_catalog(client)
    second = client.post("/api/v1/products", headers=auth(), json={
        "sku": "SHEMAGH-BLUE-55", "name": "Blue-white shemagh"
    })
    assert second.status_code == 201, second.text
    order = client.post("/api/v1/purchase-orders", headers=auth(), json={
        "order_no": "PO-MULTI-LINE-RECEIPT", "supplier_id": supplier_id, "currency": "CNY",
        "lines": [
            {"product_id": first_product_id, "quantity": 10, "unit_cost": "28.5"},
            {"product_id": second.json()["id"], "quantity": 6, "unit_cost": "31.0"}
        ]
    })
    assert order.status_code == 201, order.text
    data = order.json()
    assert len(data["lines"]) == 2
    assert client.post(f"/api/v1/purchase-orders/{data['id']}/approve", headers=auth()).status_code == 200
    payload = {"lines": [
        {"purchase_order_line_id": data["lines"][0]["id"], "quantity": 4},
        {"purchase_order_line_id": data["lines"][1]["id"], "quantity": 2}
    ], "note": "first partial receipt"}
    headers = {**auth(), "Idempotency-Key": "receipt-multi-line-batch-001"}
    first = client.post(f"/api/v1/purchase-orders/{data['id']}/receive", headers=headers, json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "partially_received"
    assert [line["received_quantity"] for line in first.json()["lines"]] == [4, 2]
    replay = client.post(f"/api/v1/purchase-orders/{data['id']}/receive", headers=headers, json=payload)
    assert replay.status_code == 200
    assert [line["received_quantity"] for line in replay.json()["lines"]] == [4, 2]
    stock = {row["product_id"]: row["on_hand"] for row in client.get("/api/v1/inventory", headers=auth()).json()}
    assert stock[first_product_id] == 4
    assert stock[second.json()["id"]] == 2


def test_multi_line_receipt_rolls_back_all_skus_when_one_line_exceeds_remaining(client):
    supplier_id, first_product_id = setup_catalog(client)
    second = client.post("/api/v1/products", headers=auth(), json={
        "sku": "SHEMAGH-GREEN-55", "name": "Green-white shemagh"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=auth(), json={
        "order_no": "PO-MULTI-LINE-ATOMIC", "supplier_id": supplier_id,
        "lines": [
            {"product_id": first_product_id, "quantity": 5, "unit_cost": "10"},
            {"product_id": second["id"], "quantity": 2, "unit_cost": "12"}
        ]
    }).json()
    client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=auth())
    result = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**auth(), "Idempotency-Key": "receipt-multi-line-atomic-001"}, json={"lines": [
            {"purchase_order_line_id": order["lines"][0]["id"], "quantity": 3},
            {"purchase_order_line_id": order["lines"][1]["id"], "quantity": 3}
        ]})
    assert result.status_code == 409
    current = client.get(f"/api/v1/purchase-orders", headers=auth()).json()[0]
    assert [line["received_quantity"] for line in current["lines"]] == [0, 0]
    assert all(row["on_hand"] == 0 for row in client.get("/api/v1/inventory", headers=auth()).json())



def test_supplier_quotes_are_authenticated_and_compared_only_within_currency(client):
    supplier_id, product_id = setup_catalog(client)
    assert client.get("/api/v1/supplier-quotes").status_code == 401

    quotes = [
        {"quote_no": "Q-CNY-002", "supplier_id": supplier_id, "product_id": product_id,
         "currency": "CNY", "unit_cost": "28.50", "moq": 10, "lead_time_days": 14,
         "notes": "Written quotation; EXW; polybag excluded"},
        {"quote_no": "Q-CNY-001", "supplier_id": supplier_id, "product_id": product_id,
         "currency": "CNY", "unit_cost": "28.50", "moq": 5, "lead_time_days": 18,
         "notes": "Written quotation; sample reviewed"},
        {"quote_no": "Q-USD-001", "supplier_id": supplier_id, "product_id": product_id,
         "currency": "USD", "unit_cost": "4.20", "moq": 10, "lead_time_days": 12,
         "notes": "USD quote; freight excluded"},
    ]
    created = []
    for payload in quotes:
        response = client.post("/api/v1/supplier-quotes", headers=auth(), json=payload)
        assert response.status_code == 201, response.text
        created.append(response.json())

    duplicate = client.post("/api/v1/supplier-quotes", headers=auth(), json=quotes[0])
    assert duplicate.status_code == 409

    comparison = client.get(
        f"/api/v1/supplier-quotes/compare?product_id={product_id}", headers=auth()
    )
    assert comparison.status_code == 200
    data = comparison.json()
    assert set(data["quotes_by_currency"]) == {"CNY", "USD"}
    cny = data["quotes_by_currency"]["CNY"]
    assert [row["quote_no"] for row in cny] == ["Q-CNY-001", "Q-CNY-002"]
    assert [row["rank"] for row in cny] == [1, 2]
    assert data["quotes_by_currency"]["USD"][0]["quote_no"] == "Q-USD-001"
    assert "Different currencies are deliberately not converted" in data["assumptions"][0]
    assert "freight" in data["assumptions"][1].lower()

    listed = client.get(
        f"/api/v1/supplier-quotes?product_id={product_id}&currency=CNY", headers=auth()
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 2
