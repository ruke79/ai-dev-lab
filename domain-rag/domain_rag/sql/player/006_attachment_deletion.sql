-- ROLLBACK-SAFE: 列の追加と制約の緩和だけ。前の版のサービスもそのまま動く。
-- 証拠画像の削除: 中身(content)だけを消し、いつ · 誰が · なぜ消したかの行を残す — 判定のときに画像があったことは分かるように。
ALTER TABLE player.report_attachments
    ALTER COLUMN content DROP NOT NULL,
    ADD COLUMN deleted_at    TIMESTAMPTZ,
    ADD COLUMN deleted_by    TEXT,                  -- 'player:<id>' · 'staff:<社員番号>' · 'retention'
    ADD COLUMN delete_reason TEXT,
    ADD CONSTRAINT report_attachments_deletion CHECK (
        (content IS NULL) = (deleted_at IS NOT NULL) AND (deleted_at IS NULL) = (deleted_by IS NULL));

-- 重複の検査は残っている画像だけで — 消した画像を、あとで送り直せるように。
ALTER TABLE player.report_attachments DROP CONSTRAINT report_attachments_report_id_sha256_key;
CREATE UNIQUE INDEX report_attachments_live ON player.report_attachments (report_id, sha256) WHERE deleted_at IS NULL;

-- サービスのアカウントに content の更新を許すので、「消す」以外の書き換え(差し替え · 復活 · 記録の改変)は DB が断る。
CREATE FUNCTION player.attachment_only_deleted() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.deleted_at IS NOT NULL OR NEW.content IS NOT NULL THEN
        RAISE EXCEPTION 'an attachment can only be deleted, once';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER attachment_only_deleted BEFORE UPDATE ON player.report_attachments
    FOR EACH ROW EXECUTE FUNCTION player.attachment_only_deleted();
