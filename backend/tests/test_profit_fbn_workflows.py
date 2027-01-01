import csv
import io
import json
import pytest
from decimal import Decimal
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import (FbnInboundPlanTransition, app, ensure_dispatch_batch_ref_column,
                      ensure_grn_dispatch_batch_ref_column,
                      ensure_rejected_return_grn_batch_ref_column,
                      get_fbn_grn_reconciliation, get_fbn_procurement_grn_trace,
                      transition_fbn_inbound_plan)
from app.models import FbnGrnReconciliationLine, FbnInboundPlan, FbnInboundPlanLine, Product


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


def headers():
    return {"Authorization": "Bearer noon-api-test-token"}


def approve_supplier(client, supplier_id):
    response = client.post(f"/api/v1/suppliers/{supplier_id}/qualification", headers=headers(), json={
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


def make_product(client, sku="GHUTRAH-RED-55"):
    response = client.post("/api/v1/products", headers=headers(), json={
        "sku": sku, "name": "Generic red-white Shemagh",
        "pbarcode": f"BAR-{sku}", "length_cm": 140, "width_cm": 140,
        "height_cm": 2, "weight_kg": 0.18
    })
    assert response.status_code == 201
    return response.json()


def test_product_listing_readiness_reports_local_gaps_without_claiming_platform_compliance(client):
    incomplete = make_product(client, "LISTING-READINESS-INCOMPLETE")
    complete_response = client.post("/api/v1/products", headers=headers(), json={
        "sku": "LISTING-READINESS-COMPLETE",
        "name": "Cotton white ghutrah",
        "category": "Ghutrah",
        "material": "100% cotton",
        "size": "55",
        "color_or_pattern": "White",
        "pbarcode": "BAR-LISTING-READY-001",
        "length_cm": 140, "width_cm": 140, "height_cm": 2, "weight_kg": 0.18,
    })
    assert complete_response.status_code == 201, complete_response.text
    complete = complete_response.json()

    unauthorized = client.get("/api/v1/products/listing-readiness")
    assert unauthorized.status_code == 401

    response = client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"country": "sa"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["summary"] == {
        "product_count": 2, "complete_local_data_count": 1,
        "incomplete_local_data_count": 1,
        "localized_content_complete_count": 0,
        "localized_content_internal_review_complete_count": 0,
        "localized_content_pending_review_count": 0,
    }
    rows = {row["product_id"]: row for row in payload["items"]}
    missing = {row["field"] for row in rows[incomplete["id"]]["missing_fields"]}
    assert {"material", "size", "color_or_pattern"} <= missing
    assert rows[incomplete["id"]]["local_data_status"] == "incomplete"
    assert rows[complete["id"]]["missing_fields"] == []
    assert rows[complete["id"]]["local_data_status"] == "complete"
    assert rows[complete["id"]]["official_category_mapping_status"] == "manual_confirmation_required"
    assert rows[complete["id"]]["image_assets_status"] == "no_registered_assets"
    assert rows[complete["id"]]["image_assets_verified"] is False
    assert rows[complete["id"]]["platform_compliance_status"] == "not_verified"
    assert payload["source_is_read_only"] is True
    assert payload["scope"] == "local_product_master_completeness_only"

    filtered = client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"product_id": complete["id"], "country": "ae"})
    assert filtered.status_code == 200 and len(filtered.json()["items"]) == 1
    assert filtered.json()["items"][0]["country"] == "ae"
    assert client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"country": "uk"}).status_code == 422
    assert client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"product_id": 0}).status_code == 422


def test_product_localized_content_drafts_are_versioned_audited_and_market_scoped(client):
    product = make_product(client, "LOCALE-DRAFT-001")
    base = f"/api/v1/products/{product['id']}/localized-content"

    unauthorized = client.put(base, json={
        "country": "sa", "language": "en",
        "title": "Red white cotton shemagh",
        "description": "Traditional cotton shemagh for everyday wear.",
    })
    assert unauthorized.status_code == 401

    english = client.put(base, headers=headers(), json={
        "country": "sa", "language": "en",
        "title": "  Red white cotton shemagh  ",
        "description": "  Traditional cotton shemagh for everyday wear.  ",
        "bullet_points": ["100% cotton", "Lightweight fabric"],
    })
    assert english.status_code == 200, english.text
    first = english.json()
    assert first["title"] == "Red white cotton shemagh"
    assert first["bullet_points"] == ["100% cotton", "Lightweight fabric"]
    assert first["status"] == "draft" and first["revision"] == 1
    assert first["platform_submission_status"] == "not_submitted"

    updated = client.put(base, headers=headers(), json={
        "country": "sa", "language": "en",
        "title": "Premium red white cotton shemagh",
        "description": "Premium cotton shemagh with a traditional red and white pattern.",
        "bullet_points": ["Natural cotton", "Traditional pattern"],
    })
    assert updated.status_code == 200
    assert updated.json()["revision"] == 2
    assert updated.json()["status"] == "draft"

    arabic = client.put(base, headers=headers(), json={
        "country": "sa", "language": "ar",
        "title": "شماغ قطني أحمر وأبيض",
        "description": "شماغ قطني بنقشة تقليدية للاستخدام اليومي.",
        "bullet_points": ["قطن طبيعي", "نسيج خفيف"],
    })
    assert arabic.status_code == 200, arabic.text
    listed = client.get(base, headers=headers())
    assert listed.status_code == 200
    assert {(row["country"], row["language"]) for row in listed.json()} == {
        ("sa", "en"), ("sa", "ar")
    }

    readiness = client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"product_id": product["id"], "country": "sa"})
    assert readiness.status_code == 200
    coverage = readiness.json()["items"][0]["localized_content_coverage"]
    assert coverage["missing_languages"] == []
    assert {row["language"] for row in coverage["present_pairs"]} == {"en", "ar"}

    ae_readiness = client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"product_id": product["id"], "country": "ae"})
    assert ae_readiness.status_code == 200
    assert ae_readiness.json()["items"][0]["localized_content_coverage"]["missing_languages"] == ["en", "ar"]

    assert client.put(base, headers=headers(), json={
        "country": "uk", "language": "en", "title": "Invalid",
        "description": "Invalid country must fail.",
    }).status_code == 422
    assert client.put(base, headers=headers(), json={
        "country": "sa", "language": "fr", "title": "Invalid",
        "description": "Invalid language must fail.",
    }).status_code == 422
    assert client.put(base, headers=headers(), json={
        "country": "sa", "language": "en", "title": "Invalid",
        "description": "Duplicate bullets.", "bullet_points": ["same", " same "],
    }).status_code == 422

    events = client.get("/api/v1/audit-events", headers=headers()).json()
    actions = [row["action"] for row in events]
    assert "product.localized_content.created" in actions
    assert "product.localized_content.updated" in actions


def test_product_image_assets_are_registered_safely_and_reflected_in_readiness(client):
    product = make_product(client, "IMAGE-ASSET-001")
    base = f"/api/v1/products/{product['id']}/image-assets"
    payload = {
        "asset_ref": "front-main",
        "image_url": "https://cdn.example.com/products/front-main.jpg",
        "alt_text": "Front view of red and white cotton shemagh",
        "country": "sa", "role": "primary", "sort_order": 0,
    }
    unauthorized = client.put(base, json=payload)
    assert unauthorized.status_code == 401

    created = client.put(base, headers=headers(), json=payload)
    assert created.status_code == 200, created.text
    row = created.json()
    assert row["asset_ref"] == "front-main"
    assert row["revision"] == 1
    assert row["remote_image_verified"] is False

    duplicate_primary = client.put(base, headers=headers(), json={
        **payload, "asset_ref": "front-second",
        "image_url": "https://cdn.example.com/products/front-second.jpg",
    })
    assert duplicate_primary.status_code == 409

    updated = client.put(base, headers=headers(), json={
        **payload, "image_url": "https://cdn.example.com/products/front-v2.jpg",
        "alt_text": "Updated front view of red and white cotton shemagh",
    })
    assert updated.status_code == 200
    assert updated.json()["revision"] == 2

    gallery = client.put(base, headers=headers(), json={
        "asset_ref": "detail-one",
        "image_url": "https://cdn.example.com/products/detail-one.jpg",
        "alt_text": "Close-up detail of cotton fabric",
        "country": "all", "role": "gallery", "sort_order": 1,
    })
    assert gallery.status_code == 200
    listed = client.get(base, headers=headers(), params={"country": "sa"})
    assert listed.status_code == 200
    assert [item["asset_ref"] for item in listed.json()] == ["front-main", "detail-one"]

    readiness = client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"product_id": product["id"], "country": "sa"})
    item = readiness.json()["items"][0]
    assert item["image_assets_status"] == "registered"
    assert item["image_asset_count"] == 2
    assert item["image_assets_verified"] is False
    ae = client.get("/api/v1/products/listing-readiness",
        headers=headers(), params={"product_id": product["id"], "country": "ae"})
    assert ae.json()["items"][0]["image_assets_status"] == "registered"
    assert ae.json()["items"][0]["image_asset_count"] == 1

    for unsafe in (
        "http://cdn.example.com/image.jpg",
        "https://localhost/image.jpg",
        "https://127.0.0.1/image.jpg",
        "https://192.168.1.10/image.jpg",
        "https://user:pass@cdn.example.com/image.jpg",
        "https://cdn.example.com/image.jpg#fragment",
    ):
        invalid = client.put(base, headers=headers(), json={
            **payload, "asset_ref": "unsafe-" + str(abs(hash(unsafe))),
            "image_url": unsafe, "role": "gallery",
        })
        assert invalid.status_code == 422, (unsafe, invalid.text)

    events = client.get("/api/v1/audit-events", headers=headers()).json()
    actions = [row["action"] for row in events]
    assert "product.image_asset.created" in actions
    assert "product.image_asset.updated" in actions


def test_profit_calculation_defaults_by_market_and_returns_break_even(client):
    sa = client.post("/api/v1/profit/calculate", headers=headers(), json={
        "name": "KSA test", "sku": "GHUTRAH-RED-55", "country": "sa",
        "selling_price": "99", "purchase_cost": "40", "referral_fee_rate": "0.15",
        "fulfilment_fee": "10"
    })
    ae = client.post("/api/v1/profit/calculate", headers=headers(), json={
        "name": "UAE test", "sku": "GHUTRAH-WHITE-55", "country": "ae",
        "selling_price": "99", "purchase_cost": "40", "referral_fee_rate": "0.15"
    })
    assert sa.status_code == 200 and sa.json()["currency"] == "SAR"
    assert sa.json()["estimated_output_vat"] == "12.91"
    assert ae.status_code == 200 and ae.json()["currency"] == "AED"
    assert ae.json()["estimated_output_vat"] == "4.71"
    assert sa.json()["estimated_break_even_price"] is not None


def test_ksa_fbn_fee_estimator_auto_classifies_and_adds_packaging_weight(client):
    headers_ = headers()
    payload = {
        "selling_price": "99", "product_physical_weight_kg": "0.18",
        "length_cm": "30", "width_cm": "25", "height_cm": "2",
        "storage_days": 30, "referral_fee_rate": "0.27", "packaging_service": "polybag"
    }
    response = client.post("/api/v1/profit/ksa-fbn-fee-estimate", headers=headers_, json=payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["classification"]["size_tier"] == "standard_parcel"
    assert data["classification"]["packaging_material_weight_kg"] == "0.100"
    assert data["classification"]["unrounded_shipping_weight_kg"] == "0.280"
    assert data["classification"]["shipping_weight_kg"] == "0.30"
    assert data["estimated_referral_fee"] == "26.73"
    assert data["estimated_outbound_fee"] == "9.50"
    assert data["estimated_packaging_service_fee"] == "0.80"
    assert data["estimated_monthly_storage_fee"] == "0.15"
    assert data["estimated_known_fbn_fees_ex_vat"] == "37.18"
    assert data["fee_vat_included"] is False

    envelope = client.post("/api/v1/profit/ksa-fbn-fee-estimate", headers=headers_, json={
        **payload, "length_cm": "30", "width_cm": "22", "height_cm": "2"
    })
    assert envelope.status_code == 200, envelope.text
    envelope_data = envelope.json()
    assert envelope_data["classification"]["size_tier"] == "standard_envelope"
    assert envelope_data["classification"]["packaging_material_weight_kg"] == "0.040"
    assert envelope_data["classification"]["shipping_weight_kg"] == "0.20"
    assert envelope_data["estimated_outbound_fee"] == "8.20"

    mismatch = client.post("/api/v1/profit/ksa-fbn-fee-estimate", headers=headers_, json={
        **payload, "size_tier": "standard_envelope"
    })
    assert mismatch.status_code == 200
    assert mismatch.json()["classification"]["size_tier"] == "standard_parcel"
    assert mismatch.json()["classification"]["manual_size_tier_mismatch"] == "standard_envelope"


def test_ksa_fbn_fee_estimator_rejects_weight_tier_and_asp_boundaries(client):
    headers_ = headers()
    payload = {
        "selling_price": "99", "product_physical_weight_kg": "0.49",
        "length_cm": "30", "width_cm": "22", "height_cm": "2",
        "storage_days": 30, "packaging_service": "none"
    }
    too_heavy = client.post("/api/v1/profit/ksa-fbn-fee-estimate", headers=headers_, json=payload)
    assert too_heavy.status_code == 422
    assert too_heavy.json()["detail"]["code"] == "FBN_PACKAGING_TIER_WEIGHT_EXCEEDED"

    boundary = client.post("/api/v1/profit/ksa-fbn-fee-estimate", headers=headers_, json={
        **payload, "product_physical_weight_kg": "0.18", "selling_price": "25"
    })
    assert boundary.status_code == 422
    assert boundary.json()["detail"]["code"] == "FBN_ASP_BOUNDARY_REQUIRES_CONFIRMATION"

    legacy = client.post("/api/v1/profit/ksa-fbn-fee-estimate", headers=headers_, json={
        "selling_price": "99", "shipping_weight_kg": "0.30", "size_tier": "standard_parcel",
        "length_cm": "30", "width_cm": "25", "height_cm": "2", "storage_days": 30,
        "packaging_service": "none"
    })
    assert legacy.status_code == 200
    assert legacy.json()["classification"]["weight_source"] == "seller_lab_vms_confirmed_legacy_input"



def test_profit_scenario_is_persisted_and_audited(client):
    payload = {"name": "First batch red", "sku": "GHUTRAH-RED-55", "country": "sa",
               "selling_price": "89", "purchase_cost": "40", "inbound_shipping_cost": "4",
               "customs_cost": "2", "referral_fee_rate": "0.15", "fulfilment_fee": "9"}
    created = client.post("/api/v1/profit/scenarios", headers=headers(), json=payload)
    assert created.status_code == 201
    assert created.json()["result"]["currency"] == "SAR"
    rows = client.get("/api/v1/profit/scenarios", headers=headers())
    assert rows.status_code == 200 and len(rows.json()) == 1
    events = client.get("/api/v1/audit-events", headers=headers()).json()
    assert any(x["action"] == "profit_scenario.created" for x in events)


def test_profit_rejects_negative_costs_and_invalid_market(client):
    invalid_cost = client.post("/api/v1/profit/calculate", headers=headers(), json={
        "name": "bad", "sku": "SKU-1", "country": "sa", "selling_price": "20", "purchase_cost": "-1"
    })
    invalid_market = client.post("/api/v1/profit/calculate", headers=headers(), json={
        "name": "bad", "sku": "SKU-1", "country": "us", "selling_price": "20", "purchase_cost": "1"
    })
    assert invalid_cost.status_code == 422
    assert invalid_market.status_code == 422


def test_fbn_inbound_plan_has_manual_seller_lab_lifecycle(client):
    product = make_product(client)
    payload = {"plan_no": "FBN-KSA-2026-001", "country": "sa",
               "lines": [{"product_id": product["id"], "quantity": 10}]}
    created = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json=payload)
    assert created.status_code == 201
    plan = created.json()
    assert plan["total_units"] == 10
    assert plan["workflow_boundary"].startswith("LOCAL_PREPARATION_ONLY")

    not_ready = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
                            headers=headers(), json={"status": "ready_for_seller_lab"})
    assert not_ready.status_code == 409
    assert not_ready.json()["detail"]["code"] == "FBN_PLAN_NOT_READY"

    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "FBN test supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-FBN-TEST-001", "supplier_id": supplier["id"], "currency": "CNY",
        "lines": [{"product_id": product["id"], "quantity": 10, "unit_cost": "28"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers())
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
                           headers={**headers(), "Idempotency-Key": "FBN-RECEIPT-001"},
                           json={"lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 10}]})
    assert received.status_code == 200

    ready = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
                        headers=headers(), json={"status": "ready_for_seller_lab"})
    assert ready.status_code == 200
    missing_ref = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
                              headers=headers(), json={"status": "seller_lab_created"})
    assert missing_ref.status_code == 422
    missing_evidence = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "seller_lab_created",
                                  "seller_lab_asn_ref": "REAL-SELLER-LAB-ASN-001"})
    assert missing_evidence.status_code == 422
    recorded = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
                           headers=headers(), json={"status": "seller_lab_created",
                                                     "seller_lab_asn_ref": "REAL-SELLER-LAB-ASN-001",
                                                     "seller_lab_asn_evidence_ref": "seller-lab/asn-001.png"})
    assert recorded.status_code == 200
    assert recorded.json()["seller_lab_asn_ref"] == "REAL-SELLER-LAB-ASN-001"
    evidence = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/seller-lab-asn", headers=headers())
    assert evidence.status_code == 200
    assert evidence.json()["seller_lab_asn_ref"] == "REAL-SELLER-LAB-ASN-001"
    assert evidence.json()["evidence_ref"] == "seller-lab/asn-001.png"
    assert evidence.json()["manifest"] == [{
        "product_id": product["id"], "sku": product["sku"], "planned_quantity": 10
    }]
    assert "not independently verified" in evidence.json()["data_boundary"]


def test_fbn_inbound_plan_rejects_duplicate_skus_and_illegal_transitions(client):
    product = make_product(client)
    payload = {"plan_no": "FBN-KSA-2026-002", "lines": [
        {"product_id": product["id"], "quantity": 2},
        {"product_id": product["id"], "quantity": 3}
    ]}
    duplicate = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json=payload)
    assert duplicate.status_code == 422
    valid = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-KSA-2026-003", "lines": [{"product_id": product["id"], "quantity": 5}]
    })
    plan_id = valid.json()["id"]
    illegal = client.post(f"/api/v1/fbn/inbound-plans/{plan_id}/transition",
                          headers=headers(), json={"status": "grn_completed"})
    assert illegal.status_code == 409


def test_dashboard_summary_is_authenticated_and_reports_module_counts(client):
    product = make_product(client)
    response = client.get("/api/v1/dashboard/summary")
    assert response.status_code == 401
    response = client.get("/api/v1/dashboard/summary", headers=headers())
    assert response.status_code == 200
    assert response.json()["modules"]["products"] == 1
    assert response.json()["live_order_sync"] is False


def test_operational_csv_exports_are_authenticated_and_excel_friendly(client):
    product = make_product(client)
    scenario = client.post("/api/v1/profit/scenarios", headers=headers(), json={
        "name": "Export scenario", "sku": "GHUTRAH-RED-55", "country": "sa",
        "selling_price": "89", "purchase_cost": "40"
    })
    assert scenario.status_code == 201
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Export supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-EXPORT-001", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 10, "unit_cost": "28"}]
    })
    assert order.status_code == 201
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-EXPORT-001", "lines": [{"product_id": product["id"], "quantity": 10}]
    })
    assert plan.status_code == 201

    endpoints = [
        "/api/v1/reports/products.csv",
        "/api/v1/reports/purchase-orders.csv",
        "/api/v1/reports/fbn-inbound-plans.csv",
        "/api/v1/reports/profit-scenarios.csv",
    ]
    for endpoint in endpoints:
        assert client.get(endpoint).status_code == 401
        response = client.get(endpoint, headers=headers())
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment;" in response.headers["content-disposition"]
        assert response.content.startswith(b"\xef\xbb\xbf")


def test_noon_report_category_discovery_is_authenticated_and_read_only(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "list_export_categories", lambda: {
        "export_categories": [{"export_category_code": "SELLER_SALES", "params": {"date_range": "required"}}]
    })
    assert client.get("/api/v1/noon/reports/categories").status_code == 401
    response = client.get("/api/v1/noon/reports/categories", headers=headers())
    assert response.status_code == 200
    assert response.json()["export_categories"][0]["export_category_code"] == "SELLER_SALES"


def test_noon_report_export_creation_requires_explicit_confirmation_and_is_audited(client, monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(main, "create_export", lambda category, params: (
        calls.append((category, params)) or {"export_code": "EXP-TEST-001", "export_status": "REQUESTED"}
    ))
    payload = {"export_category_code": "SELLER_SALES", "params": {"from_date": "2026-12-01"}}
    denied = client.post("/api/v1/noon/reports/exports", headers=headers(), json=payload)
    assert denied.status_code == 409
    assert calls == []
    created = client.post("/api/v1/noon/reports/exports", headers=headers(), json={**payload, "confirm": True})
    assert created.status_code == 201
    assert created.json()["export_code"] == "EXP-TEST-001"
    assert calls == [("SELLER_SALES", {"from_date": "2026-12-01"})]
    rows = client.get("/api/v1/noon/reports/exports", headers=headers())
    assert rows.status_code == 200 and rows.json()[0]["export_code"] == "EXP-TEST-001"
    events = client.get("/api/v1/audit-events", headers=headers()).json()
    assert any(x["action"] == "noon.report_export.created" for x in events)


def test_noon_report_export_refresh_updates_status_and_returns_download_url(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "create_export", lambda category, params: {
        "export_code": "EXP-TEST-002", "export_status": "REQUESTED"
    })
    created = client.post("/api/v1/noon/reports/exports", headers=headers(), json={
        "export_category_code": "SELLER_SALES", "params": {}, "confirm": True
    })
    assert created.status_code == 201
    monkeypatch.setattr(main, "get_export_status", lambda code: {
        "export_code": code, "export_category_code": "SELLER_SALES",
        "export_status": "COMPLETED", "download_url": "https://downloads.example.test/report.csv"
    })
    refreshed = client.post("/api/v1/noon/reports/exports/EXP-TEST-002/refresh", headers=headers())
    assert refreshed.status_code == 200
    assert refreshed.json()["export_status"] == "COMPLETED"
    assert refreshed.json()["download_url"] == "https://downloads.example.test/report.csv"
    rows = client.get("/api/v1/noon/reports/exports", headers=headers()).json()
    assert rows[0]["export_status"] == "COMPLETED"



def _seed_fbn_inventory(client, product_id, quantity, adjustment_no):
    created = client.post("/api/v1/inventory/adjustments", headers=headers(), json={
        "adjustment_no": adjustment_no, "product_id": product_id,
        "quantity_delta": quantity, "reason": "FBN inbound test stock"
    })
    assert created.status_code == 201, created.text
    approved = client.post(f"/api/v1/inventory/adjustments/{created.json()['id']}/approve", headers=headers())
    assert approved.status_code == 200, approved.text


def _record_fbn_dispatch_handover(client, plan_id, ref=None):
    ref = ref or f"FBN-HANDOVER-EVIDENCE-{plan_id}"
    return client.post(f"/api/v1/fbn/inbound-plans/{plan_id}/dispatch-handover",
        headers=headers(), json={
            "handover_ref": ref,
            "carrier_name": "Test Carrier",
            "tracking_number": "TRACK-" + ref,
            "handed_over_at": "2026-12-29T12:00:00+08:00",
            "evidence_ref": "proofs/" + ref + ".pdf",
            "notes": "Carrier pickup record"
        })


def _move_fbn_plan_to_receiving(client, plan_id):
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {"seller_lab_asn_ref": f"ASN-GRN-TEST-{plan_id}", "seller_lab_asn_evidence_ref": f"seller-lab/ASN-GRN-TEST-{plan_id}.png"}),
    ]:
        response = client.post(f"/api/v1/fbn/inbound-plans/{plan_id}/transition",
                               headers=headers(), json={"status": status, **extra})
        assert response.status_code == 200, response.text
    evidence = _record_fbn_dispatch_handover(client, plan_id)
    assert evidence.status_code == 201, evidence.text
    for status in ("handed_over", "receiving"):
        response = client.post(f"/api/v1/fbn/inbound-plans/{plan_id}/transition",
                               headers=headers(), json={"status": status})
        assert response.status_code == 200, response.text


def test_fbn_grn_reconciliation_requires_exact_quantity_and_all_skus(client):
    product_a = make_product(client, "GRN-SKU-A")
    product_b = make_product(client, "GRN-SKU-B")
    _seed_fbn_inventory(client, product_a["id"], 10, "GRN-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 5, "GRN-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-GRN-001", "lines": [
            {"product_id": product_a["id"], "quantity": 10},
            {"product_id": product_b["id"], "quantity": 5},
        ]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    incomplete = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product_a["id"], "accepted_quantity": 9,
            "rejected_quantity": 0, "unidentified_quantity": 0
        }]})
    assert incomplete.status_code == 422
    wrong_total = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [
            {"product_id": product_a["id"], "accepted_quantity": 9, "rejected_quantity": 0, "unidentified_quantity": 0},
            {"product_id": product_b["id"], "accepted_quantity": 5, "rejected_quantity": 0, "unidentified_quantity": 0},
        ]})
    assert wrong_total.status_code == 422
    payload = {"lines": [
        {"product_id": product_a["id"], "accepted_quantity": 9, "rejected_quantity": 1, "unidentified_quantity": 0, "notes": "One damaged"},
        {"product_id": product_b["id"], "accepted_quantity": 4, "rejected_quantity": 0, "unidentified_quantity": 1},
    ]}
    saved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
                        headers=headers(), json=payload)
    assert saved.status_code == 201, saved.text
    assert saved.json()["complete"] is True
    assert saved.json()["totals"] == {"planned": 15, "accepted": 13, "rejected": 1, "unidentified": 1, "identified_accepted": 0, "identified_rejected": 0, "resolution_count": 0}
    duplicate = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
                            headers=headers(), json={"lines": list(reversed(payload["lines"]))})
    assert duplicate.status_code == 200
    assert duplicate.json()["already_recorded"] is True
    changed_payload = {"lines": [dict(line) for line in payload["lines"]]}
    changed_payload["lines"][0]["accepted_quantity"] = 8
    changed_payload["lines"][0]["rejected_quantity"] = 2
    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
                           headers=headers(), json=changed_payload)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "FBN_GRN_SUBMISSION_CONFLICT"
    blocked_unresolved = client.post("/api/v1/fbn/inbound-plans/" + str(plan["id"]) + "/transition",
        headers=headers(), json={"status": "grn_completed"})
    assert blocked_unresolved.status_code == 409
    assert blocked_unresolved.json()["detail"]["code"] == "FBN_GRN_UNIDENTIFIED_REMAINS"
    resolved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"resolution_ref": "GRN-RESOLVE-REPLAY-01",
        "product_id": product_b["id"], "outcome": "identified_accepted", "quantity": 1})
    assert resolved.status_code == 200
    replay_after_resolution = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json=payload)
    assert replay_after_resolution.status_code == 200
    assert replay_after_resolution.json()["already_recorded"] is True
    resolved_line = next(line for line in replay_after_resolution.json()["lines"]
                         if line["product_id"] == product_b["id"])
    assert resolved_line["accepted_quantity"] == 5
    assert resolved_line["unidentified_quantity"] == 0
    completed = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
                            headers=headers(), json={"status": "grn_completed"})
    assert completed.status_code == 200


