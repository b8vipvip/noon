"""Transparent calculator for Noon KSA FBN fees.

Rates and packaging classification are transcribed from Noon Seller Help Center.
The selected size tier must be confirmed in Seller Lab; dimensions are validated
against that selected tier. Shipping weight = physical product weight + the
tier's packaging-material allowance, rounded to the nearest 50 g.
All amounts are SAR and platform fees are exclusive of VAT.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, Field, model_validator

D = Decimal
SizeTier = Literal["small_envelope", "standard_envelope", "large_envelope", "standard_parcel", "oversize_parcel"]

# longest side, median side, shortest side (cm), packaging allowance (kg), max shipping weight (kg)
_CLASSIFICATIONS = {
    "small_envelope": (D("20"), D("15"), D("1"), D("0.020"), D("0.1")),
    "standard_envelope": (D("33"), D("23"), D("2.5"), D("0.040"), D("0.5")),
    "large_envelope": (D("33"), D("23"), D("5"), D("0.040"), D("1")),
    "standard_parcel": (D("45"), D("34"), D("26"), D("0.100"), D("12")),
    "oversize_parcel": (D("130"), D("34"), D("26"), D("0.240"), D("30")),
}


class KsaFbnFeeInput(BaseModel):
    asp_sar: Decimal = Field(gt=0, max_digits=12, decimal_places=4)
    size_tier: SizeTier
    product_physical_weight_kg: Decimal = Field(gt=0, max_digits=10, decimal_places=3)
    length_cm: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    width_cm: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    height_cm: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    referral_fee_rate: Decimal = Field(default=D("0.27"), ge=0, le=1, max_digits=8, decimal_places=6)
    long_term_storage_over_365_days: bool = False
    inbound_polybag_service: bool = False
    inbound_bubble_wrap_service: bool = False
    inbound_box_with_filler_service: bool = False

    @model_validator(mode="after")
    def validate_published_rules(self):
        if self.asp_sar == D("25"):
            raise ValueError("Noon KSA FBN outbound fee table does not specify ASP exactly SAR 25; confirm the Seller Lab fee quote before estimating")
        longest, median, shortest = sorted((self.length_cm, self.width_cm, self.height_cm), reverse=True)
        max_longest, max_median, max_shortest, packaging_weight, max_shipping_weight = _CLASSIFICATIONS[self.size_tier]
        if longest > max_longest or median > max_median or shortest > max_shortest:
            raise ValueError("包装尺寸超过所选尺寸等级限制；请核对 Seller Lab 分类或选择更高等级")
        shipping_weight = calculate_shipping_weight(self.product_physical_weight_kg, packaging_weight)
        if shipping_weight > max_shipping_weight:
            raise ValueError(f"按包装材料重量及 50g 进位后运输重量为 {shipping_weight}kg，超过所选 {self.size_tier} 等级上限 {max_shipping_weight}kg；请核对更高等级")
        return self


def calculate_shipping_weight(product_physical_weight_kg: Decimal, packaging_weight_kg: Decimal) -> Decimal:
    raw = product_physical_weight_kg + packaging_weight_kg
    return ((raw / D("0.05")).quantize(D("1"), rounding=ROUND_HALF_UP) * D("0.05")).quantize(D("0.01"))


def _money(value: Decimal) -> str:
    return str(value.quantize(D("0.01"), rounding=ROUND_HALF_UP))


def _classification(data: KsaFbnFeeInput) -> dict:
    longest, median, shortest = sorted((data.length_cm, data.width_cm, data.height_cm), reverse=True)
    max_longest, max_median, max_shortest, packaging_weight, max_shipping_weight = _CLASSIFICATIONS[data.size_tier]
    shipping_weight = calculate_shipping_weight(data.product_physical_weight_kg, packaging_weight)
    return {
        "size_tier": data.size_tier,
        "longest_side_cm": str(longest), "median_side_cm": str(median), "shortest_side_cm": str(shortest),
        "dimension_limits_cm": {"longest": str(max_longest), "median": str(max_median), "shortest": str(max_shortest)},
        "product_physical_weight_kg": str(data.product_physical_weight_kg),
        "packaging_material_weight_kg": str(packaging_weight),
        "shipping_weight_kg": _money(shipping_weight),
        "max_shipping_weight_kg": str(max_shipping_weight),
        "weight_rounding": "nearest 0.05 kg (50 g)",
    }


def _outbound_fee(tier: str, weight: Decimal, asp: Decimal) -> Decimal:
    high_asp = asp > D("25")
    low_rates = {
        "small_envelope": D("5.5"),
        "standard_envelope": D("6.0") if weight <= D("0.1") else D("6.2") if weight <= D("0.25") else D("6.5"),
        "large_envelope": D("7.0"),
    }
    high_rates = {
        "small_envelope": D("7.5"),
        "standard_envelope": D("8.0") if weight <= D("0.1") else D("8.2") if weight <= D("0.25") else D("8.5"),
        "large_envelope": D("9.0"),
    }
    if tier in low_rates:
        return (high_rates if high_asp else low_rates)[tier]
    low_table = ((D("0.25"), D("7.2")), (D("0.50"), D("7.5")), (D("1.0"), D("8.0")), (D("1.5"), D("8.5")), (D("2.0"), D("9.0")), (D("3.0"), D("10.0")))
    high_table = ((D("0.25"), D("9.2")), (D("0.50"), D("9.5")), (D("1.0"), D("10.0")), (D("1.5"), D("11.5")), (D("2.0"), D("12.0")), (D("3.0"), D("13.0")))
    if tier == "standard_parcel":
        table = high_table if high_asp else low_table
        for limit, fee in table:
            if weight <= limit:
                return fee
        extra_kg = (weight - D("3")).to_integral_value(rounding=ROUND_CEILING)
        return (D("13") if high_asp else D("10")) + extra_kg
    base_table = (
        (D("1"), D("10"), D("14")), (D("2"), D("11"), D("15")),
        (D("3"), D("12"), D("16")), (D("4"), D("13"), D("17")),
        (D("5"), D("14"), D("18")), (D("10"), D("24"), D("28")),
        (D("15"), D("24"), D("28")), (D("20"), D("29"), D("33")),
        (D("25"), D("34"), D("38")), (D("30"), D("39"), D("43")),
    )
    if weight <= D("5"):
        for limit, low, high in base_table[:5]:
            if weight <= limit:
                return high if high_asp else low
    if weight <= D("10"):
        return (D("18") if high_asp else D("14")) + (weight - D("5")).to_integral_value(rounding=ROUND_CEILING)
    for limit, low, high in base_table[5:]:
        if weight <= limit:
            return high if high_asp else low
    return (D("43") if high_asp else D("39")) + (weight - D("30")).to_integral_value(rounding=ROUND_CEILING)


def calculate_ksa_fbn_fees(data: KsaFbnFeeInput) -> dict:
    classification = _classification(data)
    shipping_weight = D(classification["shipping_weight_kg"])
    outbound = _outbound_fee(data.size_tier, shipping_weight, data.asp_sar)
    referral = max(D("1"), data.asp_sar * data.referral_fee_rate)
    cbf = data.length_cm * data.width_cm * data.height_cm / D("28317")
    monthly_storage = cbf * D("2.75")
    long_term_storage = cbf * D("25") if data.long_term_storage_over_365_days else D("0")
    polybag = D("0.8") if data.inbound_polybag_service else D("0")
    bubble = D("2.0") if data.inbound_bubble_wrap_service else D("0")
    box = D("2.0") if data.inbound_box_with_filler_service else D("0")
    return_admin = min(D("15"), referral * D("0.20"))
    return {
        "market": "sa", "currency": "SAR",
        "fee_schedule": {
            "referral_and_outbound_effective_from": "2026-09-10",
            "monthly_storage_effective_from": "2026-10-01",
            "source": "Noon Seller Help Center — Fulfilled by noon (FBN) fees in KSA",
            "source_url": "https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/fulfilled-by-noon-fbn-fees-in-ksa",
            "classification_source_url": "https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/how-to-calculate-the-fbn-outbound-fee-and-the-inventory-removal-fee-in-ksa",
        },
        "inputs": {
            "asp_sar": _money(data.asp_sar), "size_tier": data.size_tier,
            "product_physical_weight_kg": str(data.product_physical_weight_kg),
            "dimensions_cm": {"length": str(data.length_cm), "width": str(data.width_cm), "height": str(data.height_cm)},
            "referral_fee_rate": str(data.referral_fee_rate),
        },
        "classification": classification,
        "per_unit_fees_excluding_vat": {
            "referral_fee": _money(referral), "outbound_fee": _money(outbound),
            "monthly_storage_fee": _money(monthly_storage),
            "long_term_storage_fee_if_over_365_days": _money(long_term_storage),
            "inbound_polybag_service": _money(polybag),
            "inbound_bubble_wrap_service": _money(bubble),
            "inbound_box_with_filler_service": _money(box),
            "return_administration_fee_ceiling": _money(return_admin),
        },
        "volume": {"cubic_feet": _money(cbf), "formula": "length_cm * width_cm * height_cm / 28317"},
        "known_fee_subtotal_excluding_vat": _money(referral + outbound + monthly_storage + long_term_storage + polybag + bubble + box),
        "assumptions": [
            "默认 referral fee 27% 假设商品归入 Fashion > Apparel；品牌/PST 例外可能改变费率，须以 Seller Lab 为准。",
            "运输重量按 Noon 官方规则：商品实重 + 所选尺寸等级包装材料重量，再四舍五入到最近 50g。",
            "尺寸等级由运营人员按 Seller Lab 确认；系统只验证所选等级的尺寸/重量上限，不自动猜测或升级等级。",
            "Noon 公布的费率不含 VAT；本计算器不推断平台费用 VAT 的抵扣资格。",
            "ASP 恰好 SAR 25 的 outbound 档位未在公开费率表明确，已拒绝计算。",
            "月仓储按每件每月等值估算；不按天折算，不推断具体账单周期。",
            "退货管理费仅给出符合条件的 seller-controllable return fee 上限公式，不计入基础费用小计。",
            "库存移除、Retention、Warranty、广告、税务和关税不计入基础小计。",
            "仅供内部场景估算，不会创建 Noon 费用任务、商品、Offer、价格、库存或 ASN。",
        ],
    }
