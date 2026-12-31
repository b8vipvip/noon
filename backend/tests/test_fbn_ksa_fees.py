import pytest

from app.fbn_ksa_fees import KsaFbnFeeInput, calculate_ksa_fbn_fees, calculate_shipping_weight


def base(**overrides):
    values = {
        "asp_sar": "100",
        "size_tier": "standard_parcel",
        "product_physical_weight_kg": "0.18",
        "length_cm": "30",
        "width_cm": "20",
        "height_cm": "2",
    }
    values.update(overrides)
    return KsaFbnFeeInput(**values)


def test_standard_parcel_adds_packaging_weight_and_rounds_to_50g():
    result = calculate_ksa_fbn_fees(base())
    classification = result["classification"]
    fees = result["per_unit_fees_excluding_vat"]
    assert classification["packaging_material_weight_kg"] == "0.100"
    assert classification["shipping_weight_kg"] == "0.30"
    assert fees["referral_fee"] == "27.00"
    assert fees["outbound_fee"] == "9.50"
    assert fees["monthly_storage_fee"] == "0.12"
    assert result["fee_schedule"]["referral_and_outbound_effective_from"] == "2026-09-10"


def test_shipping_weight_rounds_half_up_to_nearest_50g():
    from decimal import Decimal
    assert calculate_shipping_weight(Decimal("0.175"), Decimal("0.100")) == Decimal("0.30")
    assert calculate_shipping_weight(Decimal("0.160"), Decimal("0.100")) == Decimal("0.25")


def test_low_asp_standard_parcel_uses_low_price_band_after_shipping_rounding():
    result = calculate_ksa_fbn_fees(base(asp_sar="24.99"))
    assert result["classification"]["shipping_weight_kg"] == "0.30"
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "7.50"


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
    assert fees["long_term_storage_fee_if_over_365_days"] == "1.06"


def test_standard_parcel_max_shipping_weight_enforced_after_packaging():
    with pytest.raises(ValueError, match="超过所选 standard_parcel"):
        base(product_physical_weight_kg="12.0")


def test_standard_parcel_additional_kg_uses_rounded_shipping_weight():
    result = calculate_ksa_fbn_fees(base(product_physical_weight_kg="2.96"))
    assert result["classification"]["shipping_weight_kg"] == "3.05"
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "14.00"


def test_small_envelope_uses_its_packaging_allowance_and_fixed_outbound_fee():
    result = calculate_ksa_fbn_fees(base(
        size_tier="small_envelope", product_physical_weight_kg="0.01",
        length_cm="20", width_cm="15", height_cm="1",
    ))
    assert result["classification"]["packaging_material_weight_kg"] == "0.020"
    assert result["classification"]["shipping_weight_kg"] == "0.05"
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "7.50"


def test_dimensions_outside_selected_tier_are_rejected():
    with pytest.raises(ValueError, match="包装尺寸超过所选尺寸等级限制"):
        base(size_tier="standard_envelope", width_cm="25")


def test_oversize_parcel_packaging_allowance_is_applied():
    result = calculate_ksa_fbn_fees(base(
        size_tier="oversize_parcel", product_physical_weight_kg="1.0",
        length_cm="100", width_cm="30", height_cm="20",
    ))
    assert result["classification"]["packaging_material_weight_kg"] == "0.240"
    assert result["classification"]["shipping_weight_kg"] == "1.25"
    assert result["per_unit_fees_excluding_vat"]["outbound_fee"] == "15.00"
