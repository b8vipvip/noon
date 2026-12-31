import json

import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app import noon_client


def test_credentials_are_encrypted_and_status_is_non_sensitive(tmp_path, monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    monkeypatch.setattr(noon_client, "DATA_DIR", tmp_path)
    monkeypatch.setattr(noon_client, "KEY_FILE", tmp_path / "key.fernet")
    monkeypatch.setattr(noon_client, "CREDENTIAL_FILE", tmp_path / "credentials.enc")

    result = noon_client.save_credentials({
        "key_id": "service-key-id-123456",
        "project_code": "PRJ688067",
        "private_key": pem,
    })

    assert result["configured"] is True
    assert result["project_code"] == "PRJ688067"
    assert "private_key" not in result
    assert noon_client.credential_status()["configured"] is True
    ciphertext = (tmp_path / "credentials.enc").read_bytes()
    assert pem.encode("utf-8") not in ciphertext
    assert (tmp_path / "credentials.enc").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "key.fernet").stat().st_mode & 0o777 == 0o600


def test_rejects_missing_or_invalid_credential_fields():
    try:
        noon_client.validate_credentials({"key_id": "x", "project_code": "p", "private_key": "not-a-key"})
    except noon_client.NoonApiError as exc:
        assert exc.code == "INVALID_PRIVATE_KEY"
    else:
        raise AssertionError("invalid private key must be rejected")



def test_batch_get_pricing_uses_documented_read_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "project"))
    def fake_request(session, method, path, payload=None):
        calls.append((session, method, path, payload))
        return 200, {"items": [{"partner_sku": "SHEMAGH-01", "country_code": "sa",
                                "status": {"status_code": "OK"}, "price": 89.0}]}
    monkeypatch.setattr(noon_client, "_request", fake_request)

    result = noon_client.batch_get_pricing([
        {"partner_sku": "SHEMAGH-01", "country_code": "sa"},
        {"partner_sku": "SHEMAGH-01", "country_code": "ae"},
    ])

    assert result["items"][0]["price"] == 89.0
    assert calls == [("session", "POST", "/pricing/v1/pricing/get", {"items": [
        {"partner_sku": "SHEMAGH-01", "country_code": "sa"},
        {"partner_sku": "SHEMAGH-01", "country_code": "ae"},
    ]})]


def test_product_offers_url_encodes_partner_sku(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "project"))
    def fake_request(session, method, path, payload=None):
        calls.append((session, method, path, payload))
        return 200, {"offers": []}
    monkeypatch.setattr(noon_client, "_request", fake_request)

    assert noon_client.get_product_offers("SKU 01/RED") == {"offers": []}
    assert calls == [("session", "GET", "/offer/v1/product/SKU%2001%2FRED", None)]


def test_request_does_not_leak_upstream_error_body(monkeypatch):
    from urllib.error import HTTPError
    class BrokenOpener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 403, "Forbidden", {}, None)
    try:
        noon_client._request(BrokenOpener(), "GET", "/identity/v1/whoami")
    except noon_client.NoonApiError as exc:
        assert exc.code == "UPSTREAM_HTTP_403"
        assert "private" not in str(exc).lower()
    else:
        raise AssertionError("upstream HTTP errors must be sanitized")


def test_content_category_attributes_uses_project_header(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, payload, headers))
        return 200, {"attributes": [{"attribute_code": "product_title", "is_mandatory": True}]}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    result = noon_client.list_content_category_attributes("apparel-traditional_wear-shemagh")
    assert result["attributes"][0]["attribute_code"] == "product_title"
    assert calls[0][4] == {"X-Project": "PRJ688067"}


def test_content_upsert_uses_documented_endpoint_and_project_header(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((method, path, payload, headers))
        if path == "/content/v1/categories/attributes/list":
            return 200, {"attributes": [
                {"attribute_code": "product_title", "is_mandatory": True}
            ]}
        return 200, {"sku_parent": "PARENT-1", "variants": [], "status": {"status_id": 0, "status_code": "OK"}}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-001"}],
        "brand": "Verified Brand",
        "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/shemagh.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [{"value": "Shemagh", "language": "LANGUAGE_EN"}]}},
    }
    result = noon_client.upsert_content_product(payload)
    assert result["sku_parent"] == "PARENT-1"
    assert calls[0][0:2] == ("POST", "/content/v1/categories/attributes/list")
    assert calls[0][2] == {"category_code": "apparel-traditional_wear-shemagh"}
    assert calls[0][3] == {"X-Project": "PRJ688067"}
    assert calls[1][0:2] == ("POST", "/content/v1/product/upsert")
    assert calls[1][2] == payload
    assert calls[1][3] == {"X-Project": "PRJ688067"}


