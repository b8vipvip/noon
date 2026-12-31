import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import InventoryAdjustmentCreate, app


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


def test_noon_credentials_endpoint_requires_admin_and_never_returns_private_key(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "credential_status", lambda: {
        "configured": True, "key_id_hint": "abcd…wxyz", "project_code": "PRJ123"
    })
    assert client.get("/api/v1/noon/credentials").status_code == 401
    response = client.get("/api/v1/noon/credentials", headers=admin_headers())
    assert response.status_code == 200
    assert response.json() == {
        "configured": True, "key_id_hint": "abcd…wxyz", "project_code": "PRJ123"
    }
    assert "private_key" not in response.text


def test_noon_pricing_endpoint_validates_country_and_calls_read_adapter(client, monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(main, "batch_get_pricing", lambda items: calls.append(items) or {"items": []})
    invalid = client.post("/api/v1/noon/pricing/get", headers=admin_headers(),
                          json={"items": [{"partner_sku": "SKU-1", "country_code": "US"}]})
    assert invalid.status_code == 422
    response = client.post("/api/v1/noon/pricing/get", headers=admin_headers(),
                           json={"items": [{"partner_sku": "SKU-1", "country_code": "sa"}]})
    assert response.status_code == 200
    assert calls == [[{"partner_sku": "SKU-1", "country_code": "sa"}]]


def test_noon_offer_endpoint_rejects_invalid_sku_and_is_read_only(client, monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(main, "get_product_offers", lambda sku: calls.append(sku) or {"offers": []})
    invalid = client.post("/api/v1/noon/offers/get", headers=admin_headers(),
                          json={"partner_sku": "../other"})
    assert invalid.status_code == 422
    response = client.post("/api/v1/noon/offers/get", headers=admin_headers(),
                           json={"partner_sku": "SHEMAGH-01"})
    assert response.status_code == 200
    assert response.json() == {"offers": []}
    assert calls == ["SHEMAGH-01"]


def test_credential_update_writes_audit_without_secret_material(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "save_credentials", lambda body: {
        "configured": True, "key_id_hint": "abcd…wxyz", "project_code": "PRJ123"
    })
    response = client.put("/api/v1/noon/credentials", headers=admin_headers(),
                          json={"key_id": "hidden-service-id", "project_code": "PRJ123",
                                "private_key": "do-not-record-this-value"})
    assert response.status_code == 200
    events = client.get("/api/v1/audit-events", headers=admin_headers()).json()
    event = next(item for item in events if item["action"] == "noon.credentials.updated")
    assert event["detail"]["project_code"] == "PRJ123"
    assert "do-not-record-this-value" not in str(event["detail"])
    assert "hidden-service-id" not in str(event["detail"])


def test_product_dimensions_are_saved_for_fbn_asn_preparation(client):
    created = client.post("/api/v1/products", headers=admin_headers(), json={
        "sku": "SHEMAGH-DIM-01", "name": "Royal Shemagh",
        "pbarcode": "6291234567890", "length_cm": 30, "width_cm": 25,
        "height_cm": 2.5, "weight_kg": 0.18
    })
    assert created.status_code == 201
    product = created.json()
    assert product["length_cm"] == "30.00"
    assert product["weight_kg"] == "0.180"
    updated = client.put(f"/api/v1/products/{product['id']}/dimensions", headers=admin_headers(),
                         json={"length_cm": 31.5, "weight_kg": 0.2})
    assert updated.status_code == 200
    assert updated.json()["length_cm"] == "31.50"
    assert updated.json()["width_cm"] == "25.00"
    assert updated.json()["weight_kg"] == "0.200"


def test_product_dimensions_reject_non_positive_values(client):
    response = client.post("/api/v1/products", headers=admin_headers(), json={
        "sku": "SHEMAGH-DIM-02", "name": "Invalid dimension", "length_cm": 0
    })
    assert response.status_code == 422


def test_fbn_asn_readiness_reports_missing_dimensions_and_local_stock(client):
    created = client.post("/api/v1/products", headers=admin_headers(), json={
        "sku": "SHEMAGH-PRECHECK-01", "name": "Shemagh", "pbarcode": "6291234567891",
        "length_cm": 30, "width_cm": 25, "height_cm": 2, "weight_kg": 0.18
    })
    product_id = created.json()["id"]
    response = client.post("/api/v1/fbn/asn-readiness", headers=admin_headers(), json={
        "items": [{"product_id": product_id, "quantity": 10}]
    })
    assert response.status_code == 200
    result = response.json()
    assert result["workflow"] == "FBN_ASN_PREPARATION_ONLY"
    assert result["creates_or_submits_asn"] is False
    assert result["ready"] is False
    assert result["items"][0]["local_on_hand"] == 0
    assert any("低于计划入仓数量" in message for message in result["items"][0]["warnings"])


def test_fbn_asn_readiness_rejects_unknown_product_id(client):
    response = client.post("/api/v1/fbn/asn-readiness", headers=admin_headers(), json={
        "items": [{"product_id": 999999, "quantity": 10}]
    })
    assert response.status_code == 200
    assert response.json()["items"][0]["ready"] is False
    assert response.json()["items"][0]["errors"] == ["商品 SKU 不存在"]


def test_content_category_and_attribute_discovery(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "list_content_categories", lambda: {
        "categories": ["apparel-traditional_wear-shemagh"]
    })
    monkeypatch.setattr(main, "list_content_category_attributes", lambda code: {
        "category_code": code,
        "attributes": [
            {"attribute_code": "product_title", "is_mandatory": True},
            {"attribute_code": "department", "is_mandatory": True},
        ],
    })
    categories = client.post("/api/v1/noon/content/categories/list", headers=admin_headers())
    assert categories.status_code == 200
    assert "apparel-traditional_wear-shemagh" in categories.json()["categories"]
    attrs = client.post("/api/v1/noon/content/category-attributes", headers=admin_headers(),
                        json={"category_code": "apparel-traditional_wear-shemagh"})
    assert attrs.status_code == 200
    assert len(attrs.json()["attributes"]) == 2
    invalid = client.post("/api/v1/noon/content/category-attributes", headers=admin_headers(),
                          json={"category_code": "../invalid"})
    assert invalid.status_code == 422


def test_content_product_submit_and_status_are_audited(client, monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(main, "upsert_content_product", lambda payload: calls.append(payload) or {
        "sku_parent": "NOONPARENT1",
        "variants": [{"partner_sku": "NB-SHEMAGH-001", "sku": "N123"}],
        "status": {"status_id": 0, "status_code": "OK", "message": ""},
    })
    monkeypatch.setattr(main, "get_content_product", lambda parent: {
        "sku_parent": parent, "statuses": [{"language": "LANGUAGE_EN", "overall_status": "OVERALL_STATUS_INACTIVE"}]
    })
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-001"}],
        "brand": "Example Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://images.example.test/shemagh.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [
            {"value": "Men's Shemagh", "language": "LANGUAGE_EN"},
            {"value": "شماغ رجالي", "language": "LANGUAGE_AR"},
        ]}},
    }
    response = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert response.status_code == 200
    assert response.json()["sku_parent"] == "NOONPARENT1"
    assert response.json()["accepted"] is True
    assert calls == [payload]
    status = client.post("/api/v1/noon/content/products/status", headers=admin_headers(),
                         json={"sku_parent": "NOONPARENT1"})
    assert status.status_code == 200
    assert status.json()["statuses"][0]["overall_status"] == "OVERALL_STATUS_INACTIVE"
    events = client.get("/api/v1/audit-events", headers=admin_headers()).json()
    assert any(e["action"] == "noon.content_product.submitted" for e in events)


