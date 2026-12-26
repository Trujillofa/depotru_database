"""Tests for the deterministic hashing embedding function and store metadata."""

import json

import pytest

from business_analyzer.ai.embeddings import (
    EMBEDDING_DIMENSIONS_KEY,
    EMBEDDING_VERSION_KEY,
    HashingEmbeddingFunction,
    collection_metadata,
    validate_chroma_store,
)

VERSION = "deterministic-hashing-v6"


def _vector(ef, text):
    return [float(value) for value in ef([text])[0]]


def _assert_same(ef, left, right):
    assert _vector(ef, left) == pytest.approx(_vector(ef, right), abs=1e-12)


def _assert_different(ef, left, right):
    assert _vector(ef, left) != pytest.approx(_vector(ef, right), abs=1e-6)


def _assert_unit_vector(vector, dimensions=384):
    assert len(vector) == dimensions
    assert sum(value * value for value in vector) == pytest.approx(1.0, abs=1e-6)


class _Store:
    """Minimal Vanna Chroma store for tests (no LLM provider needed)."""

    @staticmethod
    def _build_store(path=None, include_metadata=True):
        from chromadb.api.client import SharedSystemClient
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

        config = {"embedding_function": HashingEmbeddingFunction()}
        if path is None:
            SharedSystemClient.clear_system_cache()
            config["client"] = "in-memory"
        else:
            config["path"] = str(path)
        if include_metadata:
            config["collection_metadata"] = collection_metadata()
        return Store(config=config)


def test_accents_are_stripped_before_tokenizing():
    ef = HashingEmbeddingFunction()
    _assert_same(ef, "año artículos", "ano articulos")
    _assert_same(ef, "AÑO ARTÍCULOS", "ano articulos")
    _assert_different(ef, "año", "")


def test_empty_and_non_latin_unicode_are_safe():
    ef = HashingEmbeddingFunction()
    empty = _vector(ef, "")
    _assert_unit_vector(empty)
    for text in ("   ", "\u0301", "📈", "∑∫"):
        vector = _vector(ef, text)
        _assert_unit_vector(vector)
        assert vector == pytest.approx(empty, abs=1e-12)
    unicode_text = "📈 Ventas — año / artículos ✓"
    _assert_unit_vector(_vector(ef, unicode_text))
    _assert_same(ef, unicode_text, "ventas ano articulos")
    _assert_different(ef, "año", "")


def test_embeddings_are_deterministic_and_normalized():
    ef = HashingEmbeddingFunction()
    first = _vector(ef, "ventas por mes")
    second = _vector(HashingEmbeddingFunction(), "ventas por mes")
    assert first == pytest.approx(second, abs=1e-12)
    _assert_unit_vector(first)


def test_non_string_inputs_do_not_raise():
    vectors = HashingEmbeddingFunction()([None, 123, {"question": "ventas"}, ""])
    assert len(vectors) == 4
    for vector in vectors:
        _assert_unit_vector([float(value) for value in vector])


def test_name_and_config_round_trip():
    ef = HashingEmbeddingFunction(dimensions=256)
    assert ef.name() == VERSION
    config = ef.get_config()
    assert config == {"dimensions": 256, "version": VERSION}
    rebuilt = HashingEmbeddingFunction.build_from_config(config)
    assert rebuilt.name() == VERSION
    assert rebuilt.get_config() == config
    assert (
        HashingEmbeddingFunction.build_from_config({}).get_config()["dimensions"] == 384
    )


@pytest.mark.parametrize(
    "version",
    [
        "deterministic-hashing-v2",
        "deterministic-hashing-v3",
        "deterministic-hashing-v4",
        "deterministic-hashing-v5",
    ],
)
def test_build_from_config_rejects_other_embedding_versions(version):
    with pytest.raises(ValueError, match="Unsupported embedding version"):
        HashingEmbeddingFunction.build_from_config(
            {"dimensions": 384, "version": version}
        )


def test_chroma_serializes_known_embedding_function_config():
    from chromadb.api.collection_configuration import collection_configuration_to_json

    serialized = collection_configuration_to_json(
        {"embedding_function": HashingEmbeddingFunction()}
    )
    assert serialized["embedding_function"] == {
        "type": "known",
        "name": VERSION,
        "config": {"dimensions": 384, "version": VERSION},
    }
    rebuilt = HashingEmbeddingFunction.build_from_config(
        serialized["embedding_function"]["config"]
    )
    assert rebuilt.get_config() == serialized["embedding_function"]["config"]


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


