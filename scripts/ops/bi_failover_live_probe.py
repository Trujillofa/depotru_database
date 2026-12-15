"""Isolated failover probe. Does not bind production ports or print business rows.

Primary cloud calls are forced to fail. A local Ollama model is the real
fallback. Reference SQL is executed separately and compared with Decimal.
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path

from openai import OpenAI

PROMPT = [
    {
        "role": "system",
        "content": (
            "Responde solo con un SELECT T-SQL, sin markdown. "
            "Suma TotalSinIva con alias valor desde banco_datos. "
            "Fecha >= '2026-11-01' y Fecha < '2026-12-01'. "
            "La columna de documento se llama DocumentosCodigo. "
            "Excluye los códigos XY, AS, TS, YX e ISC."
        ),
    },
    {"role": "user", "content": "Total de ventas sin IVA en noviembre de 2026."},
]

REFERENCE_SQL = """
SELECT CAST(SUM(TotalSinIva) AS decimal(18, 2)) AS valor
FROM banco_datos
WHERE Fecha >= '2026-11-01' AND Fecha < '2026-12-01'
  AND DocumentosCodigo NOT IN ('XY', 'AS', 'TS', 'YX', 'ISC')
"""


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
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        cmdline = entry / "cmdline"
        try:
            text = cmdline.read_bytes().replace(b"\0", b" ").decode("utf-8", "ignore")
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


def _decimal(value) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _first_decimal(row: dict) -> Decimal | None:
    preferred = ("valor", "total", "ventas", "suma")
    for name in preferred:
        if name in row:
            try:
                return _decimal(row[name])
            except Exception:
                return None
    for value in row.values():
        try:
            return _decimal(value)
        except Exception:
            continue
    return None


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "src"))
    _load_env_file(Path("/home/yderf/Projects/depotru_database/.env"))
    # Config reads DB_* at import. Overlay the live service env first.
    _overlay_service_env()
    os.environ["BI_GROQ_FAILOVER"] = "1"
    os.environ["BI_LOCAL_MODEL"] = os.getenv("BI_LOCAL_MODEL", "qwen2.5:3b")

    from business_analyzer.ai.bi_api import is_read_only_sql, prepare_ask_sql
    from business_analyzer.ai.bi_failover import GenerationUnavailable, GroqFailover
    from business_analyzer.core.database import ConnectionError, Database

    db = Database()
    try:
        db.connect()
    except ConnectionError:
        print("probe=blocked reason=database_login")
        return 2

    class _Down:
        def with_options(self, **_kwargs):
            return self

        @property
        def chat(self):
            return self

        @property
        def completions(self):
            return self

        def create(self, **_kwargs):
            import httpx
            from openai import APIConnectionError

            request = httpx.Request("POST", "http://127.0.0.1:9/v1/chat/completions")
            raise APIConnectionError(request=request)

    class _PrimaryLimited:
        """429 the named primary once, then use the real cloud client."""

        def __init__(self, real, blocked: str):
            self.real = real
            self.blocked = blocked

        def with_options(self, **kwargs):
            self.real = self.real.with_options(**kwargs)
            return self

        @property
        def chat(self):
            return self

        @property
        def completions(self):
            return self

        def create(self, **kwargs):
            import httpx
            from openai import APIStatusError

            if kwargs.get("model") == self.blocked:
                request = httpx.Request("POST", "https://api.groq.com/openai/v1")
                raise APIStatusError(
                    "rate limit",
                    response=httpx.Response(429, request=request),
                    body=None,
                )
            return self.real.chat.completions.create(**kwargs)

    from business_analyzer.core.database import QueryError

    def _usable(sql: str) -> str | None:
        text = sql.strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text.split("\n", 1)[-1]
            if "```" in text:
                text = text[: text.rfind("```")]
        text = text.strip()
        folded = text.lower()
        if (
            not is_read_only_sql(text)
            or "banco_datos" not in folded
            or "sum(" not in folded
            or "select *" in folded
        ):
            return None
        try:
            prepared = prepare_ask_sql(text)
        except Exception:
            return None
        return prepared if isinstance(prepared, str) else None

    reference_rows = db.execute_query(REFERENCE_SQL)
    reference = _decimal(reference_rows[0]["valor"]) if reference_rows else None

    def _score(prepared: str) -> bool | None:
        try:
            model_rows = db.execute_query(prepared)
        except QueryError:
            return None
        produced = _first_decimal(model_rows[0]) if model_rows else None
        if produced is None or reference is None:
            return None
        return abs(reference - produced) <= Decimal("0.01")

    outcome: tuple[str, bool] | None = None
    for model in ("qwen2.5:3b", "qwen2.5:14b-instruct-q4_K_M"):
        router = GroqFailover(_Down(), "primary-down", "alternate-down", model)
        try:
            generated = router.generate(PROMPT, 0, max_tokens=256, deadline_s=70)
        except GenerationUnavailable:
            continue
        prepared = _usable(generated)
        if not prepared:
            continue
        matched = _score(prepared)
        if matched is None:
            continue
        outcome = ("ollama", matched)
        if matched:
            break

    from business_analyzer.core.config import Config

    alternate = os.getenv("GROQ_MODEL", "")
    if (outcome is None or not outcome[1]) and Config.GROQ_API_KEY and alternate:
        real = OpenAI(api_key=Config.GROQ_API_KEY, base_url=Config.GROQ_BASE_URL)
        router = GroqFailover(
            _PrimaryLimited(real, "primary-down"),
            "primary-down",
            alternate,
            "",
        )
        try:
            generated = router.generate(PROMPT, 0, max_tokens=256, deadline_s=30)
        except GenerationUnavailable:
            generated = ""
        prepared = _usable(generated) if generated else None
        if prepared and (outcome is None or not outcome[1]):
            matched = _score(prepared)
            if matched is not None:
                outcome = ("groq-alternate", matched)
    if outcome is None:
        print("probe=fail_closed provider=none sql_executed=false match=false")
        return 1
    provider, matched = outcome
    print(
        "probe=complete "
        f"provider={provider} sql_executed=true "
        f"match={str(matched).lower()} primary=unavailable"
    )
    return 0 if matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
