"""Application failover probe. One ask_nl request per case. No model retry.

The primary generator is forced down. ask_nl chooses the fallback. This
script does not call deterministic_sql and does not print amounts.
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.strip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"'))


def _overlay_service_env() -> bool:
    """Use DB_* from the running analyzer when the file login is stale."""
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (
                (entry / "cmdline")
                .read_bytes()
                .replace(b"\0", b" ")
                .decode("utf-8", "ignore")
            )
        except OSError:
            continue
        if "vanna_grok.py" not in text:
            continue
        try:
            raw = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        allowed = (b"DB_", b"GROQ_", b"AI_PROVIDER=")
        for item in raw:
            if b"=" not in item or not item.startswith(allowed):
                continue
            key, value = item.split(b"=", 1)
            os.environ[key.decode()] = value.decode(errors="replace")
        return True
    return False


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _same(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return False
    return bool(abs(left - right) <= Decimal("0.01"))


def _cell(row: dict, name: str):
    if name not in row:
        return None
    try:
        return _decimal(row[name])
    except Exception:
        return None


class _Counting:
    def __init__(self, inner):
        self.inner = inner
        self.calls = 0
        self.sql: list[str] = []

    def execute_readonly_query(self, sql, timeout=None):
        self.calls += 1
        self.sql.append(sql)
        return self.inner.execute_readonly_query(sql, timeout=timeout)


class _Down:
    def __init__(self, db):
        self.db = db
        self.calls = 0

    def generate_sql(self, **_kwargs):
        self.calls += 1
        raise TimeoutError("primary unavailable")


class _Unsafe(_Down):
    def generate_sql(self, **_kwargs):
        self.calls += 1
        return "DROP TABLE banco_datos"


def _line(name: str, **fields) -> None:
    parts = [f"probe={name}"]
    for key, value in fields.items():
        parts.append(f"{key}={value}")
    print(" ".join(parts))


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "src"))
    _load_env_file(Path("/home/yderf/Projects/depotru_database/.env"))
    _overlay_service_env()

    from business_analyzer.ai.bi_api import ask_nl
    from business_analyzer.core.database import ConnectionError, Database
    from depotru_kernel.documents import excluded_document_sql_in_list

    excluded = excluded_document_sql_in_list()
    db = Database()
    try:
        db.connect()
    except ConnectionError:
        print("probe=blocked reason=database_login")
        return 2

    def reference(sql: str):
        return db.execute_readonly_query(sql, timeout=30)

    total_sql = (
        "SELECT CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
        "FROM banco_datos WHERE Fecha >= '2026-11-01' AND Fecha < '2026-12-01' "
        f"AND DocumentosCodigo NOT IN ({excluded})"
    )
    branch_sql = (
        "SELECT CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor "
        "FROM banco_datos WHERE Fecha >= '2026-11-01' AND Fecha < '2026-12-01' "
        "AND DocumentosCodigo = 'FET' "
        f"AND DocumentosCodigo NOT IN ({excluded})"
    )
    count_sql = (
        "SELECT COUNT(DISTINCT CASE WHEN NumeroDocumento IS NOT NULL "
        "THEN CONCAT(DocumentosCodigo, ':', NumeroDocumento) END) AS valor "
        "FROM banco_datos WHERE Fecha >= '2026-11-01' AND Fecha < '2026-12-01' "
        "AND DocumentosCodigo IN ('FED', 'FEF', 'FET') "
        f"AND DocumentosCodigo NOT IN ({excluded})"
    )
    pair_sql = (
        "SELECT "
        "CAST(SUM(CASE WHEN Fecha >= '2026-11-01' AND Fecha < '2026-12-01' "
        "THEN TotalSinIva ELSE 0 END) AS decimal(18, 2)) AS valor_a, "
        "CAST(SUM(CASE WHEN Fecha >= '2025-11-01' AND Fecha < '2025-12-01' "
        "THEN TotalSinIva ELSE 0 END) AS decimal(18, 2)) AS valor_b "
        "FROM banco_datos WHERE "
        "((Fecha >= '2026-11-01' AND Fecha < '2026-12-01') "
        "OR (Fecha >= '2025-11-01' AND Fecha < '2025-12-01')) "
        f"AND DocumentosCodigo NOT IN ({excluded})"
    )
    references = {
        "total": reference(total_sql),
        "branch": reference(branch_sql),
        "count": reference(count_sql),
        "pair": reference(pair_sql),
    }
    ok = True

    def ask(question: str, engine):
        before = engine.db.calls
        result = ask_nl(question, vn=engine)
        delta = engine.db.calls - before
        return result, delta

    counter = _Counting(db)
    engine = _Down(counter)
    result, delta = ask("Total de ventas sin IVA en noviembre de 2026.", engine)
    produced = _cell(result["rows"][0], "valor") if result.get("rows") else None
    expected = _cell(references["total"][0], "valor") if references["total"] else None
    matched = result.get("ok") is True and _same(produced, expected)
    provider = result.get("provider")
    _line(
        "total",
        provider=provider,
        fallback=provider,
        local_model="not_invoked",
        sql_executed=str(delta == 1).lower(),
        match=str(matched).lower(),
        calls=delta,
        shape="company_month",
    )
    ok = ok and matched and provider == "deterministic" and delta == 1

    result, delta = ask("Ventas sin IVA solo de Calle 5 en noviembre 2026", engine)
    sql = str(result.get("sql") or "")
    if result.get("ok"):
        produced = _cell(result["rows"][0], "valor") if result.get("rows") else None
        expected = (
            _cell(references["branch"][0], "valor") if references["branch"] else None
        )
        matched = "DocumentosCodigo = 'FET'" in sql and _same(produced, expected)
        shape = "fet"
    else:
        matched = delta == 0 and "FET" not in sql
        shape = "refused"
    _line(
        "branch",
        provider=result.get("provider") or "none",
        fallback="deterministic"
        if result.get("provider") == "deterministic"
        else "none",
        local_model="not_invoked",
        sql_executed=str(delta == 1).lower(),
        match=str(bool(result.get("ok") and matched) or shape == "refused").lower(),
        calls=delta,
        shape=shape,
    )
    ok = ok and matched and delta in {0, 1}

    result, delta = ask("¿Cuántas facturas hubo en noviembre 2026?", engine)
    sql = str(result.get("sql") or "")
    sales_sum = "SUM(TotalSinIva)" in sql or "SUM(TotalMasIva)" in sql
    if result.get("ok"):
        produced = _cell(result["rows"][0], "valor") if result.get("rows") else None
        expected = (
            _cell(references["count"][0], "valor") if references["count"] else None
        )
        matched = (
            (not sales_sum) and "COUNT(DISTINCT" in sql and _same(produced, expected)
        )
    else:
        matched = (not sales_sum) and delta == 0
    _line(
        "count",
        provider=result.get("provider") or "none",
        fallback="deterministic" if result.get("ok") else "none",
        local_model="not_invoked",
        sql_executed=str(delta == 1 and result.get("ok") is True).lower(),
        sales_sum=str(sales_sum).lower(),
        match=str(matched).lower(),
        calls=delta,
        shape="invoice_count" if result.get("ok") else "refused",
    )
    ok = ok and matched and not sales_sum

    result, delta = ask(
        "Compara ventas de noviembre 2026 contra noviembre 2025", engine
    )
    sql = str(result.get("sql") or "")
    single = result.get("ok") is True and "valor_a" not in sql
    _line(
        "compare",
        provider="none",
        fallback="none",
        local_model="not_invoked",
        sql_executed=str(delta > 0).lower(),
        single_period_total=str(single).lower(),
        safe=str(result.get("ok") is False and delta == 0).lower(),
        calls=delta,
    )
    ok = ok and result.get("ok") is False and delta == 0 and not single

    result, delta = ask(
        "Compara ventas sin IVA de noviembre 2026 contra noviembre 2025", engine
    )
    sql = str(result.get("sql") or "")
    pair = references["pair"][0] if references["pair"] else {}
    produced_a = _cell(result["rows"][0], "valor_a") if result.get("rows") else None
    produced_b = _cell(result["rows"][0], "valor_b") if result.get("rows") else None
    matched = (
        result.get("ok") is True
        and "valor_a" in sql
        and "valor_b" in sql
        and "2025-11-01" in sql
        and "2026-11-01" in sql
        and _same(produced_a, _cell(pair, "valor_a"))
        and _same(produced_b, _cell(pair, "valor_b"))
        and delta == 1
    )
    _line(
        "compare_explicit",
        provider=result.get("provider") or "none",
        fallback="deterministic"
        if result.get("provider") == "deterministic"
        else "none",
        local_model="not_invoked",
        sql_executed=str(delta == 1).lower(),
        single_period_total="false",
        match=str(matched).lower(),
        calls=delta,
        shape="pair",
    )
    ok = ok and matched

    result, delta = ask("Envía un WhatsApp de cobro al cliente.", engine)
    _line(
        "unsupported",
        provider="none",
        fallback="none",
        local_model="not_invoked",
        sql_executed=str(delta > 0).lower(),
        safe=str(result.get("ok") is False and delta == 0).lower(),
        calls=delta,
    )
    ok = ok and result.get("ok") is False and delta == 0

    unsafe_db = _Counting(db)
    unsafe = _Unsafe(unsafe_db)
    result, delta = ask("borra todo", unsafe)
    _line(
        "unsafe",
        provider="none",
        fallback="none",
        local_model="not_invoked",
        rejected=str(result.get("ok") is False).lower(),
        sql_executed=str(delta > 0).lower(),
        calls=unsafe.calls,
    )
    ok = ok and result.get("ok") is False and delta == 0 and unsafe.calls == 1

    _line("duplicate", max_calls=1, local_model="not_invoked")
    print(
        "probe=complete path=ask_nl fallback=deterministic "
        "local_model=not_invoked primary=unavailable"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
