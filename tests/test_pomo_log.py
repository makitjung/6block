# 포모도로 집중 기록(/pomo/log) 저장·중복 방지·잘못된 값 거절 테스트
import app.db as db


def _rows():
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM pomo_log ORDER BY id")]


def test_집중_기록이_남고_같은_집중은_한_번만(client):
    start = 1796378400000            # 2026-12-04 19:00 KST
    body = {"slot": "19:00", "started_at": start, "ended_at": start + 25 * 60000, "completed": True}
    assert client.post("/pomo/log", json=body).json() == {"ok": True, "minutes": 25}
    client.post("/pomo/log", json=body)
    rows = _rows()
    assert len(rows) == 1 and rows[0]["date"] == "2026-12-04" and rows[0]["completed"] == 1


def test_중간에_멈춘_집중은_그만큼만(client):
    start = 1796380200000            # 19:30 KST
    r = client.post("/pomo/log", json={"slot": "19:30", "started_at": start,
                                       "ended_at": start + 12 * 60000, "completed": False})
    assert r.json()["minutes"] == 12
    assert _rows()[-1]["completed"] == 0


def test_잘못된_값은_거절(client):
    assert client.post("/pomo/log", json={"slot": "19:00"}).status_code == 400
    assert client.post("/pomo/log", json={"slot": "x", "started_at": 0, "ended_at": 60000}).status_code == 400
    assert client.post("/pomo/log", json={"slot": "19:00", "started_at": 0, "ended_at": 3600000}).status_code == 400
