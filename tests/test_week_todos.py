# 주간 탭 7일 격자의 각 블록(B1~B6) 안에 30분 칸 할 일이 보이는지
from datetime import date

import app.db as db
from app.common import today_str, week_start
from app.routes.week import _slot_runs


def _monday():
    return week_start(date.fromisoformat(today_str())).isoformat()


def _block_slots(date_str, label):
    with db.get_conn() as conn:
        return conn.execute(
            "SELECT s.* FROM slots s JOIN blocks b ON b.id = s.block_id "
            "WHERE s.date = ? AND b.block_label = ? ORDER BY s.slot_index", (date_str, label),
        ).fetchall()


def _save(client, sid, field, value):
    r = client.post("/save/field", data={"entity": "slot", "id": sid, "field": field, "value": value})
    assert r.json()["ok"], r.text


def test_이어진_같은_할_일은_한_줄로_묶는다():
    rows = [
        {"block_id": 1, "slot_index": 3, "start_time": "09:40", "do_text": "전기 수학 기초", "done": 1, "is_routine": 0},
        {"block_id": 1, "slot_index": 4, "start_time": "10:10", "do_text": "전기  수학 기초", "done": 0, "is_routine": 0},
        {"block_id": 1, "slot_index": 5, "start_time": "10:40", "do_text": "논문", "done": 0, "is_routine": 0},
        {"block_id": 1, "slot_index": 7, "start_time": "11:40", "do_text": "논문", "done": 1, "is_routine": 0},
        {"block_id": 2, "slot_index": 8, "start_time": "12:30", "do_text": "산책", "done": 0, "is_routine": 1},
    ]
    runs = _slot_runs(rows)
    assert [(r["time"], r["text"], r["n"], r["done"]) for r in runs[1]] == [
        ("09:40", "전기 수학 기초", 2, 1),
        ("10:40", "논문", 1, 0),
        ("11:40", "논문", 1, 1),          # 사이에 빈 칸이 있으면 따로 센다
    ]
    assert runs[2][0]["routine"] is True


def test_주간_탭_블록에_칸_할_일이_보인다(client):
    ws = _monday()
    client.get(f"/week/{ws}")
    b2 = _block_slots(ws, "B2")
    _save(client, b2[0]["id"], "do_text", "장가계동영상 만들기")
    _save(client, b2[1]["id"], "do_text", "장가계동영상 만들기")
    _save(client, b2[2]["id"], "do_text", "메일 정리")
    client.post(f"/slot/done/{b2[2]['id']}", data={"done": "1"})
    html = client.get(f"/week/{ws}").text
    # B2 블록 칸 안에 들어 있어야 한다(다음 블록이 시작하기 전).
    start = html.index(f'data-date="{ws}" data-block-label="B2"')
    end = html.index('class="mini-block', start + 1)
    cell = html[start:end]
    assert "장가계동영상 만들기" in cell and "×2" in cell
    assert "메일 정리" in cell and "is-done" in cell and "✓" in cell
    other = html[html.index(f'data-date="{ws}" data-block-label="B1"'):start]
    assert "장가계동영상" not in other, "다른 블록에는 나오지 않는다"
