-- 通報審査アシストの記録 — 所有者は review_app。AI の提案と人の判定を並べて残す(どれだけ一致したかを測る)。
-- 判定そのものは player.reports にある(所有者は player サービス) — ここは提案の記録にすぎない。
CREATE TABLE review.suggestion (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    report_id            BIGINT      NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by           TEXT        NOT NULL,
    status               TEXT        NOT NULL CHECK (status IN ('PENDING', 'NO_SUGGESTION', 'DECIDED', 'SUPERSEDED')),
    suggested_decision   TEXT CHECK (suggested_decision IN ('actioned', 'dismissed')),
    suggested_resolution TEXT,
    note                 TEXT,                       -- 提案の根拠([n] の引用を含む)
    checks               JSONB       NOT NULL,       -- 人が確認すべきこと(システムからは見えない証拠)
    precedents           JSONB       NOT NULL,       -- 根拠として渡した判定事例
    warnings             TEXT[]      NOT NULL,
    model                TEXT,
    final_decision       TEXT,
    final_resolution     TEXT,
    agreed               BOOLEAN,                    -- 人の判定が提案と一致したか(判定 · 措置の両方)
    decided_at           TIMESTAMPTZ,
    decided_by           TEXT
);
CREATE INDEX suggestion_report ON review.suggestion (report_id, id);
