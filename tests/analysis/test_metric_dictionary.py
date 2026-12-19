"""Canonical metrics and the invoice-grain defect stay locked."""

from decimal import Decimal

from business_analyzer.analysis.manager_report.aggregations import summary_from_rows
from business_analyzer.analysis.manager_report.helpers import BRANCH_STORES
from business_analyzer.analysis.metrics.dictionary import METRICS, metric_by_id
from business_analyzer.jobs.category_snapshot import invoice_counts_sql
from depotru_kernel.auth import Audience, ToolScope, audience_may_use
from depotru_kernel.documents import CANONICAL_EXCLUDED_DOCUMENT_CODES


def test_dictionary_covers_twenty_five_areas():
    assert len(METRICS) == 25
    assert len({spec.id for spec in METRICS}) == 25
    unavailable = [spec.id for spec in METRICS if not spec.available]
    assert set(unavailable) == {
        "cartera_abierta",
        "rotacion_existencias",
        "presupuesto",
        "flete_transporte",
    }
    for spec in METRICS:
        if not spec.available:
            assert spec.formula is None


def test_branches_and_exclusions_match_the_canonical_maps():
    assert metric_by_id("sucursal_fet").formula == "DocumentosCodigo = 'FET'"
    assert metric_by_id("sucursal_fed").formula == "DocumentosCodigo = 'FED'"
    assert metric_by_id("sucursal_fef").formula == "DocumentosCodigo = 'FEF'"
    assert BRANCH_STORES == {
        "FEF": "Sika Center",
        "FET": "Calle 5",
        "FED": "Almacén Principal",
    }
    assert CANONICAL_EXCLUDED_DOCUMENT_CODES == ("XY", "AS", "TS", "YX", "ISC")
    assert metric_by_id("zona_horaria").formula == "America/Bogota"


def test_sales_audience_cannot_use_bi_and_bi_audience_is_dedicated():
    assert not audience_may_use(Audience.SALES, ToolScope.BI_INTERNAL)
    assert audience_may_use(Audience.BI, ToolScope.BI_INTERNAL)
    assert audience_may_use(Audience.BI, ToolScope.BI_INTERNAL)
    from depotru_kernel.auth import scopes_for_audience

    assert scopes_for_audience(Audience.BI) == frozenset({ToolScope.BI_INTERNAL})


def test_document_count_is_not_a_line_count_and_returns_stay_in_the_net():
    rows = [
        {
            "TotalMasIva": 119,
            "TotalSinIva": 100,
            "ValorCosto": 40,
            "Cantidad": 2,
            "DocumentosCodigo": "FED",
            "NumeroDocumento": "10",
        },
        {
            "TotalMasIva": 59,
            "TotalSinIva": 50,
            "ValorCosto": 20,
            "Cantidad": 1,
            "DocumentosCodigo": "FED",
            "NumeroDocumento": "10",
        },
        {
            "TotalMasIva": -19,
            "TotalSinIva": -10,
            "ValorCosto": -4,
            "Cantidad": -1,
            "DocumentosCodigo": "FET",
            "NumeroDocumento": "11",
        },
    ]
    summary = summary_from_rows(rows)
    assert summary["order_count"] == 2
    assert summary["total_revenue_without_iva"] == 140
    assert summary["total_quantity_sold"] == 2
    profit = Decimal(str(summary["gross_profit"]))
    assert profit == Decimal("84")


def test_invoice_count_sql_counts_documents_and_keeps_exclusions():
    sql = invoice_counts_sql()
    assert "COUNT(*)" in sql
    assert "SELECT DISTINCT" in sql
    assert "DocumentosCodigo, NumeroDocumento" in sql
    for code in CANONICAL_EXCLUDED_DOCUMENT_CODES:
        assert code in sql
    assert "Cantidad > 0" in sql
