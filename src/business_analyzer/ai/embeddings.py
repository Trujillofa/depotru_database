"""Model-free embedding function for Vanna's Chroma store.

Chroma's default embedding function downloads the all-MiniLM-L6-v2 ONNX
model into ``~/.cache/chroma``. This workstation must not keep local model
weights, so training and retrieval use deterministic feature hashing over
normalized tokens instead. No model files, downloads, or optional
dependencies are required.

The token normalizer folds accents, removes Spanish function words, and maps
common Spanish BI inflections/synonyms (``vendimos``/``ventas`` ->
``venta``) to a small canonical vocabulary. The embedding version is stored
in each Chroma collection's metadata so an incompatible store cannot be
opened silently.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from typing import Any, Sequence

from chromadb.api.types import EmbeddingFunction

_VERSION = "deterministic-hashing-v6"
_DEFAULT_DIMENSIONS = 384
EMBEDDING_VERSION_KEY = "embedding_version"
EMBEDDING_DIMENSIONS_KEY = "embedding_dimensions"

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Spanish function words and conversational fillers that add noise to
# retrieval. They are removed before feature hashing.
_STOPWORDS = frozenset(
    """
    a al algo algun alguna algunas alguno algunos ante antes asi cada como con
    contra cual cuales cualquier cuando de del desde donde durante e el ella
    ellas ellos en entre era eres es esa esas ese eso esos
    esto estos fue fueron ha han hasta hay la las le les lo los me mi mis
    mucho muchos muy nada ni nos nosotros nuestra nuestras nuestro nuestros
    o os otra otras otro otros para pero por porque que quien quienes se sea
    ser si sobre solo son su sus te tiene tienen todo todos tu tus un una
    unas uno unos y ya
    cuanto cuantos cuanta cuantas
    dame lista listar muestra mostrar
    segun dentro
    """.split()
)

# Small canonical Spanish BI vocabulary. One-to-many entries add synonymous
# search terms while preserving the original concept token.
_SYNONYMS: dict[str, tuple[str, ...]] = {
    # Sales / revenue
    "venta": ("venta",),
    "ventas": ("venta",),
    "vende": ("venta",),
    "venden": ("venta",),
    "vendes": ("venta",),
    "vendemos": ("venta",),
    "vendimos": ("venta",),
    "vendia": ("venta",),
    "vendian": ("venta",),
    "vendio": ("venta",),
    "vendieron": ("venta",),
    "vendiendo": ("venta",),
    "vendido": ("venta",),
    "vendida": ("venta",),
    "vendidos": ("venta",),
    "vendidas": ("venta",),
    "vender": ("venta",),
    "venderse": ("venta",),
    "facturacion": ("venta",),
    "facturamos": ("venta",),
    "facturo": ("venta",),
    "facturaron": ("venta",),
    "facturando": ("venta",),
    "facturado": ("venta",),
    "facturar": ("venta",),
    "facturan": ("venta",),
    "ingreso": ("venta",),
    "ingresos": ("venta",),
    "factura": ("factura",),
    "facturas": ("factura",),
    "transaccion": ("transaccion", "venta"),
    "transacciones": ("transaccion", "venta"),
    # Purchases
    "compra": ("compra",),
    "compras": ("compra",),
    "compramos": ("compra",),
    "compro": ("compra",),
    "compraron": ("compra",),
    "comprando": ("compra",),
    "comprado": ("compra",),
    "comprar": ("compra",),
    # People / entities
    "cliente": ("cliente",),
    "clientes": ("cliente",),
    "producto": ("producto",),
    "productos": ("producto",),
    "articulo": ("producto",),
    "articulos": ("producto",),
    "item": ("producto",),
    "items": ("producto",),
    "sku": ("producto",),
    "skus": ("producto",),
    "proveedor": ("proveedor",),
    "proveedores": ("proveedor",),
    "vendedor": ("vendedor",),
    "vendedores": ("vendedor",),
    "vendedora": ("vendedor",),
    "vendedoras": ("vendedor",),
    "categoria": ("categoria",),
    "categorias": ("categoria",),
    "subcategoria": ("subcategoria",),
    "subcategorias": ("subcategoria",),
    "marca": ("marca",),
    "marcas": ("marca",),
    "ciudad": ("ciudad",),
    "ciudades": ("ciudad",),
    "departamento": ("departamento",),
    "departamentos": ("departamento",),
    "almacen": ("almacen",),
    "almacenes": ("almacen",),
    "bodega": ("bodega",),
    "bodegas": ("bodega",),
    "sede": ("sede",),
    "sedes": ("sede",),
    "inventario": ("inventario",),
    "inventarios": ("inventario",),
    "stock": ("inventario",),
    "documento": ("documento",),
    "documentos": ("documento",),
    "doc": ("documento",),
    "docs": ("documento",),
    "devolucion": ("devolucion",),
    "devoluciones": ("devolucion",),
    "cotizacion": ("cotizacion",),
    "cotizaciones": ("cotizacion",),
    "entrega": ("entrega",),
    "entregas": ("entrega",),
    # Measures
    "margen": ("margen",),
    "margenes": ("margen",),
    "ganancia": ("ganancia",),
    "ganancias": ("ganancia",),
    "utilidad": ("ganancia",),
    "utilidades": ("ganancia",),
    "rentabilidad": ("rentabilidad",),
    "rentable": ("rentabilidad",),
    "rentables": ("rentabilidad",),
    "costo": ("costo",),
    "costos": ("costo",),
    "gasto": ("gasto",),
    "gastos": ("gasto",),
    "precio": ("precio",),
    "precios": ("precio",),
    "cantidad": ("cantidad",),
    "cantidades": ("cantidad",),
    "unidad": ("cantidad",),
    "unidades": ("cantidad",),
    "numero": ("cantidad",),
    "numeros": ("cantidad",),
    "total": ("total",),
    "totales": ("total",),
    "promedio": ("promedio",),
    "promedios": ("promedio",),
    "media": ("promedio",),
    "rotacion": ("rotacion",),
    # Time
    "ano": ("ano",),
    "anos": ("ano",),
    "anio": ("ano",),
    "anios": ("ano",),
    "anual": ("ano",),
    "anuales": ("ano",),
    "mes": ("mes",),
    "meses": ("mes",),
    "mensual": ("mes",),
    "mensuales": ("mes",),
    "semana": ("semana",),
    "semanas": ("semana",),
    "semanal": ("semana",),
    "semanales": ("semana",),
    "dia": ("dia",),
    "dias": ("dia",),
    "diario": ("dia",),
    "diaria": ("dia",),
    "diarias": ("dia",),
    "diarios": ("dia",),
    "trimestre": ("trimestre",),
    "trimestres": ("trimestre",),
    "trimestral": ("trimestre",),
    "trimestrales": ("trimestre",),
    # Comparison / intent
    "comparacion": ("comparacion",),
    "comparar": ("comparacion",),
    "compara": ("comparacion",),
    "comparando": ("comparacion",),
    "comparada": ("comparacion",),
    "comparadas": ("comparacion",),
    "comparado": ("comparacion",),
    "comparativa": ("comparacion",),
    "versus": ("comparacion",),
    "vs": ("comparacion",),
    "mas": ("mayor",),
    "top": ("top", "mayor"),
    "mayor": ("mayor",),
    "mayores": ("mayor",),
    "menos": ("menor",),
    "menor": ("menor",),
    "menores": ("menor",),
    "mejor": ("mejor",),
    "mejores": ("mejor",),
    "principales": ("mejor",),
    "principal": ("mejor",),
    "destacados": ("mejor",),
    "destacado": ("mejor",),
    "alta": ("alto",),
    "alto": ("alto",),
    "altos": ("alto",),
    "altas": ("alto",),
    "baja": ("bajo",),
    "bajo": ("bajo",),
    "bajos": ("bajo",),
    "bajas": ("bajo",),
    "poca": ("bajo",),
    "poco": ("bajo",),
    "pocos": ("bajo",),
    "pocas": ("bajo",),
    "orden": ("orden",),
    "ordenada": ("orden",),
    "ordenadas": ("orden",),
    "ordenado": ("orden",),
    "ordenados": ("orden",),
    "ordenar": ("orden",),
    "este": ("actual",),
    "esta": ("actual",),
    "actual": ("actual",),
    "actuales": ("actual",),
    "presente": ("actual",),
    "ayer": ("dia", "reciente"),
    "hoy": ("dia", "reciente"),
    "reciente": ("reciente",),
    "recientes": ("reciente",),
    "ultimo": ("ultimo", "reciente"),
    "ultima": ("ultimo", "reciente"),
    "ultimos": ("ultimo", "reciente"),
    "ultimas": ("ultimo", "reciente"),
    "temporada": ("estacional",),
    "estacional": ("estacional",),
    "estacionales": ("estacional",),
    "patron": ("patron",),
    "patrones": ("patron",),
    # Numeric words commonly used in BI thresholds/ranges
    "cero": ("0",),
    "uno": ("1",),
    "dos": ("2",),
    "tres": ("3",),
    "cuatro": ("4",),
    "cinco": ("5",),
    "seis": ("6",),
    "siete": ("7",),
    "ocho": ("8",),
    "nueve": ("9",),
    "diez": ("10",),
    "veinte": ("20",),
    "veinticuatro": ("24",),
    "treinta": ("30",),
    "sesenta": ("60",),
    "noventa": ("90",),
    # Platform / dataset aliases
    "j3": ("j3",),
    "j3system": ("j3",),
}


def _strip_accents(text: str) -> str:
    """Fold accented characters to ASCII (``año`` -> ``ano``)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _is_sql_example(payload: Any) -> bool:
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("question"), str)
        and isinstance(payload.get("sql"), str)
    )


