-- ROLLBACK-SAFE: テーブルを 1 つ追加するだけ。
-- [拡張] 通報に添付された証拠画像(スクリーンショット)。設計案にはない — 審査で人が見るための元データである。
-- プレイヤーが提出した画像なので、個人情報や加工された内容を含みうる。RAG のビュー(rag_*_docs)には出さない。
CREATE TABLE player.report_attachments (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report_id    BIGINT      NOT NULL REFERENCES player.reports (id),
    content_type TEXT        NOT NULL CHECK (content_type IN ('image/png', 'image/jpeg')),
    byte_size    INTEGER     NOT NULL CHECK (byte_size > 0),
    sha256       TEXT        NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    content      BYTEA       NOT NULL,
    uploaded_by  TEXT        NOT NULL,              -- 'player:<id>' または 'staff:<社員番号>'
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (octet_length(content) = byte_size),
    UNIQUE (report_id, sha256)                      -- 同じ画像の再送は 1 件として扱う
);
