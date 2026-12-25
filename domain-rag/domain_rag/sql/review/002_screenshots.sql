-- スクリーンショットの読み取り(AI)。提案と一緒に、そのとき人に見せた読み取りを残す。
ALTER TABLE review.suggestion ADD COLUMN screenshots JSONB NOT NULL DEFAULT '[]';

-- 読み取りの控え — 同じ画像を同じモデルで 2 回読まない(提案を開き直すたびに数十秒かからないように)。
-- 画像の中の文章(会話 · 名前)が入る。インデックスには入れない — 閲覧は review スキーマの権限で絞る。
CREATE TABLE review.screenshot_reading (
    sha256     TEXT        NOT NULL,
    model      TEXT        NOT NULL,
    kind       TEXT        NOT NULL,
    summary    TEXT        NOT NULL,
    lines      JSONB       NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (sha256, model)
);
