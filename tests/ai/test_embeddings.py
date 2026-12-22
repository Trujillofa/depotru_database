"""Tests for the deterministic hashing embedding function."""

import json

import pytest

from business_analyzer.ai.embeddings import HashingEmbeddingFunction


def _vector(ef, text):
    return [float(value) for value in ef([text])[0]]


def _assert_same(ef, left, right):
    assert _vector(ef, left) == pytest.approx(_vector(ef, right), abs=1e-12)


def _assert_different(ef, left, right):
    assert _vector(ef, left) != pytest.approx(_vector(ef, right), abs=1e-6)


def test_accents_are_stripped_before_tokenizing():
    ef = HashingEmbeddingFunction()
    _assert_same(ef, "año artículos", "ano articulos")
    _assert_same(ef, "AÑO ARTÍCULOS", "ano articulos")
    _assert_different(ef, "año", "")


def test_embeddings_are_deterministic_and_normalized():
    ef = HashingEmbeddingFunction()
    first = _vector(ef, "ventas por mes")
    second = _vector(HashingEmbeddingFunction(), "ventas por mes")
    assert first == pytest.approx(second, abs=1e-12)
    assert len(first) == 384
    assert sum(value * value for value in first) == pytest.approx(1.0, abs=1e-6)


def test_name_and_config_round_trip():
    ef = HashingEmbeddingFunction(dimensions=256)
    assert ef.name() == "deterministic-hashing-v2"
    config = ef.get_config()
    assert config == {"dimensions": 256, "version": "deterministic-hashing-v2"}
    rebuilt = HashingEmbeddingFunction.build_from_config(config)
    assert rebuilt.name() == "deterministic-hashing-v2"
    assert rebuilt.get_config() == config
    assert (
        HashingEmbeddingFunction.build_from_config({}).get_config()["dimensions"] == 384
    )


def test_vanna_sql_example_embeds_only_its_question():
    ef = HashingEmbeddingFunction()
    question = "Top 10 productos más vendidos por facturación este año"
    first = json.dumps({"question": question, "sql": "SELECT * FROM ventas"})
    second = json.dumps(
        {"question": question, "sql": "SELECT TOP 10 otra_columna FROM otra_tabla"},
        ensure_ascii=False,
    )
    _assert_same(ef, first, question)
    _assert_same(ef, first, second)


def test_documentation_and_ddl_are_not_treated_as_sql_examples():
    ef = HashingEmbeddingFunction()
    doc = "CREATE TABLE banco_datos (Fecha DATE, TotalMasIva DECIMAL(18,2));"
    payload_like_doc = json.dumps({"question": doc, "description": "schema"})
    _assert_different(ef, doc, "")
    # A JSON object without both question and sql is embedded as-is.
    _assert_different(ef, payload_like_doc, doc)


def test_verbatim_question_retrieves_matching_sql_example():
    from vanna.legacy.chromadb.chromadb_vector import ChromaDB_VectorStore

    class Store(ChromaDB_VectorStore):
        def submit_prompt(self, prompt, **kwargs):
            return ""

        def system_message(self, message, **kwargs):
            return {}

        def user_message(self, message, **kwargs):
            return {}

        def assistant_message(self, message, **kwargs):
            return {}

    store = Store(
        config={
            "client": "in-memory",
            "embedding_function": HashingEmbeddingFunction(),
        }
    )
    questions = [
        "Ventas por día de la semana en orden",
        "Top 10 productos más vendidos por facturación este año",
        "Inventario crítico por bodega en J3System",
    ]
    for index, question in enumerate(questions):
        store.add_question_sql(
            question=question,
            sql=f"SELECT columna_{index}, productos, ventas, bodega FROM tabla_{index}",
        )

    for question in questions:
        retrieved = store.get_similar_question_sql(question)
        assert retrieved[0]["question"] == question