def test_malformed_json_and_non_string_values_fall_back_safely():
    ef = HashingEmbeddingFunction()
    malformed = "{not valid json"
    non_string_question = '{"question": 123, "sql": "SELECT 1"}'
    non_string_sql = '{"question": "ventas", "sql": null}'
    mixed = '{"question": ["ventas"], "sql": 42}'
    json_list = '["question", "sql"]'

    expected_vectors = {
        malformed: _vector(ef, malformed),
        non_string_question: _vector(ef, non_string_question),
        non_string_sql: _vector(ef, non_string_sql),
        mixed: _vector(ef, mixed),
        json_list: _vector(ef, json_list),
    }
    for text, expected in expected_vectors.items():
        vector = _vector(ef, text)
        _assert_unit_vector(vector)
        assert vector == pytest.approx(expected, abs=1e-12)

    # Malformed JSON is indexed as plain text, not dropped as empty.
    _assert_different(ef, malformed, "")
    # Non-string question/sql values fall back to the raw document text.
    _assert_same(ef, non_string_question, "question 123 sql select 1")
    _assert_same(ef, non_string_sql, "question ventas sql null")
    # Valid SQL examples still extract only the question.
    _assert_same(
        ef,
        '{"question": "ventas por mes", "sql": "SELECT * FROM ventas"}',
        "ventas por mes",
    )


def test_verbatim_question_retrieves_matching_sql_example():
    store = _Store._build_store()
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


def test_ddl_and_documentation_remain_searchable():
    store = _Store._build_store()
    ddl = (
        "CREATE TABLE banco_datos (Fecha DATE, TotalMasIva DECIMAL(18,2), "
        "ArticulosNombre NVARCHAR(200));"
    )
    documentation = (
        "Reglas de negocio: las ventas a crédito usan DiasCredito y TotalMasIva."
    )
    store.add_ddl(ddl)
    store.add_documentation(documentation)

    related_ddl = store.get_related_ddl("columnas de banco_datos fecha totalmasiva")
    related_docs = store.get_related_documentation("reglas ventas credito diascredito")
    assert related_ddl and "banco_datos" in related_ddl[0]
    assert related_docs and "DiasCredito" in related_docs[0]


def test_collection_metadata_persists_across_reopen(tmp_path):
    from chromadb.api.client import SharedSystemClient

    store = _Store._build_store(tmp_path)
    store.add_question_sql("Ventas por mes", "SELECT 1")
    store.add_ddl("CREATE TABLE ventas (fecha DATE, total DECIMAL)")
    store.add_documentation("Reglas de negocio: ventas netas")
    validate_chroma_store(store, expected_version=VERSION, expected_dimensions=384)
    assert collection_metadata() == {
        EMBEDDING_VERSION_KEY: "deterministic-hashing-v6",
        EMBEDDING_DIMENSIONS_KEY: 384,
    }
    for collection in (
        store.documentation_collection,
        store.ddl_collection,
        store.sql_collection,
    ):
        assert collection.metadata == collection_metadata()

    SharedSystemClient.clear_system_cache()
    reopened = _Store._build_store(tmp_path)
    validate_chroma_store(reopened, expected_version=VERSION, expected_dimensions=384)
    for collection in (
        reopened.documentation_collection,
        reopened.ddl_collection,
        reopened.sql_collection,
    ):
        assert collection.metadata == collection_metadata()
    assert reopened.sql_collection.count() == 1
    assert reopened.ddl_collection.count() == 1
    assert reopened.documentation_collection.count() == 1
    retrieved = reopened.get_similar_question_sql("Ventas por mes")
    assert retrieved[0]["question"] == "Ventas por mes"


def test_incompatible_embedding_metadata_is_rejected():
    store = _Store._build_store()
    store.add_question_sql("Ventas por mes", "SELECT 1")

    store.sql_collection.modify(
        metadata={
            EMBEDDING_VERSION_KEY: "deterministic-hashing-v2",
            EMBEDDING_DIMENSIONS_KEY: 384,
        }
    )
    with pytest.raises(ValueError, match="incompatible embeddings") as exc_info:
        validate_chroma_store(store, expected_version=VERSION, expected_dimensions=384)
    message = str(exc_info.value)
    assert "sql" in message
    assert "deterministic-hashing-v2" in message

    store.sql_collection.modify(
        metadata={
            EMBEDDING_VERSION_KEY: "deterministic-hashing-v4",
            EMBEDDING_DIMENSIONS_KEY: 384,
        }
    )
    with pytest.raises(ValueError, match="incompatible embeddings") as exc_info:
        validate_chroma_store(store, expected_version=VERSION, expected_dimensions=384)
    assert "deterministic-hashing-v4" in str(exc_info.value)

    store.sql_collection.modify(
        metadata={
            EMBEDDING_VERSION_KEY: "deterministic-hashing-v5",
            EMBEDDING_DIMENSIONS_KEY: 384,
        }
    )
    with pytest.raises(ValueError, match="incompatible embeddings") as exc_info:
        validate_chroma_store(store, expected_version=VERSION, expected_dimensions=384)
    assert "deterministic-hashing-v5" in str(exc_info.value)

    store.sql_collection.modify(
        metadata={
            EMBEDDING_VERSION_KEY: VERSION,
            EMBEDDING_DIMENSIONS_KEY: 128,
        }
    )
    with pytest.raises(ValueError, match="incompatible embeddings") as exc_info:
        validate_chroma_store(store, expected_version=VERSION, expected_dimensions=384)
    assert "dimensions=128" in str(exc_info.value)


