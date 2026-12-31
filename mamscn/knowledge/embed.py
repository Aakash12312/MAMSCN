"""Embeddings, behind an interface.

Two backends:

* `HashingEmbedder` -- the default. Deterministic, offline, no model download.
  It is a hashed bag of words with sublinear term weighting: it captures
  *lexical* similarity only. It does not know that "transceiver" and "SFP" are
  related. It exists so the pipeline can be built, tested and re-run anywhere
  without a 2 GB download, and so CI is deterministic.

* `SentenceTransformerEmbedder` -- real semantic embeddings, used when
  sentence-transformers is installed. This is what a real deployment should
  run.

Switch with EMBEDDING_BACKEND=hashing|sentence-transformers.

Both produce 384-dimension vectors, matching the `vector(384)` column and the
all-MiniLM-L6-v2 model. Changing the dimension means a migration.

A retrieval score measured with the hashing backend says the plumbing works.
It is not a measure of semantic retrieval quality -- the lexical half of
hybrid search already does that job better, via PostgreSQL full-text.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Protocol, Sequence

EMBEDDING_DIM = 384
_TOKEN = re.compile(r"[a-z0-9_.]+")


class Embedder(Protocol):
    name: str
    dim: int

    def encode(self, texts: Sequence[str]) -> list[list[float]]: ...


def _tokenize(text: str) -> list[str]:
    words = _TOKEN.findall(text.lower())
    bigrams = [f"{a}_{b}" for a, b in zip(words, words[1:])]
    return words + bigrams


class HashingEmbedder:
    """Hashed bag of words. Lexical, deterministic, dependency-free."""

    name = "hashing-v1"

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.dim = dim

    def _bucket(self, token: str) -> tuple[int, float]:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        # The low bit sets the sign, so colliding tokens cancel rather than
        # always reinforcing each other.
        return value % self.dim, 1.0 if (value >> 63) & 1 else -1.0

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            counts: dict[str, int] = {}
            for token in _tokenize(text):
                counts[token] = counts.get(token, 0) + 1

            vector = [0.0] * self.dim
            for token, count in counts.items():
                index, sign = self._bucket(token)
                # Sublinear weighting: the tenth "interface" matters less
                # than the first.
                vector[index] += sign * (1.0 + math.log(count))

            norm = math.sqrt(sum(v * v for v in vector))
            vectors.append([v / norm for v in vector] if norm else vector)
        return vectors


class SentenceTransformerEmbedder:
    """all-MiniLM-L6-v2. Requires sentence-transformers and a model download."""

    name = "all-MiniLM-L6-v2"

    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2") -> None:
        from sentence_transformers import SentenceTransformer  # noqa: PLC0415

        self._model = SentenceTransformer(model_name)
        self.dim = int(self._model.get_sentence_embedding_dimension())
        if self.dim != EMBEDDING_DIM:
            raise RuntimeError(
                f"{model_name} produces {self.dim} dimensions but the schema "
                f"declares vector({EMBEDDING_DIM}); a migration is needed."
            )

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            v.tolist()
            for v in self._model.encode(list(texts), normalize_embeddings=True)
        ]


def get_embedder(backend: str | None = None) -> Embedder:
    backend = (backend or os.getenv("EMBEDDING_BACKEND") or "hashing").lower()
    if backend in ("st", "sentence-transformers", "minilm"):
        return SentenceTransformerEmbedder()
    if backend == "hashing":
        return HashingEmbedder()
    raise ValueError(f"unknown EMBEDDING_BACKEND {backend!r}")
