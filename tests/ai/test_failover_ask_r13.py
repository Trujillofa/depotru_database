"""Application failover goes through ask_nl. The test does not pick the SQL."""

from business_analyzer.ai.bi_api import ask_nl


class _DB:
    def __init__(self):
        self.sql = []

    def execute_readonly_query(self, sql, timeout=None):
        self.sql.append(sql)
        return [{"valor": 1, "valor_a": 1, "valor_b": 2}]


class _Down:
    def __init__(self):
        self.db = _DB()
        self.calls = 0

    def generate_sql(self, **_kwargs):
        self.calls += 1
        raise TimeoutError("primary unavailable")


class _Unsafe(_Down):
    def generate_sql(self, **_kwargs):
        self.calls += 1
        return "DROP TABLE banco_datos; SELECT 1"


def _result(question, engine=None):
    chosen = engine or _Down()
    return chosen, ask_nl(question, vn=chosen)


def test_supported_total_uses_the_runtime_fallback_once():
    engine, result = _result("Total de ventas sin IVA en noviembre de 2026.")
    assert engine.calls == 1
    assert len(engine.db.sql) == 1
    assert result["ok"] is True
    assert result["provider"] == "deterministic"
    assert "SUM(TotalSinIva)" in result["sql"]
    for code in ("XY", "AS", "TS", "YX", "ISC"):
        assert code in result["sql"]


def test_branch_question_is_filtered_or_refused():
    engine, result = _result("Ventas sin IVA solo de Calle 5 en noviembre 2026")
    assert engine.calls == 1
    if result["ok"]:
        assert "DocumentosCodigo = 'FET'" in result["sql"]
        assert len(engine.db.sql) == 1
    else:
        assert engine.db.sql == []


def test_invoice_count_never_returns_a_sales_amount_sql():
    engine, result = _result("¿Cuántas facturas hubo en noviembre 2026?")
    assert "SUM(TotalSinIva)" not in str(result.get("sql"))
    if result["ok"]:
        assert "COUNT(DISTINCT" in result["sql"]
        assert len(engine.db.sql) == 1
    else:
        assert engine.db.sql == []


def test_comparison_never_returns_a_single_period_total():
    engine, result = _result("Compara ventas de noviembre 2026 contra noviembre 2025")
    assert result["ok"] is False
    assert engine.db.sql == []
    explicit, compared = _result(
        "Compara ventas sin IVA de noviembre 2026 contra noviembre 2025"
    )
    assert compared["ok"] is True
    assert "valor_a" in compared["sql"] and "valor_b" in compared["sql"]
    assert "2025-11-01" in compared["sql"]
    assert "2026-11-01" in compared["sql"]
    assert len(explicit.db.sql) == 1


def test_unsupported_request_is_safe():
    engine, result = _result("Envía un WhatsApp de cobro al cliente.")
    assert result["ok"] is False
    assert engine.db.sql == []


def test_unsafe_generated_sql_is_rejected_once():
    engine = _Unsafe()
    result = ask_nl("borra todo", vn=engine)
    assert engine.calls == 1
    assert engine.db.sql == []
    assert result["ok"] is False


def test_a_successful_fallback_executes_sql_once():
    engine, result = _result("Total de ventas sin IVA en noviembre de 2026.")
    assert result["ok"] is True
    assert len(engine.db.sql) == 1
