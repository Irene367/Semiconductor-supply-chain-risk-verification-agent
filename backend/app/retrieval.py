"""Scoped BM25 and vector retrieval over reviewed filing passages."""
from __future__ import annotations

from collections import Counter
import math
import os
from pathlib import Path
import re

from .snapshot import Snapshot


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower())


class FilingIndex:
    def __init__(self, snapshot: Snapshot, embedding_backend: str) -> None:
        self.snapshot = snapshot
        self.embedding_backend = embedding_backend
        texts = {
            key: " ".join((passage["excerpt"], passage.get("review_summary_en", ""),
                           passage.get("review_summary_zh", "")))
            for key, passage in snapshot.passages.items()
        }
        self.term_counts = {key: Counter(tokens(text)) for key, text in texts.items()}
        frequency: Counter[str] = Counter(
            term for counts in self.term_counts.values() for term in counts
        )
        total = len(self.term_counts)
        self.idf = {
            term: math.log1p((total - count + 0.5) / (count + 0.5))
            for term, count in frequency.items()
        }
        self.avg_size = sum(sum(counts.values()) for counts in self.term_counts.values()) / total
        self.model = None
        self.embedding_metadata = {"backend": embedding_backend}
        if embedding_backend == "e5":
            directory = os.environ.get("E5_ONNX_DIR")
            if directory:
                from .e5_onnx import OnnxE5

                self.model = OnnxE5(Path(directory))
                self.embedding_metadata.update(self.model.metadata)
            else:
                from sentence_transformers import SentenceTransformer

                model = "intfloat/multilingual-e5-small"
                revision = os.environ.get("EMBEDDING_MODEL_REVISION", "main")
                self.model = SentenceTransformer(model, revision=revision)
                self.embedding_metadata.update(model=model, revision=revision,
                                               runtime="sentence-transformers")
            keys = list(snapshot.passages)
            vectors = self.model.encode(
                ["passage: " + texts[key] for key in keys],
                normalize_embeddings=True,
            )
            self.vectors = dict(zip(keys, vectors, strict=True))
            self.embedding_metadata["dimensions"] = len(vectors[0])
        elif embedding_backend == "tfidf":
            self.vectors = {key: self._tfidf(counts) for key, counts in self.term_counts.items()}
        else:
            raise ValueError(f"Unsupported embedding backend: {embedding_backend}")

    def _tfidf(self, counts: Counter[str]) -> dict[str, float]:
        weighted = {term: count * self.idf[term] for term, count in counts.items()
                    if term in self.idf}
        norm = math.sqrt(sum(value * value for value in weighted.values()))
        return {term: weight / norm for term, weight in weighted.items()} if norm else {}

    def _bm25(self, passage_id: str, query: Counter[str]) -> float:
        counts = self.term_counts[passage_id]
        length_ratio = sum(counts.values()) / self.avg_size
        k1, b = 1.5, 0.75
        return sum(
            self.idf[term] * count * (k1 + 1) / (count + k1 * (1 - b + b * length_ratio))
            for term in query if (count := counts.get(term, 0))
        )

    def retrieve_filing_passages(
        self, query: str, report_id: str, linked_ids: list[str], *, limit: int = 12
    ) -> list[dict]:
        eligible = [key for key, passage in self.snapshot.passages.items()
                    if passage["report_id"] == report_id]
        if not eligible:
            return []
        terms = Counter(tokens(query))
        sparse = {key: self._bm25(key, terms) for key in eligible}
        if self.model is not None:
            vector = self.model.encode("query: " + query, normalize_embeddings=True)
            dense = {key: float(vector @ self.vectors[key]) for key in eligible}
        else:
            vector = self._tfidf(terms)
            dense = {key: sum(value * self.vectors[key].get(term, 0.0)
                              for term, value in vector.items()) for key in eligible}
        combined: Counter[str] = Counter()
        for scores in (sparse, dense):
            ranking = sorted(scores, key=lambda key: (-scores[key], key))
            for rank, key in enumerate(ranking, 1):
                if scores[key] > 0:
                    combined[key] += 1 / (60 + rank)
        linked = set(linked_ids)
        ranked = sorted(eligible, key=lambda key: (key not in linked, -combined[key], key))
        return [self.snapshot.evidence(key) for key in ranked[:limit]
                if key in linked or combined[key] > 0]