def test_content_product_submission_rejects_bad_payload_before_upstream(client, monkeypatch):
    from app import main
    def reject_payload(payload):
        raise main.NoonApiError("INVALID_PRODUCT", "商品必须至少包含一张自有商品主图")
    monkeypatch.setattr(main, "upsert_content_product", reject_payload)
    response = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json={
        "skus": [{"partner_sku": "NB-SHEMAGH-001"}],
        "brand": "Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [],
        "attributes": {"product_title": {"values": [{"value": "Title"}]}},
    })
    assert response.status_code == 422
    assert "主图" in response.text


def test_content_product_submit_blocks_reusing_previously_submitted_partner_sku(client, monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(main, "upsert_content_product", lambda payload: calls.append(payload) or {
        "sku_parent": "PARENT-1", "variants": [], "status": {"status_id": 0, "status_code": "OK"}
    })
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-REUSED"}],
        "brand": "Verified Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [{"value": "Shemagh", "language": "LANGUAGE_EN"}]}},
    }
    first = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert first.status_code == 200
    second = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "PARTNER_SKU_ALREADY_SUBMITTED"
    assert len(calls) == 1


def test_noon_product_image_upload_accepts_raster_and_rejects_svg(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "NOON_PRODUCT_IMAGE_DIR", tmp_path)
    png = b"\x89PNG\r\n\x1a\n" + b"test-image-data"
    response = client.post("/api/v1/noon/product-images", headers=admin_headers(),
                           files={"file": ("supplier-photo.png", png, "image/png")})
    assert response.status_code == 201
    result = response.json()
    assert result["url"].startswith("https://noon.numbot.cn/product-images/")
    assert result["mime"] == "image/png"
    saved = tmp_path / result["filename"]
    assert saved.read_bytes() == png
    assert saved.stat().st_mode & 0o777 == 0o644
    invalid = client.post("/api/v1/noon/product-images", headers=admin_headers(),
                          files={"file": ("fake.svg", b"<svg/>", "image/svg+xml")})
    assert invalid.status_code == 415