def test_content_upsert_rejects_duplicate_skus_and_missing_original_image(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    payload = {
        "skus": [{"partner_sku": "SAME"}, {"partner_sku": "SAME"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/a.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [{"value": "Shemagh"}]}},
    }
    try:
        noon_client.upsert_content_product(payload)
    except noon_client.NoonApiError as exc:
        assert exc.code == "INVALID_PRODUCT"
        assert "重复" in exc.message
    else:
        raise AssertionError("duplicate partner SKU must be rejected")
    payload["skus"] = [{"partner_sku": "NEW-SKU"}]
    payload["images"] = []
    try:
        noon_client.upsert_content_product(payload)
    except noon_client.NoonApiError as exc:
        assert exc.code == "INVALID_PRODUCT"
        assert "图片" in exc.message
    else:
        raise AssertionError("missing product image must be rejected")


def test_get_content_uses_authenticated_session_without_project_header(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, payload, headers))
        return 200, {"sku_parent": "PARENT-1", "images": [], "statuses": []}
    monkeypatch.setattr(noon_client, "_request", fake_request)

    result = noon_client.get_content_product("PARENT-1")

    assert result["sku_parent"] == "PARENT-1"
    assert calls == [("session", "POST", "/content/v1/product/content/get",
                      {"sku_parent": "PARENT-1"}, None)]


def test_noon_reports_category_list_uses_documented_read_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, payload, headers))
        return 200, {"export_categories": [{"export_category_code": "SALES_REPORT", "params": {}}]}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    result = noon_client.list_export_categories()
    assert result["export_categories"][0]["export_category_code"] == "SALES_REPORT"
    assert calls == [("session", "GET", "/impex/v1/export/category/list", None, None)]


@pytest.mark.parametrize("categories", [
    None,
    {},
    ["SALES_REPORT"],
    [{}],
    [{"export_category_code": ""}],
    [{"export_category_code": 123}],
    [{"export_category_code": "X" * 129}],
])
def test_noon_reports_category_list_rejects_malformed_categories(monkeypatch, categories):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"export_categories": categories}))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.list_export_categories()
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_noon_reports_create_export_uses_documented_payload(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, payload, headers))
        return 200, {"export_code": "EXP-001"}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    result = noon_client.create_export("SALES_REPORT", {"from_date": "2026-12-01"})
    assert result["export_code"] == "EXP-001"
    assert calls == [("session", "POST", "/impex/v1/export/create",
                      {"export_category_code": "SALES_REPORT", "params": {"from_date": "2026-12-01"}}, None)]


@pytest.mark.parametrize("response", [
    {"export_code": " "},
    {"export_code": " EXP-001"},
    {"export_code": "EXP-001 "},
    {"export_code": "EXP-001", "export_status": ""},
    {"export_code": "EXP-001", "export_status": 3},
    {"export_code": "EXP-001", "download_url": "http://example.test/report.csv"},
    {"export_code": "EXP-001", "download_url": "https://user:pass@example.test/report.csv"},
])
def test_noon_reports_create_rejects_malformed_response(monkeypatch, response):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request", lambda *args, **kwargs: (200, response))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.create_export("SALES", {})
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_noon_reports_create_accepts_export_code_without_optional_status(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"export_code": "EXP-001"}))
    result = noon_client.create_export("SALES", {})
    assert result["export_code"] == "EXP-001"


def test_noon_reports_status_uses_documented_export_code(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, payload, headers))
        return 200, {"export_code": "EXP-001", "export_status": "COMPLETED",
                     "download_url": "https://downloads.example.test/report.csv"}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    result = noon_client.get_export_status("EXP-001")
    assert result["export_status"] == "COMPLETED"
    assert calls == [("session", "POST", "/impex/v1/export/status", {"export_code": "EXP-001"}, None)]


