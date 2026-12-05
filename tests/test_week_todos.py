# 주간 탭 7일 격자의 각 블록(B1~B6) 안에 30분 칸 할 일이 보이는지
from datetime import date

import app.db as db
from app.common import today_str, week_start
from app.routes.week import _slot_runs, _todo_name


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


def test_이름_칸에는_칸을_가장_많이_차지한_할_일부터_두_개까지():
    run = lambda t, n, done=0, routine=False, time="09:30": {
        "time": time, "text": t, "n": n, "done": done, "routine": routine}
    name, detail = _todo_name([run("메일 정리", 1, 1, time="09:30"),
                               run("전기 회로 8~10장 → 회로 11장", 3, time="10:00")])
    assert name == "전기 회로 8~10장→회로 11장 · 메일 정리"
    assert detail == "09:30 메일 정리 ✓\n10:00 전기 회로 8~10장 → 회로 11장 ×3"
    many = [run(t, 1) for t in ("가", "나", "다", "라")]
    assert _todo_name(many)[0] == "가 · 나 외 2"
    # 고정할일이 채운 것은 사람이 적은 할 일이 있으면 이름에 쓰지 않는다
    assert _todo_name([run("아침 루틴", 3, routine=True), run("독서", 1)])[0] == "독서"
    assert _todo_name([run("아침 루틴", 3, routine=True)])[0] == "아침 루틴"
    assert _todo_name([]) == ("", "")


def _name_input(html, ws, label):
    start = html.index(f'data-date="{ws}" data-block-label="{label}"')
    cell = html[start:html.index('class="mini-block', start + 1)]
    return cell[cell.index('class="mini-name'):].split(">", 1)[0]


def test_주간_탭_블록_이름_칸에_할_일_핵심이_들어간다(client):
    ws = _monday()
    client.get(f"/week/{ws}")
    b2 = _block_slots(ws, "B2")
    _save(client, b2[0]["id"], "do_text", "장가계동영상 만들기")
    _save(client, b2[1]["id"], "do_text", "장가계동영상 만들기")
    _save(client, b2[2]["id"], "do_text", "메일 정리")
    html = client.get(f"/week/{ws}").text
    tag = _name_input(html, ws, "B2")
    assert 'placeholder="장가계동영상 만들기 · 메일 정리"' in tag and "from-todo" in tag
    assert 'value=""' in tag, "이름 값 자체는 비워 두어 내가 적은 이름과 섞이지 않는다"
    assert 'placeholder="이름"' in _name_input(html, ws, "B1")
    assert "mini-todo" not in html, "따로 늘어놓던 할 일 줄은 없앴다"
    # 주간 이름이 있으면 그것이 먼저다
    client.post(f"/week/save/{ws}", data={"theme_B2": "영상 작업"})
    tag = _name_input(client.get(f"/week/{ws}").text, ws, "B2")
    assert 'placeholder="영상 작업"' in tag and "from-todo" not in tag
    assert 'data-todo="장가계동영상 만들기 · 메일 정리"' in tag
