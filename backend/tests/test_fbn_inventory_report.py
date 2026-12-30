import pytest

from app.fbn_inventory_report import (
    FbnInventoryReportError,
    parse_fbn_inventory_detail_csv,
)


HEADER = (
    "close_date,barcode,pbarcode_canonical,sku,psku_canonical,warehouse_code,"
    "country,warehouse_type,title,brand,family,inventory_type,exdoc_ref,qty,"
    "volumetric_weight,longest_side,median_side,shortest_side,size_classification"
)


def _csv(*rows, header=HEADER, encoding="utf-8"):
    return (header + "\n" + "\n".join(rows) + "\n").encode(encoding)


def _row(**overrides):
    values = {
        "close_date": "2026-12-29", "barcode": "123", "pbarcode_canonical": "PB-1",
        "sku": "NOON-SKU-1", "psku_canonical": "RG-SHEMAGH-01",
        "warehouse_code": "JED1", "country": "sa", "warehouse_type": "fbn",
        "title": "Shemagh", "brand": "Royal Ghutrah", "family": "Shemagh",
        "inventory_type": "Saleable live", "exdoc_ref": "", "qty": "10",
        "volumetric_weight": "0.5", "longest_side": "30", "median_side": "20",
        "shortest_side": "2", "size_classification": "standard_parcel",
    }
    values.update(overrides)
    return ",".join(values[key] for key in (
        "close_date", "barcode", "pbarcode_canonical", "sku", "psku_canonical",
        "warehouse_code", "country", "warehouse_type", "title", "brand", "family",
        "inventory_type", "exdoc_ref", "qty", "volumetric_weight", "longest_side",
        "median_side", "shortest_side", "size_classification"
    ))


def test_parses_utf8_bom_and_summarizes_by_inventory_type():
    content = ("\ufeff" + HEADER + "\n" + _row() + "\n" +
               _row(sku="NOON-SKU-2", inventory_type="Damaged", qty="2") + "\n").encode()
    result = parse_fbn_inventory_detail_csv(
        content, expected_country="sa", expected_close_date="2026-12-29"
    )
    assert result["row_count"] == 2
    assert result["sku_count"] == 2
    assert result["qty_by_inventory_type"] == {"damaged": 2, "saleable live": 10}
    assert result["rows"][0]["pbarcode_canonical"] == "PB-1"


def test_accepts_noons_historical_pbarocde_header_typo():
    header = HEADER.replace("pbarcode_canonical", "pbarocde_canonical")
    result = parse_fbn_inventory_detail_csv(
        _csv(_row(), header=header), expected_country="sa"
    )
    assert result["rows"][0]["pbarcode_canonical"] == "PB-1"


def test_accepts_utf16_export():
    content = (HEADER + "\n" + _row() + "\n").encode("utf-16")
    assert parse_fbn_inventory_detail_csv(content, expected_country="sa")["row_count"] == 1


@pytest.mark.parametrize("country", ["", "us", "ksa", "UAE"])
def test_rejects_unsupported_market(country):
    with pytest.raises(FbnInventoryReportError, match="市场"):
        parse_fbn_inventory_detail_csv(_csv(_row()), expected_country=country)


def test_rejects_cross_market_rows():
    with pytest.raises(FbnInventoryReportError, match="目标市场"):
        parse_fbn_inventory_detail_csv(_csv(_row(country="ae")), expected_country="sa")


def test_rejects_mixed_close_dates():
    with pytest.raises(FbnInventoryReportError, match="多个 close_date"):
        parse_fbn_inventory_detail_csv(
            _csv(_row(), _row(sku="SKU-2", close_date="2026-12-28")),
            expected_country="sa",
        )


def test_rejects_report_date_mismatch():
    with pytest.raises(FbnInventoryReportError, match="请求日期"):
        parse_fbn_inventory_detail_csv(
            _csv(_row()), expected_country="sa", expected_close_date="2026-12-28"
        )


