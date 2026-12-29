"""埋め込み · リランクのバックエンド。

重いライブラリ(torch · sentence-transformers)は、そのバックエンドを選んだときだけ読み込む — テスト · CI(hash · lexical)は
軽い依存関係だけで動く。
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence

import httpx

from .config import Settings


def l2_normalize(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    if n == 0:
        return [0.0 for _ in v]
    return [x / n for x in v]


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class Reranker(Protocol):
    name: str

    def score(self, query: str, documents: list[str]) -> list[float]: ...


# ── 埋め込み ──────────────────────────────────────────────────────────────────


class OllamaEmbedder:
    """Ollama の /api/embed — インストール済みの Ollama をそのまま使う(ollama pull bge-m3)。"""

    def __init__(self, s: Settings):
        self.name = f"ollama:{s.embed_model}"
        self.dim = s.embed_dim
        self._model = s.embed_model
        options = {"num_gpu": 0} if s.embed_device == "cpu" else {}      # num_gpu = GPU に載せる層の数
        if s.embed_num_thread is not None:
            options["num_thread"] = s.embed_num_thread
        self._options = {"options": options} if options else {}
        self._client = httpx.Client(base_url=s.ollama_url, timeout=s.request_timeout_s)

    def embed(self, texts: list[str]) -> list[list[float]]:
        r = self._client.post("/api/embed", json={"model": self._model, "input": texts, **self._options})
        r.raise_for_status()
        return [l2_normalize(v) for v in r.json()["embeddings"]]


class SentenceTransformerEmbedder:
    """sentence-transformers で直接(GPU)。Ollama を経由しないため、一括インデックス作成が速い。"""

    def __init__(self, s: Settings):
        from sentence_transformers import SentenceTransformer  # 重い依存関係 — 選んだときだけ

        self.name = f"st:{s.embed_model}"
        self._model = SentenceTransformer(s.embed_model, device="cpu" if s.embed_device == "cpu" else None)
        self.dim = self._model.get_sentence_embedding_dimension()

    def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = self._model.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
        return [v.tolist() for v in vecs]


_TOKEN = re.compile(r"\w+", re.UNICODE)


class HashEmbedder:
    """テスト · CI 用のフェイク — 単語(と文字 2-gram)をハッシュして固定次元のベクトルにする。同じ単語が多いほど近い。

    意味は分からないが決定的で、GPU · モデルなしでパイプライン全体(インデックス作成 → 検索 → RRF)を動かしてみることができる。
    """

    def __init__(self, s: Settings):
        self.name = "hash"
        self.dim = s.embed_dim

    def _features(self, text: str) -> list[str]:
        words = [w.lower() for w in _TOKEN.findall(text)]
        grams = [w[i : i + 2] for w in words for i in range(max(1, len(w) - 1))]
        return words + grams

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for f in self._features(t):
                h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
                v[h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
            out.append(l2_normalize(v))
        return out


# ── リランク ──────────────────────────────────────────────────────────────────


class CrossEncoderReranker:
    """BAAI/bge-reranker-v2-m3 — 多言語対応のリランクモデル。"""

    def __init__(self, s: Settings):
        from sentence_transformers.cross_encoder import CrossEncoder  # 重い依存関係 — 選んだときだけ

        device = None if s.rerank_device == "auto" else s.rerank_device
        self.name = f"cross-encoder:{s.rerank_model}"
        extra = {}
        if s.rerank_dtype == "fp16":
            import torch

            if device == "cpu" or not torch.cuda.is_available():
                raise ValueError("MS_RERANK_DTYPE=fp16 には GPU が必要(CPU ではかえって遅い) — MS_RERANK_DEVICE と CUDA を確認する")
            extra["model_kwargs"] = {"torch_dtype": torch.float16}
        self._model = CrossEncoder(s.rerank_model, max_length=s.rerank_max_length, device=device, **extra)

    def score(self, query: str, documents: list[str]) -> list[float]:
        scores = self._model.predict([(query, d) for d in documents])
        return [float(x) for x in scores]


class LexicalReranker:
    """テスト · CI 用 — クエリの単語がドキュメントにいくつあるか(割合)。順序は決定的である。"""

    name = "lexical"

    def score(self, query: str, documents: list[str]) -> list[float]:
        q = {w.lower() for w in _TOKEN.findall(query)}
        if not q:
            return [0.0 for _ in documents]
        return [len(q & {w.lower() for w in _TOKEN.findall(d)}) / len(q) for d in documents]


class NoneReranker:
    """リランクしない — 前にあるものほど高いスコア(入力順のまま)。"""

    name = "none"

    def score(self, query: str, documents: list[str]) -> list[float]:
        n = len(documents)
        return [float(n - i) for i in range(n)]


def make_embedder(s: Settings) -> Embedder:
    match s.embed_backend:
        case "ollama":
            return OllamaEmbedder(s)
        case "st":
            return SentenceTransformerEmbedder(s)
        case "hash":
            return HashEmbedder(s)
    raise ValueError(f"不明な MS_EMBED_BACKEND: {s.embed_backend}")


def make_reranker(s: Settings) -> Reranker:
    match s.rerank_backend:
        case "cross-encoder":
            return CrossEncoderReranker(s)
        case "lexical":
            return LexicalReranker()
        case "none":
            return NoneReranker()
    raise ValueError(f"不明な MS_RERANK_BACKEND: {s.rerank_backend}")
