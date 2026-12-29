"""player スキーマの所有者 — G&NS プレイヤー/サービスドメイン(ruke79/domain-analysis の sony-group/player-service 設計案)。

    python -m domain_rag.player migrate            # スキーマ · RAG に公開するビュー
    python -m domain_rag.player migrate --sample   # + 架空のサンプルデータ

    python -m domain_rag.player reconcile [秒]      # それより長く pending の決済をゲートウェイに問い合わせて整理(既定 120)

API は player_app にある(定型照会 · 通報の判定 · 購入 · 返金)。
"""
from __future__ import annotations

import sys

from psycopg_pool import PoolTimeout

from . import db
from .config import Settings


def main(argv: list[str]) -> int:
    if argv and argv[0] == "reconcile":
        from . import purchase
        from .upstream import PaymentGateway
        s = Settings()
        p = db.pool(s.db_url, size=1)
        try:
            print(purchase.reconcile(p, PaymentGateway(s.payment_url, timeout_s=s.payment_timeout_s),
                                     int(argv[1]) if len(argv) > 1 else 120))
        finally:
            p.close()
        return 0
    if not argv or argv[0] != "migrate":
        print(__doc__)
        return 2
    p = db.pool(Settings().db_url, size=1)
    try:
        done = db.migrate(p, "player", "player")
        print("applied:", done or "(なし — 最新です)")
        if "--sample" in argv:
            db.run_file(p, "player", "sample_data.sql")
            print("sample data: ok")
    finally:
        p.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except PoolTimeout:
        print("PostgreSQL に接続できない。DB が起動しているか、DR_DB_URL が正しいかを確認する"
              "(デフォルト: postgresql://postgres:postgres@localhost:5432/rag — RUNBOOK.md「起動前の準備」)。", file=sys.stderr)
        sys.exit(1)
