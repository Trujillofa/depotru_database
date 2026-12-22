"""Model-free embedding function for Vanna's Chroma store.

Chroma's default embedding function downloads the all-MiniLM-L6-v2 ONNX
model into ``~/.cache/chroma``. This workstation must not keep local model
weights, so training and retrieval use deterministic feature hashing over
tokens instead. No model files, downloads, or optional dependencies are
required.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from typing import Any, Sequence

from chromadb.api.types import EmbeddingFunction

_VERSION = "deterministic-hashing-v2"
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _strip_accents(text: str) -> str:
    """Fold accented characters to ASCII (``año`` -> ``ano``)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _embedding_text(text: str) -> str:
    """Select the text that represents a Chroma document.

    Vanna stores SQL examples as JSON objects with ``question`` and ``sql``
    keys and hands that serialized JSON to the embedding function. Indexing
    the SQL tokens drowns out the natural-language question, so only the
    question is embedded. Documentation and DDL are plain text and are kept
    intact.
    """
    stripped = (text or "").strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            payload = json.loads(stripped)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            question = payload.get("question")
            sql = payload.get("sql")
            if isinstance(question, str) and isinstance(sql, str):
                return question
    return text or ""


class HashingEmbeddingFunction(EmbeddingFunction):
    """Deterministic bag-of-token-hashes embedding compatible with Chroma."""

    def __init__(self, dimensions: int = 384) -> None:
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        self._dimensions = int(dimensions)

    def name(self) -> str:
        return _VERSION

    def get_config(self) -> dict[str, Any]:
        return {"dimensions": self._dimensions, "version": _VERSION}

    @classmethod
    def build_from_config(cls, config: dict[str, Any]) -> "HashingEmbeddingFunction":
        return cls(dimensions=int(config.get("dimensions", 384)))

    def __call__(self, input: Sequence[str]) -> list[list[float]]:
        texts = [input] if isinstance(input, str) else input
        embeddings: list[list[float]] = []
        for text in texts:
            normalized = _strip_accents(_embedding_text(text)).lower()
            vector = [0.0] * self._dimensions
            for token in _TOKEN_RE.findall(normalized):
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
