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
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)

    def override_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    from app import main
    monkeypatch.setattr(main.settings, "environment", "test")
    monkeypatch.setattr(main.settings, "admin_token", "noon-api-test-token")
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def admin_headers():
    return {"Authorization": "Bearer noon-api-test-token"}


def create_supplier_and_product(client):
    supplier = client.post("/api/v1/suppliers", headers=admin_headers(), json={
        "name": "RFQ Test Supplier", "country": "China", "website": "https://supplier.example"
    })
    assert supplier.status_code == 201
    product = client.post("/api/v1/products", headers=admin_headers(), json={
        "sku": "RFQ-TEST-RED-55", "name": "Red White Shemagh", "material": "100% cotton",
        "size": "55x55", "color_or_pattern": "red-white"
    })
    assert product.status_code == 201
    return supplier.json(), product.json()


def test_supplier_rfq_requires_admin_and_records_draft_without_sending_email(client):
    supplier, product = create_supplier_and_product(client)
    payload = {
        "rfq_no": "RFQ-2027-0001", "supplier_id": supplier["id"], "product_id": product["id"],
        "channel": "email", "recipient": "sales@supplier.example", "subject": "RFQ sample",
        "external_message_id": "gmail-message-123"
    }
    assert client.post("/api/v1/supplier-rfqs", json=payload).status_code == 401
    response = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "draft"
    assert data["supplier_name"] == "RFQ Test Supplier"
    assert data["sku"] == "RFQ-TEST-RED-55"
    assert data["external_message_id"] == "gmail-message-123"
    assert client.get("/api/v1/supplier-rfqs", headers=admin_headers()).json()[0]["rfq_no"] == "RFQ-2027-0001"


def test_supplier_rfq_status_updates_are_audited_and_closed_is_terminal(client):
    supplier, _ = create_supplier_and_product(client)
    created = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-2027-0002", "supplier_id": supplier["id"], "channel": "email"
    })
    rfq_id = created.json()["id"]
    sent = client.patch(f"/api/v1/supplier-rfqs/{rfq_id}/status", headers=admin_headers(), json={
        "status": "sent", "external_message_id": "gmail-456"
    })
    assert sent.status_code == 200
    assert sent.json()["sent_at"] is not None
    closed = client.patch(f"/api/v1/supplier-rfqs/{rfq_id}/status", headers=admin_headers(), json={
        "status": "closed"
    })
    assert closed.status_code == 200
    reopened = client.patch(f"/api/v1/supplier-rfqs/{rfq_id}/status", headers=admin_headers(), json={
        "status": "replied"
    })
    assert reopened.status_code == 409
    events = client.get("/api/v1/audit-events", headers=admin_headers()).json()
    assert any(item["action"] == "supplier_rfq.status_changed" for item in events)


def test_supplier_quote_quantity_tiers_are_currency_consistent_and_unique(client):
    supplier, product = create_supplier_and_product(client)
    quote = client.post("/api/v1/supplier-quotes", headers=admin_headers(), json={
        "quote_no": "SUP-QUOTE-2027-01", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "SAR", "unit_cost": "18.50",
        "moq": 10, "lead_time_days": 14
    })
    assert quote.status_code == 201
    quote_id = quote.json()["id"]
    tier_payload = {
        "min_quantity": 10, "unit_cost": "18.50", "currency": "SAR",
        "incoterm": "DAP", "named_place": "Riyadh, Saudi Arabia",
        "shipping_cost": "35", "lead_time_days": 14, "payment_terms": "Net 30"
    }
    created = client.post(f"/api/v1/supplier-quotes/{quote_id}/tiers",
                          headers=admin_headers(), json=tier_payload)
    assert created.status_code == 201
    assert created.json()["min_quantity"] == 10
    assert client.get(f"/api/v1/supplier-quotes/{quote_id}/tiers",
                      headers=admin_headers()).json()[0]["currency"] == "SAR"
    duplicate = client.post(f"/api/v1/supplier-quotes/{quote_id}/tiers",
                            headers=admin_headers(), json=tier_payload)
    assert duplicate.status_code == 409
    mismatched = dict(tier_payload, min_quantity=30, currency="CNY")
    assert client.post(f"/api/v1/supplier-quotes/{quote_id}/tiers",
                       headers=admin_headers(), json=mismatched).status_code == 422


def test_supplier_rfq_rejects_unknown_supplier_and_invalid_channel(client):
    response = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-2027-0003", "supplier_id": 999, "channel": "email"
    })
    assert response.status_code == 404
    supplier, _ = create_supplier_and_product(client)
    invalid = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-2027-0004", "supplier_id": supplier["id"], "channel": "telegram"
    })
    assert invalid.status_code == 422


