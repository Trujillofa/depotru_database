"""Deterministic SQL generation and Database-backed execution.

Financial SQL comes only from the reviewed deterministic builder. No model
call and no cached SQL can reach execution. AI remains available for report
narratives, summaries and charts.
"""

from __future__ import annotations

import os

from .deterministic_sql import (
    DeterministicRefusal,
    clarification,
    deterministic_refusal,
    deterministic_sql,
)

# Late-bound by business_analyzer.ai.vanna after AIVanna is composed.
AIVanna = None


class SqlRuntimeMixin:
    """generate_sql / run_sql / MSSQL connect for AIVanna."""

    def _is_sqlalchemy_run_sql(self) -> bool:
        func = getattr(self.run_sql, "__func__", self.run_sql)
        return getattr(func, "__qualname__", "").endswith("run_sql_mssql")

    def _is_project_run_sql(self) -> bool:
        """True when run_sql is our Database-backed implementation."""
        func = getattr(self.run_sql, "__func__", self.run_sql)
        module = getattr(func, "__module__", "")
        qualname = getattr(func, "__qualname__", "")
        if "business_analyzer" in module:
            return True
        return qualname.endswith(("AIVanna.run_sql", "EnhancedAIVanna.run_sql"))

    def _bind_project_run_sql(self) -> None:
        """Keep Vanna on the resilient Database-backed run_sql (not SQLAlchemy)."""
        for cls in type(self).__mro__:
            if cls.__name__ == "EnhancedAIVanna" and "run_sql" in cls.__dict__:
                self.run_sql = cls.__dict__["run_sql"].__get__(self, type(self))
                self.run_sql_is_set = True
                return
            if cls is AIVanna and "run_sql" in cls.__dict__:
                self.run_sql = cls.__dict__["run_sql"].__get__(self, type(self))
                self.run_sql_is_set = True
                return
        self.run_sql = AIVanna.run_sql.__get__(self, AIVanna)
        self.run_sql_is_set = True

    def _ensure_project_run_sql(self) -> None:
        """Re-bind if Vanna's SQLAlchemy connect_to_mssql replaced run_sql."""
        if self._is_sqlalchemy_run_sql() or not self._is_project_run_sql():
            self._bind_project_run_sql()

    def connect_to_mssql(self, odbc_conn_str: str = "", **kwargs):
        """Register MSSQL dialect; SQL runs through project Database layer."""
        self.dialect = "T-SQL / Microsoft SQL Server"
        self._bind_project_run_sql()

    def generate_sql(
        self, question: str, allow_llm_to_see_data: bool = True, **kwargs
    ) -> str | None:
        """Return reviewed deterministic SQL or raise a typed refusal.

        The model and the old SQL cache are intentionally unreachable here.
        """
        del allow_llm_to_see_data, kwargs
        self._clear_manager_report_result()
        text = (question or "").strip()
        if text:
            routed = self.route_manager_report_question(text)
            if routed is not None:
                self._set_manager_report_result(routed)
                return None

        sql = deterministic_sql(text)
        if sql:
            return sql

        refusal = deterministic_refusal(text)
        if refusal is not None:
            kind, message = refusal
            raise DeterministicRefusal(kind, message)

        message = clarification(text) or (
            "No puedo responder esa pregunta con los cálculos soportados. "
            "Indique un periodo cerrado, una sucursal o una métrica explícita."
        )
        raise DeterministicRefusal("unsupported", message)

    def run_sql(self, sql: str, **kwargs):
        """Execute SQL via shared Database layer (pooling, timeouts, retry)."""
        import time

        import pandas as pd

        from business_analyzer.core.database import QueryError
        from business_analyzer.core.db_factory import (
            get_database,
            release_thread_connections,
        )

        self._ensure_project_run_sql()

        if not sql:
            return pd.DataFrame()

        sql = self._prepare_sql_for_execution(sql)

        def _with_customer_space_normalization(query: str) -> str:
            normalized = query.replace(
                "TercerosNombres LIKE",
                "REPLACE(REPLACE(TercerosNombres, '  ', ' '), '  ', ' ') LIKE",
            )
            normalized = normalized.replace(
                "tercerosnombres like",
                "REPLACE(REPLACE(tercerosnombres, '  ', ' '), '  ', ' ') like",
            )
            return normalized

        from business_analyzer.core.database import is_transient_db_error

        def _is_transient_connection_error(error: Exception) -> bool:
            if is_transient_db_error(error):
                return True
            if isinstance(error, QueryError) and error.__cause__ is not None:
                return is_transient_db_error(error.__cause__)
            return False

        def _execute_via_database(query: str) -> pd.DataFrame:
            db = get_database(reuse=True)
            if not db.is_connected():
                db.connect()
            rows = db.execute_query(query)
            if not isinstance(rows, list):
                return pd.DataFrame()
            return pd.DataFrame(rows) if rows else pd.DataFrame()

        max_attempts = int(os.getenv("DB_QUERY_RETRIES", "2")) + 1
        last_error: Exception | None = None

        for attempt in range(max_attempts):
            try:
                df = _execute_via_database(sql)
                if (
                    df.empty
                    and "tercerosnombres" in sql.lower()
                    and " like " in sql.lower()
                ):
                    normalized_sql = _with_customer_space_normalization(sql)
                    if normalized_sql != sql:
                        normalized_df = _execute_via_database(normalized_sql)
                        if not normalized_df.empty:
                            return normalized_df
                return df
            except Exception as e:
                last_error = e
                if _is_transient_connection_error(e) and attempt < max_attempts - 1:
                    print(
                        f"⚠️ Conexión DB inestable (intento {attempt + 1}/{max_attempts}); "
                        "reintentando…"
                    )
                    release_thread_connections()
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break

        if last_error is not None:
            print(f"❌ Database error executing SQL: {last_error}")
            raise last_error
        return pd.DataFrame()

    def connect_to_mssql_odbc(self):
        """Connect & verify via project Database layer (pooling, timeouts, retry)."""
        self.connect_to_mssql()
        self._bind_project_run_sql()
        df = self.run_sql("SELECT 1 AS ping;")
        if df is not None and not df.empty:
            print("✓ MSSQL connected & ping successful!")
        else:
            raise ValueError("Ping returned empty—check DB access")
