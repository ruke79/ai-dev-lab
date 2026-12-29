"""model-serving の設定 — すべて環境変数(MS_*)で変更する。

デフォルト値は、GPU(12GB 級)のホストで Ollama と同居して動く構成である。
"""
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MS_")

    # 埋め込みバックエンド: ollama(デフォルト — インストール済みの Ollama の bge-m3) · st(sentence-transformers で直接、GPU) · hash(テスト · CI 用のフェイク)
    embed_backend: str = "ollama"
    embed_model: str = "bge-m3"
    # bge-m3 の次元。インデックスのスキーマ(domain-rag の DR_EMBED_DIM)と同じでなければならない — 異なれば /embed が 500 で知らせる。
    embed_dim: int = 1024
    # auto = バックエンドに任せる(GPU があれば GPU) · cpu = GPU を使わない。GPU メモリが足りないと Ollama は埋め込みモデルと LLM を
    # 質問のたびに入れ替える — 質問 1 件の埋め込みは軽いので、CPU に移せば LLM を GPU に載せたままにできる。一括インデックスは遅くなる。
    embed_device: Literal["auto", "cpu"] = "auto"
    # 埋め込みに使う CPU スレッドの数(Ollama の num_thread)。None なら Ollama が決める(物理コアの数)。LLM の一部の層も CPU で動く構成では、
    # 両方が全部のコアを使おうとして取り合う(experiments/05-llm-degradation)。
    embed_num_thread: int | None = None
    # e5 系のように、クエリ · ドキュメントのプレフィックスが必要なモデルのみ(bge-m3 では空にしておく)。
    query_prefix: str = ""
    passage_prefix: str = ""

    # リランクバックエンド: cross-encoder(bge-reranker-v2-m3、GPU) · lexical(テスト · CI 用 — 単語の重なり) · none(入力順のまま)
    rerank_backend: str = "cross-encoder"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    # auto = あれば cuda。12GB の VRAM を LLM と分け合うなら、cpu に移すのではなく rerank_dtype=fp16 と embed_device=cpu を使う —
    # CPU では候補 30 件で 20 秒以上かかった(experiments/02-real-models)。
    # rerank_max_length は下げない — 256 では本文が後ろにあるチャンクが切られ、110 問のうち 2 問で回答を拒否した(2026-12-28)。
    rerank_device: str = "auto"
    # auto = モデルの既定(bge-reranker-v2-m3 は fp32) · fp16 = 半精度(重みのメモリが半分)。fp16 は GPU 専用 — CPU ではかえって遅い。
    rerank_dtype: Literal["auto", "fp16"] = "auto"
    rerank_max_length: int = 512

    ollama_url: str = "http://localhost:11434"
    request_timeout_s: float = 60.0
    # 1 リクエストあたりの最大テキスト数 — インデックス作成の一括処理が GPU メモリを超えないようにする。
    max_batch: int = 64


settings = Settings()