def test_fbn_grn_completion_is_blocked_until_reconciliation_exists(client):
    product = make_product(client, "GRN-SKU-C")
    _seed_fbn_inventory(client, product["id"], 3, "GRN-STOCK-C")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-GRN-002", "lines": [{"product_id": product["id"], "quantity": 3}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    denied = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
                         headers=headers(), json={"status": "grn_completed"})
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "FBN_GRN_RECONCILIATION_REQUIRED"
    assert client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
                      headers=headers()).json()["complete"] is False



def test_purchase_order_draft_can_be_cancelled_without_stock_movement(client):
    product = make_product(client, "PO-CANCEL-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO cancellation supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-CANCEL-001", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 10, "unit_cost": "12.50"}]
    }).json()
    before = client.get("/api/v1/inventory", headers=headers()).json()
    cancelled = client.post(f"/api/v1/purchase-orders/{order['id']}/cancel", headers=headers())
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    repeated = client.post(f"/api/v1/purchase-orders/{order['id']}/cancel", headers=headers())
    assert repeated.status_code == 409
    after = client.get("/api/v1/inventory", headers=headers()).json()
    assert after == before
    events = client.get("/api/v1/audit-events", headers=headers()).json()
    assert any(event["action"] == "purchase_order.cancelled" for event in events)


def test_purchase_order_cannot_be_cancelled_after_approval_or_receipt(client):
    product = make_product(client, "PO-LOCK-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO locked supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-LOCK-001", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 2, "unit_cost": "8"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    approved = client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers())
    assert approved.status_code == 200
    denied = client.post(f"/api/v1/purchase-orders/{order['id']}/cancel", headers=headers())
    assert denied.status_code == 409
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-LOCK-RECEIPT-1"},
        json={"lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 2}]})
    assert received.status_code == 200
    denied_after_receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/cancel", headers=headers())
    assert denied_after_receipt.status_code == 409


def test_purchase_order_rejects_duplicate_sku_lines(client):
    product = make_product(client, "PO-DUP-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO duplicate supplier", "country": "China"
    }).json()
    response = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-DUP-001", "supplier_id": supplier["id"],
        "lines": [
            {"product_id": product["id"], "quantity": 1, "unit_cost": "8"},
            {"product_id": product["id"], "quantity": 2, "unit_cost": "9"}
        ]
    })
    assert response.status_code == 422



def test_fbn_readiness_preflight_accounts_for_other_active_plans(client):
    product = make_product(client, "FBN-RESERVED-SKU")
    _seed_fbn_inventory(client, product["id"], 10, "FBN-RESERVED-STOCK")
    first = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RESERVE-001", "lines": [{"product_id": product["id"], "quantity": 7}]
    }).json()
    second = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RESERVE-002", "lines": [{"product_id": product["id"], "quantity": 5}]
    }).json()
    first_ready = client.get(f"/api/v1/fbn/inbound-plans/{first['id']}/readiness", headers=headers())
    assert first_ready.status_code == 200
    assert first_ready.json()["ready"] is True
    first_transition = client.post(f"/api/v1/fbn/inbound-plans/{first['id']}/transition",
        headers=headers(), json={"status": "ready_for_seller_lab"})
    assert first_transition.status_code == 200
    second_ready = client.get(f"/api/v1/fbn/inbound-plans/{second['id']}/readiness", headers=headers())
    assert second_ready.status_code == 200
    assert second_ready.json()["ready"] is False
    assert second_ready.json()["lines"][0]["reserved_by_other_plans"] == 7
    denied = client.post(f"/api/v1/fbn/inbound-plans/{second['id']}/transition",
        headers=headers(), json={"status": "ready_for_seller_lab"})
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "FBN_PLAN_NOT_READY"


def test_fbn_readiness_reports_dimensions_and_inventory_without_mutating_state(client):
    product = make_product(client, "FBN-READINESS-DETAIL")
    _seed_fbn_inventory(client, product["id"], 4, "FBN-READINESS-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-READINESS-DETAIL-001", "lines": [{"product_id": product["id"], "quantity": 3}]
    }).json()
    before = client.get("/api/v1/inventory/movements", headers=headers()).json()
    report = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/readiness", headers=headers())
    assert report.status_code == 200
    assert report.json()["ready"] is True
    line = report.json()["lines"][0]
    assert line["on_hand"] == 4
    assert line["available_for_plan"] == 4
    assert line["planned_quantity"] == 3
    after = client.get("/api/v1/inventory/movements", headers=headers()).json()
    assert after == before



def test_fbn_handover_decrements_local_stock_and_releases_plan_reservation(client):
    product = make_product(client, "FBN-HANDOVER-STOCK")
    _seed_fbn_inventory(client, product["id"], 10, "FBN-HANDOVER-SEED")
    first = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-HANDOVER-001", "lines": [{"product_id": product["id"], "quantity": 6}]
    }).json()
    second = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-HANDOVER-002", "lines": [{"product_id": product["id"], "quantity": 4}]
    }).json()
    ready = client.post(f"/api/v1/fbn/inbound-plans/{first['id']}/transition",
        headers=headers(), json={"status": "ready_for_seller_lab"})
    assert ready.status_code == 200
    second_readiness = client.get(f"/api/v1/fbn/inbound-plans/{second['id']}/readiness", headers=headers()).json()
    assert second_readiness["lines"][0]["reserved_by_other_plans"] == 6
    assert second_readiness["lines"][0]["available_for_plan"] == 4
    created = client.post(f"/api/v1/fbn/inbound-plans/{first['id']}/transition",
        headers=headers(), json={"status": "seller_lab_created", "seller_lab_asn_ref": "ASN-HANDOVER-001", "seller_lab_asn_evidence_ref": "seller-lab/ASN-HANDOVER-001.png"})
    assert created.status_code == 200
    evidence = _record_fbn_dispatch_handover(client, first["id"], "FBN-HANDOVER-STOCK-EVIDENCE")
    assert evidence.status_code == 201, evidence.text
    handed_over = client.post(f"/api/v1/fbn/inbound-plans/{first['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert handed_over.status_code == 200, handed_over.text
    movements = client.get("/api/v1/inventory/movements", headers=headers(), params={"product_id": product["id"]}).json()
    handover_rows = [row for row in movements["items"] if row["movement_type"] == "fbn_handover"]
    assert len(handover_rows) == 1
    assert handover_rows[0]["quantity_delta"] == -6
    second_after = client.get(f"/api/v1/fbn/inbound-plans/{second['id']}/readiness", headers=headers()).json()
    assert second_after["lines"][0]["reserved_by_other_plans"] == 0
    assert second_after["lines"][0]["on_hand"] == 4
    assert second_after["ready"] is True
    repeated = client.post(f"/api/v1/fbn/inbound-plans/{first['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert repeated.status_code == 409
    movements_after = client.get("/api/v1/inventory/movements", headers=headers(), params={"product_id": product["id"]}).json()
    assert len([row for row in movements_after["items"] if row["movement_type"] == "fbn_handover"]) == 1


def test_fbn_handover_rechecks_stock_before_committing_ledger_movement(client):
    product = make_product(client, "FBN-HANDOVER-RECHECK")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-HANDOVER-RECHECK-SEED")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-HANDOVER-RECHECK-001", "lines": [{"product_id": product["id"], "quantity": 5}]
    }).json()
    for status, extra in [("ready_for_seller_lab", {}), ("seller_lab_created", {"seller_lab_asn_ref": "ASN-RECHECK-001", "seller_lab_asn_evidence_ref": "seller-lab/ASN-RECHECK-001.png"})]:
        response = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert response.status_code == 200, response.text
    evidence = _record_fbn_dispatch_handover(client, plan["id"], "FBN-HANDOVER-RECHECK-EVIDENCE")
    assert evidence.status_code == 201, evidence.text
    # Simulate a stock decrease after readiness was approved but before handover.
    changed = client.post("/api/v1/inventory/adjustments", headers=headers(), json={
        "adjustment_no": "FBN-HANDOVER-RECHECK-LOSS", "product_id": product["id"],
        "quantity_delta": -2, "reason": "Stock discrepancy before handover"
    }).json()
    approved = client.post(f"/api/v1/inventory/adjustments/{changed['id']}/approve", headers=headers())
    assert approved.status_code == 200
    denied = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "FBN_HANDOVER_STOCK_CHANGED"
    after = client.get("/api/v1/inventory/movements", headers=headers(), params={"product_id": product["id"]}).json()
    assert not any(row["movement_type"] == "fbn_handover" for row in after["items"])



def test_fbn_handover_and_manual_adjustment_share_stock_guard(client):
    product = make_product(client, "FBN-LOCK-SKU")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-LOCK-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-LOCK-001", "lines": [{"product_id": product["id"], "quantity": 4}]
    }).json()
    for status, extra in [("ready_for_seller_lab", {}),
                          ("seller_lab_created", {"seller_lab_asn_ref": "ASN-LOCK-001", "seller_lab_asn_evidence_ref": "seller-lab/ASN-LOCK-001.png"})]:
        response = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert response.status_code == 200, response.text
    evidence = _record_fbn_dispatch_handover(client, plan["id"], "FBN-LOCK-EVIDENCE")
    assert evidence.status_code == 201, evidence.text
    adjustment = client.post("/api/v1/inventory/adjustments", headers=headers(), json={
        "adjustment_no": "FBN-LOCK-LOSS", "product_id": product["id"],
        "quantity_delta": -2, "reason": "Counted shortage"
    }).json()
    handed_over = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert handed_over.status_code == 200, handed_over.text
    approval = client.post(f"/api/v1/inventory/adjustments/{adjustment['id']}/approve", headers=headers())
    assert approval.status_code == 409
    inventory = client.get("/api/v1/inventory/movements", headers=headers(), params={"product_id": product["id"]}).json()
    assert sum(row["quantity_delta"] for row in inventory["items"]) == 1


def test_manual_adjustment_before_handover_blocks_insufficient_fbn_transfer(client):
    product = make_product(client, "FBN-LOCK-REVERSE")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-LOCK-REVERSE-SEED")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-LOCK-REVERSE-001", "lines": [{"product_id": product["id"], "quantity": 4}]
    }).json()
    for status, extra in [("ready_for_seller_lab", {}),
                          ("seller_lab_created", {"seller_lab_asn_ref": "ASN-LOCK-REVERSE", "seller_lab_asn_evidence_ref": "seller-lab/ASN-LOCK-REVERSE.png"})]:
        response = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert response.status_code == 200, response.text
    evidence = _record_fbn_dispatch_handover(client, plan["id"], "FBN-LOCK-REVERSE-EVIDENCE")
    assert evidence.status_code == 201, evidence.text
    adjustment = client.post("/api/v1/inventory/adjustments", headers=headers(), json={
        "adjustment_no": "FBN-LOCK-REVERSE-LOSS", "product_id": product["id"],
        "quantity_delta": -2, "reason": "Counted shortage before handover"
    }).json()
    approved = client.post(f"/api/v1/inventory/adjustments/{adjustment['id']}/approve", headers=headers())
    assert approved.status_code == 200
    handed_over = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert handed_over.status_code == 409
    assert handed_over.json()["detail"]["code"] == "FBN_HANDOVER_STOCK_CHANGED"
    inventory = client.get("/api/v1/inventory/movements", headers=headers(), params={"product_id": product["id"]}).json()
    assert sum(row["quantity_delta"] for row in inventory["items"]) == 3



def test_fbn_grn_csv_export_contains_reconciled_and_pending_skus(client):
    product_a = make_product(client, "GRN-CSV-A")
    product_b = make_product(client, "GRN-CSV-B")
    _seed_fbn_inventory(client, product_a["id"], 3, "GRN-CSV-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 2, "GRN-CSV-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-GRN-CSV-001", "country": "sa", "lines": [
            {"product_id": product_a["id"], "quantity": 3},
            {"product_id": product_b["id"], "quantity": 2}
        ]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    saved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [
            {"product_id": product_a["id"], "accepted_quantity": 2, "rejected_quantity": 1,
             "unidentified_quantity": 0, "notes": "Damaged carton"},
            {"product_id": product_b["id"], "accepted_quantity": 2, "rejected_quantity": 0,
             "unidentified_quantity": 0}
        ]})
    assert saved.status_code == 201
    response = client.get("/api/v1/reports/fbn-grn-reconciliation.csv", headers=headers())
    assert response.status_code == 200
    assert "noon-fbn-grn-reconciliation.csv" in response.headers["content-disposition"]
    assert "FBN-GRN-CSV-001" in response.text
    assert "GRN-CSV-A" in response.text
    assert "Damaged carton" in response.text
    assert "GRN-CSV-B" in response.text
    filtered = client.get(f"/api/v1/reports/fbn-grn-reconciliation.csv?plan_id={plan['id']}", headers=headers())
    assert filtered.status_code == 200
    assert filtered.text.count("FBN-GRN-CSV-001") == 2
    missing = client.get("/api/v1/reports/fbn-grn-reconciliation.csv?plan_id=999999", headers=headers())
    assert missing.status_code == 404


def test_landed_cost_allocation_preserves_every_cost_cent(client):
    response = client.post("/api/v1/procurement/landed-cost/allocate", headers=headers(), json={
        "currency": "SAR", "allocation_basis": "value",
        "shipping_cost": "10.01", "customs_cost": "3.33", "handling_cost": "1.00",
        "lines": [
            {"sku": "SCARF-A", "quantity": 2, "purchase_unit_cost": "10.00"},
            {"sku": "SCARF-B", "quantity": 1, "purchase_unit_cost": "30.00"}
        ]
    })
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["totals"]["purchase"] == "50.00"
    assert data["totals"]["shared_cost"] == "14.34"
    assert data["totals"]["landed"] == "64.34"
    assert sum(Decimal(row["allocated_shipping"]) for row in data["lines"]) == Decimal("10.01")
    assert sum(Decimal(row["allocated_customs"]) for row in data["lines"]) == Decimal("3.33")
    assert sum(Decimal(row["allocated_handling"]) for row in data["lines"]) == Decimal("1.00")
    assert sum(Decimal(row["landed_total"]) for row in data["lines"]) == Decimal("64.34")


def test_landed_cost_allocation_supports_weight_and_quantity_bases(client):
    weighted = client.post("/api/v1/procurement/landed-cost/allocate", headers=headers(), json={
        "allocation_basis": "weight", "shipping_cost": "9.00",
        "lines": [
            {"sku": "LIGHT", "quantity": 2, "purchase_unit_cost": "5", "unit_weight_kg": "0.1"},
            {"sku": "HEAVY", "quantity": 1, "purchase_unit_cost": "5", "unit_weight_kg": "0.8"}
        ]
    })
    assert weighted.status_code == 200, weighted.text
    rows = {row["sku"]: row for row in weighted.json()["lines"]}
    assert rows["LIGHT"]["allocated_shipping"] == "1.80"
    assert rows["HEAVY"]["allocated_shipping"] == "7.20"
    by_quantity = client.post("/api/v1/procurement/landed-cost/allocate", headers=headers(), json={
        "allocation_basis": "quantity", "shipping_cost": "9.00",
        "lines": [
            {"sku": "QTY-A", "quantity": 2, "purchase_unit_cost": "0"},
            {"sku": "QTY-B", "quantity": 1, "purchase_unit_cost": "0"}
        ]
    })
    assert by_quantity.status_code == 200
    assert [row["allocated_shipping"] for row in by_quantity.json()["lines"]] == ["6.00", "3.00"]


def test_landed_cost_allocation_rejects_ambiguous_inputs(client):
    duplicate = client.post("/api/v1/procurement/landed-cost/allocate", headers=headers(), json={
        "shipping_cost": "1.00", "lines": [
            {"sku": "DUP", "quantity": 1, "purchase_unit_cost": "1"},
            {"sku": "dup", "quantity": 1, "purchase_unit_cost": "1"}
        ]
    })
    assert duplicate.status_code == 422
    missing_weight = client.post("/api/v1/procurement/landed-cost/allocate", headers=headers(), json={
        "allocation_basis": "weight", "shipping_cost": "1.00",
        "lines": [{"sku": "NO-WEIGHT", "quantity": 1, "purchase_unit_cost": "1"}]
    })
    assert missing_weight.status_code == 422
    zero_value = client.post("/api/v1/procurement/landed-cost/allocate", headers=headers(), json={
        "allocation_basis": "value", "shipping_cost": "1.00",
        "lines": [{"sku": "ZERO", "quantity": 1, "purchase_unit_cost": "0"}]
    })
    assert zero_value.status_code == 422


def test_fbn_rejected_return_restores_only_physically_returned_stock_and_is_idempotent(client):
    product = make_product(client, "FBN-RETURN-SKU")
    _seed_fbn_inventory(client, product["id"], 4, "FBN-RETURN-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-001", "lines": [{"product_id": product["id"], "quantity": 4}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 2,
            "rejected_quantity": 2, "unidentified_quantity": 0
        }]})
    assert grn.status_code == 201
    completed = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "grn_completed"})
    assert completed.status_code == 200
    payload = {"return_ref": "RMA-RETURN-001", "lines": [{"product_id": product["id"], "quantity": 1}]}
    returned = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=payload)
    assert returned.status_code == 200, returned.text
    assert returned.json()["already_recorded"] is False
    retried = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=payload)
    assert retried.status_code == 200
    assert retried.json()["already_recorded"] is True
    movements = client.get("/api/v1/inventory/movements", headers=headers(),
        params={"product_id": product["id"]}).json()
    assert sum(row["quantity_delta"] for row in movements["items"]) == 1


def test_fbn_rejected_return_cannot_exceed_grn_rejected_quantity(client):
    product = make_product(client, "FBN-RETURN-LIMIT")
    _seed_fbn_inventory(client, product["id"], 3, "FBN-RETURN-LIMIT-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-LIMIT-001", "lines": [{"product_id": product["id"], "quantity": 3}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 1,
            "rejected_quantity": 2, "unidentified_quantity": 0
        }]})
    assert grn.status_code == 201
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "RMA-LIMIT-001",
            "lines": [{"product_id": product["id"], "quantity": 1}]})
    assert first.status_code == 200
    excess = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "RMA-LIMIT-002",
            "lines": [{"product_id": product["id"], "quantity": 2}]})
    assert excess.status_code == 409
    assert excess.json()["detail"]["code"] == "FBN_REJECTED_RETURN_EXCEEDS_GRN"


def test_fbn_rejected_return_requires_grn_and_plan_sku(client):
    product = make_product(client, "FBN-RETURN-GUARD")
    _seed_fbn_inventory(client, product["id"], 2, "FBN-RETURN-GUARD-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-GUARD-001", "lines": [{"product_id": product["id"], "quantity": 2}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    no_grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "RMA-NO-GRN", "lines": [{"product_id": product["id"], "quantity": 1}]})
    assert no_grn.status_code == 409
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 1,
            "rejected_quantity": 1, "unidentified_quantity": 0
        }]})
    assert grn.status_code == 201
    bad_sku = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "RMA-BAD-SKU", "lines": [{"product_id": 999999, "quantity": 1}]})
    assert bad_sku.status_code == 422


def test_supplier_quotes_are_persisted_and_compared_within_currency(client):
    product = make_product(client, "QUOTE-COMPARE-SKU")
    supplier_a = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote supplier A", "country": "China"
    }).json()
    supplier_b = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote supplier B", "country": "China"
    }).json()
    payload = {
        "quote_no": "QUOTE-A-001", "supplier_id": supplier_a["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "28.50",
        "moq": 100, "lead_time_days": 12, "valid_until": "2027-01-31"
    }
    first = client.post("/api/v1/supplier-quotes", headers=headers(), json=payload)
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        **payload, "quote_no": "QUOTE-B-001", "supplier_id": supplier_b["id"],
        "unit_cost": "27.90", "moq": 200, "lead_time_days": 15
    })
    assert second.status_code == 201, second.text
    compare = client.get(f"/api/v1/supplier-quotes/compare?product_id={product['id']}",
        headers=headers())
    assert compare.status_code == 200
    ranked = compare.json()["quotes_by_currency"]["CNY"]
    assert [row["quote_no"] for row in ranked] == ["QUOTE-B-001", "QUOTE-A-001"]
    assert ranked[0]["rank"] == 1
    assert "SAR" not in compare.json()["quotes_by_currency"]


def test_supplier_quote_comparison_never_mixes_currencies_and_filters_expired(client):
    product = make_product(client, "QUOTE-CURRENCY-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote currency supplier", "country": "China"
    }).json()
    common = {"supplier_id": supplier["id"], "product_id": product["id"],
              "moq": 1, "lead_time_days": 3}
    for quote_no, currency, cost, expiry in [
        ("QUOTE-CNY-001", "CNY", "10", "2027-01-31"),
        ("QUOTE-SAR-001", "SAR", "20", "2027-01-31"),
        ("QUOTE-OLD-001", "CNY", "1", "2025-01-01")
    ]:
        payload = {"quote_no": quote_no, "currency": currency,
                   "unit_cost": cost, "valid_until": expiry, **common}
        response = client.post("/api/v1/supplier-quotes", headers=headers(), json=payload)
        if quote_no == "QUOTE-OLD-001":
            assert response.status_code == 422
        else:
            assert response.status_code == 201
    compare = client.get(f"/api/v1/supplier-quotes/compare?product_id={product['id']}",
        headers=headers())
    data = compare.json()["quotes_by_currency"]
    assert data["CNY"][0]["unit_cost"] == "10.0000"
    assert data["SAR"][0]["unit_cost"] == "20.0000"


def test_supplier_quote_withdrawal_removes_quote_from_comparison(client):
    product = make_product(client, "QUOTE-WITHDRAW-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote withdrawal supplier", "country": "China"
    }).json()
    created = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        "quote_no": "QUOTE-WITHDRAW-001", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "9.9"
    }).json()
    withdrawn = client.post(f"/api/v1/supplier-quotes/{created['id']}/withdraw",
        headers=headers())
    assert withdrawn.status_code == 200
    repeated = client.post(f"/api/v1/supplier-quotes/{created['id']}/withdraw",
        headers=headers())
    assert repeated.status_code == 409
    compare = client.get(f"/api/v1/supplier-quotes/compare?product_id={product['id']}",
        headers=headers())
    assert compare.json()["quotes_by_currency"] == {}


def test_supplier_quote_rejects_unknown_supplier_product_and_duplicate_number(client):
    product = make_product(client, "QUOTE-VALIDATION-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote validation supplier", "country": "China"
    }).json()
    payload = {"quote_no": "QUOTE-VALIDATION-001", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "10"}
    created = client.post("/api/v1/supplier-quotes", headers=headers(), json=payload)
    assert created.status_code == 201
    duplicate = client.post("/api/v1/supplier-quotes", headers=headers(), json=payload)
    assert duplicate.status_code == 409
    missing_supplier = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        **payload, "quote_no": "QUOTE-MISSING-SUPPLIER", "supplier_id": 999999
    })
    assert missing_supplier.status_code == 404
    missing_product = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        **payload, "quote_no": "QUOTE-MISSING-PRODUCT", "product_id": 999999
    })
    assert missing_product.status_code == 404


def test_supplier_quote_creates_only_a_draft_purchase_order_at_or_above_moq(client):
    product = make_product(client, "QUOTE-PO-DRAFT-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote PO draft supplier", "country": "China"
    }).json()
    quote = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        "quote_no": "QUOTE-PO-DRAFT-001", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "18.75",
        "moq": 20, "lead_time_days": 8
    }).json()
    too_small = client.post(f"/api/v1/supplier-quotes/{quote['id']}/purchase-order-draft",
        headers=headers(), json={"order_no": "QUOTE-PO-SMALL", "quantity": 19})
    assert too_small.status_code == 422
    draft = client.post(f"/api/v1/supplier-quotes/{quote['id']}/purchase-order-draft",
        headers=headers(), json={"order_no": "QUOTE-PO-DRAFT-001", "quantity": 20})
    assert draft.status_code == 201, draft.text
    data = draft.json()
    assert data["status"] == "draft"
    assert data["currency"] == "CNY"
    assert data["total_amount"] == "375.0000"
    assert data["lines"][0]["quantity"] == 20
    assert data["lines"][0]["unit_cost"] == "18.7500"
    inventory = client.get("/api/v1/inventory", headers=headers()).json()
    assert next(row for row in inventory if row["product_id"] == product["id"])["on_hand"] == 0


