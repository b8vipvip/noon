"""Strict, side-effect-free parser for Noon FBN Inventory Detail CSV exports.

This module intentionally does not download reports, create Noon exports, or
write inventory. It validates a supplied report before a later isolated import.
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any


MAX_REPORT_BYTES = 25 * 1024 * 1024
MAX_REPORT_ROWS = 250_000

# Noon Seller Help Center's FBN Inventory Detail Report column names.
# Noon documentation contains a historical typo ("pbarocde_canonical").
_HEADER_ALIASES = {
    "pbarocde_canonical": "pbarcode_canonical",
    "pbarcode": "pbarcode_canonical",
    "psku": "psku_canonical",
}
_REQUIRED = {
    "close_date", "sku", "warehouse_code", "country",
    "warehouse_type", "inventory_type", "qty",
}
_OPTIONAL_TEXT = {
    "barcode", "pbarcode_canonical", "psku_canonical", "title",
    "brand", "family", "exdoc_ref", "size_classification",
}
_OPTIONAL_DECIMAL = {
    "volumetric_weight", "longest_side", "median_side", "shortest_side",
}


class FbnInventoryReportError(ValueError):
    """A report failed validation; no business records have been changed."""


def _normalise_header(value: str) -> str:
    header = re.sub(r"\s+", "_", value.strip().lstrip("\ufeff").lower())
    return _HEADER_ALIASES.get(header, header)


def _parse_non_negative_decimal(value: str, field: str, row_number: int) -> Decimal | None:
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        raise FbnInventoryReportError(
            f"第 {row_number} 行字段 {field} 不是有效数字"
        ) from None
    if not parsed.is_finite() or parsed < 0:
        raise FbnInventoryReportError(
            f"第 {row_number} 行字段 {field} 必须是有限的非负数"
        )
    return parsed


def parse_fbn_inventory_detail_csv(
    content: bytes,
    *,
    expected_country: str,
    expected_close_date: date | str | None = None,
) -> dict[str, Any]:
    """Validate and parse one FBN Inventory Detail report without persistence."""
    if not isinstance(content, bytes):
        raise FbnInventoryReportError("报表内容必须是原始 bytes")
    if not content:
        raise FbnInventoryReportError("报表文件为空")
    if len(content) > MAX_REPORT_BYTES:
        raise FbnInventoryReportError("报表超过 25 MiB 安全限制")
    country = expected_country.strip().lower() if isinstance(expected_country, str) else ""
    if country not in {"sa", "ae"}:
        raise FbnInventoryReportError("市场仅支持 sa 或 ae")
    expected_date = None
    if expected_close_date is not None:
        try:
            expected_date = (
                expected_close_date if isinstance(expected_close_date, date)
                else date.fromisoformat(str(expected_close_date))
            )
        except ValueError:
            raise FbnInventoryReportError("预期 close_date 必须是 YYYY-MM-DD") from None

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = content.decode("utf-16")
        except UnicodeDecodeError:
            raise FbnInventoryReportError("报表编码必须为 UTF-8、UTF-8 BOM 或 UTF-16") from None

    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text, newline=""), dialect=dialect)
    if not reader.fieldnames:
        raise FbnInventoryReportError("报表缺少表头")
    headers = [_normalise_header(name or "") for name in reader.fieldnames]
    if any(not header for header in headers):
        raise FbnInventoryReportError("报表包含空列名")
    if len(headers) != len(set(headers)):
        raise FbnInventoryReportError("报表包含重复列名或别名冲突")
    missing = sorted(_REQUIRED - set(headers))
    if missing:
        raise FbnInventoryReportError("报表缺少必需列：" + ", ".join(missing))

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    qty_by_inventory_type: Counter[str] = Counter()
    report_date: date | None = None
    noon_sku_identifiers: dict[str, dict[str, str]] = {}
    for row_number, raw_row in enumerate(reader, start=2):
        if row_number > MAX_REPORT_ROWS + 1:
            raise FbnInventoryReportError("报表超过 250,000 行安全限制")
        if None in raw_row:
            raise FbnInventoryReportError(f"第 {row_number} 行列数多于表头")
        if all(value is None or not str(value).strip() for value in raw_row.values()):
            continue
        raw = {
            _normalise_header(key): (value or "").strip()
            for key, value in raw_row.items() if key is not None
        }
        close_date_text = raw.get("close_date", "")
        try:
            row_date = date.fromisoformat(close_date_text)
        except ValueError:
            raise FbnInventoryReportError(
                f"第 {row_number} 行 close_date 必须是 YYYY-MM-DD"
            ) from None
        if report_date is None:
            report_date = row_date
        elif row_date != report_date:
            raise FbnInventoryReportError("同一报表包含多个 close_date")
        if expected_date is not None and row_date != expected_date:
            raise FbnInventoryReportError(
                f"报表 close_date {row_date.isoformat()} 与请求日期 {expected_date.isoformat()} 不一致"
            )

        row_country = raw.get("country", "").lower()
        if row_country != country:
            raise FbnInventoryReportError(
                f"第 {row_number} 行市场 {raw.get('country')!r} 与目标市场 {country.upper()} 不一致"
            )
        for field in ("sku", "warehouse_code", "warehouse_type", "inventory_type"):
            if not raw.get(field):
                raise FbnInventoryReportError(f"第 {row_number} 行字段 {field} 不能为空")
        try:
            qty_decimal = Decimal(raw["qty"])
        except InvalidOperation:
            raise FbnInventoryReportError(f"第 {row_number} 行 qty 不是有效整数") from None
        if not qty_decimal.is_finite() or qty_decimal < 0 or qty_decimal != qty_decimal.to_integral_value():
            raise FbnInventoryReportError(f"第 {row_number} 行 qty 必须是非负整数")

        parsed_row: dict[str, Any] = {
            "close_date": row_date.isoformat(),
            "country": country,
            "sku": raw["sku"],
            "warehouse_code": raw["warehouse_code"],
            "warehouse_type": raw["warehouse_type"].lower(),
            "inventory_type": raw["inventory_type"].strip().lower(),
            "qty": int(qty_decimal),
        }
        for field in _OPTIONAL_TEXT:
            value = raw.get(field, "")
            if value:
                parsed_row[field] = value
        for field in _OPTIONAL_DECIMAL:
            value = _parse_non_negative_decimal(raw.get(field, ""), field, row_number)
            if value is not None:
                parsed_row[field] = str(value.normalize())

        # Preserve future Noon columns for audit/forward compatibility, but
        # exclude them from identity and never infer business meaning from them.
        for key, value in raw.items():
            if key not in parsed_row and key not in _OPTIONAL_DECIMAL and value:
                parsed_row.setdefault("extra_fields", {})[key] = value

        # A Noon SKU must keep stable canonical identifiers across every
        # warehouse/inventory row in the same report. Missing values may be
        # supplemented by another row, but contradictory non-empty values
        # make the report unsafe to reconcile automatically.
        known_identifiers = noon_sku_identifiers.setdefault(parsed_row["sku"], {})
        for field in ("psku_canonical", "pbarcode_canonical"):
            value = str(parsed_row.get(field) or "").strip().casefold()
            if not value:
                continue
            previous = known_identifiers.get(field)
            if previous is not None and previous != value:
                raise FbnInventoryReportError(
                    f"第 {row_number} 行 Noon SKU {parsed_row['sku']} 的 {field} "
                    "与同一报表中的其他记录不一致"
                )
            known_identifiers[field] = value

        identity = (
            parsed_row["country"], parsed_row["warehouse_code"],
            parsed_row["warehouse_type"], parsed_row["sku"],
            parsed_row["inventory_type"], parsed_row.get("exdoc_ref", ""),
        )
        if identity in seen:
            raise FbnInventoryReportError(
                f"第 {row_number} 行重复出现相同仓库、SKU、库存类型和来源单据"
            )
        seen.add(identity)
        qty_by_inventory_type[parsed_row["inventory_type"]] += parsed_row["qty"]
        rows.append(parsed_row)

    if not rows:
        raise FbnInventoryReportError("报表没有有效库存明细")
    assert report_date is not None
    return {
        "report_type": "fbn_inventory_detail",
        "country": country,
        "close_date": report_date.isoformat(),
        "row_count": len(rows),
        "sku_count": len({row["sku"] for row in rows}),
        "warehouse_count": len({row["warehouse_code"] for row in rows}),
        "qty_by_inventory_type": dict(sorted(qty_by_inventory_type.items())),
        "rows": rows,
    }