def test_noon_product_image_upload_enforces_size_limit(client, monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(main, "NOON_PRODUCT_IMAGE_DIR", tmp_path)
    oversized = b"\x89PNG\r\n\x1a\n" + b"x" * (main.NOON_PRODUCT_IMAGE_MAX_BYTES + 1)
    response = client.post("/api/v1/noon/product-images", headers=admin_headers(),
                           files={"file": ("large.png", oversized, "image/png")})
    assert response.status_code == 413


def test_content_product_timeout_keeps_durable_claim_and_blocks_duplicate_create(client, monkeypatch):
    from app import main
    calls = []
    def timeout_after_dispatch(payload):
        calls.append(payload)
        raise main.NoonApiError("UPSTREAM_UNAVAILABLE", "Noon request timed out; outcome unknown")
    monkeypatch.setattr(main, "upsert_content_product", timeout_after_dispatch)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-TIMEOUT-001"}],
        "brand": "Verified Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/timeout.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [
            {"value": "Shemagh", "language": "LANGUAGE_EN"}
        ]}},
    }
    first = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert first.status_code == 503
    assert first.json()["detail"]["submission_state"] == "unknown"
    assert first.json()["detail"]["retry_safe"] is False

    second = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "PARTNER_SKU_SUBMISSION_IN_PROGRESS_OR_UNKNOWN"
    assert len(calls) == 1


def test_content_product_local_validation_failure_releases_claim_for_corrected_retry(client, monkeypatch):
    from app import main
    calls = []
    def reject_then_accept(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise main.NoonApiError("INVALID_PRODUCT", "商品主图资料无效")
        return {
            "sku_parent": "PARENT-CORRECTED",
            "variants": [],
            "status": {"status_id": 0, "status_code": "OK"},
        }
    monkeypatch.setattr(main, "upsert_content_product", reject_then_accept)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-RETRY-001"}],
        "brand": "Verified Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/retry.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [
            {"value": "Shemagh", "language": "LANGUAGE_EN"}
        ]}},
    }
    first = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert first.status_code == 422
    assert first.json()["detail"]["submission_state"] == "rejected"
    assert first.json()["detail"]["retry_safe"] is True

    second = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert second.status_code == 200
    assert second.json()["sku_parent"] == "PARENT-CORRECTED"
    assert len(calls) == 2


def test_content_product_submission_claims_expose_unknown_outcome_for_reconciliation(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "upsert_content_product", lambda payload: (
        (_ for _ in ()).throw(main.NoonApiError("UPSTREAM_UNAVAILABLE", "response lost"))
    ))
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-CLAIM-QUEUE"}],
        "brand": "Verified Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/claim.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [
            {"value": "Shemagh", "language": "LANGUAGE_EN"}
        ]}},
    }
    response = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert response.status_code == 503
    queue = client.get("/api/v1/noon/content/products/submission-claims", headers=admin_headers())
    assert queue.status_code == 200
    claim = next(row for row in queue.json()["claims"]
                 if row["partner_sku"] == "NB-SHEMAGH-CLAIM-QUEUE")
    assert claim["status"] == "unknown"
    assert claim["sku_parent"] is None
    assert claim["last_error"] == "response lost"