def test_withdrawn_supplier_quote_cannot_create_purchase_order_draft(client):
    product = make_product(client, "QUOTE-PO-WITHDRAWN-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote PO withdrawn supplier", "country": "China"
    }).json()
    quote = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        "quote_no": "QUOTE-PO-WITHDRAWN-001", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "8"
    }).json()
    assert client.post(f"/api/v1/supplier-quotes/{quote['id']}/withdraw",
        headers=headers()).status_code == 200
    response = client.post(f"/api/v1/supplier-quotes/{quote['id']}/purchase-order-draft",
        headers=headers(), json={"order_no": "QUOTE-PO-WITHDRAWN-DRAFT", "quantity": 1})
    assert response.status_code == 409


def test_fbn_unidentified_resolution_updates_grn_totals_without_creating_local_stock(client):
    product = make_product(client, "FBN-UNIDENTIFIED-RESOLVE")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-UNIDENTIFIED-RESOLVE-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-UNIDENTIFIED-RESOLVE-001",
        "lines": [{"product_id": product["id"], "quantity": 5}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 2,
            "rejected_quantity": 1, "unidentified_quantity": 2
        }]})
    assert grn.status_code == 201
    accepted = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"resolution_ref": "RESOLVE-ACCEPT-001",
            "product_id": product["id"], "outcome": "identified_accepted", "quantity": 1})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["accepted_quantity"] == 3
    assert accepted.json()["remaining_unidentified"] == 1
    rejected = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"resolution_ref": "RESOLVE-REJECT-001",
            "product_id": product["id"], "outcome": "identified_rejected", "quantity": 1})
    assert rejected.status_code == 200
    assert rejected.json()["rejected_quantity"] == 2
    assert rejected.json()["remaining_unidentified"] == 0
    current = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers()).json()
    assert current["totals"] == {
        "planned": 5, "accepted": 3, "rejected": 2, "unidentified": 0,
        "identified_accepted": 1, "identified_rejected": 1, "resolution_count": 2
    }
    assert current["resolution_history_is_append_only"] is True
    resolved_line = next(line for line in current["lines"] if line["product_id"] == product["id"])
    assert [(item["resolution_ref"], item["outcome"], item["quantity"])
            for item in resolved_line["resolutions"]] == [
        ("RESOLVE-ACCEPT-001", "identified_accepted", 1),
        ("RESOLVE-REJECT-001", "identified_rejected", 1)
    ]
    assert resolved_line["resolutions"][0]["notes"] is None
    movements = client.get("/api/v1/inventory/movements", headers=headers(),
        params={"product_id": product["id"]}).json()
    assert sum(row["quantity_delta"] for row in movements["items"]) == 0


def test_fbn_unidentified_resolution_is_idempotent_and_rejects_over_resolution(client):
    product = make_product(client, "FBN-UNIDENTIFIED-IDEMPOTENT")
    _seed_fbn_inventory(client, product["id"], 3, "FBN-UNIDENTIFIED-IDEMPOTENT-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-UNIDENTIFIED-IDEMPOTENT-001",
        "lines": [{"product_id": product["id"], "quantity": 3}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 1,
            "rejected_quantity": 0, "unidentified_quantity": 2
        }]})
    payload = {"resolution_ref": "RESOLVE-IDEMPOTENT-001", "product_id": product["id"],
               "outcome": "identified_accepted", "quantity": 1, "notes": "Counted against carton label"}
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json=payload)
    assert first.status_code == 200
    retry = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json=payload)
    assert retry.status_code == 200 and retry.json()["already_recorded"] is True
    changed_notes = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={**payload, "notes": "Different evidence note"})
    assert changed_notes.status_code == 409
    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={**payload, "outcome": "identified_rejected"})
    assert conflict.status_code == 409
    excess = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"resolution_ref": "RESOLVE-EXCESS-001",
            "product_id": product["id"], "outcome": "identified_rejected", "quantity": 2})
    assert excess.status_code == 409
    assert excess.json()["detail"]["code"] == "FBN_GRN_RESOLUTION_EXCEEDS_UNIDENTIFIED"


def test_fbn_unidentified_resolution_requires_existing_grn_row_and_valid_plan_state(client):
    product = make_product(client, "FBN-UNIDENTIFIED-GUARD")
    _seed_fbn_inventory(client, product["id"], 1, "FBN-UNIDENTIFIED-GUARD-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-UNIDENTIFIED-GUARD-001",
        "lines": [{"product_id": product["id"], "quantity": 1}]
    }).json()
    response = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"resolution_ref": "RESOLVE-NO-GRN",
            "product_id": product["id"], "outcome": "identified_accepted", "quantity": 1})
    assert response.status_code == 409
    _move_fbn_plan_to_receiving(client, plan["id"])
    client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 1,
            "rejected_quantity": 0, "unidentified_quantity": 0
        }]})
    no_unidentified = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"resolution_ref": "RESOLVE-NONE",
            "product_id": product["id"], "outcome": "identified_accepted", "quantity": 1})
    assert no_unidentified.status_code == 409


def test_supplier_quote_profit_preview_uses_explicit_fx_and_market_assumptions(client):
    product = make_product(client, "QUOTE-PROFIT-PREVIEW")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote profit preview supplier", "country": "China"
    }).json()
    quote = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        "quote_no": "QUOTE-PROFIT-001", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "30"
    }).json()
    preview = client.post(f"/api/v1/supplier-quotes/{quote['id']}/profit-preview",
        headers=headers(), json={"country": "sa", "selling_price": "99",
            "exchange_rate_to_market": "0.52", "fx_note": "manual quote checked 2026-12-26",
            "inbound_shipping_cost": "3", "customs_cost": "2", "fulfilment_fee": "10"})
    assert preview.status_code == 200, preview.text
    data = preview.json()["profit_preview"]
    assert data["currency"] == "SAR"
    assert data["purchase_cost_from_quote"]["converted_unit_cost"] == "15.6000"
    assert data["purchase_cost_from_quote"]["quote_currency"] == "CNY"
    assert data["estimated_referral_fee"] == "26.73"
    assert data["estimated_total_cost"] == "57.33"
    assert "not a live FX quote" in data["assumptions"][-1]
    assert "CALCULATION_ONLY" in preview.json()["workflow_boundary"]




@pytest.mark.parametrize(("country", "currency"), [("sa", "SAR"), ("ae", "AED")])
def test_profit_calculator_defaults_apparel_referral_to_current_noon_rate(client, country, currency):
    response = client.post("/api/v1/profit/calculate", headers=headers(), json={
        "name": "Apparel default fee check", "sku": "SHEMAGH-DEFAULT-FEE",
        "country": country, "selling_price": "99", "purchase_cost": "20"
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["currency"] == currency
    assert result["estimated_referral_fee"] == "26.73"
    assert result["estimated_total_cost"] == "46.73"

def test_supplier_quote_profit_preview_rejects_withdrawn_quotes_and_invalid_fx(client):
    product = make_product(client, "QUOTE-PROFIT-GUARD")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "Quote profit guard supplier", "country": "China"
    }).json()
    quote = client.post("/api/v1/supplier-quotes", headers=headers(), json={
        "quote_no": "QUOTE-PROFIT-GUARD-001", "supplier_id": supplier["id"],
        "product_id": product["id"], "currency": "CNY", "unit_cost": "20"
    }).json()
    bad_fx = client.post(f"/api/v1/supplier-quotes/{quote['id']}/profit-preview",
        headers=headers(), json={"country": "sa", "selling_price": "99",
            "exchange_rate_to_market": "0", "fx_note": "invalid"})
    assert bad_fx.status_code == 422
    assert client.post(f"/api/v1/supplier-quotes/{quote['id']}/withdraw",
        headers=headers()).status_code == 200
    withdrawn = client.post(f"/api/v1/supplier-quotes/{quote['id']}/profit-preview",
        headers=headers(), json={"country": "sa", "selling_price": "99",
            "exchange_rate_to_market": "0.5", "fx_note": "manual rate"})
    assert withdrawn.status_code == 409


def test_fbn_warehouse_snapshot_persists_market_stock_and_reports_sku_deltas(client):
    product_a = make_product(client, "FBN-SNAPSHOT-RED")
    product_b = make_product(client, "FBN-SNAPSHOT-WHITE")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-KSA-SNAPSHOT-001", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "Seller Lab export 2026-12-25.csv",
        "lines": [
            {"product_id": product_a["id"], "on_hand_quantity": 30, "reserved_quantity": 5,
             "damaged_quantity": 1, "inbound_quantity": 8},
            {"product_id": product_b["id"], "on_hand_quantity": 12}
        ]
    })
    assert first.status_code == 201, first.text
    assert first.json()["currency"] == "SAR"
    assert first.json()["totals"] == {
        "on_hand": 42, "reserved": 5, "damaged": 1, "inbound": 8, "available": 37
    }
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-KSA-SNAPSHOT-002", "country": "sa",
        "as_of": "2026-12-26T10:00:00+03:00", "source_ref": "Seller Lab export 2026-12-26.csv",
        "lines": [
            {"product_id": product_a["id"], "on_hand_quantity": 24, "reserved_quantity": 4,
             "damaged_quantity": 2, "inbound_quantity": 3}
        ]
    })
    assert second.status_code == 201, second.text
    delta = client.get(f"/api/v1/fbn/warehouse-snapshots/{second.json()['id']}/delta",
        headers=headers())
    assert delta.status_code == 200
    data = delta.json()
    assert data["previous_snapshot"]["snapshot_ref"] == "NOON-KSA-SNAPSHOT-001"
    assert data["deltas"] == [{
        "product_id": product_a["id"], "sku": product_a["sku"],
        "on_hand_delta": -6, "reserved_delta": -1,
        "damaged_delta": 1, "inbound_delta": -5
    }]
    assert data["unmatched_previous_product_ids"] == [product_b["id"]]
    assert "never treated as zero" in data["comparison_boundary"]


def test_fbn_warehouse_snapshots_are_market_scoped_and_require_monotonic_timestamps(client):
    product = make_product(client, "FBN-SNAPSHOT-MARKET")
    base = {"country": "sa", "as_of": "2026-12-25T10:00:00+03:00",
            "source_ref": "Seller Lab export", "lines": [{"product_id": product["id"], "on_hand_quantity": 10}]}
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(),
        json={"snapshot_ref": "NOON-MARKET-SA-001", **base})
    assert first.status_code == 201
    older = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-MARKET-SA-OLDER", **{**base, "as_of": "2026-12-24T10:00:00+03:00"}
    })
    assert older.status_code == 409
    same_time_uae = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-MARKET-AE-001", **{**base, "country": "ae"}
    })
    assert same_time_uae.status_code == 201
    listed = client.get("/api/v1/fbn/warehouse-snapshots?country=sa", headers=headers())
    assert listed.status_code == 200
    assert [row["snapshot_ref"] for row in listed.json()] == ["NOON-MARKET-SA-001"]


def test_fbn_warehouse_snapshot_rejects_duplicate_skus_unknown_products_and_bad_quantities(client):
    product = make_product(client, "FBN-SNAPSHOT-VALIDATION")
    base = {"snapshot_ref": "NOON-SNAPSHOT-VALIDATION", "country": "sa",
            "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "Seller Lab export"}
    duplicate = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        **base, "lines": [
            {"product_id": product["id"], "on_hand_quantity": 5},
            {"product_id": product["id"], "on_hand_quantity": 6}
        ]
    })
    assert duplicate.status_code == 422
    unknown = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        **{**base, "snapshot_ref": "NOON-SNAPSHOT-UNKNOWN"},
        "lines": [{"product_id": 999999, "on_hand_quantity": 5}]
    })
    assert unknown.status_code == 422
    over_reserved = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        **{**base, "snapshot_ref": "NOON-SNAPSHOT-RESERVED"},
        "lines": [{"product_id": product["id"], "on_hand_quantity": 5, "reserved_quantity": 6}]
    })
    assert over_reserved.status_code == 422
    no_timezone = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        **{**base, "snapshot_ref": "NOON-SNAPSHOT-NO-TZ", "as_of": "2026-12-25T10:00:00"},
        "lines": [{"product_id": product["id"], "on_hand_quantity": 5}]
    })
    assert no_timezone.status_code == 422


def test_fbn_warehouse_snapshot_delta_does_not_assume_missing_skus_are_zero(client):
    product_a = make_product(client, "FBN-SNAPSHOT-PRESENT")
    product_b = make_product(client, "FBN-SNAPSHOT-MISSING")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-SNAPSHOT-COVERAGE-001", "country": "ae",
        "as_of": "2026-12-25T10:00:00+04:00", "source_ref": "Noon report 1",
        "lines": [{"product_id": product_a["id"], "on_hand_quantity": 8},
                  {"product_id": product_b["id"], "on_hand_quantity": 4}]
    }).json()
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-SNAPSHOT-COVERAGE-002", "country": "ae",
        "as_of": "2026-12-26T10:00:00+04:00", "source_ref": "Noon report 2",
        "lines": [{"product_id": product_a["id"], "on_hand_quantity": 7}]
    }).json()
    delta = client.get(f"/api/v1/fbn/warehouse-snapshots/{second['id']}/delta",
        headers=headers()).json()
    assert len(delta["deltas"]) == 1
    assert delta["deltas"][0]["on_hand_delta"] == -1
    assert delta["unmatched_previous_product_ids"] == [product_b["id"]]
    assert delta["previous_snapshot"]["id"] == first["id"]


def test_fbn_warehouse_snapshot_endpoints_require_admin_auth(client):
    response = client.get("/api/v1/fbn/warehouse-snapshots")
    assert response.status_code == 401

def test_fbn_warehouse_snapshot_exact_retry_is_idempotent_and_changed_payload_conflicts(client):
    product = make_product(client, "FBN-SNAPSHOT-IDEMPOTENT")
    payload = {
        "snapshot_ref": "NOON-SNAPSHOT-IDEMPOTENT-001", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "Seller Lab export 001",
        "notes": "source report hash 123",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 20,
                   "reserved_quantity": 3, "damaged_quantity": 1, "inbound_quantity": 5}]
    }
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json=payload)
    assert first.status_code == 201, first.text
    assert first.json()["already_recorded"] is False
    retry_payload = {**payload, "as_of": "2026-12-25T07:00:00Z"}
    retry = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json=retry_payload)
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == first.json()["id"]
    assert retry.json()["already_recorded"] is True
    assert retry.json()["totals"] == first.json()["totals"]
    changed = {**payload, "lines": [{"product_id": product["id"], "on_hand_quantity": 21,
                                      "reserved_quantity": 3, "damaged_quantity": 1,
                                      "inbound_quantity": 5}]}
    conflict = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json=changed)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "FBN_SNAPSHOT_REFERENCE_CONFLICT"
    listed = client.get("/api/v1/fbn/warehouse-snapshots?country=sa", headers=headers()).json()
    assert [row["snapshot_ref"] for row in listed].count(payload["snapshot_ref"]) == 1


def test_fbn_warehouse_snapshot_csv_exports_deltas_and_explicit_unmatched_skus(client):
    product_a = make_product(client, "FBN-SNAPSHOT-CSV-A")
    product_b = make_product(client, "FBN-SNAPSHOT-CSV-B")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-CSV-SNAPSHOT-001", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "Seller Lab export 001",
        "lines": [
            {"product_id": product_a["id"], "on_hand_quantity": 20, "reserved_quantity": 3},
            {"product_id": product_b["id"], "on_hand_quantity": 8}
        ]
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-CSV-SNAPSHOT-002", "country": "sa",
        "as_of": "2026-12-26T10:00:00+03:00", "source_ref": "Seller Lab export 002",
        "lines": [{"product_id": product_a["id"], "on_hand_quantity": 17, "reserved_quantity": 2}]
    })
    assert second.status_code == 201, second.text
    exported = client.get("/api/v1/reports/fbn-warehouse-snapshots.csv?country=sa", headers=headers())
    assert exported.status_code == 200, exported.text
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    latest = [row for row in rows if row["snapshot_ref"] == "NOON-CSV-SNAPSHOT-002"]
    by_sku = {row["sku"]: row for row in latest}
    assert by_sku[product_a["sku"]]["on_hand_delta"] == "-3"
    assert by_sku[product_a["sku"]]["reserved_delta"] == "-1"
    assert by_sku[product_a["sku"]]["comparison_status"] == "compared"
    assert by_sku[product_b["sku"]]["on_hand_quantity"] == ""
    assert by_sku[product_b["sku"]]["on_hand_delta"] == ""
    assert by_sku[product_b["sku"]]["comparison_status"] == "not_listed_in_current_snapshot"
    assert client.get("/api/v1/reports/fbn-warehouse-snapshots.csv?country=xx",
                      headers=headers()).status_code == 422


def test_fbn_warehouse_snapshot_csv_export_requires_admin_auth(client):
    response = client.get("/api/v1/reports/fbn-warehouse-snapshots.csv")
    assert response.status_code in (401, 403)


def test_fbn_rejected_return_batch_replay_requires_the_entire_original_payload(client):
    product_a = make_product(client, "FBN-RETURN-BATCH-A")
    product_b = make_product(client, "FBN-RETURN-BATCH-B")
    _seed_fbn_inventory(client, product_a["id"], 3, "FBN-RETURN-BATCH-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 4, "FBN-RETURN-BATCH-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-BATCH-001", "lines": [
            {"product_id": product_a["id"], "quantity": 3},
            {"product_id": product_b["id"], "quantity": 4}
        ]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [
            {"product_id": product_a["id"], "accepted_quantity": 1, "rejected_quantity": 2, "unidentified_quantity": 0},
            {"product_id": product_b["id"], "accepted_quantity": 1, "rejected_quantity": 3, "unidentified_quantity": 0}
        ]})
    assert grn.status_code == 201, grn.text
    payload = {"return_ref": "RMA-BATCH-ATOMIC-001", "lines": [
        {"product_id": product_a["id"], "quantity": 1},
        {"product_id": product_b["id"], "quantity": 2}
    ]}
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["already_recorded"] is False
    subset = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": payload["return_ref"], "lines": payload["lines"][:1]})
    assert subset.status_code == 409
    assert subset.json()["detail"]["code"] == "FBN_REJECTED_RETURN_BATCH_CONFLICT"
    changed = {"return_ref": payload["return_ref"], "lines": [
        {"product_id": product_a["id"], "quantity": 2},
        {"product_id": product_b["id"], "quantity": 2}
    ]}
    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=changed)
    assert conflict.status_code == 409
    reordered = {"return_ref": payload["return_ref"], "lines": list(reversed(payload["lines"]))}
    replay = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=reordered)
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    for product in (product_a, product_b):
        movements = client.get("/api/v1/inventory/movements", headers=headers(),
            params={"product_id": product["id"]}).json()["items"]
        returned = [row["quantity_delta"] for row in movements if row["movement_type"] == "fbn_rejected_return"]
        expected = 1 if product["id"] == product_a["id"] else 2
        assert sum(returned) == expected


def test_fbn_rejected_return_batch_reference_is_scoped_to_plan(client):
    product = make_product(client, "FBN-RETURN-BATCH-SCOPE")
    _seed_fbn_inventory(client, product["id"], 4, "FBN-RETURN-BATCH-SCOPE-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-BATCH-SCOPE-001",
        "lines": [{"product_id": product["id"], "quantity": 2}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{"product_id": product["id"],
            "accepted_quantity": 1, "rejected_quantity": 1, "unidentified_quantity": 0}]})
    assert grn.status_code == 201
    payload = {"return_ref": "RMA-SAME-REF-DIFFERENT-PLAN",
               "lines": [{"product_id": product["id"], "quantity": 1}]}
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=payload)
    assert first.status_code == 200
    assert client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=payload).json()["already_recorded"] is True
    second_plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-BATCH-SCOPE-002",
        "lines": [{"product_id": product["id"], "quantity": 2}]
    }).json()
    _move_fbn_plan_to_receiving(client, second_plan["id"])
    second_grn = client.post(f"/api/v1/fbn/inbound-plans/{second_plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{"product_id": product["id"],
            "accepted_quantity": 1, "rejected_quantity": 1, "unidentified_quantity": 0}]})
    assert second_grn.status_code == 201, second_grn.text
    scoped = client.post(f"/api/v1/fbn/inbound-plans/{second_plan['id']}/rejected-returns",
        headers=headers(), json=payload)
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["already_recorded"] is False


def test_fbn_rejected_return_audit_and_csv_export_preserve_batch_sku_details(client):
    product_a = make_product(client, "FBN-RETURN-AUDIT-A")
    product_b = make_product(client, "FBN-RETURN-AUDIT-B")
    _seed_fbn_inventory(client, product_a["id"], 3, "FBN-RETURN-AUDIT-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 2, "FBN-RETURN-AUDIT-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-AUDIT-001", "country": "sa", "lines": [
            {"product_id": product_a["id"], "quantity": 3},
            {"product_id": product_b["id"], "quantity": 2}
        ]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [
            {"product_id": product_a["id"], "accepted_quantity": 1, "rejected_quantity": 2, "unidentified_quantity": 0},
            {"product_id": product_b["id"], "accepted_quantity": 1, "rejected_quantity": 1, "unidentified_quantity": 0}
        ]})
    assert grn.status_code == 201, grn.text
    returned = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "RMA-AUDIT-001", "lines": [
            {"product_id": product_a["id"], "quantity": 1},
            {"product_id": product_b["id"], "quantity": 1}
        ]})
    assert returned.status_code == 200, returned.text
    audit_rows = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers())
    assert audit_rows.status_code == 200
    assert len(audit_rows.json()) == 1
    batch = audit_rows.json()[0]
    assert batch["return_ref"] == "RMA-AUDIT-001"
    assert batch["country"] == "sa"
    assert batch["total_units"] == 2
    assert {line["sku"] for line in batch["lines"]} == {product_a["sku"], product_b["sku"]}
    exported = client.get("/api/v1/reports/fbn-rejected-returns.csv?country=sa", headers=headers())
    assert exported.status_code == 200, exported.text
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert len(rows) == 2
    assert {row["return_ref"] for row in rows} == {"RMA-AUDIT-001"}
    assert {row["sku"] for row in rows} == {product_a["sku"], product_b["sku"]}
    assert sum(int(row["returned_quantity"]) for row in rows) == 2
    filtered = client.get(f"/api/v1/reports/fbn-rejected-returns.csv?plan_id={plan['id']}",
        headers=headers())
    assert filtered.status_code == 200
    assert len(list(csv.DictReader(io.StringIO(filtered.content.decode("utf-8-sig"))))) == 2
    assert client.get("/api/v1/reports/fbn-rejected-returns.csv?country=xx",
        headers=headers()).status_code == 422


def test_fbn_rejected_return_audit_and_csv_require_admin_auth(client):
    assert client.get("/api/v1/fbn/inbound-plans/1/rejected-returns").status_code in (401, 403)
    assert client.get("/api/v1/reports/fbn-rejected-returns.csv").status_code in (401, 403)


def test_purchase_order_landed_cost_allocates_only_received_units_and_replays_immutably(client):
    product_a = make_product(client, "PO-LANDED-COST-A")
    product_b = make_product(client, "PO-LANDED-COST-B")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO landed cost supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-LANDED-COST-001", "supplier_id": supplier["id"], "currency": "CNY",
        "lines": [
            {"product_id": product_a["id"], "quantity": 4, "unit_cost": "10.00"},
            {"product_id": product_b["id"], "quantity": 2, "unit_cost": "20.00"}
        ]
    }).json()
    approve_supplier(client, order["supplier_id"])
    approved = client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers())
    assert approved.status_code == 200
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-LANDED-COST-RECEIPT-001"},
        json={"lines": [
            {"purchase_order_line_id": order["lines"][0]["id"], "quantity": 2},
            {"purchase_order_line_id": order["lines"][1]["id"], "quantity": 1}
        ]})
    assert received.status_code == 200, received.text
    payload = {"allocation_ref": "FREIGHT-ALLOC-001", "allocation_basis": "value",
        "shipping_cost": "10.00", "customs_cost": "3.01", "handling_cost": "1.01",
        "lines": [
            {"purchase_order_line_id": order["lines"][0]["id"], "quantity": 2},
            {"purchase_order_line_id": order["lines"][1]["id"], "quantity": 1}
        ]}
    allocated = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json=payload)
    assert allocated.status_code == 201, allocated.text
    data = allocated.json()
    assert data["currency"] == "CNY"
    assert data["already_recorded"] is False
    assert sum(Decimal(line["allocated_shipping"]) for line in data["lines"]) == Decimal("10.00")
    assert sum(Decimal(line["allocated_customs"]) for line in data["lines"]) == Decimal("3.01")
    assert sum(Decimal(line["allocated_handling"]) for line in data["lines"]) == Decimal("1.01")
    assert all(Decimal(line["landed_unit_cost"]) > Decimal(line["purchase_unit_cost"]) for line in data["lines"])
    replay = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={**payload, "lines": list(reversed(payload["lines"]))})
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    changed = {**payload, "shipping_cost": "11.00"}
    conflict = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json=changed)
    assert conflict.status_code == 409
    listed = client.get(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations", headers=headers())
    assert listed.status_code == 200
    assert len(listed.json()) == 1


def test_purchase_order_landed_cost_cannot_allocate_unreceived_or_previously_costed_units(client):
    product = make_product(client, "PO-LANDED-COST-LIMIT")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO landed cost limit supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-LANDED-COST-LIMIT-001", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 5, "unit_cost": "8.50"}]
    }).json()
    line_id = order["lines"][0]["id"]
    payload = {"allocation_ref": "COST-BEFORE-RECEIPT", "shipping_cost": "1.00",
        "lines": [{"purchase_order_line_id": line_id, "quantity": 1}]}
    before_receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json=payload)
    assert before_receipt.status_code == 409
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers()).status_code == 200
    receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-LANDED-COST-LIMIT-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": line_id, "quantity": 2}]})
    assert receipt.status_code == 200
    first = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "COST-LIMIT-001", "shipping_cost": "1.00",
            "lines": [{"purchase_order_line_id": line_id, "quantity": 2}]})
    assert first.status_code == 201, first.text
    excess = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "COST-LIMIT-002", "shipping_cost": "1.00",
            "lines": [{"purchase_order_line_id": line_id, "quantity": 1}]})
    assert excess.status_code == 409
    assert excess.json()["detail"]["code"] == "PO_LANDED_COST_QUANTITY_EXCEEDS_UNALLOCATED_RECEIPT"


