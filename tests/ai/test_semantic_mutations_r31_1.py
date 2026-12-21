"""R31.1 vocabulary-driven semantic mutations over every supported question."""

from __future__ import annotations

from business_analyzer.ai.capability import definitional_answer
from business_analyzer.ai.deterministic_sql import (
    build_query_plan,
    render_plan,
    route_deterministic,
)
from business_analyzer.bi_acceptance.catalog import questions

# Independent vocabulary plus terms from the parser's own business domains.
MUTATIONS = (
    (" por marca", "grouping", "brand"),
    (" por categoría", "grouping", "category"),
    (" por día", "grouping", "day"),
    (" por proveedor", "grouping", "supplier"),
    (" por bodega", "refusal", None),
    (" por semana", "refusal", None),
    (" por subcategoría", "refusal", None),
    (" sin IVA", "tax", "sin_iva"),
    (" con IVA", "tax", "con_iva"),
    (" en noviembre de 2024", "period", "2024-11"),
    (" contra noviembre de 2024", "comparison", "period"),
    (" de FEF", "branch", "FEF"),
    (" de la sede norte", "refusal", None),
    (" con descuento", "refusal", None),
    (" porcentaje", "refusal", None),
)


def _supported_questions():
    supported = []
    for item in questions():
        question = item["question"]
        if item["comparison"] in {"unsupported", "ambiguous", "unavailable"}:
            continue
        if definitional_answer(question):
            continue
        plan = build_query_plan(question)
        if plan is None:
            continue
        if render_plan(plan) is None:
            raise AssertionError(f"supported question unrenderable: {item['id']}")
        supported.append(question)
    return supported


def test_supported_catalog_questions_remain_renderable():
    supported = _supported_questions()
    assert len(supported) >= 440
    for question in supported:
        base = build_query_plan(question)
        assert base is not None
        assert render_plan(base) is not None


def test_every_added_vocabulary_word_is_consumed_or_refused():
    supported = _supported_questions()
    failures: list[str] = []
    for question in supported:
        base_plan = build_query_plan(question)
        assert base_plan is not None
        for suffix, kind, expected in MUTATIONS:
            mutated = question + suffix
            route = route_deterministic(mutated)
            if route.kind == "refusal":
                if route.sql is not None:
                    failures.append(f"{mutated}: refusal carried SQL")
                continue
            if route.kind != "sql" or not route.sql:
                failures.append(f"{mutated}: unrecognized instead of sql/refusal")
                continue
            plan = build_query_plan(mutated)
            if plan is None:
                failures.append(f"{mutated}: sql without plan")
                continue
            sql = route.sql
            if kind == "grouping":
                if plan.grouping != expected:
                    failures.append(
                        f"{mutated}: requested grouping {expected} lost; "
                        f"got {plan.grouping}"
                    )
                if "GROUP BY" not in sql.upper():
                    failures.append(f"{mutated}: grouping SQL missing")
            elif kind == "refusal":
                consumed_terms = " ".join(
                    f"{f.kind} {f.value}" for f in plan.filters if f.kind != "sql"
                ).lower()
                added = [
                    token
                    for token in suffix.strip().split()
                    if token not in {"de", "la", "el", "con", "por", "en", "del"}
                ]
                if not all(token.lower() in consumed_terms for token in added):
                    failures.append(f"{mutated}: unsupported qualifier accepted")
            elif kind == "tax":
                if plan.tax_mode != expected:
                    failures.append(
                        f"{mutated}: requested tax {expected} lost; got {plan.tax_mode}"
                    )
            elif kind == "period":
                if not any(p.start.startswith("2024-11") for p in plan.periods):
                    failures.append(f"{mutated}: requested period lost")
            elif kind == "comparison":
                if plan.comparison != "period":
                    failures.append(f"{mutated}: requested comparison lost")
                if "valor_a" not in sql or "valor_b" not in sql:
                    failures.append(f"{mutated}: cross-period values missing")
                if plan.metric != base_plan.metric:
                    failures.append(f"{mutated}: metric changed from base")
                if (
                    base_plan.grouping is not None
                    and plan.grouping != base_plan.grouping
                ):
                    failures.append(
                        f"{mutated}: base grouping lost in comparison; "
                        f"{base_plan.grouping} -> {plan.grouping}"
                    )
                if plan.grouping is not None and "GROUP BY" not in sql.upper():
                    failures.append(f"{mutated}: grouped comparison lost GROUP BY")
                if base_plan.grouping == "brand" and "GROUP BY marca" not in sql:
                    failures.append(f"{mutated}: brand comparison lost GROUP BY marca")
            elif kind == "branch":
                branch_present = any(
                    f.kind in {"branch", "branch_in"} and expected in f.value
                    for f in plan.filters
                ) or (
                    plan.branch_comparison is not None
                    and expected in plan.branch_comparison
                )
                if not branch_present or expected not in sql:
                    failures.append(f"{mutated}: requested branch {expected} lost")
    assert not failures, "\n".join(failures[:25])
