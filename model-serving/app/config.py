"""model-serving の設定 — すべて環境変数(MS_*)で変更する。

デフォルト値は、GPU(12GB 級)のホストで Ollama と同居して動く構成である。
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MS_")

    # 埋め込みバックエンド: ollama(デフォルト — インストール済みの Ollama の bge-m3) · st(sentence-transformers で直接、GPU) · hash(テスト · CI 用のフェイク)
    embed_backend: str = "ollama"
    embed_model: str = "bge-m3"
    # bge-m3 の次元。インデックスのスキーマ(domain-rag の DR_EMBED_DIM)と同じでなければならない — 異なれば /embed が 500 で知らせる。
    embed_dim: int = 1024
    # e5 系のように、クエリ · ドキュメントのプレフィックスが必要なモデルのみ(bge-m3 では空にしておく)。
    query_prefix: str = ""
    passage_prefix: str = ""

    # リランクバックエンド: cross-encoder(bge-reranker-v2-m3、GPU) · lexical(テスト · CI 用 — 単語の重なり) · none(入力順のまま)
    rerank_backend: str = "cross-encoder"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    # 12GB の VRAM を LLM と分け合う — リランカーは CPU で動かしても、候補が 30〜50 件なら十分に速い(auto = あれば cuda)。
    rerank_device: str = "auto"
    rerank_max_length: int = 512

    ollama_url: str = "http://localhost:11434"
    request_timeout_s: float = 60.0
    # 1 リクエストあたりの最大テキスト数 — インデックス作成の一括処理が GPU メモリを超えないようにする。
    max_batch: int = 64


settings = Settings()
