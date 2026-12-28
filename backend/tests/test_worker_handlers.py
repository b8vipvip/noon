from decimal import Decimal

import pytest

from worker.handlers import execute_task, inventory_check, pricing_analysis, product_draft


def test_pricing_analysis_returns_sar_profit_and_margin():
    result = pricing_analysis({
        "selling_price": "115",
        "purchase_cost": "40",
        "shipping_cost": "10",
        "customs_cost": "2",
        "fulfilment_fee": "8",
        "referral_fee_rate": "0.10",
        "vat_rate": "0.15"
    })
    assert result["currency"] == "SAR"
    assert result["estimated_sales_excluding_vat"] == "100.00"
    assert result["estimated_referral_fee"] == "11.50"
    assert result["estimated_total_cost"] == "71.50"
    assert result["estimated_profit"] == "28.50"


def test_pricing_rejects_invalid_rate():
    with pytest.raises(ValueError, match="INVALID_TASK_PAYLOAD"):
        execute_task("pricing_analysis", {"selling_price": "100", "purchase_cost": "10", "vat_rate": "1.5"})


def test_product_draft_never_claims_publishable():
    result = product_draft({
        "title": "Royal Cotton Shemagh",
        "product_type": "Shemagh",
        "material": "100% cotton",
        "size": "55 x 55 inch",
        "color_or_pattern": "red white",
        "features": ["Gift-ready box", "Soft woven cotton"]
    })
    assert result["status"] == "draft_only"
    assert result["publishable"] is False
    assert len(result["feature_bullets"]) == 2


def test_inventory_uses_available_not_on_hand():
    result = inventory_check({"on_hand": 12, "reserved": 8, "reorder_point": 5})
    assert result["available"] == 4
    assert result["reorder_required"] is True


def test_unknown_task_type_fails_closed():
    with pytest.raises(ValueError, match="UNSUPPORTED_TASK_TYPE"):
        execute_task("arbitrary_shell", {"command": "echo nope"})


def test_pricing_analysis_supports_aed_currency():
    result = pricing_analysis({
        "currency": "AED",
        "selling_price": "100",
        "purchase_cost": "35",
        "vat_rate": "0.05",
        "referral_fee_rate": "0.10"
    })
    assert result["currency"] == "AED"
    assert result["estimated_sales_excluding_vat"] == "95.24"


def test_pricing_analysis_rejects_unknown_currency():
    with pytest.raises(ValueError, match="INVALID_TASK_PAYLOAD"):
        execute_task("pricing_analysis", {
            "currency": "USD",
            "selling_price": "100",
            "purchase_cost": "10"
        })


def test_research_evidence_preserves_source_title_summary_and_url():
    result = execute_task("research", {
        "evidence": [{
            "source": "Seller Lab",
            "title": "Competitor listing",
            "summary": "Cotton shemagh, listed price 89 SAR",
            "url": "https://example.com/listing"
        }]
    })
    assert result["evidence_count"] == 1
    assert result["sources"] == ["Seller Lab"]
    assert result["evidence_items"][0]["title"] == "Competitor listing"
    assert result["evidence_items"][0]["summary"] == "Cotton shemagh, listed price 89 SAR"
    assert result["evidence_items"][0]["url"] == "https://example.com/listing"
    assert result["manual_review_required"] is True


def test_research_evidence_rejects_more_than_500_records():
    with pytest.raises(ValueError, match="UNSUPPORTED_TASK_TYPE|evidence must be a list"):
        execute_task("research", {"evidence": [{}] * 501})
