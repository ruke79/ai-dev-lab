"""土台が動くことの確認(規則のテストではない)。"""
from conftest import PLAYER4, STAFF, rows


def test_env_boots(env):
    assert rows(env, "SELECT count(*) FROM player.players")[0][0] >= 4
    assert env.player.get("/health").json() == {"status": "UP"}
    assert env.player.get("/api/player/reports", headers=STAFF).status_code == 200
    assert env.player.get("/api/player/purchases/999999", headers=PLAYER4).status_code == 404


def test_review_boots(review):
    assert review.review.get("/api/review/reports", headers=STAFF).status_code == 200


def test_service_conn(service_conn):
    assert service_conn.execute("SELECT current_user").fetchone()[0] == "player_service"
