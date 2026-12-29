"""証拠画像の保存期間 — 判定から DR_ATTACHMENT_RETENTION_DAYS 日が過ぎた通報の画像と、その読み取りを消す。

    python -m domain_rag.retention --dry-run    # 件数だけを出す(何も変えない)
    python -m domain_rag.retention              # 消す(1 日 1 回)

未判定の通報の画像は、どれだけ古くても消さない。日数が 0(既定)なら期間による削除はせず、
すでに消された画像の読み取りが残っていれば片付ける — 通報者が player サービスで直接消したとき、
審査アシストが落ちていたとき、読み取っている最中に消されたときに残る。
player と review の両方のスキーマに書くので、サービスのアカウントではなく管理用のアカウントで実行する。
"""
from __future__ import annotations

import sys

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from . import db
from .config import Settings, audit_logger
from .screenshot import without_reading

audit = audit_logger("audit.player")

EXPIRED = ("SELECT a.id FROM player.report_attachments a JOIN player.reports r ON r.id = a.report_id"
           " WHERE a.deleted_at IS NULL AND r.status IN ('actioned', 'dismissed') AND r.reviewed_at < now() - make_interval(days => %s)")

# 消された画像の読み取り。同じ画像が別の通報に残っていれば、控えは残す。
LEFT_READINGS = ("review.screenshot_reading r WHERE EXISTS (SELECT 1 FROM player.report_attachments a WHERE a.sha256 = r.sha256)"
                 " AND NOT EXISTS (SELECT 1 FROM player.report_attachments a WHERE a.sha256 = r.sha256 AND a.deleted_at IS NULL)")
LEFT_SUGGESTIONS = ("SELECT s.id, s.screenshots, array_agg(a.id) FROM review.suggestion s"
                    " JOIN player.report_attachments a ON a.report_id = s.report_id AND a.deleted_at IS NOT NULL"
                    " WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(s.screenshots) x"
                    " WHERE (x->>'attachmentId')::bigint = a.id AND x->>'status' <> 'deleted')"
                    " GROUP BY s.id, s.screenshots ORDER BY s.id")


def run(pool: ConnectionPool, days: int, dry_run: bool = False) -> dict:
    """1 トランザクションで — 途中で失敗したら、画像も読み取りも残ったままになる。"""
    if days < 0:
        raise ValueError("DR_ATTACHMENT_RETENTION_DAYS は 0 以上")
    out = {"retentionDays": days, "dryRun": dry_run, "images": 0, "readings": 0, "suggestions": 0}
    with pool.connection() as conn:
        gone = []
        if days:
            # 試すだけのときも実際に消してから取り消す — 数え方を 2 通り持たない。
            gone = conn.execute(
                "UPDATE player.report_attachments SET content = NULL, deleted_at = now(), deleted_by = 'retention', delete_reason = %s"
                f" WHERE id IN ({EXPIRED}) AND deleted_at IS NULL RETURNING id, report_id", (f"{days} days after decision", days)).fetchall()
            out["images"] = len(gone)
        if conn.execute("SELECT to_regclass('review.screenshot_reading')").fetchone()[0]:      # 審査アシストを使っていなければない
            out["readings"] = conn.execute("DELETE FROM " + LEFT_READINGS).rowcount
            for sid, shots, ids in conn.execute(LEFT_SUGGESTIONS).fetchall():
                conn.execute("UPDATE review.suggestion SET screenshots = %s WHERE id = %s", (Jsonb(without_reading(shots, ids)), sid))
                out["suggestions"] += 1
        conn.rollback() if dry_run else conn.commit()
    if not dry_run:
        for aid, report_id in gone:
            audit.info("attachment-delete report=%d id=%d by=retention", report_id, aid)
    return out


def main(argv: list[str]) -> int:
    if set(argv) - {"--dry-run"}:
        print(__doc__)
        return 2
    s = Settings()
    p = db.pool(s.db_url, size=1)
    try:
        print(run(p, s.attachment_retention_days, "--dry-run" in argv))
    finally:
        p.close()
    if not s.attachment_retention_days:
        print("DR_ATTACHMENT_RETENTION_DAYS が 0 なので、期間による画像の削除はしていない。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except PoolTimeout:
        print("PostgreSQL に接続できない。DB が起動しているか、DR_DB_URL が正しいかを確認する。", file=sys.stderr)
        sys.exit(1)
