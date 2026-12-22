"""Model-free embedding function for Vanna's Chroma store.

Chroma's default embedding function downloads the all-MiniLM-L6-v2 ONNX
model into ``~/.cache/chroma``. This workstation must not keep local model
weights, so training and retrieval use deterministic feature hashing over
tokens instead. No model files, downloads, or optional dependencies are
required.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Sequence

from chromadb.api.types import EmbeddingFunction

_TOKEN_RE = re.compile(r"[a-z0-9_]+", re.IGNORECASE)


class HashingEmbeddingFunction(EmbeddingFunction):
    """Deterministic bag-of-token-hashes embedding compatible with Chroma."""

    def __init__(self, dimensions: int = 384) -> None:
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        self._dimensions = int(dimensions)

    def name(self) -> str:
        return "deterministic-hashing-v1"

    def get_config(self) -> dict[str, Any]:
        return {"dimensions": self._dimensions}

    @classmethod
    def build_from_config(cls, config: dict[str, Any]) -> "HashingEmbeddingFunction":
        return cls(dimensions=int(config.get("dimensions", 384)))

    def __call__(self, input: Sequence[str]) -> list[list[float]]:
        texts = [input] if isinstance(input, str) else input
        embeddings: list[list[float]] = []
        for text in texts:
            vector = [0.0] * self._dimensions
            for token in _TOKEN_RE.findall((text or "").lower()):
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