def test_purchase_order_landed_cost_weight_basis_and_admin_auth(client):
    product = make_product(client, "PO-LANDED-COST-WEIGHT")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO landed cost weight supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-LANDED-COST-WEIGHT-001", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 2, "unit_cost": "5.00"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers()).status_code == 200
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-LANDED-COST-WEIGHT-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": order['lines'][0]['id'], "quantity": 1}]}).status_code == 200
    missing_weight = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "COST-WEIGHT-MISSING", "allocation_basis": "weight",
            "shipping_cost": "2.00", "lines": [{"purchase_order_line_id": order['lines'][0]['id'], "quantity": 1}]})
    assert missing_weight.status_code == 422
    assert client.get(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations").status_code in (401, 403)


def test_purchase_order_landed_cost_csv_export_and_filters(client):
    product_a = make_product(client, "PO-LANDED-CSV-A")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO landed CSV supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-LANDED-CSV-001", "supplier_id": supplier["id"], "currency": "CNY",
        "lines": [{"product_id": product_a["id"], "quantity": 3, "unit_cost": "12.50"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers()).status_code == 200
    receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-LANDED-CSV-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 2}]})
    assert receipt.status_code == 200, receipt.text
    allocation = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "FREIGHT-CSV-001", "allocation_basis": "quantity",
            "shipping_cost": "3.00", "customs_cost": "1.25", "handling_cost": "0.50",
            "lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 2}]})
    assert allocation.status_code == 201, allocation.text

    exported = client.get("/api/v1/reports/purchase-order-landed-costs.csv", headers=headers())
    assert exported.status_code == 200
    assert "noon-purchase-order-landed-costs.csv" in exported.headers["content-disposition"]
    assert "PO-LANDED-CSV-001" in exported.text
    assert "FREIGHT-CSV-001" in exported.text
    assert "CNY" in exported.text and "PO-LANDED-CSV-A" in exported.text
    filtered = client.get(f"/api/v1/reports/purchase-order-landed-costs.csv?purchase_order_id={order['id']}",
        headers=headers())
    assert filtered.status_code == 200 and filtered.text.count("PO-LANDED-CSV-001") == 1
    by_product = client.get(f"/api/v1/reports/purchase-order-landed-costs.csv?product_id={product_a['id']}",
        headers=headers())
    assert by_product.status_code == 200 and "FREIGHT-CSV-001" in by_product.text
    assert client.get("/api/v1/reports/purchase-order-landed-costs.csv?purchase_order_id=999999",
        headers=headers()).status_code == 404
    assert client.get("/api/v1/reports/purchase-order-landed-costs.csv").status_code in (401, 403)


def test_fbn_warehouse_snapshot_delta_csv_preserves_unmatched_sku_semantics(client):
    product_a = make_product(client, "FBN-DELTA-CSV-A")
    product_b = make_product(client, "FBN-DELTA-CSV-B")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "DELTA-CSV-SA-001", "country": "sa",
        "as_of": "2026-12-24T10:00:00+03:00", "source_ref": "Seller Lab 001",
        "lines": [
            {"product_id": product_a["id"], "on_hand_quantity": 10, "reserved_quantity": 2},
            {"product_id": product_b["id"], "on_hand_quantity": 7}
        ]
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "DELTA-CSV-SA-002", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "Seller Lab 002",
        "lines": [{"product_id": product_a["id"], "on_hand_quantity": 8, "reserved_quantity": 1}]
    })
    assert second.status_code == 201, second.text

    exported = client.get("/api/v1/reports/fbn-warehouse-snapshot-delta.csv?country=sa",
        headers=headers())
    assert exported.status_code == 200
    assert "noon-fbn-warehouse-snapshot-delta.csv" in exported.headers["content-disposition"]
    assert "DELTA-CSV-SA-002" in exported.text and "FBN-DELTA-CSV-A" in exported.text
    assert "compared" in exported.text and "not_listed_in_current_snapshot" in exported.text
    rows = list(csv.DictReader(io.StringIO(exported.text.lstrip("\ufeff"))))
    matched = next(row for row in rows if row["snapshot_ref"] == "DELTA-CSV-SA-002"
                   and row["sku"] == "FBN-DELTA-CSV-A")
    missing = next(row for row in rows if row["snapshot_ref"] == "DELTA-CSV-SA-002"
                   and row["sku"] == "FBN-DELTA-CSV-B")
    assert matched["on_hand_delta"] == "-2" and matched["reserved_delta"] == "-1"
    assert missing["comparison_status"] == "not_listed_in_current_snapshot"
    assert missing["current_on_hand"] == "" and missing["on_hand_delta"] == ""

    filtered = client.get(f"/api/v1/reports/fbn-warehouse-snapshot-delta.csv?snapshot_id={second.json()['id']}",
        headers=headers())
    assert filtered.status_code == 200
    filtered_rows = list(csv.DictReader(io.StringIO(filtered.text.lstrip("\ufeff"))))
    assert filtered_rows and {row["snapshot_ref"] for row in filtered_rows} == {"DELTA-CSV-SA-002"}
    assert all(row["previous_snapshot_ref"] == "DELTA-CSV-SA-001" for row in filtered_rows)
    mismatch = client.get(f"/api/v1/reports/fbn-warehouse-snapshot-delta.csv?snapshot_id={second.json()['id']}&country=ae",
        headers=headers())
    assert mismatch.status_code == 422
    assert client.get("/api/v1/reports/fbn-warehouse-snapshot-delta.csv?snapshot_id=999999",
        headers=headers()).status_code == 404
    assert client.get("/api/v1/reports/fbn-warehouse-snapshot-delta.csv").status_code in (401, 403)

def test_purchase_order_landed_cost_readiness_reconciles_received_and_costed_units(client):
    product_a = make_product(client, "PO-COST-READY-A")
    product_b = make_product(client, "PO-COST-READY-B")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO readiness supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-COST-READY-001", "supplier_id": supplier["id"], "currency": "CNY",
        "lines": [
            {"product_id": product_a["id"], "quantity": 5, "unit_cost": "10.00"},
            {"product_id": product_b["id"], "quantity": 3, "unit_cost": "20.00"}
        ]
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-COST-READY-RECEIPT"},
        json={"lines": [
            {"purchase_order_line_id": order["lines"][0]["id"], "quantity": 3},
            {"purchase_order_line_id": order["lines"][1]["id"], "quantity": 2}
        ]})
    assert receipt.status_code == 200
    allocation = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "PO-COST-READY-ALLOC",
            "shipping_cost": "5.00", "customs_cost": "2.00",
            "lines": [{"purchase_order_line_id": order["lines"][0]["id"], "quantity": 2}]})
    assert allocation.status_code == 201, allocation.text

    report = client.get(f"/api/v1/purchase-orders/{order['id']}/landed-cost-readiness",
        headers=headers())
    assert report.status_code == 200
    data = report.json()
    assert data["currency"] == "CNY"
    assert data["totals"]["ordered"] == 8
    assert data["totals"]["received"] == 5
    assert data["totals"]["costed"] == 2
    assert data["totals"]["uncosted_received"] == 3
    assert data["totals"]["unreceived"] == 3
    assert data["totals"]["landed_cost_coverage_percent"] == "40.00"
    line_a = next(line for line in data["lines"] if line["sku"] == "PO-COST-READY-A")
    line_b = next(line for line in data["lines"] if line["sku"] == "PO-COST-READY-B")
    assert line_a["status"] == "partially_costed"
    assert line_a["uncosted_received_quantity"] == 1
    assert line_a["allocation_refs"] == ["PO-COST-READY-ALLOC"]
    assert line_b["status"] == "awaiting_landed_cost"
    assert line_b["uncosted_received_quantity"] == 2
    assert client.get("/api/v1/purchase-orders/999999/landed-cost-readiness",
        headers=headers()).status_code == 404
    assert client.get(f"/api/v1/purchase-orders/{order['id']}/landed-cost-readiness").status_code in (401, 403)

def test_purchase_order_landed_cost_profit_preview_uses_allocated_weighted_cost_and_fx(client):
    product = make_product(client, "PO-LANDED-PROFIT-PREVIEW")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO landed profit supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "PO-LANDED-PROFIT-001", "supplier_id": supplier["id"],
        "currency": "CNY",
        "lines": [{"product_id": product["id"], "quantity": 4, "unit_cost": "10.00"}]
    }).json()
    line_id = order["lines"][0]["id"]
    preview_url = f"/api/v1/purchase-order-lines/{line_id}/landed-profit-preview"
    payload = {"country": "sa", "selling_price": "30.00",
        "exchange_rate_to_market": "0.5", "fx_note": "manual CNY to SAR test rate"}
    before_receipt = client.post(preview_url, headers=headers(), json=payload)
    assert before_receipt.status_code == 409
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    receipt = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "PO-LANDED-PROFIT-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": line_id, "quantity": 3}]})
    assert receipt.status_code == 200
    allocated = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "PO-LANDED-PROFIT-ALLOC",
            "shipping_cost": "5.00", "customs_cost": "2.00",
            "lines": [{"purchase_order_line_id": line_id, "quantity": 2}]})
    assert allocated.status_code == 201, allocated.text

    response = client.post(preview_url, headers=headers(), json=payload)
    assert response.status_code == 200, response.text
    data = response.json()
    source = data["profit_preview"]["purchase_cost_from_landed_cost"]
    assert source["costed_quantity"] == 2
    assert source["order_currency"] == "CNY"
    assert source["landed_total"] == "27.00"
    assert source["landed_unit_cost"] == "13.5000"
    assert source["converted_unit_cost"] == "6.7500"
    assert source["market_currency"] == "SAR"
    assert data["profit_preview"]["estimated_total_cost"] != "0.00"
    assert "uncosted received units are excluded" in " ".join(data["profit_preview"]["assumptions"])
    assert client.post(preview_url, json=payload).status_code in (401, 403)
    assert client.post("/api/v1/purchase-order-lines/999999/landed-profit-preview",
        headers=headers(), json=payload).status_code == 404



def test_fbn_inbound_plan_csv_exports_seller_lab_prep_and_live_local_readiness(client):
    product = make_product(client, "FBN-PACKING-SHEET-SKU")
    _seed_fbn_inventory(client, product["id"], 12, "FBN-PACKING-SHEET-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-PACKING-SHEET-001", "country": "sa",
        "notes": "First KSA pilot carton",
        "lines": [{"product_id": product["id"], "quantity": 10}]
    }).json()
    response = client.get(
        f"/api/v1/reports/fbn-inbound-plans.csv?plan_id={plan['id']}&country=sa",
        headers=headers()
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    row = rows[0]
    assert row["plan_no"] == "FBN-PACKING-SHEET-001"
    assert row["partner_sku"] == "FBN-PACKING-SHEET-SKU"
    assert row["pbarcode"] == "BAR-FBN-PACKING-SHEET-SKU"
    assert row["planned_quantity"] == "10"
    assert row["length_cm"] == "140.00"
    assert row["width_cm"] == "140.00"
    assert row["height_cm"] == "2.00"
    assert row["weight_kg"] == "0.180"
    assert row["local_on_hand"] == "12"
    assert row["available_for_plan"] == "12"
    assert row["stock_sufficient"] == "True"
    assert row["dimensions_complete"] == "True"
    assert row["plan_ready"] == "True"
    assert client.get("/api/v1/reports/fbn-inbound-plans.csv").status_code in (401, 403)


def test_fbn_inbound_plan_csv_filters_validate_and_show_other_plan_reservations(client):
    product = make_product(client, "FBN-PACKING-RESERVED-SKU")
    _seed_fbn_inventory(client, product["id"], 10, "FBN-PACKING-RESERVED-STOCK")
    first = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-PACKING-RESERVE-001",
        "lines": [{"product_id": product["id"], "quantity": 7}]
    }).json()
    second = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-PACKING-RESERVE-002",
        "lines": [{"product_id": product["id"], "quantity": 5}]
    }).json()
    approved = client.post(
        f"/api/v1/fbn/inbound-plans/{first['id']}/transition",
        headers=headers(), json={"status": "ready_for_seller_lab"}
    )
    assert approved.status_code == 200
    response = client.get(
        f"/api/v1/reports/fbn-inbound-plans.csv?plan_id={second['id']}",
        headers=headers()
    )
    assert response.status_code == 200
    row = next(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert row["reserved_by_other_plans"] == "7"
    assert row["available_for_plan"] == "3"
    assert row["stock_sufficient"] == "False"
    assert row["plan_ready"] == "False"
    assert client.get("/api/v1/reports/fbn-inbound-plans.csv?plan_id=999999",
        headers=headers()).status_code == 404
    assert client.get(f"/api/v1/reports/fbn-inbound-plans.csv?plan_id={second['id']}&country=ae",
        headers=headers()).status_code == 422
    assert client.get("/api/v1/reports/fbn-inbound-plans.csv?plan_id=0",
        headers=headers()).status_code == 422
    assert client.get("/api/v1/reports/fbn-inbound-plans.csv?country=xx",
        headers=headers()).status_code == 422


def test_fbn_grn_reconciliation_csv_closes_resolution_and_rejected_return_loop(client):
    product = make_product(client, "FBN-GRN-CLOSURE-SKU")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-GRN-CLOSURE-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-GRN-CLOSURE-001", "country": "sa",
        "lines": [{"product_id": product["id"], "quantity": 5}]
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 2,
            "rejected_quantity": 1, "unidentified_quantity": 2
        }]})
    assert grn.status_code == 201
    resolution = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"product_id": product["id"],
            "resolution_ref": "GRN-CLOSURE-RES-01",
            "outcome": "identified_accepted", "quantity": 1}
    )
    assert resolution.status_code == 200
    returned = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "GRN-CLOSURE-RETURN-01",
            "lines": [{"product_id": product["id"], "quantity": 1}]})
    assert returned.status_code == 200

    response = client.get(
        f"/api/v1/reports/fbn-grn-reconciliation.csv?plan_id={plan['id']}&country=sa",
        headers=headers()
    )
    assert response.status_code == 200
    assert response.content.startswith(b"\xef\xbb\xbf")
    row = next(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert row["accepted_quantity"] == "3"
    assert row["rejected_quantity"] == "1"
    assert row["unidentified_quantity"] == "1"
    assert row["identified_accepted_quantity"] == "1"
    assert row["identified_rejected_quantity"] == "0"
    assert row["resolution_refs"] == "GRN-CLOSURE-RES-01"
    assert row["rejected_returned_quantity"] == "1"
    assert row["rejected_quantity_not_yet_returned"] == "0"
    assert row["unidentified_quantity_remaining"] == "1"
    assert row["rejected_return_refs"] == "GRN-CLOSURE-RETURN-01"
    assert row["submitted_accepted_quantity"] == "2"
    assert row["submitted_rejected_quantity"] == "1"
    assert row["submitted_unidentified_quantity"] == "2"
    assert client.get("/api/v1/reports/fbn-grn-reconciliation.csv").status_code in (401, 403)
    assert client.get("/api/v1/reports/fbn-grn-reconciliation.csv?plan_id=999999",
        headers=headers()).status_code == 404
    assert client.get(f"/api/v1/reports/fbn-grn-reconciliation.csv?plan_id={plan['id']}&country=ae",
        headers=headers()).status_code == 422
    assert client.get("/api/v1/reports/fbn-grn-reconciliation.csv?country=xx",
        headers=headers()).status_code == 422



def test_fbn_warehouse_snapshot_delta_csv_classifies_stock_risks_without_zero_filling(client):
    product = make_product(client, "FBN-SNAPSHOT-RISK-SKU")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "SNAPSHOT-RISK-001", "country": "sa",
        "as_of": "2026-12-20T00:00:00Z", "source_ref": "seller-lab-export-001",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 20,
                   "reserved_quantity": 2, "damaged_quantity": 1, "inbound_quantity": 0}]
    })
    assert first.status_code == 201
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "SNAPSHOT-RISK-002", "country": "sa",
        "as_of": "2026-12-21T00:00:00Z", "source_ref": "seller-lab-export-002",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 15,
                   "reserved_quantity": 10, "damaged_quantity": 8, "inbound_quantity": 3}]
    })
    assert second.status_code == 201
    response = client.get(
        f"/api/v1/reports/fbn-warehouse-snapshot-delta.csv?snapshot_id={second.json()['id']}",
        headers=headers()
    )
    assert response.status_code == 200
    row = next(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert row["estimated_unreserved_undamaged_quantity"] == "-3"
    assert row["reserved_plus_damaged_exceeds_on_hand"] == "True"
    assert row["on_hand_delta"] == "-5"
    assert row["reserved_delta"] == "8"
    assert row["damaged_delta"] == "7"
    assert row["stock_change_status"] == "decreased"
    assert row["reservation_change_status"] == "increased"
    assert row["damage_change_status"] == "increased"
    assert row["risk_flags"] == (
        "reserved_plus_damaged_exceeds_on_hand;on_hand_decreased;"
        "damaged_quantity_increased;reserved_quantity_increased"
    )
    review = client.post(
        f"/api/v1/fbn/warehouse-snapshots/{second.json()['id']}/exceptions",
        headers=headers(), json={
            "product_id": product["id"], "exception_type": "on_hand_decreased",
            "resolution_ref": "SNAPSHOT-RISK-REVIEW-001", "outcome": "investigating",
            "notes": "Reconcile the stock movement against the warehouse export.",
            "evidence_ref": "seller-lab://snapshot-risk-002"
        })
    assert review.status_code == 201, review.text
    reviewed_export = client.get(
        f"/api/v1/reports/fbn-warehouse-snapshot-delta.csv?snapshot_id={second.json()['id']}",
        headers=headers())
    reviewed_row = next(csv.DictReader(io.StringIO(reviewed_export.content.decode("utf-8-sig"))))
    assert reviewed_row["exception_review_status"] == "partially_reviewed"
    assert reviewed_row["exception_review_outcomes"] == "on_hand_decreased=investigating"
    history = json.loads(reviewed_row["exception_review_history"])
    assert len(history) == 1
    assert history[0]["resolution_ref"] == "SNAPSHOT-RISK-REVIEW-001"
    assert history[0]["evidence_ref"] == "seller-lab://snapshot-risk-002"
    first_export = client.get(
        f"/api/v1/reports/fbn-warehouse-snapshot-delta.csv?snapshot_id={first.json()['id']}",
        headers=headers()
    )
    first_row = next(csv.DictReader(io.StringIO(first_export.content.decode("utf-8-sig"))))
    assert first_row["comparison_status"] == "new_in_current_or_no_prior_row"
    assert first_row["stock_change_status"] == "not_comparable"
    assert first_row["risk_flags"] == ""





@pytest.mark.parametrize("quantities", [(6,), (2, 4)])
def test_fbn_procurement_source_mapping_tracks_received_and_landed_costed_po_units(client, quantities):
    product = make_product(client, "FBN-PROCUREMENT-TRACE-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "FBN trace supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "FBN-TRACE-PO-001", "supplier_id": supplier["id"], "currency": "CNY",
        "lines": [{"product_id": product["id"], "quantity": 10, "unit_cost": "12.00"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    po_line_id = order["lines"][0]["id"]
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "FBN-TRACE-RECEIPT-001"},
        json={"lines": [{"purchase_order_line_id": po_line_id, "quantity": 8}]})
    assert received.status_code == 200
    landed = client.post(f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={"allocation_ref": "FBN-TRACE-LANDED-001",
            "shipping_cost": "16.00", "customs_cost": "4.00", "handling_cost": "0.00",
            "lines": [{"purchase_order_line_id": po_line_id, "quantity": 5}]})
    assert landed.status_code == 201
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-TRACE-PLAN-001", "country": "sa",
        "lines": [{"product_id": product["id"], "quantity": 6}]
    }).json()
    plan_line_id = plan["lines"][0]["id"]
    endpoint = f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-sources"
    for index, quantity in enumerate(quantities, start=1):
        payload = {"source_ref": f"FBN-TRACE-SOURCE-{index:03d}", "lines": [{
            "inbound_plan_line_id": plan_line_id, "purchase_order_line_id": po_line_id,
            "quantity": quantity
        }]}
        linked = client.post(endpoint, headers=headers(), json=payload)
        assert linked.status_code == 200, linked.text
        assert linked.json()["already_recorded"] is False
    row = linked.json()["lines"][0]
    assert row["purchase_order_no"] == "FBN-TRACE-PO-001"
    assert row["supplier_name"] == "FBN trace supplier"
    assert row["received_quantity"] == 8
    assert row["landed_costed_quantity"] == 5
    assert row["unlanded_received_quantity"] == 3
    detail = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}", headers=headers())
    assert detail.status_code == 200
    detail_line = detail.json()["lines"][0]
    assert detail_line["procurement_mapping_status"] == "complete"
    assert detail_line["procurement_mapped_quantity"] == 6
    assert detail_line["procurement_unmapped_quantity"] == 0
    assert detail_line["procurement_sources"][0]["purchase_order_no"] == "FBN-TRACE-PO-001"
    replay = client.post(endpoint, headers=headers(), json=payload)
    assert replay.status_code == 200 and replay.json()["already_recorded"] is True
    before_grn = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-grn-trace",
        headers=headers())
    assert before_grn.status_code == 200, before_grn.text
    assert before_grn.json()["lines"][0]["grn_reconciliation_status"] == "not_recorded"
    assert before_grn.json()["lines"][0]["reconciliation_status"] == "awaiting_grn"
    assert before_grn.json()["lines"][0]["risk_flags"] == ["grn_not_recorded"]
    assert before_grn.json()["reconciliation_summary"]["awaiting_grn"] == 1
    listed = client.get(endpoint, headers=headers())
    assert listed.status_code == 200 and len(listed.json()["lines"]) == len(quantities)
    exported = client.get(
        f"/api/v1/reports/fbn-procurement-traceability.csv?plan_id={plan['id']}&country=sa",
        headers=headers())
    assert exported.status_code == 200
    trace = next(row for row in csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig")))
                 if row["row_type"] == "procurement_source")
    assert trace["purchase_order_no"] == "FBN-TRACE-PO-001"
    assert trace["mapped_source_quantity"] == str(quantities[0])
    assert trace["unmapped_fbn_planned_quantity"] == "0"
    assert trace["purchase_order_received_not_landed_costed"] == "3"
    assert trace["landed_cost_allocation_refs"] == "FBN-TRACE-LANDED-001"
    _move_fbn_plan_to_receiving(client, plan["id"])
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{"product_id": product["id"],
            "accepted_quantity": 4, "rejected_quantity": 1, "unidentified_quantity": 1}]})
    assert grn.status_code == 201
    resolution = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-unidentified-resolutions",
        headers=headers(), json={"product_id": product["id"],
            "resolution_ref": "FBN-TRACE-GRN-RES-01",
            "outcome": "identified_accepted", "quantity": 1})
    assert resolution.status_code == 200
    returned = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={"return_ref": "FBN-TRACE-GRN-RETURN-01",
            "lines": [{"product_id": product["id"], "quantity": 1}]})
    assert returned.status_code == 200
    combined = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-grn-trace", headers=headers())
    assert combined.status_code == 200, combined.text
    combined_line = combined.json()["lines"][0]
    assert combined_line["sku"] == "FBN-PROCUREMENT-TRACE-SKU"
    assert combined_line["procurement_mapped_quantity"] == 6
    assert combined_line["purchase_order_received_quantity"] == 8
    assert combined_line["landed_costed_quantity"] == 5
    assert combined_line["received_not_landed_costed_quantity"] == 3
    assert sum(row["quantity"] for row in combined_line["procurement_sources"]) == 6
    assert len(combined_line["procurement_sources"]) == len(quantities)
    assert combined.json()["totals"]["procurement_mapped_quantity"] == 6
    assert combined.json()["totals"]["purchase_order_received_quantity"] == 8
    assert combined.json()["totals"]["landed_costed_quantity"] == 5
    assert combined_line["grn_accepted_quantity"] == 5
    assert combined_line["grn_submitted_accepted_quantity"] == 4
    assert combined_line["grn_identified_accepted_quantity"] == 1
    assert combined_line["grn_rejected_quantity"] == 1
    assert combined_line["grn_unidentified_quantity"] == 0
    assert combined_line["grn_accounted_quantity"] == 6
    assert combined_line["grn_rejected_returned_quantity"] == 1
    assert combined_line["grn_rejected_quantity_not_yet_returned"] == 0
    assert combined_line["grn_reconciliation_status"] == "balanced"
    assert combined_line["reconciliation_status"] == "reconciled"
    assert combined_line["risk_flags"] == []
    assert combined.json()["reconciliation_summary"] == {
        "line_count": 1, "awaiting_grn": 0, "in_progress": 0,
        "attention": 0, "blocked": 0, "reconciled": 1,
        "scope": "inbound_plan_lines"
    }
    assert combined_line["grn_resolution_refs"] == ["FBN-TRACE-GRN-RES-01"]
    assert combined_line["grn_rejected_return_refs"] == ["FBN-TRACE-GRN-RETURN-01"]
    assert combined_line["procurement_sources"][0]["purchase_order_no"] == "FBN-TRACE-PO-001"
    assert combined.json()["source_is_read_only"] is True
    assert client.get("/api/v1/fbn/inbound-plans/999999/procurement-grn-trace", headers=headers()).status_code == 404
    closed_trace = client.get(
        f"/api/v1/reports/fbn-procurement-traceability.csv?plan_id={plan['id']}",
        headers=headers())
    closed_row = next(row for row in csv.DictReader(io.StringIO(closed_trace.content.decode("utf-8-sig")))
                      if row["row_type"] == "plan_line_summary")
    assert closed_row["grn_accepted_quantity"] == "5"
    assert closed_row["grn_rejected_quantity"] == "1"
    assert closed_row["grn_unidentified_quantity"] == "0"
    assert closed_row["grn_identified_accepted_quantity"] == "1"
    assert closed_row["grn_submitted_accepted_quantity"] == "4"
    assert closed_row["grn_submitted_rejected_quantity"] == "1"
    assert closed_row["grn_submitted_unidentified_quantity"] == "1"
    assert closed_row["grn_resolution_refs"] == "FBN-TRACE-GRN-RES-01"
    assert closed_row["grn_rejected_returned_quantity"] == "1"
    assert closed_row["grn_rejected_quantity_not_yet_returned"] == "0"
    assert closed_row["grn_rejected_return_refs"] == "FBN-TRACE-GRN-RETURN-01"
    assert client.get("/api/v1/fbn/inbound-plans/999999/procurement-sources",
        headers=headers()).status_code == 404
    assert client.get("/api/v1/reports/fbn-procurement-traceability.csv?purchase_order_id=999999",
        headers=headers()).status_code == 404