def _embedding_text(text: Any) -> str:
    """Select the text that represents a Chroma document.

    Vanna stores SQL examples as JSON objects with string ``question`` and
    ``sql`` keys and hands that serialized JSON to the embedding function.
    Indexing the SQL tokens drowns out the natural-language question, so only
    the question is embedded. Documentation, DDL, malformed JSON, and JSON
    with non-string values are embedded as plain text without raising.
    """
    if not isinstance(text, str):
        return ""
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            payload = json.loads(stripped)
        except (TypeError, ValueError):
            payload = None
        if _is_sql_example(payload):
            question = payload["question"]
            if isinstance(question, str):
                return question
    return text


# Year spans such as "dos años" or "5 anos" expand to months. Calendar
# phrases such as "mes 5 ano 2024", "trimestre 2 año 2024", or
# "semana 3 año 2024" are preserved: when an explicit 1900-2099 year follows
# the phrase (optionally separated by whitespace/punctuation and "de"/"del"),
# "año" is a calendar label rather than a duration.
_YEAR_PHRASE_RE = re.compile(r"\b(un|uno|dos|tres|cuatro|cinco|[1-5])\s+anos?\b")
_FOLLOWING_YEAR_RE = re.compile(
    r"(?:\s|[^\w\s])*(?:(?:de|del)(?:\s|[^\w\s])*)?(?<!\d)(?:19|20)\d{2}\b"
)
_NUMBER_WORDS = {
    "un": 1,
    "uno": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
}