def test_content_product_explicit_noon_rejection_releases_claim_for_correction(client, monkeypatch):
    from app import main
    calls = []
    def reject_then_accept(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise main.NoonApiError("CONTENT_SUBMISSION_REJECTED", "Noon rejected required content")
        return {
            "sku_parent": "PARENT-AFTER-REJECTION",
            "variants": [],
            "status": {"status_id": 0, "status_code": "OK"},
        }
    monkeypatch.setattr(main, "upsert_content_product", reject_then_accept)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-REJECT-001"}],
        "brand": "Verified Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/rejected.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [
            {"value": "Shemagh", "language": "LANGUAGE_EN"}
        ]}},
    }
    first = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert first.status_code == 502
    assert first.json()["detail"]["submission_state"] == "rejected"
    assert first.json()["detail"]["retry_safe"] is True
    second = client.post("/api/v1/noon/content/products/upsert", headers=admin_headers(), json=payload)
    assert second.status_code == 200
    assert second.json()["sku_parent"] == "PARENT-AFTER-REJECTION"
    assert len(calls) == 2


def test_noon_warehouse_list_passes_cursor_and_requires_admin(client, monkeypatch):
    from app import main
    calls = []
    monkeypatch.setattr(main, "list_warehouses", lambda system, cursor: calls.append(
        (system, cursor)) or {
            "warehouses": [{"warehouse_code": "KSA-FBN-01"}],
            "pages": 1, "has_more": True, "next_token": "CURSOR-NEXT",
        })
    payload = {"fulfillment_system_code": "FBN", "next_token": "CURSOR-CURRENT"}
    assert client.post("/api/v1/noon/warehouses/list", json=payload).status_code == 401
    response = client.post("/api/v1/noon/warehouses/list",
        headers=admin_headers(), json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["next_token"] == "CURSOR-NEXT"
    assert calls == [("FBN", "CURSOR-CURRENT")]
    invalid = client.post("/api/v1/noon/warehouses/list",
        headers=admin_headers(), json={"next_token": "x" * 4097})
    assert invalid.status_code == 422


def test_fbn_report_reconciliation_keeps_warehouse_types_separate(client, monkeypatch, tmp_path):
    from app import main
    from app.db import Base
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    content = (
        "close_date,sku,psku_canonical,warehouse_code,country,warehouse_type,"
        "inventory_type,exdoc_ref,qty\n"
        "2026-12-29,NOON-1,LOCAL-1,JED1,sa,fbn,Saleable live,,10\n"
        "2026-12-29,NOON-1,LOCAL-1,JED1,sa,cross_dock,Saleable live,,7\n"
    ).encode()
    digest = hashlib.sha256(content).hexdigest()
    staging_dir = tmp_path / "fbn-inventory-report-staging"
    staging_dir.mkdir()
    source_path = staging_dir / f"{digest}.csv"
    source_path.write_bytes(content)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)

    db = testing_session()
    db.add(main.Product(sku="LOCAL-1", name="Test Shemagh"))
    db.add(main.FbnInventoryReportStage(
        report_ref=f"FBN-SA-2026-12-29-{digest[:12]}",
        country="sa", close_date=__import__("datetime").date(2026, 12, 29),
        source_filename="inventory.csv", source_sha256=digest,
        source_byte_count=len(content), source_path=str(source_path),
        row_count=2, sku_count=1, warehouse_count=1,
        qty_by_inventory_type_json='{"saleable live": 17}', status="staged",
    ))
    db.commit()
    db.close()

    def override_db():
        session = testing_session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[main.get_db] = override_db
    try:
        response = client.get(
            f"/api/v1/noon/reports/fbn-inventory/stages/FBN-SA-2026-12-29-{digest[:12]}/reconciliation",
            headers=admin_headers(),
        )
    finally:
        app.dependency_overrides.pop(main.get_db, None)
        Base.metadata.drop_all(engine)
        engine.dispose()

    assert response.status_code == 200
    aggregates = response.json()["aggregates"]
    assert len(aggregates) == 2
    by_type = {item["warehouse_type"]: item["qty"] for item in aggregates}
    assert by_type == {"fbn": 10, "cross_dock": 7}
    assert response.json()["inventory_mutated"] is False


