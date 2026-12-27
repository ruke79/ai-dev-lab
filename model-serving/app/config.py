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
    # ollama バックエンドの埋め込みをどこで動かすか: auto(Ollama に任せる — 空きがあれば GPU) · cpu(num_gpu=0 を渡す)。
    # 12GB の VRAM に LLM と bge-m3 が一緒に載らないと、Ollama はリクエストごとにモデルを入れ替える(検索が数秒遅くなる) —
    # 質問 1 件の埋め込みは CPU でも速いので、そのときは cpu にして GPU を LLM に譲る。
    embed_device: str = "auto"
    # e5 系のように、クエリ · ドキュメントのプレフィックスが必要なモデルのみ(bge-m3 では空にしておく)。
    query_prefix: str = ""
    passage_prefix: str = ""

    # リランクバックエンド: cross-encoder(bge-reranker-v2-m3、GPU) · lexical(テスト · CI 用 — 単語の重なり) · none(入力順のまま)
    rerank_backend: str = "cross-encoder"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    # auto = あれば cuda。cpu でも動くが遅い — 候補 30 件で検索 1 回が約 19 秒(Ryzen 9 5900X、2026-12-27)。VRAM を空けたいときは
    # まず rerank_max_length を下げる(256 でも品質は同じで 3.5GB → 2.8GB)か、embed_device を cpu にする。
    rerank_device: str = "auto"
    rerank_max_length: int = 512

    ollama_url: str = "http://localhost:11434"
    request_timeout_s: float = 60.0
    # 1 リクエストあたりの最大テキスト数 — インデックス作成の一括処理が GPU メモリを超えないようにする。
    max_batch: int = 64


settings = Settings()
