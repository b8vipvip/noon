from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from pydantic import BaseModel, Field, ValidationError


class PricingInput(BaseModel):
    selling_price: Decimal = Field(gt=0)
    purchase_cost: Decimal = Field(ge=0)
    shipping_cost: Decimal = Field(ge=0, default=Decimal("0"))
    customs_cost: Decimal = Field(ge=0, default=Decimal("0"))
    fulfilment_fee: Decimal = Field(ge=0, default=Decimal("0"))
    other_cost: Decimal = Field(ge=0, default=Decimal("0"))
    referral_fee_rate: Decimal = Field(ge=0, le=1, default=Decimal("0"))
    vat_rate: Decimal = Field(ge=0, le=1, default=Decimal("0.15"))
    currency: str = Field(default="SAR", pattern=r"^(SAR|AED)$")


class ProductDraftInput(BaseModel):
    title: str = Field(min_length=5, max_length=180)
    product_type: str = Field(min_length=2, max_length=80)
    material: str = Field(min_length=2, max_length=100)
    size: str = Field(min_length=1, max_length=80)
    color_or_pattern: str = Field(min_length=1, max_length=100)
    features: list[str] = Field(default_factory=list, max_length=12)
    language: str = Field(default="en", pattern=r"^(en|ar|zh)$")


class InventoryInput(BaseModel):
    on_hand: int = Field(ge=0)
    reserved: int = Field(ge=0, default=0)
    reorder_point: int = Field(ge=0, default=5)


def money(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def pricing_analysis(payload: dict[str, Any]) -> dict[str, Any]:
    data = PricingInput.model_validate(payload)
    referral = data.selling_price * data.referral_fee_rate
    net_sales_ex_vat = data.selling_price / (Decimal("1") + data.vat_rate)
    total_cost = (data.purchase_cost + data.shipping_cost + data.customs_cost
                  + data.fulfilment_fee + data.other_cost + referral)
    profit = net_sales_ex_vat - total_cost
    margin = (profit / net_sales_ex_vat * Decimal("100")) if net_sales_ex_vat else Decimal("0")
    return {
        "currency": data.currency,
        "selling_price_including_vat": money(data.selling_price),
        "estimated_sales_excluding_vat": money(net_sales_ex_vat),
        "estimated_referral_fee": money(referral),
        "estimated_total_cost": money(total_cost),
        "estimated_profit": money(profit),
        "estimated_margin_percent": money(margin),
        "assumptions": [
            "售价按含 VAT 输入，按 vat_rate 拆分销项 VAT。",
            "referral_fee_rate 按含 VAT 售价估算；实际计费基数以 Noon 费率规则为准。",
            "未输入的费用按 0 计算；结果是测算值，不是税务申报结果。"
        ]
    }


def product_draft(payload: dict[str, Any]) -> dict[str, Any]:
    data = ProductDraftInput.model_validate(payload)
    return {
        "status": "draft_only",
        "publishable": False,
        "title": data.title.strip(),
        "product_type": data.product_type.strip(),
        "attributes": {
            "material": data.material.strip(),
            "size": data.size.strip(),
            "color_or_pattern": data.color_or_pattern.strip()
        },
        "feature_bullets": [item.strip() for item in data.features if item.strip()],
        "language": data.language,
        "next_step": "人工核对 Noon 类目、属性、品牌授权、图片版权和商品合规后再提交。"
    }


def inventory_check(payload: dict[str, Any]) -> dict[str, Any]:
    data = InventoryInput.model_validate(payload)
    available = data.on_hand - data.reserved
    return {
        "on_hand": data.on_hand,
        "reserved": data.reserved,
        "available": available,
        "reorder_point": data.reorder_point,
        "reorder_required": available <= data.reorder_point
    }


def evidence_summary(payload: dict[str, Any]) -> dict[str, Any]:
    records = payload.get("evidence", [])
    if not isinstance(records, list) or len(records) > 500:
        raise ValueError("evidence must be a list with at most 500 entries")
    valid = []
    for item in records:
        if not isinstance(item, dict):
            continue
        valid.append({
            "source": str(item.get("source", "unknown")).strip()[:80] or "unknown",
            "title": str(item.get("title", "")).strip()[:200],
            "summary": str(item.get("summary", "")).strip()[:1000],
            "url": str(item.get("url", "")).strip()[:2048]
        })
    return {
        "evidence_count": len(valid),
        "sources": sorted({item["source"] for item in valid}),
        "evidence_items": valid,
        "manual_review_required": True,
        "note": "仅整理用户提供的证据记录，不代表已完成联网检索、销量核验或市场排名验证。"
    }


def system_check(payload: dict[str, Any]) -> dict[str, Any]:
    scope = str(payload.get("scope", "noon-ops"))[:80]
    return {"status": "ok", "scope": scope, "handler": "system_check"}


HANDLERS = {
    "pricing_analysis": pricing_analysis,
    "product_draft": product_draft,
    "inventory_check": inventory_check,
    "research": evidence_summary,
    "system_check": system_check,
}


def execute_task(task_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    handler = HANDLERS.get(task_type)
    if handler is None:
        raise ValueError("UNSUPPORTED_TASK_TYPE")
    try:
        return handler(payload)
    except ValidationError as exc:
        raise ValueError("INVALID_TASK_PAYLOAD") from exc
    except (InvalidOperation, ArithmeticError) as exc:
        raise ValueError("INVALID_NUMERIC_INPUT") from exc