@pytest.mark.parametrize("download_url", [
    "http://downloads.example.test/report.csv",
    "javascript:alert(1)",
    "https://user:pass@downloads.example.test/report.csv",
    "https://downloads.example.test:8443/report.csv",
    "https://downloads.example.test/report.csv#fragment",
    "not a url",
    123,
])
def test_noon_reports_status_rejects_unsafe_download_url(monkeypatch, download_url):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request", lambda *args, **kwargs: (
        200, {"export_code": "EXP-001", "export_status": "COMPLETED", "download_url": download_url}
    ))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.get_export_status("EXP-001")
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_noon_reports_status_accepts_https_signed_download_url(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request", lambda *args, **kwargs: (
        200, {"export_code": "EXP-001", "export_status": "COMPLETED",
              "download_url": "https://cdn.example.test/report.csv?signature=opaque"}
    ))
    result = noon_client.get_export_status("EXP-001")
    assert result["download_url"].startswith("https://cdn.example.test/")


def test_noon_reports_status_rejects_missing_export_status(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"export_code": "EXP-001"}))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.get_export_status("EXP-001")
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"
    assert "状态" in error.value.message


@pytest.mark.parametrize("invalid_status", [None, "", "   ", 0, {}, []])
def test_noon_reports_status_rejects_invalid_export_status(monkeypatch, invalid_status):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"export_code": "EXP-001", "export_status": invalid_status}))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.get_export_status("EXP-001")
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_content_upsert_rejects_select_values_outside_official_category_options(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))

    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((method, path, payload, headers))
        if path == "/content/v1/categories/attributes/list":
            return 200, {"attributes": [
                {"attribute_code": "product_title", "attribute_type": "ATTRIBUTE_TYPE_TEXT",
                 "is_mandatory": True},
                {"attribute_code": "department", "attribute_type": "ATTRIBUTE_TYPE_SELECT",
                 "attribute_options": ["men", "unisex"], "is_mandatory": True},
            ]}
        return 200, {"sku_parent": "PARENT-SELECT-1",
                     "status": {"status_id": 0, "status_code": "OK"}}

    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-SELECT-001"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {
            "product_title": {"values": [{"value": "Shemagh", "language": "LANGUAGE_EN"}]},
            "department": {"values": [{"value": "men's"}]},
        },
    }

    with pytest.raises(noon_client.NoonApiError, match="官方选项代码") as error:
        noon_client.upsert_content_product(payload)
    assert error.value.code == "INVALID_PRODUCT"
    assert [call[1] for call in calls] == ["/content/v1/categories/attributes/list"]

    payload["attributes"]["department"]["values"][0]["value"] = "men"
    result = noon_client.upsert_content_product(payload)
    assert result["sku_parent"] == "PARENT-SELECT-1"
    assert [call[1] for call in calls[-2:]] == [
        "/content/v1/categories/attributes/list", "/content/v1/product/upsert"
    ]


def test_content_upsert_rejects_attributes_not_in_selected_category_schema(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append(path)
        return 200, {"attributes": [
            {"attribute_code": "product_title", "attribute_type": "ATTRIBUTE_TYPE_TEXT", "is_mandatory": True},
            {"attribute_code": "department", "attribute_type": "ATTRIBUTE_TYPE_SELECT",
             "attribute_options": ["men", "unisex"], "is_mandatory": True},
        ]}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-UNKNOWN-001"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {
            "product_title": {"values": [{"value": "Shemagh"}]},
            "department": {"values": [{"value": "men"}]},
            "legacy_material": {"values": [{"value": "cotton"}]},
        },
    }
    with pytest.raises(noon_client.NoonApiError, match="不属于当前 Noon 官方类目") as error:
        noon_client.upsert_content_product(payload)
    assert error.value.code == "INVALID_PRODUCT"
    assert calls == ["/content/v1/categories/attributes/list"]