def test_fbn_report_stage_removes_new_file_when_database_commit_fails(client, monkeypatch, tmp_path):
    from app import main
    from sqlalchemy.orm import Session

    content = (
        "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
        "country,warehouse_type,title,brand,family,inventory_type,exdoc_ref,qty,"
        "volumetric_weight,longest_side,median_side,shortest_side,size_classification\n"
        "2026-12-29,123,PB-1,NOON-SKU-1,LOCAL-1,JED1,sa,fbn,Shemagh,Royal Ghutrah,"
        "Shemagh,Saleable live,,10,0.5,30,20,2,standard_parcel\n"
    ).encode()
    staging_dir = tmp_path / "fbn-inventory-report-staging"
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)

    def fail_commit(self):
        raise RuntimeError("simulated database commit failure")

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="simulated database commit failure"):
            client.post(
                "/api/v1/noon/reports/fbn-inventory/stage",
                headers=admin_headers(),
                params={"country": "sa", "close_date": "2026-12-29"},
                files={"file": ("inventory.csv", content, "text/csv")},
            )

    assert staging_dir.exists()
    assert list(staging_dir.iterdir()) == []


def test_fbn_report_stage_preserves_file_when_commit_succeeds_then_raises(client, monkeypatch, tmp_path):
    from app import main
    from sqlalchemy.orm import Session

    content = (
        "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
        "country,warehouse_type,title,brand,family,inventory_type,exdoc_ref,qty,"
        "volumetric_weight,longest_side,median_side,shortest_side,size_classification\n"
        "2026-12-29,123,PB-1,NOON-SKU-1,LOCAL-1,JED1,sa,fbn,Shemagh,Royal Ghutrah,"
        "Shemagh,Saleable live,,10,0.5,30,20,2,standard_parcel\n"
    ).encode()
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    real_commit = Session.commit

    def commit_then_raise(self):
        real_commit(self)
        raise RuntimeError("simulated lost commit acknowledgement")

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", commit_then_raise)
        with pytest.raises(RuntimeError, match="lost commit acknowledgement"):
            client.post(
                "/api/v1/noon/reports/fbn-inventory/stage",
                headers=admin_headers(),
                params={"country": "sa", "close_date": "2026-12-29"},
                files={"file": ("inventory.csv", content, "text/csv")},
            )

    staging_dir = tmp_path / "fbn-inventory-report-staging"
    files = list(staging_dir.glob("*.csv"))
    assert len(files) == 1
    retry = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        headers=admin_headers(),
        params={"country": "sa", "close_date": "2026-12-29"},
        files={"file": ("inventory-retry.csv", content, "text/csv")},
    )
    assert retry.status_code == 201
    assert retry.json()["already_staged"] is True
    assert retry.json()["inventory_mutated"] is False
    assert files[0].is_file()


def test_fbn_staged_report_preview_is_paginated_and_read_only(client, monkeypatch, tmp_path):
    from app import main

    content = (
        "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
        "country,warehouse_type,title,brand,family,inventory_type,exdoc_ref,qty,"
        "volumetric_weight,longest_side,median_side,shortest_side,size_classification\n"
        "2026-12-29,123,PB-1,NOON-SKU-1,LOCAL-1,JED1,sa,fbn,Shemagh,Royal Ghutrah,"
        "Shemagh,Saleable live,,10,0.5,30,20,2,standard_parcel\n"
        "2026-12-29,124,PB-2,NOON-SKU-2,LOCAL-2,JED1,sa,fbn,Ghutrah,Royal Ghutrah,"
        "Ghutrah,Reserved,,3,0.6,31,21,3,standard_parcel\n"
    ).encode()
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        headers=admin_headers(),
        params={"country": "sa", "close_date": "2026-12-29"},
        files={"file": ("inventory.csv", content, "text/csv")},
    )
    assert staged.status_code == 201
    report_ref = staged.json()["report_ref"]

    unauthorized = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview"
    )
    assert unauthorized.status_code == 401

    first = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview",
        headers=admin_headers(), params={"offset": 0, "limit": 1},
    )
    assert first.status_code == 200
    body = first.json()
    assert body["row_count"] == 2
    assert body["returned"] == 1
    assert body["has_more"] is True
    assert body["next_offset"] == 1
    assert body["preview_rows"][0]["sku"] == "NOON-SKU-1"
    assert body["imported"] is False
    assert body["inventory_mutated"] is False

    second = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview",
        headers=admin_headers(), params={"offset": 1, "limit": 1},
    )
    assert second.status_code == 200
    assert second.json()["preview_rows"][0]["sku"] == "NOON-SKU-2"
    assert second.json()["has_more"] is False
    assert second.json()["next_offset"] is None

    assert client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview",
        headers=admin_headers(), params={"limit": 201},
    ).status_code == 422
    assert client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview",
        headers=admin_headers(), params={"offset": -1},
    ).status_code == 422