def test_fbn_procurement_source_mapping_rejects_sku_and_quantity_mismatches(client):
    product = make_product(client, "FBN-PROCUREMENT-VALIDATION-A")
    other = make_product(client, "FBN-PROCUREMENT-VALIDATION-B")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "FBN validation supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "FBN-TRACE-PO-VALIDATION", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 5, "unit_cost": "5.00"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    client.post(f"/api/v1/purchase-orders/{order['id']}/approve", headers=headers())
    po_line_id = order["lines"][0]["id"]
    client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "FBN-TRACE-VALIDATION-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": po_line_id, "quantity": 3}]})
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-TRACE-VALIDATION-PLAN",
        "lines": [{"product_id": product["id"], "quantity": 4},
                  {"product_id": other["id"], "quantity": 1}]
    }).json()
    plan_line_id = plan["lines"][0]["id"]
    other_plan_line_id = plan["lines"][1]["id"]
    endpoint = f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-sources"
    mismatch = client.post(endpoint, headers=headers(), json={"source_ref": "TRACE-MISMATCH",
        "lines": [{"inbound_plan_line_id": other_plan_line_id, "purchase_order_line_id": order["lines"][0]["id"], "quantity": 1}]})
    assert mismatch.status_code == 422
    too_many = client.post(endpoint, headers=headers(), json={"source_ref": "TRACE-TOO-MANY",
        "lines": [{"inbound_plan_line_id": plan_line_id, "purchase_order_line_id": po_line_id, "quantity": 4}]})
    assert too_many.status_code == 409
    valid = client.post(endpoint, headers=headers(), json={"source_ref": "TRACE-VALID",
        "lines": [{"inbound_plan_line_id": plan_line_id, "purchase_order_line_id": po_line_id, "quantity": 3}]})
    assert valid.status_code == 200
    over_plan = client.post(endpoint, headers=headers(), json={"source_ref": "TRACE-OVER-PLAN",
        "lines": [{"inbound_plan_line_id": plan_line_id, "purchase_order_line_id": po_line_id, "quantity": 2}]})
    assert over_plan.status_code == 409
    assert over_plan.json()["detail"]["code"] == "FBN_PROCUREMENT_SOURCE_EXCEEDS_PLAN_QUANTITY"
    replay_conflict = client.post(endpoint, headers=headers(), json={"source_ref": "TRACE-VALID",
        "lines": [{"inbound_plan_line_id": plan_line_id, "purchase_order_line_id": po_line_id, "quantity": 2}]})
    assert replay_conflict.status_code == 409





def test_fbn_warehouse_snapshot_exception_reviews_are_append_only_audited_and_idempotent(client):
    product = make_product(client, "FBN-SNAPSHOT-EXCEPTION")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-EXCEPTION-001", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "Seller Lab export 001",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 20,
                   "reserved_quantity": 2, "damaged_quantity": 1}]
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-EXCEPTION-002", "country": "sa",
        "as_of": "2026-12-26T10:00:00+03:00", "source_ref": "Seller Lab export 002",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 15,
                   "reserved_quantity": 4, "damaged_quantity": 3}]
    })
    assert second.status_code == 201, second.text
    snapshot_id = second.json()["id"]
    payload = {
        "product_id": product["id"], "exception_type": "on_hand_decreased",
        "resolution_ref": "NOON-EXCEPTION-REVIEW-001", "outcome": "investigating",
        "notes": "Compare seller report with warehouse movement export.",
        "evidence_ref": "seller-lab://export/2026-12-26"
    }
    endpoint = f"/api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions"
    reviewed = client.post(endpoint, headers=headers(), json=payload)
    assert reviewed.status_code == 201, reviewed.text
    assert reviewed.json()["already_recorded"] is False
    replay = client.post(endpoint, headers=headers(), json=payload)
    assert replay.status_code == 200 and replay.json()["already_recorded"] is True
    conflict = client.post(endpoint, headers=headers(), json={**payload, "outcome": "accepted_variance"})
    assert conflict.status_code == 409
    listed = client.get(endpoint, headers=headers())
    assert listed.status_code == 200, listed.text
    item = next(row for row in listed.json()["exceptions"]
                if row["exception_type"] == "on_hand_decreased")
    assert item["status"] == "investigating"
    assert len(item["history"]) == 1
    assert item["history"][0]["evidence_ref"] == payload["evidence_ref"]
    assert {row["exception_type"] for row in listed.json()["exceptions"]} == {
        "on_hand_decreased", "reserved_quantity_increased", "damaged_quantity_increased"
    }
    assert listed.json()["history_is_append_only"] is True
    summary = listed.json()["summary"]
    assert summary["total"] == 3
    assert summary["reviewed"] == 1
    assert summary["unreviewed"] == 2
    assert summary["by_status"] == {"unreviewed": 2, "investigating": 1}
    assert summary["open"] == 3
    assert summary["resolved"] == 0
    assert summary["by_work_status"] == {"open": 3, "resolved": 0}
    assert all(row["work_status"] == "open" for row in listed.json()["exceptions"])
    assert summary["by_exception_type"] == {
        "on_hand_decreased": 1,
        "reserved_quantity_increased": 1,
        "damaged_quantity_increased": 1
    }

    export_url = "/api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv"
    exported = client.get(export_url, headers=headers())
    assert exported.status_code == 200, exported.text
    export_rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert len(export_rows) == 1
    assert export_rows[0]["snapshot_ref"] == "NOON-EXCEPTION-002"
    assert export_rows[0]["sku"] == "FBN-SNAPSHOT-EXCEPTION"
    assert export_rows[0]["outcome"] == "investigating"
    assert export_rows[0]["evidence_ref"] == payload["evidence_ref"]
    assert export_rows[0]["resolution_ref"] == payload["resolution_ref"]
    filtered = client.get(export_url + f"?snapshot_id={snapshot_id}&country=sa", headers=headers())
    assert filtered.status_code == 200
    assert len(list(csv.DictReader(io.StringIO(filtered.content.decode("utf-8-sig"))))) == 1
    assert client.get(export_url + "?country=ae", headers=headers()).status_code == 200
    assert client.get(export_url + "?snapshot_id=999999", headers=headers()).status_code == 404
    assert client.get(export_url + f"?snapshot_id={snapshot_id}&country=ae",
                      headers=headers()).status_code == 422
    assert client.get(export_url + "?country=invalid", headers=headers()).status_code == 422
    assert client.get(export_url).status_code in (401, 403)

    # A later terminal outcome resolves the active exception without mutating
    # the earlier append-only investigation event.
    resolved_event = client.post(endpoint, headers=headers(), json={
        **payload, "resolution_ref": "NOON-EXCEPTION-REVIEW-RESOLVED-002",
        "outcome": "corrected_at_source",
        "notes": "Warehouse source export corrected; variance reconciled."
    })
    assert resolved_event.status_code == 201, resolved_event.text
    resolved_view = client.get(endpoint, headers=headers()).json()
    resolved_item = next(row for row in resolved_view["exceptions"]
                         if row["exception_type"] == "on_hand_decreased")
    assert resolved_item["status"] == "corrected_at_source"
    assert resolved_item["work_status"] == "resolved"
    assert len(resolved_item["history"]) == 2
    assert resolved_view["summary"]["open"] == 2
    assert resolved_view["summary"]["resolved"] == 1
    assert resolved_view["summary"]["by_work_status"] == {"open": 2, "resolved": 1}


def test_fbn_warehouse_snapshot_exception_review_rejects_unmatched_sku(client):
    product_a = make_product(client, "FBN-SNAPSHOT-EXCEPTION-A")
    product_b = make_product(client, "FBN-SNAPSHOT-EXCEPTION-B")
    client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-EXCEPTION-COVERAGE-001", "country": "ae",
        "as_of": "2026-12-25T10:00:00+04:00", "source_ref": "Noon export 001",
        "lines": [{"product_id": product_a["id"], "on_hand_quantity": 10},
                  {"product_id": product_b["id"], "on_hand_quantity": 5}]
    })
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "NOON-EXCEPTION-COVERAGE-002", "country": "ae",
        "as_of": "2026-12-26T10:00:00+04:00", "source_ref": "Noon export 002",
        "lines": [{"product_id": product_a["id"], "on_hand_quantity": 9}]
    }).json()
    invalid = client.post(
        f"/api/v1/fbn/warehouse-snapshots/{second['id']}/exceptions",
        headers=headers(), json={
            "product_id": product_b["id"], "exception_type": "on_hand_decreased",
            "resolution_ref": "NOON-EXCEPTION-MISSING-001", "outcome": "confirmed",
            "notes": "Do not infer zero quantity for unmatched SKU."
        })
    assert invalid.status_code == 409
    assert invalid.json()["detail"]["code"] == "FBN_SNAPSHOT_EXCEPTION_NOT_PRESENT"
    exception_rows = client.get(
        f"/api/v1/fbn/warehouse-snapshots/{second['id']}/exceptions",
        headers=headers()).json()["exceptions"]
    assert [(row["product_id"], row["exception_type"]) for row in exception_rows] == [
        (product_a["id"], "on_hand_decreased")
    ]

def test_fbn_procurement_traceability_emits_po_line_totals_once_across_multiple_plan_mappings(client):
    product = make_product(client, "FBN-PO-GRAIN-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "PO grain supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "FBN-PO-GRAIN-001", "supplier_id": supplier["id"], "currency": "CNY",
        "lines": [{"product_id": product["id"], "quantity": 10, "unit_cost": "8.00"}]
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    po_line_id = order["lines"][0]["id"]
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "FBN-PO-GRAIN-RECEIPT-001"},
        json={"lines": [{"purchase_order_line_id": po_line_id, "quantity": 8}]})
    assert received.status_code == 200, received.text

    created_plans = []
    for suffix, country in (("A", "sa"), ("B", "ae")):
        plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
            "plan_no": f"FBN-PO-GRAIN-PLAN-{suffix}", "country": country,
            "lines": [{"product_id": product["id"], "quantity": 4}]
        })
        assert plan.status_code == 201, plan.text
        plan_data = plan.json()
        created_plans.append(plan_data)
        mapped = client.post(
            f"/api/v1/fbn/inbound-plans/{plan_data['id']}/procurement-sources",
            headers=headers(), json={
                "source_ref": f"FBN-PO-GRAIN-SOURCE-{suffix}",
                "lines": [{
                    "inbound_plan_line_id": plan_data["lines"][0]["id"],
                    "purchase_order_line_id": po_line_id,
                    "quantity": 4
                }]
            })
        assert mapped.status_code == 200, mapped.text

    exported = client.get("/api/v1/reports/fbn-procurement-traceability.csv", headers=headers())
    assert exported.status_code == 200, exported.text
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    source_rows = [row for row in rows if row["row_type"] == "procurement_source"
                   and row["purchase_order_no"] == "FBN-PO-GRAIN-001"]
    summary_rows = [row for row in rows if row["row_type"] == "plan_line_summary"
                    and row["fbn_plan_no"].startswith("FBN-PO-GRAIN-PLAN-")]
    assert len(source_rows) == 2
    assert len(summary_rows) == 2
    assert sum(row["purchase_order_line_metrics_row"] == "True" for row in source_rows) == 1
    assert sum(int(row["purchase_order_line_quantity"] or 0) for row in source_rows) == 10
    assert sum(int(row["purchase_order_received_quantity"] or 0) for row in source_rows) == 8
    assert sum(int(row["purchase_order_landed_costed_quantity"] or 0) for row in source_rows) == 0
    assert sum(int(row["purchase_order_received_not_landed_costed"] or 0)
               for row in source_rows) == 8
    assert all(not row["grn_accepted_quantity"] and not row["grn_rejected_quantity"]
               for row in source_rows)


def test_grn_completion_requires_exact_sku_membership_not_only_matching_row_count():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with sessions.begin() as db:
            planned = Product(sku="GRN-COVERAGE-PLANNED", name="Planned SKU")
            unexpected = Product(sku="GRN-COVERAGE-UNEXPECTED", name="Unexpected SKU")
            db.add_all([planned, unexpected])
            db.flush()
            plan = FbnInboundPlan(plan_no="GRN-COVERAGE-001", country="sa", status="receiving")
            db.add(plan)
            db.flush()
            db.add(FbnInboundPlanLine(plan_id=plan.id, product_id=planned.id, quantity=3))
            # Simulate a corrupted/manual legacy row set: same count, wrong SKU.
            db.add(FbnGrnReconciliationLine(
                plan_id=plan.id, product_id=unexpected.id, planned_quantity=3,
                accepted_quantity=3, rejected_quantity=0, unidentified_quantity=0
            ))
            plan_id, planned_id, unexpected_id = plan.id, planned.id, unexpected.id
        with sessions() as db:
            report = get_fbn_grn_reconciliation(plan_id, db)
            assert report["complete"] is False
            assert report["missing_product_ids"] == [planned_id]
            assert report["unexpected_product_ids"] == [unexpected_id]
            with pytest.raises(HTTPException) as caught:
                transition_fbn_inbound_plan(
                    plan_id, FbnInboundPlanTransition(status="grn_completed"), db
                )
            assert caught.value.status_code == 409
            assert caught.value.detail["code"] == "FBN_GRN_RECONCILIATION_SKU_MISMATCH"
            assert caught.value.detail["missing_product_ids"] == [planned_id]
            assert caught.value.detail["unexpected_product_ids"] == [unexpected_id]
            db.rollback()
            assert db.get(FbnInboundPlan, plan_id).status == "receiving"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_grn_completion_requires_planned_quantity_to_match_inbound_plan_per_sku():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with sessions.begin() as db:
            product = Product(sku="GRN-QUANTITY-PLANNED", name="Planned SKU")
            db.add(product)
            db.flush()
            plan = FbnInboundPlan(plan_no="GRN-QUANTITY-001", country="sa", status="receiving")
            db.add(plan)
            db.flush()
            db.add(FbnInboundPlanLine(plan_id=plan.id, product_id=product.id, quantity=3))
            # SKU membership is correct, but the legacy/manual GRN planned quantity is not.
            db.add(FbnGrnReconciliationLine(
                plan_id=plan.id, product_id=product.id, planned_quantity=2,
                accepted_quantity=2, rejected_quantity=0, unidentified_quantity=0
            ))
            plan_id, product_id = plan.id, product.id
        with sessions() as db:
            report = get_fbn_grn_reconciliation(plan_id, db)
            assert report["complete"] is False
            assert report["planned_quantity_mismatches"] == [{
                "product_id": product_id, "expected_quantity": 3, "grn_planned_quantity": 2
            }]
            with pytest.raises(HTTPException) as caught:
                transition_fbn_inbound_plan(
                    plan_id, FbnInboundPlanTransition(status="grn_completed"), db
                )
            assert caught.value.status_code == 409
            assert caught.value.detail["code"] == "FBN_GRN_PLANNED_QUANTITY_MISMATCH"
            assert caught.value.detail["mismatches"][0]["expected_quantity"] == 3
            db.rollback()
            assert db.get(FbnInboundPlan, plan_id).status == "receiving"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_fbn_cross_snapshot_exception_queue_filters_review_state_and_market(client):
    product = make_product(client, "FBN-CROSS-QUEUE-SKU")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "CROSS-QUEUE-SA-001", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "seller-lab-queue-001",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 20,
                   "reserved_quantity": 2, "damaged_quantity": 1, "inbound_quantity": 0}]
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "CROSS-QUEUE-SA-002", "country": "sa",
        "as_of": "2026-12-26T10:00:00+03:00", "source_ref": "seller-lab-queue-002",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 15,
                   "reserved_quantity": 4, "damaged_quantity": 3, "inbound_quantity": 0}]
    })
    assert second.status_code == 201, second.text
    snapshot_id = second.json()["id"]
    review = client.post(
        f"/api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions",
        headers=headers(), json={
            "product_id": product["id"], "exception_type": "on_hand_decreased",
            "resolution_ref": "CROSS-QUEUE-REVIEW-001", "outcome": "investigating",
            "notes": "Reconcile against the source export.",
            "evidence_ref": "seller-lab://queue/002"
        })
    assert review.status_code == 201, review.text
    follow_up = client.post(
        f"/api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions",
        headers=headers(), json={
            "product_id": product["id"], "exception_type": "on_hand_decreased",
            "resolution_ref": "CROSS-QUEUE-REVIEW-002", "outcome": "corrected_at_source",
            "notes": "Supplier source export corrected and reconciled.",
            "evidence_ref": "seller-lab://queue/002-correction"
        })
    assert follow_up.status_code == 201, follow_up.text

    endpoint = "/api/v1/fbn/warehouse-snapshot-exceptions"
    open_queue = client.get(endpoint, headers=headers())
    assert open_queue.status_code == 200, open_queue.text
    open_items = open_queue.json()["items"]
    assert all(item["review_status"] == "unreviewed" for item in open_items)
    assert {item["exception_type"] for item in open_items} == {
        "reserved_quantity_increased", "damaged_quantity_increased"
    }
    assert open_queue.json()["summary"]["unreviewed"] == 2

    reviewed = client.get(endpoint + "?review_status=reviewed&country=sa", headers=headers())
    assert reviewed.status_code == 200, reviewed.text
    assert len(reviewed.json()["items"]) == 1
    assert reviewed.json()["items"][0]["exception_type"] == "on_hand_decreased"
    assert reviewed.json()["items"][0]["latest_outcome"] == "corrected_at_source"
    assert reviewed.json()["items"][0]["evidence_ref"] == "seller-lab://queue/002-correction"
    assert reviewed.json()["items"][0]["review_event_count"] == 2
    assert [event["resolution_ref"] for event in reviewed.json()["items"][0]["review_history"]] == [
        "CROSS-QUEUE-REVIEW-001", "CROSS-QUEUE-REVIEW-002"
    ]
    assert reviewed.json()["items"][0]["review_history"][0]["outcome"] == "investigating"
    assert reviewed.json()["items"][0]["work_status"] == "resolved"

    # Historical review is distinct from a terminal reconciliation outcome.
    unresolved = client.get(endpoint + "?review_status=open", headers=headers())
    assert unresolved.status_code == 200, unresolved.text
    assert {(item["exception_type"], item["work_status"]) for item in unresolved.json()["items"]} == {
        ("reserved_quantity_increased", "open"),
        ("damaged_quantity_increased", "open"),
    }
    resolved = client.get(endpoint + "?review_status=resolved", headers=headers())
    assert resolved.status_code == 200, resolved.text
    assert len(resolved.json()["items"]) == 1
    assert resolved.json()["items"][0]["latest_outcome"] == "corrected_at_source"
    assert resolved.json()["summary"]["resolved"] == 1
    assert resolved.json()["summary"]["open"] == 0

    all_items = client.get(endpoint + "?review_status=all", headers=headers()).json()["items"]
    assert len(all_items) == 3
    by_type = client.get(
        endpoint + "?review_status=all&exception_type=damaged_quantity_increased",
        headers=headers()
    )
    assert by_type.status_code == 200, by_type.text
    assert len(by_type.json()["items"]) == 1
    assert by_type.json()["items"][0]["exception_type"] == "damaged_quantity_increased"
    assert client.get(endpoint + "?exception_type=unknown", headers=headers()).status_code == 422
    assert client.get(endpoint + "?review_status=invalid", headers=headers()).status_code == 422
    assert client.get(endpoint + "?country=xx", headers=headers()).status_code == 422
    assert client.get(endpoint).status_code in (401, 403)


def test_fbn_cross_snapshot_exception_queue_uses_stable_snapshot_cursor(client):
    product = make_product(client, "FBN-CURSOR-SKU")
    for index, as_of in enumerate((
        "2026-12-24T10:00:00+03:00",
        "2026-12-25T10:00:00+03:00",
        "2026-12-26T10:00:00+03:00",
    ), start=1):
        response = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
            "snapshot_ref": f"FBN-CURSOR-{index:03d}", "country": "sa",
            "as_of": as_of, "source_ref": f"seller-lab://cursor/{index}",
            "lines": [{
                "product_id": product["id"], "on_hand_quantity": 30 - index * 5,
                "reserved_quantity": index, "damaged_quantity": index,
                "inbound_quantity": 0
            }]
        })
        assert response.status_code == 201, response.text

    endpoint = "/api/v1/fbn/warehouse-snapshot-exceptions"
    first = client.get(endpoint + "?review_status=all&limit=1", headers=headers())
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["page_size"] == 1
    assert page["next_cursor"]["snapshot_id"] > 0
    assert page["next_cursor"]["snapshot_as_of"].endswith("Z")
    cursor = page["next_cursor"]
    second = client.get(
        endpoint + "?review_status=all&limit=1"
        + f"&cursor_as_of={cursor['snapshot_as_of']}&cursor_id={cursor['snapshot_id']}",
        headers=headers()
    )
    assert second.status_code == 200, second.text
    assert second.json()["next_cursor"]["snapshot_id"] != cursor["snapshot_id"]
    second_cursor = second.json()["next_cursor"]
    third = client.get(
        endpoint + "?review_status=all&limit=1"
        + f"&cursor_as_of={second_cursor['snapshot_as_of']}&cursor_id={second_cursor['snapshot_id']}",
        headers=headers()
    )
    assert third.status_code == 200, third.text
    assert third.json()["has_more"] is False
    assert third.json()["next_cursor"] is None
    assert third.json()["summary_scope"] == "page"
    assert client.get(endpoint + "?cursor_id=1", headers=headers()).status_code == 422
    assert client.get(endpoint + "?cursor_as_of=2026-12-26T10:00:00Z", headers=headers()).status_code == 422
    assert client.get(endpoint + "?review_status=all&cursor_as_of=2026-12-26T10:00:00Z&cursor_id=0",
                      headers=headers()).status_code == 422
    assert client.get(endpoint + "?review_status=all&cursor_as_of=2026-12-26T10:00:00Z&cursor_id=-1",
                      headers=headers()).status_code == 422
    assert client.get(endpoint + "?review_status=all&cursor_as_of=2026-12-26T10:00:00&cursor_id=1",
                      headers=headers()).status_code == 422



def test_fbn_cross_snapshot_exception_queue_cursor_breaks_equal_timestamp_ties(client):
    product = make_product(client, "FBN-CURSOR-TIE-SKU")
    created_snapshot_ids = []
    # A market may have only one snapshot per timestamp, but the cross-market
    # queue can legitimately contain equal timestamps for KSA and UAE.
    for country in ("sa", "ae"):
        previous = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
            "snapshot_ref": f"FBN-CURSOR-TIE-{country.upper()}-PREV", "country": country,
            "as_of": "2026-12-25T10:00:00+03:00",
            "source_ref": f"seller-lab://cursor-tie/{country}/previous",
            "lines": [{
                "product_id": product["id"], "on_hand_quantity": 30,
                "reserved_quantity": 1, "damaged_quantity": 0, "inbound_quantity": 0
            }]
        })
        assert previous.status_code == 201, previous.text
        current = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
            "snapshot_ref": f"FBN-CURSOR-TIE-{country.upper()}-CURRENT", "country": country,
            "as_of": "2026-12-26T10:00:00+03:00",
            "source_ref": f"seller-lab://cursor-tie/{country}/current",
            "lines": [{
                "product_id": product["id"], "on_hand_quantity": 20,
                "reserved_quantity": 1, "damaged_quantity": 0, "inbound_quantity": 0
            }]
        })
        assert current.status_code == 201, current.text
        created_snapshot_ids.append(current.json()["id"])

    endpoint = "/api/v1/fbn/warehouse-snapshot-exceptions"
    cursor = None
    seen_snapshot_ids = []
    for _ in range(3):
        query = endpoint + "?review_status=all&limit=1"
        if cursor is not None:
            query += f"&cursor_as_of={cursor['snapshot_as_of']}&cursor_id={cursor['snapshot_id']}"
        page_response = client.get(query, headers=headers())
        assert page_response.status_code == 200, page_response.text
        page = page_response.json()
        seen_snapshot_ids.extend(item["snapshot_id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break

    assert set(seen_snapshot_ids) == set(created_snapshot_ids)
    assert len(seen_snapshot_ids) == len(created_snapshot_ids)
    assert seen_snapshot_ids == sorted(created_snapshot_ids, reverse=True)


def test_procurement_grn_trace_flags_legacy_under_and_over_accounted_rows():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with sessions.begin() as db:
            products = [
                Product(sku="TRACE-UNDER", name="Under accounted"),
                Product(sku="TRACE-OVER", name="Over accounted"),
                Product(sku="TRACE-RETURN", name="Rejected return pending"),
            ]
            db.add_all(products)
            db.flush()
            plan = FbnInboundPlan(plan_no="TRACE-RISK-001", country="sa", status="receiving")
            db.add(plan)
            db.flush()
            for product in products:
                db.add(FbnInboundPlanLine(
                    plan_id=plan.id, product_id=product.id, quantity=3
                ))
            db.flush()
            # Simulate legacy/corrupted warehouse records that bypassed the
            # database CHECK constraint; normal writes must continue enforcing it.
            db.execute(text("PRAGMA ignore_check_constraints=ON"))
            db.add_all([
                FbnGrnReconciliationLine(
                    plan_id=plan.id, product_id=products[0].id, planned_quantity=3,
                    accepted_quantity=1, rejected_quantity=1, unidentified_quantity=0
                ),
                FbnGrnReconciliationLine(
                    plan_id=plan.id, product_id=products[1].id, planned_quantity=3,
                    accepted_quantity=4, rejected_quantity=0, unidentified_quantity=0
                ),
                FbnGrnReconciliationLine(
                    plan_id=plan.id, product_id=products[2].id, planned_quantity=3,
                    accepted_quantity=2, rejected_quantity=1, unidentified_quantity=0
                ),
            ])
            db.flush()
            result = get_fbn_procurement_grn_trace(plan.id, db)
            by_sku = {line["sku"]: line for line in result["lines"]}
            assert by_sku["TRACE-UNDER"]["grn_reconciliation_status"] == "under_accounted"
            assert "grn_quantity_under_accounted" in by_sku["TRACE-UNDER"]["risk_flags"]
            assert by_sku["TRACE-UNDER"]["reconciliation_status"] == "attention"
            assert by_sku["TRACE-OVER"]["grn_reconciliation_status"] == "over_accounted"
            assert "grn_quantity_over_accounted" in by_sku["TRACE-OVER"]["risk_flags"]
            assert by_sku["TRACE-OVER"]["reconciliation_status"] == "blocked"
            assert "grn_rejected_return_pending" in by_sku["TRACE-RETURN"]["risk_flags"]
            assert result["reconciliation_summary"] == {
                "line_count": 3, "awaiting_grn": 0, "in_progress": 0,
                "attention": 2, "blocked": 1, "reconciled": 0,
                "scope": "inbound_plan_lines"
            }
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_quick_asn_readiness_subtracts_active_plan_reservations(client):
    product = make_product(client, "FBN-QUICK-RESERVATION")
    _seed_fbn_inventory(client, product["id"], 10, "FBN-QUICK-RESERVATION-STOCK")
    draft = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-QUICK-RESERVATION-001",
        "lines": [{"product_id": product["id"], "quantity": 7}],
    }).json()
    before_reservation = client.post("/api/v1/fbn/asn-readiness", headers=headers(), json={
        "items": [{"product_id": product["id"], "quantity": 4}],
    })
    assert before_reservation.status_code == 200
    assert before_reservation.json()["items"][0]["available_for_new_plan"] == 10
    assert before_reservation.json()["ready"] is True

    reserved = client.post(f"/api/v1/fbn/inbound-plans/{draft['id']}/transition",
        headers=headers(), json={"status": "ready_for_seller_lab"})
    assert reserved.status_code == 200, reserved.text
    after_reservation = client.post("/api/v1/fbn/asn-readiness", headers=headers(), json={
        "items": [{"product_id": product["id"], "quantity": 4}],
    })
    assert after_reservation.status_code == 200
    line = after_reservation.json()["items"][0]
    assert line["local_on_hand"] == 10
    assert line["reserved_by_active_plans"] == 7
    assert line["available_for_new_plan"] == 3
    assert line["ready"] is False
    assert "已被其他 FBN 计划预留 7" in line["warnings"][0]
    assert after_reservation.json()["ready"] is False