def _expand_time_phrases(normalized: str) -> str:
    """Normalize simple year spans to months (``dos años`` -> ``24 meses``).

    Collapse whitespace first, then skip matches followed by an explicit
    1900-2099 year (allowing separator punctuation and optional ``de``/``del``)
    so calendar phrases such as ``mes 5 año 2024``, ``mes 5 año de 2024``,
    ``trimestre 2 año 2024``, or ``semana 3 año 2024`` keep their
    month/quarter/week and year tokens.
    """
    normalized = re.sub(r"\s+", " ", normalized)

    def _replace(match: re.Match[str]) -> str:
        if _FOLLOWING_YEAR_RE.match(normalized, match.end()):
            return match.group(0)
        months = _NUMBER_WORDS[match.group(1)] * 12
        return f"{months} meses"

    return _YEAR_PHRASE_RE.sub(_replace, normalized)


def _normalize_tokens(text: str) -> list[str]:
    """Tokenize, normalize accents, drop stopwords, and canonicalize terms."""
    normalized = _expand_time_phrases(_strip_accents(text).lower())
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(normalized):
        if raw in _STOPWORDS:
            continue
        mapped = _SYNONYMS.get(raw)
        if mapped is None:
            tokens.append(raw)
        else:
            tokens.extend(mapped)
    return tokens