def test_fbn_staged_report_preview_rejects_tampered_source(client, monkeypatch, tmp_path):
    from app import main

    content = (
        "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
        "country,warehouse_type,title,brand,family,inventory_type,exdoc_ref,qty,"
        "volumetric_weight,longest_side,median_side,shortest_side,size_classification\n"
        "2026-12-29,123,PB-1,NOON-SKU-1,LOCAL-1,JED1,sa,fbn,Shemagh,Royal Ghutrah,"
        "Shemagh,Saleable live,,10,0.5,30,20,2,standard_parcel\n"
    ).encode()
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        headers=admin_headers(),
        params={"country": "sa", "close_date": "2026-12-29"},
        files={"file": ("inventory.csv", content, "text/csv")},
    )
    assert staged.status_code == 201
    report_ref = staged.json()["report_ref"]
    digest = hashlib.sha256(content).hexdigest()
    source_path = tmp_path / "fbn-inventory-report-staging" / f"{digest}.csv"
    source_path.write_bytes(content + b"#tampered\n")

    response = client.get(
        f"/api/v1/noon/reports/fbn-inventory/stages/{report_ref}/preview",
        headers=admin_headers(),
    )
    assert response.status_code == 409
    assert "SHA-256" in response.text



def test_fbn_snapshot_reconciliation_excludes_conflicting_psku_and_pbarcode(client, monkeypatch, tmp_path):
    from app import main
    from app.db import Base
    from datetime import date, datetime, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    content = (
        "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
        "country,warehouse_type,inventory_type,exdoc_ref,qty\n"
        "2026-12-29,123,BAR-B,NOON-1,LOCAL-A,JED1,sa,fbn,Saleable live,,10\n"
    ).encode()
    digest = hashlib.sha256(content).hexdigest()
    staging_dir = tmp_path / "fbn-inventory-report-staging"
    staging_dir.mkdir()
    source_path = staging_dir / f"{digest}.csv"
    source_path.write_bytes(content)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)

    db = testing_session()
    product_a = main.Product(sku="LOCAL-A", pbarcode="BAR-A", name="Product A")
    product_b = main.Product(sku="LOCAL-B", pbarcode="BAR-B", name="Product B")
    db.add_all([product_a, product_b])
    db.flush()
    snapshot = main.FbnWarehouseSnapshot(
        snapshot_ref="SNAP-SA-2026-12-29-CONFLICT",
        country="sa",
        as_of=datetime(2026, 12, 29, tzinfo=timezone.utc),
        source_ref="seller-lab-export-conflict-test",
    )
    db.add(snapshot)
    db.flush()
    db.add(main.FbnWarehouseSnapshotLine(
        snapshot_id=snapshot.id, product_id=product_a.id,
        on_hand_quantity=10, reserved_quantity=0, damaged_quantity=0,
        inbound_quantity=0,
    ))
    db.add(main.FbnInventoryReportStage(
        report_ref=f"FBN-SA-2026-12-29-{digest[:12]}",
        country="sa", close_date=date(2026, 12, 29),
        source_filename="inventory.csv", source_sha256=digest,
        source_byte_count=len(content), source_path=str(source_path),
        row_count=1, sku_count=1, warehouse_count=1,
        qty_by_inventory_type_json='{"saleable live": 10}', status="staged",
    ))
    db.commit()
    db.close()

    def override_db():
        session = testing_session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[main.get_db] = override_db
    try:
        response = client.get(
            f"/api/v1/noon/reports/fbn-inventory/stages/FBN-SA-2026-12-29-{digest[:12]}/reconciliation",
            headers=admin_headers(),
        )
    finally:
        app.dependency_overrides.pop(main.get_db, None)
        Base.metadata.drop_all(engine)
        engine.dispose()

    assert response.status_code == 200
    body = response.json()
    assert body["mapping_counts"]["identifier_conflict"] == 1
    assert body["snapshot_comparison"]["comparable_product_count"] == 0
    product_a_comparison = next(
        item for item in body["snapshot_comparison"]["items"]
        if item["sku"] == "LOCAL-A"
    )
    assert product_a_comparison["status"] == "not_listed_in_report"
    assert product_a_comparison["variances"] == {}
    assert body["inventory_mutated"] is False