def test_unversioned_legacy_store_is_rejected():
    store = _Store._build_store(include_metadata=False)
    with pytest.raises(ValueError, match="incompatible embeddings") as exc_info:
        validate_chroma_store(store, expected_version=VERSION, expected_dimensions=384)
    message = str(exc_info.value)
    assert "version=None" in message
    assert "Rebuild the Chroma store" in message


def _cosine(left, right):
    dot = sum(a * b for a, b in zip(left, right))
    norm = (sum(a * a for a in left) ** 0.5) * (sum(b * b for b in right) ** 0.5)
    return dot / norm if norm else 0.0


def test_negation_tokens_are_preserved_and_distinguish_opposites():
    ef = HashingEmbeddingFunction()
    pairs = [
        ("ventas con IVA", "ventas sin IVA"),
        ("clientes con compras", "clientes sin compras"),
        ("productos no vendidos", "productos vendidos"),
    ]
    for positive, negative in pairs:
        pos = _vector(ef, positive)
        neg = _vector(ef, negative)
        _assert_different(ef, positive, negative)
        assert _cosine(pos, neg) < 0.99, (positive, negative)
    # Negation is a real token, not an empty/noise token.
    _assert_different(ef, "sin", "")
    _assert_different(ef, "no", "")


@pytest.mark.parametrize(
    ("phrase", "calendar", "expanded"),
    [
        (
            "ventas mes 5 ano 2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas mes 5 año 2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas  mes   5   año   2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas mes de 5 año 2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas mes: 5 año 2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas mes 5 año de 2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas mes 5 año del 2024",
            "ventas mes 5 ano 2024",
            "ventas mes 60 meses 2024",
        ),
        (
            "ventas trimestre 2 año de 2024",
            "ventas trimestre 2 ano 2024",
            "ventas trimestre 24 meses 2024",
        ),
        (
            "ventas trimestre 2 año 2024",
            "ventas trimestre 2 ano 2024",
            "ventas trimestre 24 meses 2024",
        ),
        (
            "ventas trimestre 2 año, 2024",
            "ventas trimestre 2 ano 2024",
            "ventas trimestre 24 meses 2024",
        ),
        (
            "ventas semana 3 año 2024",
            "ventas semana 3 ano 2024",
            "ventas semana 36 meses 2024",
        ),
        (
            "ventas semana 3 año - 2024",
            "ventas semana 3 ano 2024",
            "ventas semana 36 meses 2024",
        ),
    ],
)
def test_calendar_phrases_with_explicit_year_are_not_expanded(
    phrase, calendar, expanded
):
    ef = HashingEmbeddingFunction()
    _assert_same(ef, phrase, calendar)
    _assert_different(ef, phrase, expanded)
    _assert_different(ef, phrase, calendar.replace("2024", "2023"))


def test_year_spans_still_expand_to_months():
    ef = HashingEmbeddingFunction()
    for phrase, months in (
        ("dos años", "24 meses"),
        ("un año", "12 meses"),
        ("5 anos", "60 meses"),
        ("5 años", "60 meses"),
        ("tres anos", "36 meses"),
        ("ventas de los últimos dos años", "ventas de los últimos 24 meses"),
        ("ventas por mes 2 años", "ventas por mes 24 meses"),
        ("2 años 1500 unidades", "24 meses 1500 unidades"),
        ("2 años 1899 unidades", "24 meses 1899 unidades"),
    ):
        _assert_same(ef, phrase, months)


def test_opposite_queries_retrieve_their_own_sql_example():
    store = _Store._build_store()
    questions = [
        "Ventas con IVA por mes",
        "Ventas sin IVA por mes",
        "Clientes con compras",
        "Clientes sin compras",
    ]
    for index, question in enumerate(questions):
        store.add_question_sql(
            question=question,
            sql=f"SELECT columna_{index} FROM tabla_{index}",
        )
    for question in questions:
        retrieved = store.get_similar_question_sql(question)
        assert retrieved[0]["question"] == question
