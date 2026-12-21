"""Small routing/safety helpers retained for reports and J3System.

Financial NL→SQL lives in ``deterministic_sql``; loose model-SQL templates
and classifier predicates are intentionally removed.
"""

from __future__ import annotations

import re
from typing import Optional

from business_analyzer.core.j3system_sales_warehouse import (
    is_j3system_warehouse_question,
)

# Late-bound by business_analyzer.ai.vanna after AIVanna is composed.
AIVanna = None


class SqlRoutingMixin:
    """Branch/report helpers and document-exclusion safety before execution."""

    @staticmethod
    def _branch_document_code(question: str) -> str | None:
        lower = (question or "").lower()
        if "sika center" in lower:
            return "FEF"
        if "calle 5" in lower or "distribuciones" in lower:
            return "FET"
        if re.search(r"\b(?:sede|tienda|sucursal)\s+almac[eé]n\b", lower):
            return "FED"
        if re.search(r"\balmac[eé]n\s+(?:principal|depotru|trujillo)\b", lower):
            return "FED"
        return None

    @staticmethod
    def _is_j3system_warehouse_question(question: str) -> bool:
        return is_j3system_warehouse_question(question)

    @staticmethod
    def _month_number_from_question(question: str) -> int:
        lower = (question or "").lower()
        numeric = re.search(r"month\s*\(\s*fecha\s*\)\s*=\s*(1[0-2]|[1-9])", lower)
        if numeric:
            return int(numeric.group(1))
        month_names = {
            "enero": 1,
            "febrero": 2,
            "marzo": 3,
            "abril": 4,
            "mayo": 5,
            "junio": 6,
            "julio": 7,
            "agosto": 8,
            "septiembre": 9,
            "setiembre": 9,
            "octubre": 10,
            "noviembre": 11,
            "diciembre": 12,
        }
        for name, number in month_names.items():
            if name in lower:
                return number
        return 0

    @staticmethod
    def _document_type_description_sql() -> str:
        return """
        CASE
            WHEN DocumentosCodigo = 'FED' THEN 'Factura Almacén'
            WHEN DocumentosCodigo = 'FEF' THEN 'Factura Florencia (Sika Center)'
            WHEN DocumentosCodigo = 'FET' THEN 'Factura Calle 5'
            WHEN DocumentosCodigo = 'DVD' THEN 'Devolución DVD'
            WHEN DocumentosCodigo = 'DVE' THEN 'Devolución DVE'
            WHEN DocumentosCodigo = 'DVF' THEN 'Devolución DVF'
            ELSE DocumentosCodigo
        END""".strip()

    @staticmethod
    def _document_type_sales_sql_template(question: str = "") -> str:
        """Legacy training example for grouped document-type sales."""
        year_filter = ""
        year_match = re.search(r"\b(20\d{2})\b", question or "")
        if year_match:
            year_filter = f" AND YEAR(Fecha) = {year_match.group(1)}"
        month = SqlRoutingMixin._month_number_from_question(question)
        month_filter = f" AND MONTH(Fecha) = {month}" if month else ""
        description = SqlRoutingMixin._document_type_description_sql()
        return f"""
SELECT
    DocumentosCodigo AS Tipo_Documento,
    {description} AS Descripcion,
    COUNT(*) AS Numero_Documentos,
    SUM(ImporteFactura) AS Ventas_Total,
    SUM(GananciaFactura) AS Ganancia_Total,
    AVG(CAST(ImporteFactura AS DECIMAL(28, 4))) AS Promedio_Por_Documento
FROM (
    SELECT DocumentosCodigo, NumeroDocumento,
        SUM(TotalMasIva) AS ImporteFactura,
        SUM(TotalSinIva - ValorCosto) AS GananciaFactura
    FROM banco_datos
    WHERE DocumentosCodigo IN ('FED', 'FEF', 'FET'){year_filter}{month_filter}
    GROUP BY DocumentosCodigo, NumeroDocumento
) AS Facturas
GROUP BY DocumentosCodigo
ORDER BY Ventas_Total DESC
        """.strip()

    @staticmethod
    def _extract_top_n(question: str, default: int = 10) -> int:
        lower = (question or "").lower()
        for pattern in (
            r"top\s*(\d+)",
            r"(\d+)\s+clientes?",
            r"(\d+)\s+vendedores?",
            r"(\d+)\s+productos?",
        ):
            match = re.search(pattern, lower)
            if match:
                return max(1, min(int(match.group(1)), 100))
        return default

    @staticmethod
    def _is_bare_top_n_followup(question: str) -> bool:
        return bool(re.fullmatch(r"top\s*\d+\s*", (question or "").lower().strip()))

    @staticmethod
    def resolve_question_with_context(
        question: Optional[str], prior: Optional[str] = None
    ) -> str:
        """Expand chat follow-ups like ``top 100`` using the prior question."""
        q = (question or "").strip()
        if not q or not AIVanna._is_bare_top_n_followup(q):
            return q
        prior_q = (prior or "").strip()
        n = AIVanna._extract_top_n(q)
        if prior_q and prior_q.lower() != q.lower():
            return f"{prior_q} top {n}"
        return f"top {n} productos más vendidos por facturación"

    @staticmethod
    def _ensure_document_exclusion(sql: str) -> str:
        """Guarantee canonical exclusions via verified source wraps."""
        if not sql:
            return sql
        from business_analyzer.ai.bi_api import (
            DocumentExclusionError,
            apply_canonical_document_exclusion,
            sql_requires_document_exclusion,
            verify_canonical_document_exclusions,
        )

        if not sql_requires_document_exclusion(sql):
            return sql
        repaired = apply_canonical_document_exclusion(sql)
        if not verify_canonical_document_exclusions(repaired):
            raise DocumentExclusionError(
                "La consulta toca banco_datos sin exclusiones canónicas " "verificadas."
            )
        return repaired

    @staticmethod
    def _prepare_sql_for_execution(sql: str) -> str:
        """Only canonical document-exclusion verification is needed now."""
        return AIVanna._ensure_document_exclusion(sql)