def test_fbn_procurement_trace_summary_reports_unmapped_plan_lines(client):
    product = make_product(client, "FBN-PROCUREMENT-SUMMARY-UNMAPPED")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-PROCUREMENT-SUMMARY-UNMAPPED",
        "lines": [{"product_id": product["id"], "quantity": 10}],
    })
    assert plan.status_code == 201, plan.text
    response = client.get(
        f"/api/v1/fbn/inbound-plans/{plan.json()['id']}/procurement-grn-trace",
        headers=headers())
    assert response.status_code == 200, response.text
    summary = response.json()["procurement_summary"]
    assert summary == {
        "line_count": 1,
        "complete_lines": 0,
        "partial_lines": 0,
        "unmapped_lines": 1,
        "over_mapped_lines": 0,
        "planned_quantity": 10,
        "mapped_quantity": 0,
        "unmapped_quantity": 10,
        "status": "incomplete",
        "scope": "inbound_plan_lines",
        "boundary": "Internal PO-to-FBN traceability only; not proof of supplier payment, export clearance, carrier handover, or Noon warehouse receipt.",
    }


def test_fbn_procurement_trace_summary_reports_partial_source_coverage(client):
    product = make_product(client, "FBN-PROCUREMENT-SUMMARY-PARTIAL")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "FBN summary supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "FBN-PROCUREMENT-SUMMARY-PO", "supplier_id": supplier["id"],
        "lines": [{"product_id": product["id"], "quantity": 10, "unit_cost": "5.00"}],
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    po_line_id = order["lines"][0]["id"]
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "FBN-PROCUREMENT-SUMMARY-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": po_line_id, "quantity": 6}]})
    assert received.status_code == 200, received.text
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-PROCUREMENT-SUMMARY-PARTIAL",
        "lines": [{"product_id": product["id"], "quantity": 10}],
    }).json()
    mapped = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-sources",
        headers=headers(), json={"source_ref": "SUPPLIER-BATCH-001", "lines": [{
            "inbound_plan_line_id": plan["lines"][0]["id"],
            "purchase_order_line_id": po_line_id, "quantity": 6,
        }]})
    assert mapped.status_code == 200, mapped.text
    response = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-grn-trace",
        headers=headers())
    assert response.status_code == 200, response.text
    summary = response.json()["procurement_summary"]
    assert summary["status"] == "incomplete"
    assert summary["complete_lines"] == 0
    assert summary["partial_lines"] == 1
    assert summary["unmapped_lines"] == 0
    assert summary["planned_quantity"] == 10
    assert summary["mapped_quantity"] == 6
    assert summary["unmapped_quantity"] == 4


def test_fbn_procurement_trace_exposes_po_landed_cost_allocation_evidence(client):
    product = make_product(client, "FBN-COST-EVIDENCE-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "FBN cost evidence supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "FBN-COST-EVIDENCE-PO", "supplier_id": supplier["id"],
        "currency": "CNY",
        "lines": [{"product_id": product["id"], "quantity": 5, "unit_cost": "10.00"}],
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    po_line_id = order["lines"][0]["id"]
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "FBN-COST-EVIDENCE-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": po_line_id, "quantity": 4}]})
    assert received.status_code == 200, received.text
    allocation = client.post(
        f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={
            "allocation_ref": "FBN-COST-EVIDENCE-ALLOC",
            "allocation_basis": "quantity",
            "shipping_cost": "4.00", "customs_cost": "2.00", "handling_cost": "2.00",
            "lines": [{"purchase_order_line_id": po_line_id, "quantity": 2}],
        })
    assert allocation.status_code == 201, allocation.text
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-COST-EVIDENCE-PLAN",
        "lines": [{"product_id": product["id"], "quantity": 3}],
    }).json()
    mapped = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-sources",
        headers=headers(), json={"source_ref": "FBN-COST-EVIDENCE-BATCH", "lines": [{
            "inbound_plan_line_id": plan["lines"][0]["id"],
            "purchase_order_line_id": po_line_id, "quantity": 3,
        }]})
    assert mapped.status_code == 200, mapped.text
    trace = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-grn-trace",
        headers=headers())
    assert trace.status_code == 200, trace.text
    source = trace.json()["lines"][0]["procurement_sources"][0]
    assert source["landed_cost_allocation_scope"] == "purchase_order_line"
    assert source["landed_costed_quantity"] == 2
    assert source["unlanded_received_quantity"] == 2
    assert source["landed_cost_allocations"] == [{
        "allocation_ref": "FBN-COST-EVIDENCE-ALLOC",
        "currency": "CNY",
        "allocation_basis": "quantity",
        "quantity": 2,
        "purchase_unit_cost": "10.0000",
        "allocated_shipping": "4.00",
        "allocated_customs": "2.00",
        "allocated_handling": "2.00",
        "landed_total": "28.00",
        "landed_unit_cost": "14.0000",
    }]


def test_fbn_procurement_traceability_csv_exports_cost_allocation_details_once(client):
    product = make_product(client, "FBN-COST-CSV-SKU")
    supplier = client.post("/api/v1/suppliers", headers=headers(), json={
        "name": "FBN CSV cost supplier", "country": "China"
    }).json()
    order = client.post("/api/v1/purchase-orders", headers=headers(), json={
        "order_no": "FBN-COST-CSV-PO", "supplier_id": supplier["id"],
        "currency": "CNY",
        "lines": [{"product_id": product["id"], "quantity": 4, "unit_cost": "8.00"}],
    }).json()
    approve_supplier(client, order["supplier_id"])
    assert client.post(f"/api/v1/purchase-orders/{order['id']}/approve",
        headers=headers()).status_code == 200
    po_line_id = order["lines"][0]["id"]
    received = client.post(f"/api/v1/purchase-orders/{order['id']}/receive",
        headers={**headers(), "Idempotency-Key": "FBN-COST-CSV-RECEIPT"},
        json={"lines": [{"purchase_order_line_id": po_line_id, "quantity": 4}]})
    assert received.status_code == 200, received.text
    allocation = client.post(
        f"/api/v1/purchase-orders/{order['id']}/landed-cost-allocations",
        headers=headers(), json={
            "allocation_ref": "FBN-COST-CSV-ALLOC",
            "allocation_basis": "quantity",
            "shipping_cost": "4.00", "customs_cost": "0.00", "handling_cost": "0.00",
            "lines": [{"purchase_order_line_id": po_line_id, "quantity": 2}],
        })
    assert allocation.status_code == 201, allocation.text
    plans = []
    for suffix in ("A", "B"):
        plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
            "plan_no": f"FBN-COST-CSV-PLAN-{suffix}",
            "lines": [{"product_id": product["id"], "quantity": 1}],
        }).json()
        mapped = client.post(
            f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-sources",
            headers=headers(), json={"source_ref": f"FBN-COST-CSV-BATCH-{suffix}", "lines": [{
                "inbound_plan_line_id": plan["lines"][0]["id"],
                "purchase_order_line_id": po_line_id, "quantity": 1,
            }]})
        assert mapped.status_code == 200, mapped.text
        plans.append(plan)
    exported = client.get("/api/v1/reports/fbn-procurement-traceability.csv",
        headers=headers())
    assert exported.status_code == 200, exported.text
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    source_rows = [row for row in rows if row["row_type"] == "procurement_source"
                   and row["purchase_order_no"] == "FBN-COST-CSV-PO"]
    assert len(source_rows) == 2
    metric_rows = [row for row in source_rows if row["purchase_order_line_metrics_row"] == "True"]
    assert len(metric_rows) == 1
    details = json.loads(metric_rows[0]["landed_cost_allocations_json"])
    assert details == [{
        "allocation_ref": "FBN-COST-CSV-ALLOC",
        "currency": "CNY",
        "allocation_basis": "quantity",
        "quantity": 2,
        "purchase_unit_cost": "8.0000",
        "allocated_shipping": "4.00",
        "allocated_customs": "0.00",
        "allocated_handling": "0.00",
        "landed_total": "20.00",
        "landed_unit_cost": "10.0000",
    }]
    assert all(not row["landed_cost_allocations_json"] for row in source_rows
               if row["purchase_order_line_metrics_row"] != "True")


def test_fbn_handover_requires_immutable_carrier_evidence_and_is_idempotent(client):
    product = make_product(client, "FBN-DISPATCH-EVIDENCE")
    _seed_fbn_inventory(client, product["id"], 3, "FBN-DISPATCH-EVIDENCE-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-DISPATCH-EVIDENCE-001",
        "lines": [{"product_id": product["id"], "quantity": 3}],
    }).json()
    ready = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "ready_for_seller_lab"})
    assert ready.status_code == 200
    created = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "seller_lab_created", "seller_lab_asn_ref": "ASN-DISPATCH-001", "seller_lab_asn_evidence_ref": "seller-lab/ASN-DISPATCH-001.png"})
    assert created.status_code == 200
    blocked = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "FBN_DISPATCH_HANDOVER_EVIDENCE_REQUIRED"
    inventory = client.get("/api/v1/inventory/movements", headers=headers(),
        params={"product_id": product["id"]}).json()
    assert not any(row["movement_type"] == "fbn_handover" for row in inventory["items"])
    evidence = _record_fbn_dispatch_handover(client, plan["id"], "FBN-DISPATCH-EVIDENCE-REF")
    assert evidence.status_code == 201, evidence.text
    payload = evidence.json()
    assert payload["manifest"] == [{
        "product_id": product["id"], "sku": "FBN-DISPATCH-EVIDENCE",
        "planned_quantity": 3, "handover_quantity": 3,
    }]
    assert payload["handed_over_at"] == "2026-12-29T12:00:00+08:00"
    replay = _record_fbn_dispatch_handover(client, plan["id"], "FBN-DISPATCH-EVIDENCE-REF")
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-handover",
        headers=headers(), json={
            "handover_ref": "FBN-DISPATCH-EVIDENCE-REF", "carrier_name": "Other Carrier",
            "tracking_number": "OTHER", "handed_over_at": "2026-12-29T12:00:00+08:00",
            "evidence_ref": "proofs/other.pdf"
        })
    assert conflict.status_code == 409
    fetched = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-handover",
        headers=headers())
    assert fetched.status_code == 200
    assert fetched.json()["handover_ref"] == "FBN-DISPATCH-EVIDENCE-REF"
    handed = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert handed.status_code == 200, handed.text


def test_fbn_dispatch_handover_requires_created_asn_and_timezone(client):
    product = make_product(client, "FBN-DISPATCH-ASN-GATE")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-DISPATCH-ASN-GATE-001",
        "lines": [{"product_id": product["id"], "quantity": 1}],
    }).json()
    payload = {
        "handover_ref": "FBN-DISPATCH-ASN-GATE-REF",
        "carrier_name": "Test Carrier", "tracking_number": "TRACK-ASN-GATE",
        "handed_over_at": "2026-12-29T12:00:00+08:00",
        "evidence_ref": "proofs/asn-gate.pdf",
    }
    before_asn = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-handover",
        headers=headers(), json=payload)
    assert before_asn.status_code == 409
    naive = {**payload, "handed_over_at": "2026-12-29T12:00:00"}
    rejected = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-handover",
        headers=headers(), json=naive)
    assert rejected.status_code == 422


def test_fbn_dispatch_exceptions_are_append_only_idempotent_and_bounded_by_handover(client):
    product = make_product(client, "FBN-CARRIER-EXCEPTION")
    _seed_fbn_inventory(client, product["id"], 4, "FBN-CARRIER-EXCEPTION-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-CARRIER-EXCEPTION-001",
        "lines": [{"product_id": product["id"], "quantity": 4}],
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    payload = {
        "exception_ref": "CARRIER-SHORT-001",
        "product_id": product["id"],
        "exception_type": "short_shipment",
        "quantity": 2,
        "occurred_at": "2026-12-29T12:00:00+08:00",
        "evidence_ref": "carrier/case-short-001.pdf",
        "notes": "Two units not present at delivery"
    }
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=payload)
    assert first.status_code == 201, first.text
    replay = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=payload)
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={**payload, "quantity": 1})
    assert conflict.status_code == 409
    excessive = {**payload, "exception_ref": "CARRIER-SHORT-002", "quantity": 3}
    rejected = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=excessive)
    assert rejected.status_code == 409
    listing = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers())
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 1
    assert listing.json()["unit_exception_quantity"] == 2
    assert listing.json()["inventory_mutated"] is False
    reconciliation = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-reconciliation",
        headers=headers()).json()
    assert reconciliation["lines"][0]["expected_delivery_after_exceptions"] == 2
    assert reconciliation["lines"][0]["status"] == "awaiting_grn"
    inventory = client.get("/api/v1/inventory/movements", headers=headers(),
        params={"product_id": product["id"]}).json()
    assert sum(row["quantity_delta"] for row in inventory["items"]) == 0


def test_fbn_dispatch_exception_requires_handover_and_valid_sku(client):
    product = make_product(client, "FBN-CARRIER-EXCEPTION-GATE")
    _seed_fbn_inventory(client, product["id"], 2, "FBN-CARRIER-EXCEPTION-GATE-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-CARRIER-EXCEPTION-GATE-001",
        "lines": [{"product_id": product["id"], "quantity": 2}],
    }).json()
    payload = {
        "exception_ref": "CARRIER-EXCEPTION-GATE-001",
        "product_id": product["id"], "exception_type": "lost_in_transit",
        "quantity": 1, "occurred_at": "2026-12-29T12:00:00+08:00",
        "evidence_ref": "carrier/loss.pdf"
    }
    before_handover = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=payload)
    assert before_handover.status_code == 409
    _move_fbn_plan_to_receiving(client, plan["id"])
    outside_manifest = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={**payload, "product_id": product["id"] + 99999})
    assert outside_manifest.status_code == 422


def test_fbn_delivery_delay_is_zero_quantity_and_grn_variance_is_per_sku(client):
    product = make_product(client, "FBN-CARRIER-DELAY")
    _seed_fbn_inventory(client, product["id"], 3, "FBN-CARRIER-DELAY-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-CARRIER-DELAY-001",
        "lines": [{"product_id": product["id"], "quantity": 3}],
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    payload = {
        "exception_ref": "CARRIER-DELAY-001", "product_id": product["id"],
        "exception_type": "delivery_delay", "quantity": 0,
        "occurred_at": "2026-12-29T12:00:00+08:00",
        "evidence_ref": "carrier/delay-update.pdf"
    }
    delayed = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=payload)
    assert delayed.status_code == 201, delayed.text
    damaged = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={
            **payload, "exception_ref": "CARRIER-DAMAGE-001",
            "exception_type": "damaged_in_transit", "quantity": 1,
            "evidence_ref": "carrier/damage-report.pdf"
        })
    assert damaged.status_code == 201, damaged.text
    invalid = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={**payload, "exception_ref": "CARRIER-DELAY-INVALID", "quantity": 1})
    assert invalid.status_code == 422
    grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers(), json={"lines": [{
            "product_id": product["id"], "accepted_quantity": 2,
            "rejected_quantity": 1, "unidentified_quantity": 0
        }]})
    assert grn.status_code == 201, grn.text
    reconciliation = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-reconciliation",
        headers=headers()).json()
    assert reconciliation["lines"][0]["grn_accounted_quantity"] == 3
    assert reconciliation["lines"][0]["reported_exception_quantity"] == 1
    assert reconciliation["lines"][0]["reported_damaged_quantity"] == 1
    assert reconciliation["lines"][0]["reported_short_or_lost_quantity"] == 0
    # Damage may still be delivered and recorded as rejected in the GRN;
    # it must not be treated as a missing shipment.
    assert reconciliation["lines"][0]["expected_delivery_after_exceptions"] == 3
    assert reconciliation["lines"][0]["grn_vs_expected_delivery_delta"] == 0
    assert reconciliation["lines"][0]["status"] == "matched"



def test_fbn_incremental_grn_batches_are_append_only_bounded_and_finalize_aggregate(client):
    first = make_product(client, "FBN-GRN-BATCH-FIRST")
    second = make_product(client, "FBN-GRN-BATCH-SECOND")
    _seed_fbn_inventory(client, first["id"], 5, "FBN-GRN-BATCH-FIRST-STOCK")
    _seed_fbn_inventory(client, second["id"], 3, "FBN-GRN-BATCH-SECOND-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-GRN-BATCH-001",
        "lines": [
            {"product_id": first["id"], "quantity": 5},
            {"product_id": second["id"], "quantity": 3},
        ],
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])

    first_payload = {
        "batch_ref": "GRN-BATCH-001",
        "lines": [
            {"product_id": first["id"], "accepted_quantity": 2,
             "rejected_quantity": 0, "unidentified_quantity": 0},
            {"product_id": second["id"], "accepted_quantity": 0,
             "rejected_quantity": 1, "unidentified_quantity": 0},
        ],
    }
    created = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json=first_payload)
    assert created.status_code == 201, created.text
    assert created.json()["complete"] is False
    assert created.json()["totals"]["accounted"] == 3
    assert created.json()["totals"]["remaining"] == 5
    replay = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json=first_payload)
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    conflict = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json={**first_payload, "lines": [
            {"product_id": first["id"], "accepted_quantity": 1,
             "rejected_quantity": 1, "unidentified_quantity": 0},
            {"product_id": second["id"], "accepted_quantity": 0,
             "rejected_quantity": 1, "unidentified_quantity": 0},
        ]})
    assert conflict.status_code == 409
    exceeded = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json={"batch_ref": "GRN-BATCH-OVER",
            "lines": [{"product_id": first["id"], "accepted_quantity": 4,
                       "rejected_quantity": 0, "unidentified_quantity": 0}]})
    assert exceeded.status_code == 409

    second_payload = {
        "batch_ref": "GRN-BATCH-002",
        "lines": [
            {"product_id": first["id"], "accepted_quantity": 2,
             "rejected_quantity": 1, "unidentified_quantity": 0},
            {"product_id": second["id"], "accepted_quantity": 2,
             "rejected_quantity": 0, "unidentified_quantity": 0},
        ],
    }
    completed = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json=second_payload)
    assert completed.status_code == 201, completed.text
    assert completed.json()["complete"] is True
    assert completed.json()["totals"]["accounted"] == 8
    assert completed.json()["totals"]["remaining"] == 0
    assert len(completed.json()["batches"]) == 2

    grn = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-reconciliation",
        headers=headers())
    assert grn.status_code == 200
    assert grn.json()["complete"] is True
    by_product = {line["product_id"]: line for line in grn.json()["lines"]}
    assert by_product[first["id"]]["accepted_quantity"] == 4
    assert by_product[first["id"]]["rejected_quantity"] == 1
    assert by_product[second["id"]]["accepted_quantity"] == 2
    assert by_product[second["id"]]["rejected_quantity"] == 1

    finalized = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "grn_completed"})
    assert finalized.status_code == 200, finalized.text



def test_fbn_incremental_dispatch_batches_are_append_only_and_deduct_stock_once(client):
    product_a = make_product(client, "FBN-DISPATCH-BATCH-A")
    product_b = make_product(client, "FBN-DISPATCH-BATCH-B")
    _seed_fbn_inventory(client, product_a["id"], 5, "FBN-DISPATCH-BATCH-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 3, "FBN-DISPATCH-BATCH-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-DISPATCH-BATCH-001",
        "lines": [
            {"product_id": product_a["id"], "quantity": 5},
            {"product_id": product_b["id"], "quantity": 3},
        ],
    }).json()
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {
            "seller_lab_asn_ref": "ASN-DISPATCH-BATCH-001",
            "seller_lab_asn_evidence_ref": "seller-lab/ASN-DISPATCH-BATCH-001.png",
        }),
    ]:
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert moved.status_code == 200, moved.text

    first_payload = {
        "batch_ref": "DISPATCH-BATCH-001", "carrier_name": "Carrier A",
        "tracking_number": "TRACK-A", "handed_over_at": "2026-12-29T10:00:00+08:00",
        "evidence_ref": "proofs/dispatch-a.png",
        "lines": [{"product_id": product_a["id"], "quantity": 2},
                  {"product_id": product_b["id"], "quantity": 1}],
    }
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json=first_payload)
    assert first.status_code == 201, first.text
    assert first.json()["complete"] is False
    assert first.json()["totals"] == {"planned": 8, "handed_over": 3, "remaining": 5}
    replay = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json=first_payload)
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True
    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json={**first_payload, "lines": [
            {"product_id": product_a["id"], "quantity": 1},
            {"product_id": product_b["id"], "quantity": 2},
        ]})
    assert conflict.status_code == 409
    exceeded = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json={
            "batch_ref": "DISPATCH-BATCH-OVER", "carrier_name": "Carrier A",
            "tracking_number": "TRACK-A", "handed_over_at": "2026-12-29T11:00:00+08:00",
            "evidence_ref": "proofs/dispatch-over.png",
            "lines": [{"product_id": product_a["id"], "quantity": 4}],
        })
    assert exceeded.status_code == 409
    movements = client.get("/api/v1/inventory/movements", headers=headers(),
        params={"product_id": product_a["id"]}).json()["items"]
    assert not any(row["movement_type"] == "fbn_handover" for row in movements)

    second_payload = {
        "batch_ref": "DISPATCH-BATCH-002", "carrier_name": "Carrier B",
        "tracking_number": "TRACK-B", "handed_over_at": "2026-12-29T11:00:00+08:00",
        "evidence_ref": "proofs/dispatch-b.png",
        "lines": [{"product_id": product_a["id"], "quantity": 3},
                  {"product_id": product_b["id"], "quantity": 2}],
    }
    second = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json=second_payload)
    assert second.status_code == 201, second.text
    assert second.json()["complete"] is True
    assert second.json()["totals"] == {"planned": 8, "handed_over": 8, "remaining": 0}
    assert len(second.json()["batches"]) == 2
    assert second.json()["inventory_mutated"] is False

    handover = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-handover",
        headers=headers())
    assert handover.status_code == 200
    assert handover.json()["handover_ref"] == f"BATCHED-{plan['id']}"
    moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert moved.status_code == 200, moved.text
    for product, expected_delta in [(product_a, -5), (product_b, -3)]:
        rows = client.get("/api/v1/inventory/movements", headers=headers(),
            params={"product_id": product["id"]}).json()["items"]
        handovers = [row for row in rows if row["movement_type"] == "fbn_handover"]
        assert len(handovers) == 1
        assert handovers[0]["quantity_delta"] == expected_delta

    readback = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers())
    assert readback.status_code == 200
    assert readback.json()["complete"] is True
    legacy_mix = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-handover",
        headers=headers(), json={
            "handover_ref": "LEGACY-MIX", "carrier_name": "Carrier",
            "tracking_number": "TRACK", "handed_over_at": "2026-12-29T12:00:00+08:00",
            "evidence_ref": "proofs/legacy.png"
        })
    assert legacy_mix.status_code == 409



