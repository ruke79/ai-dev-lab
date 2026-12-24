-- インデックススキーマ drag — 所有者はインデックス作成サービス(domain_rag.ingest_app)。質問サービスは読み取りのみ。
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

CREATE TABLE drag.document (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source        TEXT        NOT NULL,              -- ソース名(sources.toml)
    path          TEXT        NOT NULL,              -- ファイルの相対パス、またはビューの doc_key
    title         TEXT,
    content_hash  TEXT        NOT NULL,              -- sha256(内容 + チャンカーの署名) | 埋め込みモデル — 1 つでも変われば再インデックス
    embed_model   TEXT        NOT NULL,
    allowed_roles TEXT[]      NOT NULL DEFAULT '{}', -- 空なら全ユーザー
    indexed_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, path)
);

CREATE TABLE drag.chunk (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES drag.document (id) ON DELETE CASCADE,
    ordinal     INT    NOT NULL,
    heading     TEXT,                                -- "タイトル > 節 > 小節" — 引用位置
    content     TEXT   NOT NULL,                     -- 埋め込んだ文章そのまま(見出しの前置きを含む)
    embedding   public.vector({embedding_dim}) NOT NULL,
    UNIQUE (document_id, ordinal)
);

CREATE INDEX chunk_embedding_hnsw ON drag.chunk USING hnsw (embedding public.vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX chunk_content_trgm ON drag.chunk USING gin (content public.gin_trgm_ops);
