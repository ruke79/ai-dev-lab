"""設定 — すべて環境変数(DR_*)で変更する。ソース(何をインデックスするか)は sources.toml。"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROLE = re.compile(r"[A-Z0-9_-]{1,64}")
PACKAGE = Path(__file__).parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DR_")

    # インデックスサービスは書き込み用アカウント、クエリサービスは読み取り専用アカウント(DR_DB_URL をサービスごとに変えて渡す)。
    db_url: str = "postgresql://postgres:postgres@localhost:5432/rag"
    embed_dim: int = 1024                      # model-serving の MS_EMBED_DIM と同じでなければならない
    sources_file: str = str(PACKAGE / "sources.toml")

    model_serving_url: str = "http://localhost:8000"
    ollama_url: str = "http://localhost:11434"
    query_url: str = "http://localhost:8102"     # 通報審査補助が判定事例を探す先
    precedent_source: str = "gns-reports"
    precedent_top_k: int = 5
    payment_url: str = "http://localhost:8105"   # 決済ゲートウェイ(開発では payment_sandbox)
    payment_timeout_s: float = 10.0
    player_url: str = "http://localhost:8103"    # 定型照会(player_app)。空にすると定型照会を使わない
    llm_model: str = "qwen3:14b"
    llm_num_ctx: int = 8192
    llm_timeout_s: float = 180.0
    # LLM を同時に呼ぶ数の上限。超えた分は待たせずに「回答を作成できません」で返す(degraded: llm_busy)。0 = 上限なし。
    # サーバーのスレッド(40 本)より十分小さくする — LLM を待つリクエストがスレッドを使い切ると、検索だけのリクエストも止まる。
    # GPU 1 枚の Ollama は 1 件ずつ生成するので、増やしても答えられる数は増えず、待つ時間だけが延びる(experiments/05-llm-degradation)。
    llm_max_concurrent: int = 2
    # LLM を載せたままにする: クエリサービスの起動時に載せ、終了時に下ろす。載っていないと、最初の回答のときに Ollama が
    # 埋め込みモデルを下ろして LLM を載せ、そのあいだ検索も止まる(約 7 秒)。その代わり、動いているあいだ GPU メモリを使い続ける。
    llm_keep_loaded: bool = True
    # GPU に載せる層の数(Ollama の num_gpu)。None なら Ollama が読み込み時の空き VRAM で決める — 同じ質問でも、載った層の数が
    # 変わると回答の文面と速さが変わる(2026-12-29: 49 層のうち 37 · 43 · 44 層で 3 通りの回答)。測定を比べるなら固定する。
    # GPU に載らない層を計算する CPU スレッドの数(Ollama の num_thread)。None なら Ollama が決める(物理コアの数)。
    llm_num_thread: int | None = None
    llm_num_gpu: int | None = None              # DR_LLM_MODEL だけに使う(画像用のモデルは層の数が違う)
    # 通報のスクリーンショットを読むモデル(画像を扱えるもの)。空なら DR_LLM_MODEL — 画像を扱えないモデルなら読み取りをしない。
    vision_model: str = ""
    review_max_screenshots: int = 3            # 1 件の通報で読み取る枚数(0 で読み取りをしない)。残りは人が見る
    attachment_max_pixels: int = 25_000_000     # 展開したときの画素数の上限(小さなファイルが巨大な画像に展開されるのを防ぐ)
    attachment_max_bytes: int = 5_000_000
    attachment_max_per_report: int = 5
    attachment_retention_days: int = Field(0, ge=0)   # 判定から何日で証拠画像を消すか(retention.py)。0 = 決めていない — 期間では消さない

    chunk_max_chars: int = 1200
    embed_batch: int = 32
    max_file_bytes: int = 5_000_000
    pdf_max_bytes: int = 50_000_000            # PDF は図が大きいので、テキストのファイルとは別の上限にする
    pdf_max_pages: int = 2000
    max_rows: int = 100_000                    # DB ソース1つあたりの行数上限 — 超えるとそのソースをスキップする

    vector_candidates: int = 30                # HNSW の ef_search(既定 40)以下にする — 超えると毎回、正確な検索でやり直す
    keyword_candidates: int = 30
    rerank_candidates: int = 30
    top_k: int = 6
    max_context_chars: int = 9000


def normalize_role(raw: str | None) -> str | None:
    """ROLE_HR → HR。使えない名前なら None。"""
    if raw is None:
        return None
    r = raw.strip().upper()
    if r.startswith("ROLE_"):
        r = r[5:]
    return r if ROLE.fullmatch(r) else None


def roles_from_header(header: str | None) -> list[str]:
    """ゲートウェイの User-Role ヘッダー(カンマ区切りで複数)。読めない名前は捨てる — 誤るなら権限が狭まる側に倒す。"""
    out: list[str] = []
    for part in (header or "").split(","):
        r = normalize_role(part)
        if r and r not in out:
            out.append(r)
    return out


@dataclass(frozen=True)
class Source:
    """インデックス対象のソース1つ — ファイル(root)か DB のビュー(query)のどちらか。

    mask: 連絡先 · 番号を隠してからインデックスに入れる(デフォルト)。mask_names_query: 隠す名前の一覧(1 列目)を返す SQL。
    mask_names_sections: 名前を隠す節の見出し行(最初の見出しより後ろだけで隠す)。mask_names_except: 業務の言葉と同じなので隠さない名前。
    allowed_roles が空なら全ユーザー。誤ったロール名は起動を止める — 黙って捨てると「制限した」と思っていたソースが開いてしまう。
    """
    name: str
    root: str | None = None
    include: tuple[str, ...] = ("*.md",)
    query: str | None = None
    allowed_roles: tuple[str, ...] = field(default=())
    mask: bool = True
    mask_names_query: str | None = None
    mask_names_sections: tuple[str, ...] = ()
    mask_names_except: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.name or ":" in self.name or "," in self.name:
            raise ValueError(f"ソース名は空でなく、':' · ',' を含んではならない: {self.name!r}")
        if bool(self.root) == bool(self.query):
            raise ValueError(f"ソース {self.name}: root と query のどちらか一方だけを指定する")
        if not isinstance(self.mask, bool):
            raise ValueError(f"ソース {self.name}: mask は true か false")
        if self.mask_names_query and not self.mask:
            raise ValueError(f"ソース {self.name}: mask_names_query を使うなら mask を false にできない")
        for key in ("mask_names_sections", "mask_names_except"):
            value = getattr(self, key)
            if not isinstance(value, tuple) or not all(isinstance(x, str) and x.strip() for x in value):
                raise ValueError(f"ソース {self.name}: {key} は空でない文字列の配列")
            if value and not self.mask_names_query:
                raise ValueError(f"ソース {self.name}: {key} は mask_names_query と一緒に使う")


SOURCE_KEYS = {"name", "root", "include", "query", "allowed_roles", "mask", "mask_names_query",
               "mask_names_sections", "mask_names_except"}


def load_sources(path: str) -> list[Source]:
    with open(path, "rb") as fh:
        doc = tomllib.load(fh)
    out: list[Source] = []
    for raw in doc.get("source", []):
        unknown = sorted(set(raw) - SOURCE_KEYS)
        if unknown:                 # 書き間違いを黙って捨てると、制限 · マスクしたつもりになる
            raise ValueError(f"ソース {raw.get('name')}: 知らない項目 {unknown}")
        roles = []
        for r in raw.get("allowed_roles", []):
            n = normalize_role(r)
            if n is None:
                raise ValueError(f"ソース {raw.get('name')}: 使えないロール名 {r!r}")
            if n not in roles:
                roles.append(n)
        root = raw.get("root")
        out.append(Source(name=raw["name"], root=os.path.expandvars(root) if root else None,
                          include=tuple(raw.get("include", ["*.md"])), query=raw.get("query"), allowed_roles=tuple(roles),
                          mask=raw.get("mask", True), mask_names_query=raw.get("mask_names_query"),
                          **{k: tuple(raw[k]) if isinstance(raw[k], list) else raw[k]
                             for k in ("mask_names_sections", "mask_names_except") if k in raw}))
    names = [s.name for s in out]
    if len(set(names)) != len(names):
        raise ValueError("ソース名が重複している")
    return out


def audit_logger(name: str):
    """閲覧 · 判定記録のロガー。特に設定しなくても stderr に出力される — 設定がないせいで記録が消えないように。"""
    import logging
    log = logging.getLogger(name)
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log