def test_rfq_attachment_references_and_textile_quote_specs_are_persisted(client):
    supplier, product = create_supplier_and_product(client)
    attachment = {"name": "supplier-catalogue.pdf",
                  "url": "https://supplier.example/catalogue.pdf",
                  "sha256": "a" * 64, "mime_type": "application/pdf"}
    rfq = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-2027-EVIDENCE-01", "supplier_id": supplier["id"],
        "channel": "email", "attachment_refs": [attachment]
    })
    assert rfq.status_code == 201
    assert rfq.json()["attachment_refs"] == [attachment]
    assert rfq.json()["last_followup_at"] is None

    invalid = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-2027-EVIDENCE-02", "supplier_id": supplier["id"],
        "channel": "email", "attachment_refs": [{"name": "bad", "url": "http://unsafe.example/file"}]
    })
    assert invalid.status_code == 422

    quote = client.post("/api/v1/supplier-quotes", headers=admin_headers(), json={
        "quote_no": "SUP-QUOTE-TEXTILE-01", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "42.00",
        "moq": 10, "fiber_composition": "100% cotton", "gsm": "115",
        "yarn_count": "40s x 40s", "weave_finish": "plain weave, brushed",
        "dimensions": "55 x 55 in", "packed_length_cm": "28",
        "packed_width_cm": "22", "packed_height_cm": "2",
        "packed_weight_kg": "0.35", "country_of_origin": "CN",
        "test_report_refs": [attachment]
    })
    assert quote.status_code == 201
    body = quote.json()
    assert body["fiber_composition"] == "100% cotton"
    assert body["gsm"] == "115.00"
    assert body["packed_weight_kg"] == "0.350"
    assert body["country_of_origin"] == "CN"
    assert body["test_report_refs"] == [attachment]


def test_supplier_quote_compare_returns_textile_specs_and_test_report_refs(client):
    supplier, product = create_supplier_and_product(client)
    evidence = {"name": "cotton-test.pdf", "url": "https://supplier.example/cotton-test.pdf",
                "sha256": "b" * 64, "mime_type": "application/pdf"}
    created = client.post("/api/v1/supplier-quotes", headers=admin_headers(), json={
        "quote_no": "SUP-QUOTE-COMPARE-SPECS", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "32.00",
        "fiber_composition": "100% cotton", "gsm": "118", "yarn_count": "40s",
        "weave_finish": "plain weave", "dimensions": "55x55 in",
        "packed_length_cm": "28", "packed_width_cm": "22", "packed_height_cm": "2",
        "packed_weight_kg": "0.32", "country_of_origin": "CN",
        "test_report_refs": [evidence]
    })
    assert created.status_code == 201
    compared = client.get(f"/api/v1/supplier-quotes/compare?product_id={product['id']}",
                          headers=admin_headers())
    assert compared.status_code == 200
    row = compared.json()["quotes_by_currency"]["CNY"][0]
    assert row["fiber_composition"] == "100% cotton"
    assert row["gsm"] == "118.00"
    assert row["packed_weight_kg"] == "0.320"
    assert row["test_report_refs"] == [evidence]


def test_supplier_quote_is_traceable_to_matching_rfq_and_rejects_mismatch(client):
    supplier, product = create_supplier_and_product(client)
    other_supplier = client.post("/api/v1/suppliers", headers=admin_headers(), json={
        "name": "Different RFQ Supplier", "country": "Pakistan"
    }).json()
    rfq = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-PROVENANCE-01", "supplier_id": supplier["id"],
        "product_id": product["id"], "channel": "email"
    })
    assert rfq.status_code == 201
    rfq_id = rfq.json()["id"]
    payload = {
        "quote_no": "QUOTE-PROVENANCE-01", "supplier_id": supplier["id"],
        "product_id": product["id"], "rfq_id": rfq_id,
        "currency": "PKR", "unit_cost": "12.50", "moq": 10
    }
    payload["currency"] = "SAR"
    created = client.post("/api/v1/supplier-quotes", headers=admin_headers(), json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["rfq_id"] == rfq_id
    assert created.json()["rfq_no"] == "RFQ-PROVENANCE-01"

    compared = client.get(f"/api/v1/supplier-quotes/compare?product_id={product['id']}",
                          headers=admin_headers())
    assert compared.status_code == 200
    row = compared.json()["quotes_by_currency"]["SAR"][0]
    assert row["rfq_id"] == rfq_id
    assert row["rfq_no"] == "RFQ-PROVENANCE-01"

    wrong_supplier = dict(payload, quote_no="QUOTE-PROVENANCE-02",
                          supplier_id=other_supplier["id"])
    assert client.post("/api/v1/supplier-quotes", headers=admin_headers(),
                       json=wrong_supplier).status_code == 422

    missing_rfq = dict(payload, quote_no="QUOTE-PROVENANCE-03", rfq_id=99999)
    assert client.post("/api/v1/supplier-quotes", headers=admin_headers(),
                       json=missing_rfq).status_code == 404

    other_product = client.post("/api/v1/products", headers=admin_headers(), json={
        "sku": "RFQ-TEST-WHITE-58", "name": "White Ghutra", "material": "cotton",
        "size": "58", "color_or_pattern": "white"
    }).json()
    wrong_product = dict(payload, quote_no="QUOTE-PROVENANCE-04",
                         product_id=other_product["id"])
    assert client.post("/api/v1/supplier-quotes", headers=admin_headers(),
                       json=wrong_product).status_code == 422
    # An RFQ without a product link may legitimately cover a specific SKU quote.
    general_rfq = client.post("/api/v1/supplier-rfqs", headers=admin_headers(), json={
        "rfq_no": "RFQ-GENERAL-01", "supplier_id": supplier["id"], "product_id": None
    })
    general_quote = dict(payload, quote_no="QUOTE-GENERAL-01", product_id=product["id"],
                         rfq_id=general_rfq.json()["id"])
    assert client.post("/api/v1/supplier-quotes", headers=admin_headers(),
                       json=general_quote).status_code == 201
