"""model-serving API のテスト — 偽のバックエンド(hash · lexical)により GPU · モデルなしで動く。"""
import json
import math
import sys
import types

import httpx
import pytest
from fastapi.testclient import TestClient

from app.backends import CrossEncoderReranker, HashEmbedder, OllamaEmbedder, l2_normalize
from app.config import Settings
from app.main import create_app


def _settings(**kw) -> Settings:
    base = dict(embed_backend="hash", rerank_backend="lexical", embed_dim=64, max_batch=8)
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def client():
    with TestClient(create_app(_settings())) as c:
        yield c


def cos(a, b):
    return sum(x * y for x, y in zip(a, b))


def test_health_reports_backends(client):
    body = client.get("/health").json()
    assert body == {"status": "UP", "embed": "hash", "dim": 64, "rerank": "lexical"}


def test_embed_returns_unit_vectors_of_configured_dim(client):
    body = client.post("/embed", json={"texts": ["pgvector HNSW インデックス", "Kafka DLT 再処理"]}).json()
    assert body["dim"] == 64
    assert len(body["vectors"]) == 2
    for v in body["vectors"]:
        assert len(v) == 64
        assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, rel_tol=1e-9)


def test_hash_embedding_is_deterministic_and_closer_for_shared_words():
    e = HashEmbedder(_settings())
    a, b, c = e.embed(["pgvector HNSW インデックス 作成", "pgvector HNSW インデックス", "Redis Sentinel 切り替え"])
    assert e.embed(["pgvector HNSW インデックス 作成"])[0] == a
    assert cos(a, b) > cos(a, c)


def test_embed_rejects_oversized_batch(client):
    r = client.post("/embed", json={"texts": ["x"] * 9})
    assert r.status_code == 413


def test_embed_fails_loudly_on_dimension_mismatch(monkeypatch):
    app = create_app(_settings())
    with TestClient(app) as c:
        # モデルが設定と異なる次元を返すと(例: bge-m3 の代わりに384次元のモデル)インデックスが壊れる — 500 で知らせる。
        monkeypatch.setattr(HashEmbedder, "embed", lambda self, texts: [[1.0, 0.0, 0.0] for _ in texts])
        r = c.post("/embed", json={"texts": ["a"]})
    assert r.status_code == 500
    assert "MS_EMBED_DIM" in r.json()["detail"]


def test_query_prefix_is_applied_only_to_queries(monkeypatch):
    seen = []
    monkeypatch.setattr(HashEmbedder, "embed", lambda self, texts: seen.extend(texts) or [[1.0] + [0.0] * 63 for _ in texts])
    with TestClient(create_app(_settings(query_prefix="query: ", passage_prefix="passage: "))) as c:
        c.post("/embed", json={"texts": ["q"], "kind": "query"})
        c.post("/embed", json={"texts": ["p"]})
    assert seen == ["query: q", "passage: p"]


def test_rerank_orders_by_score_and_cuts_top_n(client):
    docs = ["Redis キャッシュ シャード", "pgvector HNSW インデックス と pgvector インストール", "pgvector インストール 方法"]
    body = client.post("/rerank", json={"query": "pgvector インストール", "documents": docs, "top_n": 2}).json()
    assert body["model"] == "lexical"
    assert [r["index"] for r in body["results"]] == [1, 2]


def test_rerank_rejects_empty_documents(client):
    assert client.post("/rerank", json={"query": "q", "documents": []}).status_code == 422


def test_ollama_embedder_calls_api_embed_and_normalizes():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        assert request.read() == b'{"model":"bge-m3","input":["a","b"]}'
        return httpx.Response(200, json={"embeddings": [[3.0, 4.0], [0.0, 2.0]]})

    e = OllamaEmbedder(_settings(embed_dim=2))
    e._client = httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(handler))
    assert e.embed(["a", "b"]) == [[0.6, 0.8], [0.0, 1.0]]


def test_ollama_embedder_can_stay_off_the_gpu():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.read()))
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})

    e = OllamaEmbedder(_settings(embed_dim=2, embed_device="cpu"))
    e._client = httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(handler))
    e.embed(["a"])
    assert seen == [{"model": "bge-m3", "input": ["a"], "options": {"num_gpu": 0}}]
    e = OllamaEmbedder(_settings(embed_dim=2, embed_device="cpu", embed_num_thread=4))
    e._client = httpx.Client(base_url="http://ollama", transport=httpx.MockTransport(handler))
    e.embed(["a"])
    assert seen[1]["options"] == {"num_gpu": 0, "num_thread": 4}


@pytest.fixture
def fake_cross_encoder(monkeypatch):
    """torch · sentence-transformers の代わり — どんな引数でモデルを読み込むかだけを見る。"""
    calls = []
    torch = types.ModuleType("torch")
    torch.float16 = "float16"
    torch.cuda = types.SimpleNamespace(is_available=lambda: True)
    ce = types.ModuleType("sentence_transformers.cross_encoder")
    ce.CrossEncoder = lambda name, **kw: calls.append(kw)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "sentence_transformers", types.ModuleType("sentence_transformers"))
    monkeypatch.setitem(sys.modules, "sentence_transformers.cross_encoder", ce)
    return calls, torch


def test_reranker_loads_in_half_precision_only_when_asked(fake_cross_encoder):
    calls, _ = fake_cross_encoder
    CrossEncoderReranker(_settings())
    CrossEncoderReranker(_settings(rerank_dtype="fp16"))
    assert calls == [{"max_length": 512, "device": None},
                     {"max_length": 512, "device": None, "model_kwargs": {"torch_dtype": "float16"}}]


def test_half_precision_reranker_refuses_the_cpu(fake_cross_encoder):
    calls, torch = fake_cross_encoder
    with pytest.raises(ValueError, match="GPU"):
        CrossEncoderReranker(_settings(rerank_dtype="fp16", rerank_device="cpu"))
    torch.cuda.is_available = lambda: False
    with pytest.raises(ValueError, match="GPU"):
        CrossEncoderReranker(_settings(rerank_dtype="fp16"))
    assert calls == []


def test_l2_normalize_zero_vector():
    assert l2_normalize([0.0, 0.0]) == [0.0, 0.0]