def collection_metadata(dimensions: int = _DEFAULT_DIMENSIONS) -> dict[str, Any]:
    """Metadata persisted on every Chroma collection for schema validation."""
    if dimensions <= 0:
        raise ValueError("dimensions must be positive")
    return {
        EMBEDDING_VERSION_KEY: _VERSION,
        EMBEDDING_DIMENSIONS_KEY: int(dimensions),
    }


class HashingEmbeddingFunction(EmbeddingFunction):
    """Deterministic bag-of-token-hashes embedding compatible with Chroma."""

    def __init__(self, dimensions: int = _DEFAULT_DIMENSIONS) -> None:
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        self._dimensions = int(dimensions)

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @staticmethod
    def name() -> str:
        return _VERSION

    def get_config(self) -> dict[str, Any]:
        return {"dimensions": self._dimensions, "version": _VERSION}

    @classmethod
    def build_from_config(cls, config: dict[str, Any]) -> "HashingEmbeddingFunction":
        config = config or {}
        version = config.get("version")
        if version is not None and version != _VERSION:
            raise ValueError(
                f"Unsupported embedding version {version!r}; expected {_VERSION!r}. "
                "Rebuild the Chroma store with the current embedding function."
            )
        return cls(dimensions=int(config.get("dimensions", _DEFAULT_DIMENSIONS)))

    def __call__(self, input: Sequence[str]) -> list[list[float]]:
        texts = [input] if isinstance(input, str) else input
        embeddings: list[list[float]] = []
        for text in texts:
            tokens = _normalize_tokens(_embedding_text(text))
            vector = [0.0] * self._dimensions
            for token in tokens:
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                value = int.from_bytes(digest, "little")
                index = value % self._dimensions
                vector[index] += 1.0 if (value >> 63) & 1 else -1.0
            norm = math.sqrt(sum(value * value for value in vector))
            if norm == 0.0:
                vector[0] = 1.0
            else:
                vector = [value / norm for value in vector]
            embeddings.append(vector)
        return embeddings


def validate_chroma_store(
    vector_store: Any,
    *,
    expected_version: str = _VERSION,
    expected_dimensions: int = _DEFAULT_DIMENSIONS,
) -> None:
    """Refuse to open a Chroma store built with a different embedding schema."""
    collections = (
        ("documentation", getattr(vector_store, "documentation_collection", None)),
        ("ddl", getattr(vector_store, "ddl_collection", None)),
        ("sql", getattr(vector_store, "sql_collection", None)),
    )
    for name, collection in collections:
        if collection is None:
            continue
        metadata = collection.metadata or {}
        actual_version = metadata.get(EMBEDDING_VERSION_KEY)
        actual_dimensions = metadata.get(EMBEDDING_DIMENSIONS_KEY)
        if isinstance(actual_dimensions, bool) or not isinstance(
            actual_dimensions, (int, str)
        ):
            dimensions_match = False
        else:
            try:
                dimensions_match = int(actual_dimensions) == int(expected_dimensions)
            except (TypeError, ValueError):
                dimensions_match = False
        if actual_version != expected_version or not dimensions_match:
            found = f"version={actual_version!r}, dimensions={actual_dimensions!r}"
            raise ValueError(
                f"Chroma collection '{name}' uses incompatible embeddings "
                f"({found}); expected version={expected_version!r}, "
                f"dimensions={expected_dimensions}. Rebuild the Chroma store "
                "with the current embedding function before starting the service."
            )
