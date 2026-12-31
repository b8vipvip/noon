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