@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize("reverse_rows", [False, True])
def test_fbn_reconciliation_resolves_canonical_identity_across_rows(
    client, monkeypatch, tmp_path, conflict, reverse_rows,
):
    from app import main
    from datetime import datetime, timezone

    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        product_a = main.Product(sku="LOCAL-A", pbarcode="BAR-A", name="Product A")
        product_b = main.Product(sku="LOCAL-B", pbarcode="BAR-B", name="Product B")
        db.add_all([product_a, product_b])
        db.flush()
        snapshot = main.FbnWarehouseSnapshot(
            snapshot_ref="SNAP-SA-2026-12-29-MULTIROW",
            country="sa", as_of=datetime(2026, 12, 29, tzinfo=timezone.utc),
            source_ref="multirow-test",
        )
        db.add(snapshot)
        db.flush()
        db.add(main.FbnWarehouseSnapshotLine(
            snapshot_id=snapshot.id, product_id=product_a.id,
            on_hand_quantity=15, reserved_quantity=0, damaged_quantity=0,
            inbound_quantity=0,
        ))
        db.commit()
    finally:
        db_generator.close()

    barcode = "BAR-B" if conflict else "BAR-A"
    rows = [
        "2026-12-29,NOON-1,,,JED1,sa,fbn,Saleable live,3",
        "2026-12-29,NOON-1,LOCAL-A,,RUH1,sa,fbn,Saleable live,5",
        f"2026-12-29,NOON-1,,{barcode},DMM1,sa,fbn,Saleable live,7",
    ]
    if reverse_rows:
        rows.reverse()
    content = (
        "close_date,sku,psku_canonical,pbarcode_canonical,warehouse_code,"
        "country,warehouse_type,inventory_type,qty\n" + "\n".join(rows) + "\n"
    ).encode()
    staged = client.post(
        "/api/v1/noon/reports/fbn-inventory/stage",
        headers=admin_headers(),
        params={"country": "sa", "close_date": "2026-12-29"},
        files={"file": ("inventory.csv", content, "text/csv")},
    )
    assert staged.status_code == 201, staged.text
    stage_url = "/api/v1/noon/reports/fbn-inventory/stages/" + staged.json()["report_ref"]

    response = client.get(stage_url + "/reconciliation", headers=admin_headers())
    assert response.status_code == 200, response.text
    body = response.json()
    status = "identifier_conflict" if conflict else "matched_by_psku"
    assert body["unique_noon_sku_count"] == 1
    assert body["mapping_counts"][status] == 3
    assert sum(body["mapping_counts"].values()) == 3
    assert body["mapping_coverage_percent"] == (0 if conflict else 100)
    mapping = body["sku_mappings"][0]
    assert mapping["psku_canonical"] == "LOCAL-A"
    assert mapping["pbarcode_canonical"] == barcode
    assert mapping["local_sku"] == (None if conflict else "LOCAL-A")
    assert mapping["mapping_status"] == status
    assert {x["warehouse_code"]: x["qty"] for x in body["aggregates"]} == {
        "JED1": 3, "RUH1": 5, "DMM1": 7,
    }
    assert all(x["mapping_status"] == status for x in body["aggregates"])
    comparison = body["snapshot_comparison"]
    assert comparison["comparable_product_count"] == (0 if conflict else 1)
    item = next(x for x in comparison["items"] if x["sku"] == "LOCAL-A")
    if conflict:
        assert item["status"] == "not_listed_in_report"
        assert item["variances"] == {}
    else:
        assert item["variances"]["available"]["report_quantity"] == 15
        assert item["variances"]["available"]["delta_report_minus_snapshot"] == 0
    assert body["inventory_mutated"] is False

    # Raw preview must still expose the source row with both identifiers
    # absent; consolidation is only for reconciliation, never source edits.
    preview = client.get(stage_url + "/preview", headers=admin_headers())
    assert preview.status_code == 200
    raw = next(x for x in preview.json()["preview_rows"] if x["warehouse_code"] == "JED1")
    assert "psku_canonical" not in raw
    assert "pbarcode_canonical" not in raw
    assert preview.json()["inventory_mutated"] is False


def test_inventory_adjustment_rejects_zero_quantity_delta():
    with pytest.raises(ValueError, match="quantity_delta must not be zero"):
        InventoryAdjustmentCreate(
            adjustment_no="ADJ-ZERO-001", product_id=1, quantity_delta=0, reason="zero delta regression"
        )


