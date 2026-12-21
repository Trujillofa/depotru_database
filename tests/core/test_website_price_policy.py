"""Website Magento list price = J3 ArticulosVenta × (1 + line IVA)."""

from decimal import Decimal

from business_analyzer.core.website_price_policy import (
    build_j3_venta_sql,
    build_price_payload,
    parse_magento_price_tsv,
    should_update,
    target_price,
    verify_price_payload,
)


def test_target_price_uses_each_line_iva_rate():
    assert target_price(100000, "19.000") == 119000
    assert target_price(100000, "5.000") == 105000
    assert target_price(100000, "0.000") == 100000


def test_target_price_rounds_half_up_for_line_rates():
    # 3118010 * 1.05 = 3273910.5 → 3273911; 21554 * 1.19 = 25649.26 → 25649
    assert target_price(3118010, "5.000") == 3273911
    assert target_price(21554, "19.000") == 25649
    assert target_price(21554, "5.000") == 22632


def test_target_price_skips_non_positive_venta_or_invalid_rate():
    assert target_price(0, "19.000") is None
    assert target_price(-10, "5.000") is None
    assert target_price(None, "19.000") is None
    assert target_price(1000, None) is None
    assert target_price(1000, "") is None
    assert target_price(1000, "bad") is None
    assert target_price(1000, "-1") is None
    assert target_price(1000, "101") is None


def test_should_update_when_magento_differs_by_one_cop_or_more():
    assert should_update(257040, 278460) is True
    assert should_update(278460, 278460) is False
    assert should_update(278460.4, 278460) is False
    assert should_update(278459, 278460) is True


def test_build_payload_skips_missing_j3_zero_venta_and_special_price():
    j3 = [
        {"sku": "A", "venta": 234000, "iva_pct": "19.000"},
        {"sku": "B", "venta": 0, "iva_pct": "19.000"},
        {"sku": "C", "venta": 1000, "iva_pct": "5.000"},
        {"sku": "D", "venta": 5000, "iva_pct": "19.000"},
        {"sku": "E", "venta": 1000},
    ]
    magento = [
        {"sku": "A", "price": 257040, "special_price": None},
        {"sku": "C", "price": 1050, "special_price": None},
        {"sku": "D", "price": 9000, "special_price": 8000},
        {"sku": "E", "price": 1, "special_price": None},
        {"sku": "F", "price": 100, "special_price": None},
    ]
    payload = build_price_payload(j3_rows=j3, magento_rows=magento)
    assert [row["sku"] for row in payload] == ["A"]
    assert payload[0]["j3_venta"] == 234000
    assert payload[0]["iva_pct"] == Decimal("19.000")
    assert payload[0]["magento_price"] == Decimal("257040")
    assert payload[0]["target"] == 278460
    assert payload[0]["delta"] == 21420


def test_build_payload_applies_each_skus_line_rate():
    j3 = [
        {"sku": "FIVE", "venta": 100000, "iva_pct": "5.000"},
        {"sku": "ZERO", "venta": 100000, "iva_pct": "0.000"},
        {"sku": "NINETEEN", "venta": 100000, "iva_pct": "19.000"},
    ]
    magento = [
        {"sku": "FIVE", "price": 1, "special_price": None},
        {"sku": "ZERO", "price": 1, "special_price": None},
        {"sku": "NINETEEN", "price": 1, "special_price": None},
    ]
    payload = build_price_payload(j3_rows=j3, magento_rows=magento)
    by_sku = {row["sku"]: row for row in payload}
    assert by_sku["FIVE"]["target"] == 105000
    assert by_sku["FIVE"]["iva_pct"] == Decimal("5.000")
    assert by_sku["ZERO"]["target"] == 100000
    assert by_sku["ZERO"]["iva_pct"] == Decimal("0.000")
    assert by_sku["NINETEEN"]["target"] == 119000
    assert by_sku["NINETEEN"]["iva_pct"] == Decimal("19.000")


def test_verify_price_payload_reports_mismatches_and_missing_prices():
    payload = [
        {"sku": "A", "target": 278460},
        {"sku": "B", "target": 105000},
        {"sku": "C", "target": 100000},
    ]
    magento = [
        {"sku": "A", "price": "278460.000000", "special_price": None},
        {"sku": "B", "price": "119000.000000", "special_price": None},
    ]
    verification = verify_price_payload(payload, magento)
    assert verification["verified_skus"] == 1
    assert verification["mismatches"] == [
        {"sku": "B", "expected": 105000, "actual": Decimal("119000.000000")},
        {"sku": "C", "expected": 100000, "actual": None, "reason": "missing"},
    ]


def test_j3_venta_sql_reads_articulos_venta_and_line_iva():
    sql = build_j3_venta_sql()
    assert "AdmArticulos" in sql
    assert "ArticulosVenta" in sql
    assert "ArticulosCodigo" in sql
    assert "AdmLineas" in sql
    assert "LineasPorcentaje" in sql
    assert "l.LineasID = a.LineasID" in sql
    assert "cache:flush" not in sql.lower()


def test_parse_magento_price_tsv_maps_special_price():
    text = "0010170536\t257040.000000\tNULL\nD\t9000\t8000\n"
    rows = parse_magento_price_tsv(text)
    assert rows[0]["sku"] == "0010170536"
    assert rows[0]["price"] == "257040.000000"
    assert rows[0]["special_price"] is None
    assert rows[1]["special_price"] == "8000"