def test_dispatch_exception_may_be_linked_to_partial_dispatch_batch_and_is_bounded(client):
    product = make_product(client, "FBN-EXCEPTION-BATCH-SKU")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-EXCEPTION-BATCH-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-EXCEPTION-BATCH-001",
        "lines": [{"product_id": product["id"], "quantity": 5}],
    }).json()
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {
            "seller_lab_asn_ref": "ASN-EXCEPTION-BATCH-001",
            "seller_lab_asn_evidence_ref": "seller-lab/ASN-EXCEPTION-BATCH-001.png",
        }),
    ]:
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert moved.status_code == 200, moved.text

    batch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json={
            "batch_ref": "DISPATCH-EXCEPTION-BATCH-001",
            "carrier_name": "Carrier A", "tracking_number": "TRACK-EXC-A",
            "handed_over_at": "2026-12-29T10:00:00+08:00",
            "evidence_ref": "proofs/dispatch-exc-a.png",
            "lines": [{"product_id": product["id"], "quantity": 2}],
        })
    assert batch.status_code == 201, batch.text
    assert batch.json()["complete"] is False

    no_batch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={
            "exception_ref": "EXC-NO-BATCH-001", "product_id": product["id"],
            "exception_type": "short_shipment", "quantity": 1,
            "occurred_at": "2026-12-29T10:30:00+08:00",
            "evidence_ref": "proofs/no-batch.png",
        })
    assert no_batch.status_code == 409

    payload = {
        "exception_ref": "EXC-BATCH-SHORT-001", "product_id": product["id"],
        "dispatch_batch_ref": "DISPATCH-EXCEPTION-BATCH-001",
        "exception_type": "short_shipment", "quantity": 1,
        "occurred_at": "2026-12-29T10:30:00+08:00",
        "evidence_ref": "proofs/short-batch-a.png",
    }
    created = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["dispatch_batch_ref"] == "DISPATCH-EXCEPTION-BATCH-001"
    replay = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json=payload)
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True

    conflict = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={**payload, "quantity": 2})
    assert conflict.status_code == 409
    batch_over = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={**payload, "exception_ref": "EXC-BATCH-OVER-001", "quantity": 2})
    assert batch_over.status_code == 409
    wrong_batch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={**payload, "exception_ref": "EXC-BATCH-MISSING-001",
                                  "dispatch_batch_ref": "NO-SUCH-BATCH"})
    assert wrong_batch.status_code == 409

    listing = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers())
    assert listing.status_code == 200
    assert listing.json()["unit_exception_quantity"] == 1
    assert listing.json()["items"][0]["dispatch_batch_ref"] == "DISPATCH-EXCEPTION-BATCH-001"


def test_dispatch_exception_batch_reference_migration_adds_column_to_existing_table():
    from sqlalchemy import inspect as sa_inspect
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE fbn_dispatch_exception_events (id INTEGER PRIMARY KEY, exception_ref VARCHAR(96))"
        )
        ensure_dispatch_batch_ref_column(connection)
        columns = {row["name"] for row in sa_inspect(connection).get_columns(
            "fbn_dispatch_exception_events")}
        indexes = {row["name"] for row in sa_inspect(connection).get_indexes(
            "fbn_dispatch_exception_events")}
        assert "dispatch_batch_ref" in columns
        assert "ix_fbn_dispatch_exception_events_dispatch_batch_ref" in indexes
    engine.dispose()



def test_fbn_grn_batches_link_to_dispatch_batches_and_enforce_per_dispatch_sku_limits(client):
    product = make_product(client, "FBN-GRN-DISPATCH-LINK")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-GRN-DISPATCH-LINK-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-GRN-DISPATCH-LINK-001",
        "lines": [{"product_id": product["id"], "quantity": 5}],
    }).json()
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {
            "seller_lab_asn_ref": "ASN-GRN-DISPATCH-LINK-001",
            "seller_lab_asn_evidence_ref": "seller-lab/ASN-GRN-DISPATCH-LINK-001.png",
        }),
    ]:
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert moved.status_code == 200, moved.text

    for batch_ref, quantity in [("DISPATCH-GRN-LINK-001", 2), ("DISPATCH-GRN-LINK-002", 3)]:
        dispatch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
            headers=headers(), json={
                "batch_ref": batch_ref, "carrier_name": "Carrier",
                "tracking_number": "TRACK-" + batch_ref,
                "handed_over_at": "2026-12-29T10:00:00+08:00",
                "evidence_ref": "proofs/" + batch_ref + ".png",
                "lines": [{"product_id": product["id"], "quantity": quantity}],
            })
        assert dispatch.status_code == 201, dispatch.text
    moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "handed_over"})
    assert moved.status_code == 200, moved.text
    moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "receiving"})
    assert moved.status_code == 200, moved.text

    first_payload = {
        "batch_ref": "GRN-DISPATCH-LINK-001",
        "dispatch_batch_ref": "DISPATCH-GRN-LINK-001",
        "lines": [{"product_id": product["id"], "accepted_quantity": 2,
                   "rejected_quantity": 0, "unidentified_quantity": 0}],
    }
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json=first_payload)
    assert first.status_code == 201, first.text
    assert first.json()["complete"] is False
    assert first.json()["batches"][0]["dispatch_batch_ref"] == "DISPATCH-GRN-LINK-001"

    over_batch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json={
            "batch_ref": "GRN-DISPATCH-LINK-OVER",
            "dispatch_batch_ref": "DISPATCH-GRN-LINK-001",
            "lines": [{"product_id": product["id"], "accepted_quantity": 1,
                       "rejected_quantity": 0, "unidentified_quantity": 0}],
        })
    assert over_batch.status_code == 409
    no_link = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json={
            "batch_ref": "GRN-DISPATCH-LINK-NOREF",
            "lines": [{"product_id": product["id"], "accepted_quantity": 1,
                       "rejected_quantity": 0, "unidentified_quantity": 0}],
        })
    assert no_link.status_code == 409
    missing_dispatch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json={
            "batch_ref": "GRN-DISPATCH-LINK-MISSING",
            "dispatch_batch_ref": "NO-SUCH-DISPATCH-BATCH",
            "lines": [{"product_id": product["id"], "accepted_quantity": 1,
                       "rejected_quantity": 0, "unidentified_quantity": 0}],
        })
    assert missing_dispatch.status_code == 409

    second = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
        headers=headers(), json={
            "batch_ref": "GRN-DISPATCH-LINK-002",
            "dispatch_batch_ref": "DISPATCH-GRN-LINK-002",
            "lines": [{"product_id": product["id"], "accepted_quantity": 3,
                       "rejected_quantity": 0, "unidentified_quantity": 0}],
        })
    assert second.status_code == 201, second.text
    assert second.json()["complete"] is True
    assert second.json()["totals"]["accepted"] == 5
    assert {row["dispatch_batch_ref"] for row in second.json()["batches"]} == {
        "DISPATCH-GRN-LINK-001", "DISPATCH-GRN-LINK-002"
    }
    completed = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
        headers=headers(), json={"status": "grn_completed"})
    assert completed.status_code == 200, completed.text


def test_grn_dispatch_batch_reference_migration_adds_column_to_existing_table():
    from sqlalchemy import inspect as sa_inspect
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE fbn_grn_batches (id INTEGER PRIMARY KEY, batch_ref VARCHAR(96))"
        )
        ensure_grn_dispatch_batch_ref_column(connection)
        columns = {row["name"] for row in sa_inspect(connection).get_columns("fbn_grn_batches")}
        indexes = {row["name"] for row in sa_inspect(connection).get_indexes("fbn_grn_batches")}
        assert "dispatch_batch_ref" in columns
        assert "ix_fbn_grn_batches_dispatch_batch_ref" in indexes
    engine.dispose()


def test_fbn_dispatch_reconciliation_reports_partial_and_per_batch_grn_variances(client):
    product = make_product(client, "FBN-BATCH-RECONCILIATION-SKU")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-BATCH-RECONCILIATION-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-BATCH-RECONCILIATION-001",
        "lines": [{"product_id": product["id"], "quantity": 5}],
    }).json()
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {
            "seller_lab_asn_ref": "ASN-BATCH-RECONCILIATION-001",
            "seller_lab_asn_evidence_ref": "seller-lab/ASN-BATCH-RECONCILIATION-001.png",
        }),
    ]:
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert moved.status_code == 200, moved.text

    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json={
            "batch_ref": "DISPATCH-RECON-001", "carrier_name": "Carrier A",
            "tracking_number": "TRACK-RECON-A",
            "handed_over_at": "2026-12-29T10:00:00+08:00",
            "evidence_ref": "proofs/dispatch-recon-a.png",
            "lines": [{"product_id": product["id"], "quantity": 2}],
        })
    assert first.status_code == 201, first.text
    exception = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={
            "exception_ref": "EXC-RECON-SHORT-001", "product_id": product["id"],
            "dispatch_batch_ref": "DISPATCH-RECON-001",
            "exception_type": "short_shipment", "quantity": 1,
            "occurred_at": "2026-12-29T10:30:00+08:00",
            "evidence_ref": "proofs/short-recon-a.png",
        })
    assert exception.status_code == 201, exception.text

    partial = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-reconciliation",
        headers=headers())
    assert partial.status_code == 200
    assert partial.json()["handover_complete"] is False
    first_line = partial.json()["batch_reconciliation"][0]["lines"][0]
    assert first_line["dispatched_quantity"] == 2
    assert first_line["expected_delivery_quantity"] == 1
    assert first_line["grn_accounted_quantity"] is None
    assert first_line["status"] == "awaiting_grn"

    second = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json={
            "batch_ref": "DISPATCH-RECON-002", "carrier_name": "Carrier B",
            "tracking_number": "TRACK-RECON-B",
            "handed_over_at": "2026-12-29T11:00:00+08:00",
            "evidence_ref": "proofs/dispatch-recon-b.png",
            "lines": [{"product_id": product["id"], "quantity": 3}],
        })
    assert second.status_code == 201, second.text
    assert second.json()["complete"] is True
    for status in ("handed_over", "receiving"):
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status})
        assert moved.status_code == 200, moved.text

    for grn_ref, dispatch_ref, quantity in [
        ("GRN-RECON-001", "DISPATCH-RECON-001", 1),
        ("GRN-RECON-002", "DISPATCH-RECON-002", 3),
    ]:
        receipt = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
            headers=headers(), json={
                "batch_ref": grn_ref, "dispatch_batch_ref": dispatch_ref,
                "lines": [{"product_id": product["id"], "accepted_quantity": quantity,
                           "rejected_quantity": 0, "unidentified_quantity": 0}],
            })
        assert receipt.status_code == 201, receipt.text

    reconciled = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-reconciliation",
        headers=headers())
    assert reconciled.status_code == 200
    by_batch = {row["batch_ref"]: row for row in reconciled.json()["batch_reconciliation"]}
    assert by_batch["DISPATCH-RECON-001"]["lines"][0]["grn_vs_expected_delta"] == 0
    assert by_batch["DISPATCH-RECON-001"]["lines"][0]["status"] == "matched"
    assert by_batch["DISPATCH-RECON-002"]["lines"][0]["grn_vs_expected_delta"] == 0
    assert by_batch["DISPATCH-RECON-002"]["lines"][0]["status"] == "matched"
    assert reconciled.json()["unallocated_exception_event_count"] == 0

    trace = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-grn-trace",
        headers=headers())
    assert trace.status_code == 200, trace.text
    trace_line = trace.json()["lines"][0]
    assert len(trace_line["fbn_dispatch_exceptions"]) == 1
    event = trace_line["fbn_dispatch_exceptions"][0]
    assert event["exception_ref"] == "EXC-RECON-SHORT-001"
    assert event["dispatch_batch_ref"] == "DISPATCH-RECON-001"
    assert event["exception_type"] == "short_shipment"
    assert event["quantity"] == 1
    exported = client.get(
        f"/api/v1/reports/fbn-procurement-traceability.csv?plan_id={plan['id']}",
        headers=headers())
    assert exported.status_code == 200, exported.text
    summary = next(row for row in csv.DictReader(
        io.StringIO(exported.content.decode("utf-8-sig")))
        if row["row_type"] == "plan_line_summary")
    exception_json = json.loads(summary["fbn_dispatch_exceptions_json"])
    assert len(exception_json) == 1
    assert exception_json[0]["exception_ref"] == "EXC-RECON-SHORT-001"
    assert exception_json[0]["dispatch_batch_ref"] == "DISPATCH-RECON-001"


def test_fbn_rejected_returns_link_to_grn_batches_and_enforce_batch_limits(client):
    product = make_product(client, "FBN-RETURN-GRN-BATCH-SKU")
    _seed_fbn_inventory(client, product["id"], 5, "FBN-RETURN-GRN-BATCH-STOCK")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-RETURN-GRN-BATCH-001",
        "lines": [{"product_id": product["id"], "quantity": 5}],
    }).json()
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {
            "seller_lab_asn_ref": "ASN-RETURN-GRN-BATCH-001",
            "seller_lab_asn_evidence_ref": "seller-lab/ASN-RETURN-GRN-BATCH-001.png",
        }),
    ]:
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert moved.status_code == 200, moved.text

    for dispatch_ref, quantity in [("DISPATCH-RETURN-GRN-001", 2), ("DISPATCH-RETURN-GRN-002", 3)]:
        dispatch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
            headers=headers(), json={
                "batch_ref": dispatch_ref, "carrier_name": "Carrier",
                "tracking_number": "TRACK-" + dispatch_ref,
                "handed_over_at": "2026-12-29T10:00:00+08:00",
                "evidence_ref": "proofs/" + dispatch_ref + ".png",
                "lines": [{"product_id": product["id"], "quantity": quantity}],
            })
        assert dispatch.status_code == 201, dispatch.text
    for status in ("handed_over", "receiving"):
        moved = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status})
        assert moved.status_code == 200, moved.text

    for grn_ref, dispatch_ref, rejected in [
        ("GRN-RETURN-BATCH-001", "DISPATCH-RETURN-GRN-001", 2),
        ("GRN-RETURN-BATCH-002", "DISPATCH-RETURN-GRN-002", 3),
    ]:
        grn = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/grn-batches",
            headers=headers(), json={
                "batch_ref": grn_ref, "dispatch_batch_ref": dispatch_ref,
                "lines": [{"product_id": product["id"], "accepted_quantity": 0,
                           "rejected_quantity": rejected, "unidentified_quantity": 0}],
            })
        assert grn.status_code == 201, grn.text

    first_payload = {
        "return_ref": "RETURN-GRN-BATCH-001",
        "grn_batch_ref": "GRN-RETURN-BATCH-001",
        "lines": [{"product_id": product["id"], "quantity": 1}],
    }
    first = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=first_payload)
    assert first.status_code == 200, first.text
    assert first.json()["grn_batch_ref"] == "GRN-RETURN-BATCH-001"
    replay = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json=first_payload)
    assert replay.status_code == 200
    assert replay.json()["already_recorded"] is True

    over_batch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={
            "return_ref": "RETURN-GRN-BATCH-OVER",
            "grn_batch_ref": "GRN-RETURN-BATCH-001",
            "lines": [{"product_id": product["id"], "quantity": 2}],
        })
    assert over_batch.status_code == 409
    no_link = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={
            "return_ref": "RETURN-GRN-BATCH-NOLINK",
            "lines": [{"product_id": product["id"], "quantity": 1}],
        })
    assert no_link.status_code == 409
    missing_batch = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={
            "return_ref": "RETURN-GRN-BATCH-MISSING",
            "grn_batch_ref": "NO-SUCH-GRN-BATCH",
            "lines": [{"product_id": product["id"], "quantity": 1}],
        })
    assert missing_batch.status_code == 409

    second = client.post(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers(), json={
            "return_ref": "RETURN-GRN-BATCH-002",
            "grn_batch_ref": "GRN-RETURN-BATCH-002",
            "lines": [{"product_id": product["id"], "quantity": 2}],
        })
    assert second.status_code == 200, second.text
    rows = client.get(f"/api/v1/fbn/inbound-plans/{plan['id']}/rejected-returns",
        headers=headers()).json()
    assert {row["grn_batch_ref"] for row in rows} == {
        "GRN-RETURN-BATCH-001", "GRN-RETURN-BATCH-002"
    }
    csv_response = client.get(f"/api/v1/reports/fbn-rejected-returns.csv?plan_id={plan['id']}",
        headers=headers())
    assert csv_response.status_code == 200
    assert "grn_batch_ref" in csv_response.text
    assert "GRN-RETURN-BATCH-001" in csv_response.text

    trace_response = client.get(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/procurement-grn-trace",
        headers=headers())
    assert trace_response.status_code == 200, trace_response.text
    trace_line = trace_response.json()["lines"][0]
    assert {row["batch_ref"] for row in trace_line["fbn_dispatch_batches"]} == {
        "DISPATCH-RETURN-GRN-001", "DISPATCH-RETURN-GRN-002"
    }
    assert {row["batch_ref"] for row in trace_line["fbn_grn_batches"]} == {
        "GRN-RETURN-BATCH-001", "GRN-RETURN-BATCH-002"
    }
    assert {row["dispatch_batch_ref"] for row in trace_line["fbn_grn_batches"]} == {
        "DISPATCH-RETURN-GRN-001", "DISPATCH-RETURN-GRN-002"
    }
    assert {row["return_ref"] for row in trace_line["fbn_rejected_return_batches"]} == {
        "RETURN-GRN-BATCH-001", "RETURN-GRN-BATCH-002"
    }
    assert {row["grn_batch_ref"] for row in trace_line["fbn_rejected_return_batches"]} == {
        "GRN-RETURN-BATCH-001", "GRN-RETURN-BATCH-002"
    }
    exported_trace = client.get(
        f"/api/v1/reports/fbn-procurement-traceability.csv?plan_id={plan['id']}",
        headers=headers())
    assert exported_trace.status_code == 200, exported_trace.text
    summary_row = next(row for row in csv.DictReader(
        io.StringIO(exported_trace.content.decode("utf-8-sig")))
        if row["row_type"] == "plan_line_summary")
    dispatch_json = json.loads(summary_row["fbn_dispatch_batches_json"])
    grn_json = json.loads(summary_row["fbn_grn_batches_json"])
    return_json = json.loads(summary_row["fbn_rejected_return_batches_json"])
    assert len(dispatch_json) == 2 and len(grn_json) == 2 and len(return_json) == 2

    movements = client.get("/api/v1/inventory/movements", headers=headers(),
        params={"product_id": product["id"]}).json()["items"]
    returned = [row for row in movements if row["movement_type"] == "fbn_rejected_return"]
    assert sum(row["quantity_delta"] for row in returned) == 3


def test_rejected_return_grn_batch_reference_migration_adds_column_to_existing_table():
    from sqlalchemy import inspect as sa_inspect
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE fbn_rejected_return_submissions (id INTEGER PRIMARY KEY, return_ref VARCHAR(96))"
        )
        ensure_rejected_return_grn_batch_ref_column(connection)
        columns = {row["name"] for row in sa_inspect(connection).get_columns(
            "fbn_rejected_return_submissions")}
        indexes = {row["name"] for row in sa_inspect(connection).get_indexes(
            "fbn_rejected_return_submissions")}
        assert "grn_batch_ref" in columns
        assert "ix_fbn_rejected_return_submissions_grn_batch_ref" in indexes
    engine.dispose()



def test_primary_image_uniqueness_accounts_for_global_and_market_scope(client):
    product = make_product(client, "IMAGE-PRIMARY-SCOPE-001")
    base = f"/api/v1/products/{product['id']}/image-assets"
    headers_value = headers()

    def save(asset_ref, country):
        return client.put(base, headers=headers_value, json={
            "asset_ref": asset_ref,
            "image_url": f"https://cdn.example.com/{asset_ref}.jpg",
            "alt_text": f"Product image for {asset_ref}",
            "country": country,
            "role": "primary",
        })

    # A global primary is effective in both SA and AE.
    assert save("global-primary", "all").status_code == 200
    assert save("sa-primary-conflict", "sa").status_code == 409
    assert save("ae-primary-conflict", "ae").status_code == 409

    # Once the global primary is changed to a gallery asset, market primaries
    # may coexist independently across SA and AE.
    global_gallery = client.put(base, headers=headers_value, json={
        "asset_ref": "global-primary",
        "image_url": "https://cdn.example.com/global-primary-gallery.jpg",
        "alt_text": "Global gallery image",
        "country": "all",
        "role": "gallery",
    })
    assert global_gallery.status_code == 200
    assert save("sa-primary", "sa").status_code == 200
    assert save("ae-primary", "ae").status_code == 200

    # A later global primary cannot silently shadow either market primary.
    assert save("global-primary-v2", "all").status_code == 409

    # Updating the same asset reference remains possible without self-conflict.
    updated = client.put(base, headers=headers_value, json={
        "asset_ref": "sa-primary",
        "image_url": "https://cdn.example.com/sa-primary-v2.jpg",
        "alt_text": "Updated Saudi market primary image",
        "country": "sa",
        "role": "primary",
    })
    assert updated.status_code == 200


def test_localized_content_requires_explicit_review_and_edits_reset_review(client):
    product = make_product(client, "LOCALIZED-REVIEW-001")
    base = f"/api/v1/products/{product['id']}/localized-content"
    payload = {
        "country": "sa", "language": "en",
        "title": "Premium cotton shemagh",
        "description": "Premium cotton shemagh with a traditional woven pattern.",
        "bullet_points": ["Natural cotton", "Traditional woven pattern"],
    }
    created = client.put(base, headers=headers(), json=payload)
    assert created.status_code == 200, created.text
    item = created.json()
    review_url = f"{base}/{item['id']}/review"

    assert client.post(review_url).status_code == 401
    wrong_product = client.post(
        f"/api/v1/products/{product['id'] + 999}/localized-content/{item['id']}/review",
        headers=headers(),
    )
    assert wrong_product.status_code == 404

    reviewed = client.post(review_url, headers=headers())
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "reviewed"
    assert reviewed.json()["platform_submission_status"] == "not_submitted"

    # Repeating review is idempotent and does not create duplicate audit events.
    repeated = client.post(review_url, headers=headers())
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "reviewed"

    edited = client.put(base, headers=headers(), json={
        **payload, "description": "Updated product copy with corrected fabric details."
    })
    assert edited.status_code == 200
    assert edited.json()["status"] == "draft"
    assert edited.json()["revision"] == 2

    events = client.get("/api/v1/audit-events", headers=headers()).json()
    reviewed_events = [row for row in events if row["action"] == "product.localized_content.reviewed"]
    assert len(reviewed_events) == 1
    assert reviewed_events[0]["detail"]["review_scope"] == "internal_human_review_only"


def test_fbn_snapshot_exception_queue_and_audit_export_filter_by_product(client):
    product_a = make_product(client, "FBN-SKU-FILTER-A")
    product_b = make_product(client, "FBN-SKU-FILTER-B")
    first = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "SKU-FILTER-SA-001", "country": "sa",
        "as_of": "2026-12-25T10:00:00+03:00", "source_ref": "seller-lab://sku-filter/001",
        "lines": [
            {"product_id": product_a["id"], "on_hand_quantity": 20},
            {"product_id": product_b["id"], "on_hand_quantity": 30},
        ],
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "SKU-FILTER-SA-002", "country": "sa",
        "as_of": "2026-12-26T10:00:00+03:00", "source_ref": "seller-lab://sku-filter/002",
        "lines": [
            {"product_id": product_a["id"], "on_hand_quantity": 15},
            {"product_id": product_b["id"], "on_hand_quantity": 24},
        ],
    })
    assert second.status_code == 201, second.text
    snapshot_id = second.json()["id"]

    for product, suffix in ((product_a, "A"), (product_b, "B")):
        reviewed = client.post(
            f"/api/v1/fbn/warehouse-snapshots/{snapshot_id}/exceptions",
            headers=headers(),
            json={
                "product_id": product["id"],
                "exception_type": "on_hand_decreased",
                "resolution_ref": f"SKU-FILTER-REVIEW-{suffix}",
                "outcome": "investigating",
                "notes": f"Review SKU {suffix} against Seller Lab evidence.",
                "evidence_ref": f"seller-lab://sku-filter/{suffix}",
            },
        )
        assert reviewed.status_code == 201, reviewed.text

    queue = "/api/v1/fbn/warehouse-snapshot-exceptions"
    filtered = client.get(
        f"{queue}?review_status=all&exception_type=on_hand_decreased&product_id={product_a['id']}",
        headers=headers(),
    )
    assert filtered.status_code == 200, filtered.text
    items = filtered.json()["items"]
    assert len(items) == 1
    assert items[0]["product_id"] == product_a["id"]
    assert items[0]["sku"] == "FBN-SKU-FILTER-A"
    assert items[0]["review_history"][0]["resolution_ref"] == "SKU-FILTER-REVIEW-A"

    by_sku = client.get(
        f"{queue}?review_status=all&exception_type=on_hand_decreased&sku=FBN-SKU-FILTER-A",
        headers=headers(),
    )
    assert by_sku.status_code == 200, by_sku.text
    assert len(by_sku.json()["items"]) == 1
    assert by_sku.json()["items"][0]["product_id"] == product_a["id"]
    assert client.get(f"{queue}?sku=missing-sku", headers=headers()).json()["items"] == []
    assert client.get(f"{queue}?sku=%20", headers=headers()).status_code == 422

    export = client.get(
        f"/api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv?product_id={product_a['id']}",
        headers=headers(),
    )
    assert export.status_code == 200, export.text
    rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
    assert len(rows) == 1
    assert rows[0]["sku"] == "FBN-SKU-FILTER-A"
    assert rows[0]["resolution_ref"] == "SKU-FILTER-REVIEW-A"

    sku_export = client.get(
        "/api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv?sku=FBN-SKU-FILTER-A",
        headers=headers(),
    )
    assert sku_export.status_code == 200, sku_export.text
    sku_rows = list(csv.DictReader(io.StringIO(sku_export.content.decode("utf-8-sig"))))
    assert len(sku_rows) == 1
    assert sku_rows[0]["sku"] == "FBN-SKU-FILTER-A"

    assert client.get(f"{queue}?product_id=0", headers=headers()).status_code == 422
    assert client.get(
        "/api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv?product_id=0",
        headers=headers(),
    ).status_code == 422