@pytest.mark.parametrize("quantity_delta", [-1, 1])
def test_inventory_adjustment_accepts_nonzero_quantity_delta(quantity_delta):
    adjustment = InventoryAdjustmentCreate(
        adjustment_no=f"ADJ-NONZERO-{quantity_delta}", product_id=1,
        quantity_delta=quantity_delta, reason="valid stock correction"
    )
    assert adjustment.quantity_delta == quantity_delta


from decimal import Decimal

import pytest

from app.fbn_ksa_fees import KsaFbnFeeInput, calculate_ksa_fbn_fees


def base(**overrides):
    values = {
        "asp_sar": "100",
        "size_tier": "standard_parcel",
        "shipping_weight_kg": "0.25",
        "length_cm": "30",
        "width_cm": "20",
        "height_cm": "2",
    }
    values.update(overrides)
    return KsaFbnFeeInput(**values)


def test_standard_parcel_high_asp_and_apparel_referral():
    result = calculate_ksa_fbn_fees(base())
    fees = result["per_unit_fees_excluding_vat"]
    assert fees["referral_fee"] == "27.00"
    assert fees["outbound_fee"] == "9.20"
    assert fees["monthly_storage_fee"] == "0.05"
    assert result["fee_schedule"]["referral_and_outbound_effective_from"] == "2026-09-10"


def test_low_asp_standard_parcel_uses_low_price_band():
    result = calculate_ksa_fbn_fees(base(asp_sar="24.99"))
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "7.20"


def test_exact_25_sar_is_rejected_due_to_published_gap():
    with pytest.raises(ValueError, match="exactly SAR 25"):
        base(asp_sar="25")


def test_minimum_referral_fee_is_one_sar():
    result = calculate_ksa_fbn_fees(base(asp_sar="2"))
    assert result["per_unit_fees_excluding_vat"]["referral_fee"] == "1.00"


def test_referral_rate_can_be_overridden_for_confirmed_brand_exception():
    result = calculate_ksa_fbn_fees(base(referral_fee_rate="0.15"))
    assert result["per_unit_fees_excluding_vat"]["referral_fee"] == "15.00"


def test_storage_and_value_added_services_are_separate():
    result = calculate_ksa_fbn_fees(base(
        inbound_polybag_service=True,
        inbound_bubble_wrap_service=True,
        inbound_box_with_filler_service=True,
        long_term_storage_over_365_days=True,
    ))
    fees = result["per_unit_fees_excluding_vat"]
    assert fees["inbound_polybag_service"] == "0.80"
    assert fees["inbound_bubble_wrap_service"] == "2.00"
    assert fees["inbound_box_with_filler_service"] == "2.00"
    assert fees["long_term_storage_fee_if_over_365_days"] == "0.53"


def test_standard_parcel_weight_above_12kg_rejected():
    with pytest.raises(ValueError, match="ends at 12 kg"):
        base(shipping_weight_kg="12.1")


def test_standard_parcel_additional_kg_rounds_up():
    result = calculate_ksa_fbn_fees(base(shipping_weight_kg="3.01"))
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "14.00"


def test_small_envelope_has_fixed_outbound_fee():
    result = calculate_ksa_fbn_fees(base(size_tier="small_envelope", shipping_weight_kg="0.1"))
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "7.50"


def test_fbn_ksa_fee_endpoint_requires_admin(client):
    response = client.post("/api/v1/profit/fbn-ksa-fees/calculate", json={
        "asp_sar": "100", "size_tier": "standard_parcel", "shipping_weight_kg": "0.25",
        "length_cm": "30", "width_cm": "20", "height_cm": "2",
    })
    assert response.status_code == 401


def test_fbn_ksa_fee_endpoint_returns_estimate_without_persisting(client):
    from app import main
    before = client.get("/api/v1/profit/scenarios", headers=admin_headers())
    response = client.post("/api/v1/profit/fbn-ksa-fees/calculate", headers=admin_headers(), json={
        "asp_sar": "100", "size_tier": "standard_parcel", "shipping_weight_kg": "0.25",
        "length_cm": "30", "width_cm": "20", "height_cm": "2",
    })
    after = client.get("/api/v1/profit/scenarios", headers=admin_headers())
    assert response.status_code == 200
    assert response.json()["known_fee_subtotal_excluding_vat"] == "36.25"
    assert before.json() == after.json()