@pytest.mark.parametrize("qty", ["-1", "1.5", "NaN", "Infinity", "many"])
def test_rejects_invalid_quantities(qty):
    with pytest.raises(FbnInventoryReportError, match="qty"):
        parse_fbn_inventory_detail_csv(_csv(_row(qty=qty)), expected_country="sa")


@pytest.mark.parametrize("value", ["-0.1", "NaN", "Infinity", "not-a-number"])
def test_rejects_invalid_optional_measurements(value):
    with pytest.raises(FbnInventoryReportError):
        parse_fbn_inventory_detail_csv(
            _csv(_row(volumetric_weight=value)), expected_country="sa"
        )


def test_rejects_duplicate_inventory_rows():
    with pytest.raises(FbnInventoryReportError, match="重复"):
        parse_fbn_inventory_detail_csv(_csv(_row(), _row()), expected_country="sa")


def test_allows_same_sku_and_type_for_distinct_source_documents():
    result = parse_fbn_inventory_detail_csv(
        _csv(_row(exdoc_ref="ASN-1"), _row(exdoc_ref="ASN-2")),
        expected_country="sa",
    )
    assert result["row_count"] == 2


def test_rejects_missing_required_columns():
    header = "close_date,sku,warehouse_code,country,qty"
    with pytest.raises(FbnInventoryReportError, match="缺少必需列"):
        parse_fbn_inventory_detail_csv(
            _csv("2026-12-29,SKU-1,JED1,sa,1", header=header),
            expected_country="sa",
        )


def test_rejects_duplicate_header_aliases():
    header = HEADER + ",pbarocde_canonical"
    with pytest.raises(FbnInventoryReportError, match="重复列名"):
        parse_fbn_inventory_detail_csv(
            _csv(_row() + ",PB-1", header=header),
            expected_country="sa",
        )


def test_rejects_rows_with_extra_columns():
    with pytest.raises(FbnInventoryReportError, match="多于表头"):
        parse_fbn_inventory_detail_csv(
            _csv(_row() + ",unexpected"), expected_country="sa"
        )


def test_rejects_empty_or_oversized_files():
    with pytest.raises(FbnInventoryReportError, match="为空"):
        parse_fbn_inventory_detail_csv(b"", expected_country="sa")
    with pytest.raises(FbnInventoryReportError, match="25 MiB"):
        parse_fbn_inventory_detail_csv(b"x" * (25 * 1024 * 1024 + 1), expected_country="sa")


def test_rejects_header_only_report():
    with pytest.raises(FbnInventoryReportError, match="没有有效"):
        parse_fbn_inventory_detail_csv((HEADER + "\n").encode(), expected_country="sa")


def test_allows_same_sku_inventory_type_and_source_for_distinct_warehouse_types():
    result = parse_fbn_inventory_detail_csv(
        _csv(_row(warehouse_type="fbn"), _row(warehouse_type="cross_dock")),
        expected_country="sa",
    )
    assert result["row_count"] == 2
    assert {row["warehouse_type"] for row in result["rows"]} == {"fbn", "cross_dock"}


@pytest.mark.parametrize(
    "field,conflicting_value",
    [("psku_canonical", "OTHER-LOCAL-SKU"), ("pbarcode_canonical", "OTHER-BARCODE")],
)
def test_rejects_inconsistent_canonical_identifiers_for_same_noon_sku(field, conflicting_value):
    first = _row(warehouse_type="fbn")
    second = _row(warehouse_type="cross_dock", **{field: conflicting_value})
    with pytest.raises(FbnInventoryReportError, match="同一报表中的其他记录不一致"):
        parse_fbn_inventory_detail_csv(
            _csv(first, second), expected_country="sa"
        )


def test_allows_canonical_identifier_to_be_supplemented_when_first_row_is_blank():
    first = _row(warehouse_type="fbn", psku_canonical="")
    second = _row(warehouse_type="cross_dock")
    result = parse_fbn_inventory_detail_csv(
        _csv(first, second), expected_country="sa"
    )
    assert result["row_count"] == 2