def test_content_upsert_fails_closed_when_submitted_select_has_no_official_options(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append(path)
        if path == "/content/v1/categories/attributes/list":
            return 200, {"attributes": [
                {"attribute_code": "product_title", "attribute_type": "ATTRIBUTE_TYPE_TEXT", "is_mandatory": True},
                {"attribute_code": "department", "attribute_type": "ATTRIBUTE_TYPE_SELECT",
                 "is_mandatory": True, "attribute_options": ["men"]},
                {"attribute_code": "material", "attribute_type": "ATTRIBUTE_TYPE_SELECT",
                 "is_mandatory": False, "attribute_options": []},
            ]}
        raise AssertionError("product create must not be dispatched with an unverifiable select code")
    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-EMPTY-OPTIONS-001"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {
            "product_title": {"values": [{"value": "Shemagh"}]},
            "department": {"values": [{"value": "men"}]},
            "material": {"values": [{"value": "cotton"}]},
        },
    }
    with pytest.raises(noon_client.NoonApiError, match="官方选项列表缺失或无效") as error:
        noon_client.upsert_content_product(payload)
    assert error.value.code == "PRE_SUBMISSION_CHECK_FAILED"
    assert calls == ["/content/v1/categories/attributes/list"]


def test_content_upsert_rejects_missing_official_mandatory_attributes_before_create(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((method, path, payload, headers))
        if path == "/content/v1/categories/attributes/list":
            return 200, {"attributes": [
                {"attribute_code": "product_title", "is_mandatory": True},
                {"attribute_code": "material", "is_mandatory": True},
            ]}
        raise AssertionError("product create must not be dispatched when a required attribute is missing")
    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-ATTR-001"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [{"value": "Shemagh"}]}},
    }
    with pytest.raises(noon_client.NoonApiError, match="material") as error:
        noon_client.upsert_content_product(payload)
    assert error.value.code == "INVALID_PRODUCT"
    assert len(calls) == 1
    assert calls[0][1] == "/content/v1/categories/attributes/list"


def test_content_upsert_rejects_empty_mandatory_attribute_values(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    calls = []
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append(path)
        return 200, {"attributes": [
            {"attribute_code": "product_title", "is_mandatory": "true"}
        ]}
    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-ATTR-002"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [{"value": "   ", "language": "LANGUAGE_EN"}]}},
    }
    with pytest.raises(noon_client.NoonApiError, match="product_title") as error:
        noon_client.upsert_content_product(payload)
    assert error.value.code == "INVALID_PRODUCT"
    assert calls == ["/content/v1/categories/attributes/list"]


def test_content_upsert_fails_closed_when_category_preflight_unavailable(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    calls = []
    def fake_request(session, method, path, payload=None, headers=None):
        calls.append(path)
        raise noon_client.NoonApiError("UPSTREAM_UNAVAILABLE", "schema endpoint unavailable")
    monkeypatch.setattr(noon_client, "_request", fake_request)
    payload = {
        "skus": [{"partner_sku": "NB-SHEMAGH-ATTR-003"}],
        "brand": "Brand", "category": "apparel-traditional_wear-shemagh",
        "images": [{"url": "https://cdn.example.test/item.jpg", "sort": 1}],
        "attributes": {"product_title": {"values": [{"value": "Shemagh"}]}},
    }
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.upsert_content_product(payload)
    assert error.value.code == "PRE_SUBMISSION_CHECK_FAILED"
    assert calls == ["/content/v1/categories/attributes/list"]


def test_list_warehouses_resumes_from_and_returns_pagination_cursor(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))

    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, {
            "next_token": payload["next_token"], "filters": dict(payload["filters"])
        }))
        if payload["next_token"] == "CURSOR-PAGE-2":
            return 200, {"warehouses": [{"code": "KSA-WH-2"}], "next_token": ""}
        return 200, {"warehouses": [{"code": "KSA-WH-1"}], "next_token": "CURSOR-PAGE-2"}

    monkeypatch.setattr(noon_client, "_request", fake_request)
    first = noon_client.list_warehouses("FBN", "CURSOR-PAGE-1")
    assert first == {
        "warehouses": [{"code": "KSA-WH-1"}, {"code": "KSA-WH-2"}],
        "pages": 2, "has_more": False, "next_token": None,
    }
    assert calls[0][3] == {
        "next_token": "CURSOR-PAGE-1",
        "filters": {"fulfillment_system_code": "FBN"},
    }