def test_fbn_dispatch_grn_reconciliation_csv_exports_batch_sku_rows_and_filters(client):
    product_a = make_product(client, "FBN-DISPATCH-CSV-A")
    product_b = make_product(client, "FBN-DISPATCH-CSV-B")
    _seed_fbn_inventory(client, product_a["id"], 4, "FBN-DISPATCH-CSV-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 3, "FBN-DISPATCH-CSV-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-DISPATCH-CSV-001", "country": "sa",
        "lines": [
            {"product_id": product_a["id"], "quantity": 4},
            {"product_id": product_b["id"], "quantity": 3},
        ],
    }).json()
    for status, extra in [
        ("ready_for_seller_lab", {}),
        ("seller_lab_created", {
            "seller_lab_asn_ref": "ASN-FBN-DISPATCH-CSV-001",
            "seller_lab_asn_evidence_ref": "seller-lab/ASN-FBN-DISPATCH-CSV-001.png",
        }),
    ]:
        moved = client.post(
            f"/api/v1/fbn/inbound-plans/{plan['id']}/transition",
            headers=headers(), json={"status": status, **extra})
        assert moved.status_code == 200, moved.text

    batch = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-batches",
        headers=headers(), json={
            "batch_ref": "DISPATCH-CSV-001", "carrier_name": "Carrier CSV",
            "tracking_number": "TRACK-CSV-001",
            "handed_over_at": "2026-12-29T10:00:00+08:00",
            "evidence_ref": "proofs/dispatch-csv-001.png",
            "lines": [
                {"product_id": product_a["id"], "quantity": 2},
                {"product_id": product_b["id"], "quantity": 1},
            ],
        })
    assert batch.status_code == 201, batch.text

    exception = client.post(
        f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
        headers=headers(), json={
            "exception_ref": "EXC-DISPATCH-CSV-A", "product_id": product_a["id"],
            "dispatch_batch_ref": "DISPATCH-CSV-001",
            "exception_type": "short_shipment", "quantity": 1,
            "occurred_at": "2026-12-29T10:30:00+08:00",
            "evidence_ref": "proofs/dispatch-csv-short-a.png",
        })
    assert exception.status_code == 201, exception.text

    url = "/api/v1/reports/fbn-dispatch-grn-reconciliation.csv"
    exported = client.get(f"{url}?plan_id={plan['id']}", headers=headers())
    assert exported.status_code == 200, exported.text
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert len(rows) == 2
    by_sku = {row["sku"]: row for row in rows}
    assert by_sku["FBN-DISPATCH-CSV-A"]["row_type"] == "dispatch_batch_sku"
    assert by_sku["FBN-DISPATCH-CSV-A"]["expected_delivery_quantity"] == "1"
    assert by_sku["FBN-DISPATCH-CSV-A"]["reconciliation_status"] == "awaiting_grn"
    assert by_sku["FBN-DISPATCH-CSV-B"]["expected_delivery_quantity"] == "1"

    filtered = client.get(
        f"{url}?plan_id={plan['id']}&product_id={product_a['id']}",
        headers=headers())
    assert filtered.status_code == 200
    filtered_rows = list(csv.DictReader(io.StringIO(filtered.content.decode("utf-8-sig"))))
    assert len(filtered_rows) == 1
    assert filtered_rows[0]["sku"] == "FBN-DISPATCH-CSV-A"
    sku_filtered = client.get(
        f"{url}?plan_id={plan['id']}&sku=FBN-DISPATCH-CSV-A", headers=headers())
    assert sku_filtered.status_code == 200, sku_filtered.text
    sku_rows = list(csv.DictReader(io.StringIO(sku_filtered.content.decode("utf-8-sig"))))
    assert len(sku_rows) == 1
    assert sku_rows[0]["sku"] == "FBN-DISPATCH-CSV-A"
    assert client.get(f"{url}?sku=missing-sku", headers=headers()).status_code == 200
    assert client.get(f"{url}?sku=%20", headers=headers()).status_code == 422
    assert client.get(f"{url}?product_id=0", headers=headers()).status_code == 422
    assert client.get(f"{url}?plan_id=999999", headers=headers()).status_code == 404
    assert client.get(f"{url}?country=uk", headers=headers()).status_code == 422


def test_fbn_dispatch_grn_csv_filters_legacy_unallocated_exception_summary_by_sku(client):
    product_a = make_product(client, "FBN-DISPATCH-CSV-LEGACY-A")
    product_b = make_product(client, "FBN-DISPATCH-CSV-LEGACY-B")
    _seed_fbn_inventory(client, product_a["id"], 2, "FBN-DISPATCH-CSV-LEGACY-STOCK-A")
    _seed_fbn_inventory(client, product_b["id"], 2, "FBN-DISPATCH-CSV-LEGACY-STOCK-B")
    plan = client.post("/api/v1/fbn/inbound-plans", headers=headers(), json={
        "plan_no": "FBN-DISPATCH-CSV-LEGACY-001",
        "lines": [
            {"product_id": product_a["id"], "quantity": 2},
            {"product_id": product_b["id"], "quantity": 2},
        ],
    }).json()
    _move_fbn_plan_to_receiving(client, plan["id"])
    for product, suffix in ((product_a, "A"), (product_b, "B")):
        created = client.post(
            f"/api/v1/fbn/inbound-plans/{plan['id']}/dispatch-exceptions",
            headers=headers(), json={
                "exception_ref": f"LEGACY-DISPATCH-CSV-{suffix}",
                "product_id": product["id"], "exception_type": "lost_in_transit",
                "quantity": 1, "occurred_at": "2026-12-29T12:00:00+08:00",
                "evidence_ref": f"proofs/legacy-dispatch-{suffix}.pdf",
            })
        assert created.status_code == 201, created.text

    url = "/api/v1/reports/fbn-dispatch-grn-reconciliation.csv"
    all_rows = list(csv.DictReader(io.StringIO(
        client.get(f"{url}?plan_id={plan['id']}", headers=headers()).content.decode("utf-8-sig"))))
    summary = next(row for row in all_rows if row["row_type"] == "unallocated_exception_summary")
    assert summary["unallocated_exception_event_count"] == "2"
    assert summary["unallocated_exception_quantity"] == "2"

    filtered = client.get(
        f"{url}?plan_id={plan['id']}&product_id={product_a['id']}", headers=headers())
    assert filtered.status_code == 200, filtered.text
    filtered_rows = list(csv.DictReader(io.StringIO(filtered.content.decode("utf-8-sig"))))
    assert len(filtered_rows) == 2
    assert next(row for row in filtered_rows
                if row["row_type"] == "unallocated_exception_summary")[
                    "unallocated_exception_event_count"] == "1"
    assert next(row for row in filtered_rows
                if row["row_type"] == "unallocated_exception_summary")[
                    "unallocated_exception_quantity"] == "1"


def test_fbn_sku_code_filters_reject_casefold_ambiguous_product_codes(client):
    upper = make_product(client, "FBN-CASE-AMBIGUOUS")
    lower = make_product(client, "fbn-case-ambiguous")
    assert upper["id"] != lower["id"]
    queue = client.get(
        "/api/v1/fbn/warehouse-snapshot-exceptions?sku=FBN-CASE-AMBIGUOUS",
        headers=headers())
    assert queue.status_code == 409
    assert queue.json()["detail"]["code"] == "SKU_CODE_AMBIGUOUS"

    snapshot_export = client.get(
        "/api/v1/reports/fbn-warehouse-snapshot-exception-reviews.csv?sku=fbn-case-ambiguous",
        headers=headers())
    assert snapshot_export.status_code == 409
    assert snapshot_export.json()["detail"]["code"] == "SKU_CODE_AMBIGUOUS"

    dispatch_export = client.get(
        "/api/v1/reports/fbn-dispatch-grn-reconciliation.csv?sku=FBN-CASE-AMBIGUOUS",
        headers=headers())
    assert dispatch_export.status_code == 409
    assert dispatch_export.json()["detail"]["code"] == "SKU_CODE_AMBIGUOUS"

def test_fbn_inventory_report_stage_is_private_and_idempotent(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    header = "close_date,sku,warehouse_code,country,warehouse_type,inventory_type,qty"
    payload = (
        header + "\n2026-12-29,STAGE-ONLY-SKU,JED1,sa,fbn,Saleable live,7\n"
    ).encode()
    path = "/api/v1/noon/reports/fbn-inventory/stage"
    params = {"country": "sa", "close_date": "2026-12-29"}
    files = {"file": ("seller-lab-export.csv", payload, "text/csv")}

    unauthorized = client.post(path, params=params, files=files)
    assert unauthorized.status_code == 401

    first = client.post(path, params=params, headers=headers(), files=files)
    assert first.status_code == 201, first.text
    result = first.json()
    assert result["status"] == "staged"
    assert result["inventory_mutated"] is False
    assert result["source_sha256"] == __import__("hashlib").sha256(payload).hexdigest()
    staged_file = tmp_path / "fbn-inventory-report-staging" / (result["source_sha256"] + ".csv")
    assert staged_file.read_bytes() == payload
    assert staged_file.stat().st_mode & 0o777 == 0o600
    assert staged_file.parent.stat().st_mode & 0o777 == 0o700

    replay = client.post(path, params=params, headers=headers(), files=files)
    assert replay.status_code == 201, replay.text
    assert replay.json()["already_staged"] is True
    assert replay.json()["id"] == result["id"]


def test_fbn_inventory_report_stage_rejects_cross_market_without_persisting(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    payload = (
        "close_date,sku,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,STAGE-ONLY-SKU,JED1,sa,fbn,Saleable live,7\n"
    ).encode()
    response = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "ae", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("report.csv", payload, "text/csv")},
    )
    assert response.status_code == 422
    assert not (tmp_path / "fbn-inventory-report-staging").exists()


def test_fbn_inventory_report_catalog_reconciliation_matches_psku_and_barcode(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    psku = make_product(client, "RECON-PSKU-001")
    barcode = client.post("/api/v1/products", headers=headers(), json={
        "sku": "RECON-BARCODE-ONLY", "name": "Barcode fallback item",
        "pbarcode": "RECON-BARCODE-001",
    })
    assert barcode.status_code == 201
    payload = (
        "close_date,sku,psku_canonical,pbarcode_canonical,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,NOON-PSKU-1,RECON-PSKU-001,BAR-RECON-PSKU-001,JED1,sa,fbn,Saleable live,7\n"
        "2026-12-29,NOON-BAR-1,UNKNOWN-PSKU,RECON-BARCODE-001,JED1,sa,fbn,Damaged,2\n"
        "2026-12-29,NOON-UNMAPPED-1,UNKNOWN-2,UNKNOWN-BARCODE,JED1,sa,fbn,Researching,1\n"
    ).encode()
    stage = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("reconciliation.csv", payload, "text/csv")},
    )
    assert stage.status_code == 201, stage.text
    report_ref = stage.json()["report_ref"]
    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/reconciliation",
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["source_integrity"] == "verified"
    assert result["mapping_counts"] == {
        "matched_by_psku": 1, "matched_by_pbarcode": 1,
        "identifier_conflict": 0, "ambiguous_local_sku": 0,
        "ambiguous_local_pbarcode": 0, "unmapped": 1,
    }
    assert result["mapping_coverage_percent"] == 66.67
    assert result["inventory_mutated"] is False
    assert result["purchase_orders_mutated"] is False
    mappings = {item["noon_sku"]: item for item in result["sku_mappings"]}
    assert mappings["NOON-PSKU-1"]["product_id"] == psku["id"]
    assert mappings["NOON-BAR-1"]["mapping_status"] == "matched_by_pbarcode"
    assert mappings["NOON-UNMAPPED-1"]["mapping_status"] == "unmapped"


def test_fbn_inventory_report_reconciliation_rejects_casefold_ambiguous_local_sku(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    first = client.post("/api/v1/products", headers=headers(), json={
        "sku": "CASEFOLD-RECON-001", "name": "First case-fold collision",
    })
    second = client.post("/api/v1/products", headers=headers(), json={
        "sku": "casefold-recon-001", "name": "Second case-fold collision",
    })
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text

    payload = (
        "close_date,sku,psku_canonical,pbarcode_canonical,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,NOON-CASEFOLD-1,CaseFold-Recon-001,,JED1,sa,fbn,Saleable live,7\n"
    ).encode()
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("casefold.csv", payload, "text/csv")},
    )
    assert staged.status_code == 201, staged.text
    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{staged.json()['report_ref']}/reconciliation",
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mapping_counts"]["ambiguous_local_sku"] == 1
    assert result["mapping_counts"]["matched_by_psku"] == 0
    mapping = result["sku_mappings"][0]
    assert mapping["mapping_status"] == "ambiguous_local_sku"
    assert mapping["product_id"] is None
    assert mapping["local_sku"] is None
    assert result["inventory_mutated"] is False


def test_fbn_inventory_report_reconciliation_rejects_casefold_ambiguous_local_pbarcode(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    first = client.post("/api/v1/products", headers=headers(), json={
        "sku": "BARCODE-CASE-001", "name": "First barcode collision",
        "pbarcode": "RG-BARCODE-CASE-001",
    })
    second = client.post("/api/v1/products", headers=headers(), json={
        "sku": "BARCODE-CASE-002", "name": "Second barcode collision",
        "pbarcode": "rg-barcode-case-001",
    })
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text

    payload = (
        "close_date,sku,psku_canonical,pbarcode_canonical,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,NOON-BARCODE-CASE-1,,RG-BARCODE-CASE-001,JED1,sa,fbn,Saleable live,7\n"
    ).encode()
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("barcode-casefold.csv", payload, "text/csv")},
    )
    assert staged.status_code == 201, staged.text
    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{staged.json()['report_ref']}/reconciliation",
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mapping_counts"]["ambiguous_local_pbarcode"] == 1
    assert result["mapping_counts"]["matched_by_pbarcode"] == 0
    mapping = result["sku_mappings"][0]
    assert mapping["mapping_status"] == "ambiguous_local_pbarcode"
    assert mapping["product_id"] is None
    assert result["inventory_mutated"] is False


def test_fbn_inventory_report_reconciliation_compares_same_day_snapshot_without_zero_filling(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    product = make_product(client, "RECON-SNAPSHOT-001")
    snapshot = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "RECON-SAME-DAY-SA", "country": "sa",
        "as_of": "2026-12-29T10:00:00Z", "source_ref": "local seller lab snapshot",
        "lines": [
            {"product_id": product["id"], "on_hand_quantity": 10,
             "reserved_quantity": 1, "damaged_quantity": 1},
        ],
    })
    assert snapshot.status_code == 201, snapshot.text
    payload = (
        "close_date,sku,psku_canonical,pbarcode_canonical,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,NOON-RECON-1,RECON-SNAPSHOT-001,,JED1,sa,fbn,Saleable live,7\n"
        "2026-12-29,NOON-RECON-1,RECON-SNAPSHOT-001,,JED1,sa,fbn,Reserved,1\n"
        "2026-12-29,NOON-RECON-1,RECON-SNAPSHOT-001,,JED1,sa,fbn,Damaged,1\n"
        "2026-12-29,NOON-RECON-1,RECON-SNAPSHOT-001,,JED1,sa,fbn,Researching,2\n"
    ).encode()
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("same-day.csv", payload, "text/csv")},
    )
    assert staged.status_code == 201, staged.text
    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{staged.json()['report_ref']}/reconciliation",
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    comparison = response.json()["snapshot_comparison"]
    assert comparison["status"] == "compared"
    assert comparison["snapshot"]["snapshot_ref"] == "RECON-SAME-DAY-SA"
    assert comparison["comparable_product_count"] == 1
    item = comparison["items"][0]
    assert item["variances"]["available"] == {
        "report_quantity": 7, "snapshot_quantity": 8,
        "delta_report_minus_snapshot": -1, "status": "compared",
    }
    assert item["variances"]["reserved"]["delta_report_minus_snapshot"] == 0
    assert item["variances"]["damaged"]["delta_report_minus_snapshot"] == 0
    assert comparison["unmapped_inventory_types"] == ["researching"]
    assert comparison["missing_rows_are_unknown_not_zero"] is True


def test_fbn_inventory_report_catalog_reconciliation_fails_closed_on_tampered_file(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    payload = (
        "close_date,sku,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,NOON-TAMPER-1,JED1,sa,fbn,Saleable live,1\n"
    ).encode()
    stage = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("tamper.csv", payload, "text/csv")},
    )
    assert stage.status_code == 201
    staged_path = tmp_path / "fbn-inventory-report-staging" / (stage.json()["source_sha256"] + ".csv")
    staged_path.write_bytes(b"tampered")
    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{stage.json()['report_ref']}/reconciliation",
        headers=headers(),
    )
    assert response.status_code == 409
    assert "SHA-256" in response.json()["detail"]


def test_fbn_inventory_report_preview_is_authenticated_and_read_only(client):
    header = (
        "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
        "country,warehouse_type,title,brand,family,inventory_type,exdoc_ref,qty,"
        "volumetric_weight,longest_side,median_side,shortest_side,size_classification"
    )
    row = (
        "2026-12-29,123,PB-1,NOON-SKU-1,RG-SHEMAGH-01,JED1,sa,fbn,"
        "Shemagh,Royal Ghutrah,Shemagh,Saleable live,,10,0.5,30,20,2,standard_parcel"
    )
    payload = (header + "\n" + row + "\n").encode()
    path = "/api/v1/noon/reports/fbn-inventory/preview"
    params = {"country": "sa", "close_date": "2026-12-29"}

    unauthorized = client.post(path, params=params, files={
        "file": ("inventory.csv", payload, "text/csv")
    })
    assert unauthorized.status_code == 401

    response = client.post(path, params=params, headers=headers(), files={
        "file": ("inventory.csv", payload, "text/csv")
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["report_type"] == "fbn_inventory_detail"
    assert result["row_count"] == 1
    assert result["sku_count"] == 1
    assert result["qty_by_inventory_type"] == {"saleable live": 10}
    assert result["source"]["filename"] == "inventory.csv"
    assert len(result["source"]["sha256"]) == 64
    assert result["preview_rows"][0]["sku"] == "NOON-SKU-1"
    assert result["imported"] is False
    assert result["inventory_mutated"] is False
    assert result["persistence"] == "preview_only_no_file_or_inventory_record_created"


def test_fbn_inventory_report_preview_rejects_wrong_market_or_close_date(client):
    header = (
        "close_date,sku,warehouse_code,country,warehouse_type,inventory_type,qty"
    )
    payload = (header + "\n2026-12-29,SKU-1,JED1,sa,fbn,Saleable live,1\n").encode()
    path = "/api/v1/noon/reports/fbn-inventory/preview"

    wrong_market = client.post(path, params={"country": "ae", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("inventory.csv", payload, "text/csv")})
    assert wrong_market.status_code == 422

    wrong_date = client.post(path, params={"country": "sa", "close_date": "2026-12-28"},
        headers=headers(), files={"file": ("inventory.csv", payload, "text/csv")})
    assert wrong_date.status_code == 422


def test_fbn_inventory_report_preview_rejects_oversized_upload(client):
    payload = b"x" * (25 * 1024 * 1024 + 1)
    response = client.post(
        "/api/v1/noon/reports/fbn-inventory/preview",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("too-large.csv", payload, "text/csv")},
    )
    assert response.status_code == 413


def test_global_china_transfer_price_uses_net_payout_formula_and_volume_weight(client):
    response = client.post(
        "/api/v1/profit/global-china-transfer-price/calculate",
        headers=headers(),
        json={
            "sku": "SHEMAGH-GLOBAL-TEST",
            "product_cost_cny": "28",
            "target_profit_cny": "20",
            "domestic_shipping_to_hub_cny": "3",
            "other_cost_reserve_cny": "2",
            "cny_per_usd": "7.2",
            "actual_weight_kg": "0.25",
            "length_cm": "30",
            "width_cm": "25",
            "height_cm": "2",
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["channel"] == "noon_global_china_directship"
    assert payload["currency"] == "USD"
    assert payload["transfer_price_cny_equivalent"] == "53.00"
    assert payload["transfer_price_usd"] == "7.36"
    assert payload["weight_check"]["volumetric_weight_kg"] == "0.30"
    assert payload["weight_check"]["chargeable_weight_kg"] == "0.30"
    assert payload["weight_check"]["within_limit"] is True
    assert payload["cost_breakdown_cny"]["domestic_shipping_to_noon_hub"] == "3.00"
    assert any("不套用 FBN" in item for item in payload["assumptions"])


def test_global_china_transfer_price_rejects_chargeable_weight_over_two_kg(client):
    response = client.post(
        "/api/v1/profit/global-china-transfer-price/calculate",
        headers=headers(),
        json={
            "sku": "SHEMAGH-GLOBAL-OVERWEIGHT",
            "product_cost_cny": "28",
            "target_profit_cny": "20",
            "domestic_shipping_to_hub_cny": "3",
            "cny_per_usd": "7.2",
            "actual_weight_kg": "0.5",
            "length_cm": "60",
            "width_cm": "50",
            "height_cm": "40",
        },
    )
    assert response.status_code == 422


def test_global_china_transfer_price_requires_valid_exchange_rate_and_dimensions(client):
    base = {
        "sku": "SHEMAGH-GLOBAL-INVALID",
        "product_cost_cny": "28",
        "target_profit_cny": "20",
        "domestic_shipping_to_hub_cny": "3",
        "cny_per_usd": "0",
        "actual_weight_kg": "0.25",
        "length_cm": "30",
        "width_cm": "25",
        "height_cm": "2",
    }
    response = client.post("/api/v1/profit/global-china-transfer-price/calculate",
        headers=headers(), json=base)
    assert response.status_code == 422
    del base["length_cm"]
    base["cny_per_usd"] = "7.2"
    response = client.post("/api/v1/profit/global-china-transfer-price/calculate",
        headers=headers(), json=base)
    assert response.status_code == 422



def test_fbn_inventory_report_snapshot_comparison_does_not_call_uncomparable_report_products_snapshot_only(
    client, monkeypatch, tmp_path
):
    from app import main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    reported_but_uncomparable = make_product(client, "RECON-UNCOMPARABLE-001")
    truly_snapshot_only = make_product(client, "RECON-SNAPSHOT-ONLY-001")
    snapshot = client.post("/api/v1/fbn/warehouse-snapshots", headers=headers(), json={
        "snapshot_ref": "RECON-UNCOMPARABLE-PRESENCE-SA", "country": "sa",
        "as_of": "2026-12-29T10:00:00Z", "source_ref": "local seller lab snapshot",
        "lines": [
            {"product_id": reported_but_uncomparable["id"], "on_hand_quantity": 9,
             "reserved_quantity": 1, "damaged_quantity": 0},
            {"product_id": truly_snapshot_only["id"], "on_hand_quantity": 4,
             "reserved_quantity": 0, "damaged_quantity": 0},
        ],
    })
    assert snapshot.status_code == 201, snapshot.text
    payload = (
        "close_date,sku,psku_canonical,pbarcode_canonical,warehouse_code,country,warehouse_type,inventory_type,qty\n"
        "2026-12-29,NOON-RESEARCHING-ONLY,RECON-UNCOMPARABLE-001,,JED1,sa,fbn,Researching,2\n"
    ).encode()
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        params={"country": "sa", "close_date": "2026-12-29"},
        headers=headers(), files={"file": ("uncomparable-presence.csv", payload, "text/csv")},
    )
    assert staged.status_code == 201, staged.text
    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{staged.json()['report_ref']}/reconciliation",
        headers=headers(),
    )
    assert response.status_code == 200, response.text
    comparison = response.json()["snapshot_comparison"]
    assert comparison["snapshot_only_product_count"] == 1
    items = {item["product_id"]: item for item in comparison["items"]}
    report_item = items[reported_but_uncomparable["id"]]
    assert report_item["status"] == "present_in_report_uncomparable"
    assert report_item["report_inventory_types"] == ["researching"]
    assert report_item["variances"] == {}
    snapshot_only_item = items[truly_snapshot_only["id"]]
    assert snapshot_only_item["status"] == "not_listed_in_report"
    assert snapshot_only_item["report_inventory_types"] == []


def test_global_china_payout_timing_uses_local_and_international_thresholds(client):
    base = {
        "transfer_price_usd": "10",
        "usd_to_sar": "3.75",
        "expected_delivered_units_per_week": 10,
        "return_reserve_percent": "10",
    }
    local = client.post(
        "/api/v1/profit/global-china-payout-timing/calculate",
        headers=headers(), json={"payout_account_type": "local_sar", **base},
    )
    assert local.status_code == 200, local.text
    local_body = local.json()
    assert local_body["payout_threshold_sar"] == "100.00"
    assert local_body["gross_weekly_delivered_value_sar"] == "375.00"
    assert local_body["net_weekly_value_after_return_reserve_sar"] == "337.50"
    assert local_body["estimated_balance_when_threshold_reached_sar"] == "337.50"
    assert local_body["estimated_excess_over_threshold_sar"] == "237.50"
    assert local_body["minimum_delivered_units_per_week_for_single_cycle_payout"] == 3
    assert local_body["estimated_statement_cycles_to_threshold"] == 1
    assert local_body["estimated_days_from_first_full_week_to_bank_arrival"] == 16

    international = client.post(
        "/api/v1/profit/global-china-payout-timing/calculate",
        headers=headers(), json={"payout_account_type": "international_currency", **base},
    )
    assert international.status_code == 200
    body = international.json()
    assert body["payout_threshold_sar"] == "1000.00"
    assert body["estimated_statement_cycles_to_threshold"] == 3
    assert body["estimated_days_to_threshold"] == 21
    assert body["estimated_balance_when_threshold_reached_sar"] == "1012.50"
    assert body["estimated_excess_over_threshold_sar"] == "12.50"
    assert body["minimum_delivered_units_per_week_for_single_cycle_payout"] == 30
    assert body["estimated_days_from_first_full_week_to_bank_arrival"] == 30


def test_global_china_payout_timing_rejects_unknown_account_type_and_full_return_reserve(client):
    base = {
        "transfer_price_usd": "10", "usd_to_sar": "3.75",
        "expected_delivered_units_per_week": 10,
    }
    invalid_account = client.post(
        "/api/v1/profit/global-china-payout-timing/calculate",
        headers=headers(), json={"payout_account_type": "unknown", **base},
    )
    assert invalid_account.status_code == 422
    no_net_value = client.post(
        "/api/v1/profit/global-china-payout-timing/calculate",
        headers=headers(), json={"payout_account_type": "local_sar",
                                  **base, "return_reserve_percent": "100"},
    )
    assert no_net_value.status_code == 422