def test_list_warehouses_returns_cursor_after_ten_page_safety_limit(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))

    def fake_request(session, method, path, payload=None, headers=None):
        calls.append(payload["next_token"])
        return 200, {
            "warehouses": [{"code": f"WH-{len(calls)}"}],
            "next_token": f"CURSOR-{len(calls) + 1}",
        }

    monkeypatch.setattr(noon_client, "_request", fake_request)
    result = noon_client.list_warehouses()
    assert result["pages"] == 10
    assert len(result["warehouses"]) == 10
    assert result["has_more"] is True
    assert result["next_token"] == "CURSOR-11"
    assert calls[0] == ""
    assert calls[-1] == "CURSOR-10"


def test_list_warehouses_rejects_invalid_upstream_page_shape(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"warehouses": {"unexpected": "object"}}))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.list_warehouses()
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_list_warehouses_rejects_missing_warehouses_collection(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"next_token": ""}))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.list_warehouses()
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"
    assert "warehouses" in error.value.message


def test_list_warehouses_rejects_non_string_next_token(monkeypatch):
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))
    monkeypatch.setattr(noon_client, "_request",
        lambda *args, **kwargs: (200, {"warehouses": [], "next_token": {"cursor": "bad"}}))
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.list_warehouses()
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_request_rejects_non_object_json_response():
    class FakeResponse:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit):
            return b"[]"

    class FakeOpener:
        def open(self, request, timeout):
            return FakeResponse()

    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client._request(FakeOpener(), "GET", "/identity/v1/whoami")
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_request_rejects_oversized_json_response():
    class FakeResponse:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit):
            return b" " * limit

    class FakeOpener:
        def open(self, request, timeout):
            return FakeResponse()

    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client._request(FakeOpener(), "GET", "/identity/v1/whoami")
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"


def test_connection_does_not_return_raw_whoami_identity(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))

    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path))
        return 200, {"email": "operator@example.test", "person_name": "Private Name", "id": "private-id"}

    monkeypatch.setattr(noon_client, "_request", fake_request)
    result = noon_client.test_connection()
    assert result == {
        "authenticated": True, "project_code": "PRJ688067", "identity_verified": True,
    }
    assert "operator@example.test" not in str(result)
    assert "Private Name" not in str(result)
    assert calls == [("session", "GET", "/identity/v1/whoami")]


def test_list_warehouses_rejects_repeated_pagination_cursor(monkeypatch):
    calls = []
    monkeypatch.setattr(noon_client, "authenticated_session", lambda: ("session", "PRJ688067"))

    def fake_request(session, method, path, payload=None, headers=None):
        calls.append(payload["next_token"])
        return 200, {"warehouses": [{"code": "WH-1"}], "next_token": "CURSOR-SAME"}

    monkeypatch.setattr(noon_client, "_request", fake_request)
    with pytest.raises(noon_client.NoonApiError) as error:
        noon_client.list_warehouses()
    assert error.value.code == "UPSTREAM_INVALID_RESPONSE"
    assert calls == ["", "CURSOR-SAME"]


def test_authenticated_session_uses_noon_service_account_jwt_claim_contract(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    monkeypatch.setattr(noon_client, "_credentials", lambda: {
        "key_id": "service-key-123", "project_code": "PRJ688067", "private_key": pem,
    })
    monkeypatch.setattr(noon_client, "build_opener", lambda *args: "session")
    calls = []

    def fake_request(session, method, path, payload=None, headers=None):
        calls.append((session, method, path, payload))
        return 200, {}

    monkeypatch.setattr(noon_client, "_request", fake_request)
    session, project = noon_client.authenticated_session()
    assert (session, project) == ("session", "PRJ688067")
    assert len(calls) == 1
    assert calls[0][1:3] == ("POST", "/identity/public/v1/api/login")
    claims = noon_client.jwt.decode(
        calls[0][3]["token"], options={"verify_signature": False})
    now = int(noon_client.time.time())
    assert claims["sub"] == "service-key-123"
    assert abs(claims["iat"] - now) <= 1
    assert noon_client.uuid.UUID(claims["jti"])
    assert "exp" not in claims
    assert calls[0][3]["default_project_code"] == "PRJ688067"
