# Things3 할 일을 슬롯에 꽂고 완료 표시를 양쪽으로 맞추는 흐름 테스트.
# 진짜 Things3 는 부르지 않는다. 할 일 상태를 사전(dict) 하나로 흉내 낸 가짜를 끼워 쓴다.
import subprocess
from datetime import datetime

import pytest

import app.db as db
import app.integrations.things as things
import app.integrations.things_sync as things_sync
import app.routes.day as day
from app.common import today_str


class FakeThings:
    """할 일 id → 상태(open · completed)만 기억하는 가짜 Things3."""

    def __init__(self):
        self.state = {}
        self.calls = []         # set_completed 가 불린 기록 [(id, done)]
        self.fail = False       # True 면 보내기가 실패한다(Things3 가 꺼져 있는 상황)

    def statuses(self, ids):
        return {i: self.state.get(i, "missing") for i in ids}

    def set_completed(self, things_id, done):
        self.calls.append((things_id, done))
        if self.fail:
            return None
        if things_id not in self.state:
            return "missing"
        self.state[things_id] = "completed" if done else "open"
        return "ok"


@pytest.fixture
def fake(monkeypatch, client):
    f = FakeThings()
    monkeypatch.setattr(things, "enabled", lambda: True)
    monkeypatch.setattr(things, "statuses", f.statuses)
    monkeypatch.setattr(things, "set_completed", f.set_completed)
    # 뒤에서 보내는 스레드 대신 그 자리에서 보내 결과를 바로 본다.
    monkeypatch.setattr(things_sync, "flush_later", lambda: things_sync.flush(force=True))
    things_sync._last_pull["at"] = 0.0
    return f


def _slots(client, block_label="B1"):
    """오늘 화면을 열어 골격을 만들고 그 블록의 슬롯 행을 시각 순으로 돌려준다."""
    client.get("/today")
    with db.get_conn() as conn:
        return conn.execute(
            "SELECT s.* FROM slots s JOIN blocks b ON b.id = s.block_id "
            "WHERE s.date = ? AND b.block_label = ? ORDER BY s.slot_index",
            (today_str(), block_label),
        ).fetchall()


def _slot(slot_id):
    with db.get_conn() as conn:
        return conn.execute("SELECT * FROM slots WHERE id = ?", (slot_id,)).fetchone()


def _link(things_id):
    with db.get_conn() as conn:
        return conn.execute(
            "SELECT * FROM things_link WHERE things_id = ?", (things_id,)
        ).fetchone()


def _pin(client, slot_id, things_id, title="보고서 쓰기"):
    return client.post(f"/slot/things/{slot_id}", data={"things_id": things_id, "title": title})


def _at(monkeypatch, hhmm):
    """맞추기 모듈이 보는 '지금'을 오늘 hh:mm 으로 고정한다."""
    hour, minute = (int(x) for x in hhmm.split(":"))

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz).replace(hour=hour, minute=minute, second=0, microsecond=0)

    monkeypatch.setattr(things_sync, "datetime", Fixed)


# -- 꽂기 ---------------------------------------------------------------------


def test_빈_칸에_꽂으면_제목이_들어가고_연결된다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    r = _pin(client, s["id"], "T1")
    assert r.json() == {"ok": True, "things_id": "T1", "do_text": "보고서 쓰기"}
    row = _slot(s["id"])
    assert (row["things_id"], row["do_text"]) == ("T1", "보고서 쓰기")
    assert _link("T1")["seen_done"] == 0


def test_이미_적어_둔_칸은_글을_두고_연결만_건다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    client.post("/save/field", data={"entity": "slot", "id": s["id"], "field": "do_text",
                                     "value": "내가 적은 글"})
    assert _pin(client, s["id"], "T1").json()["do_text"] == "내가 적은 글"
    assert _slot(s["id"])["things_id"] == "T1"


def test_고정_할일이_채운_칸은_제목으로_바꾼다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    with db.get_conn() as conn:
        conn.execute("UPDATE slots SET do_text = '아침 루틴', is_routine = 1 WHERE id = ?", (s["id"],))
    assert _pin(client, s["id"], "T1").json()["do_text"] == "보고서 쓰기"
    assert _slot(s["id"])["is_routine"] == 0


def test_떼면_연결만_사라지고_글은_남는다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    r = _pin(client, s["id"], "", "")
    assert r.json() == {"ok": True, "things_id": "", "do_text": "보고서 쓰기"}
    assert _slot(s["id"])["things_id"] is None


def test_글을_비우면_연결도_끊긴다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    client.post("/save/field", data={"entity": "slot", "id": s["id"], "field": "do_text",
                                     "value": "  "})
    assert _slot(s["id"])["things_id"] is None


def test_글을_고치기만_하면_연결은_남는다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    client.post("/save/field", data={"entity": "slot", "id": s["id"], "field": "do_text",
                                     "value": "보고서 1장만"})
    assert _slot(s["id"])["things_id"] == "T1"


def test_이상한_id_는_거절한다(client, fake):
    s = _slots(client)[0]
    assert _pin(client, s["id"], 'x"; do shell script').status_code == 400
    assert _slot(s["id"])["things_id"] is None


def test_Things가_꺼져_있으면_꽂지_못한다(client):
    s = _slots(client)[0]
    assert _pin(client, s["id"], "T1").status_code == 400


def test_다른_시간표의_칸이면_막는다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    r = client.post(f"/slot/things/{s['id']}", data={
        "things_id": "T1", "title": "x", "date": s["date"],
        "start_time": "00:00", "end_time": s["end_time"], "block_label": "B1"})
    assert r.status_code == 409
    assert _slot(s["id"])["things_id"] is None


# -- 6block → Things3 ---------------------------------------------------------


def test_칸을_완료하면_Things도_완료되고_풀면_다시_열린다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    client.post(f"/slot/done/{s['id']}", data={"done": "1"})
    assert fake.state["T1"] == "completed"
    link = _link("T1")
    assert (link["seen_done"], link["want_done"]) == (1, None)
    client.post(f"/slot/done/{s['id']}", data={"done": "0"})
    assert fake.state["T1"] == "open"
    assert _link("T1")["seen_done"] == 0


def test_여러_칸에_꽂으면_마지막_칸을_완료해야_Things가_완료된다(client, fake):
    fake.state["T1"] = "open"
    a, b = _slots(client)[:2]
    _pin(client, a["id"], "T1")
    _pin(client, b["id"], "T1")
    client.post(f"/slot/done/{a['id']}", data={"done": "1"})
    assert fake.calls == [] and fake.state["T1"] == "open", "앞 칸만 끝내면 아직 하는 중이다"
    client.post(f"/slot/done/{b['id']}", data={"done": "1"})
    assert fake.state["T1"] == "completed"
    client.post(f"/slot/done/{a['id']}", data={"done": "0"})
    assert fake.state["T1"] == "completed", "앞 칸 체크를 풀어도 마지막 칸이 끝났으면 그대로"
    client.post(f"/slot/done/{b['id']}", data={"done": "0"})
    assert fake.state["T1"] == "open"


def test_앞_칸에서_못_하고_뒤_칸에서_끝내도_Things가_완료된다(client, fake):
    # 13:00 에 꽂아 두고 못 한 채, 15:10 에 다시 꽂아 끝낸 날
    fake.state["T1"] = "open"
    early, _, late = _slots(client)[:3]
    _pin(client, early["id"], "T1")
    _pin(client, late["id"], "T1")
    client.post(f"/slot/done/{late['id']}", data={"done": "1"})
    assert fake.state["T1"] == "completed"
    assert _slot(early["id"])["done"] == 0, "앞 칸은 손대지 않는다"


def test_꽂지_않은_칸은_Things를_부르지_않는다(client, fake):
    s = _slots(client)[0]
    client.post(f"/slot/done/{s['id']}", data={"done": "1"})
    assert fake.calls == []


def test_보내기에_실패하면_남겨_두었다가_다시_보낸다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    fake.fail = True
    client.post(f"/slot/done/{s['id']}", data={"done": "1"})
    link = _link("T1")
    assert link["want_done"] == 1 and link["error"] and link["retry_at"] > 0
    assert things_sync.pending_count() == 1
    assert things_sync.flush() == 0, "다시 보낼 시각 전에는 보내지 않는다"
    fake.fail = False
    assert things_sync.flush(force=True) == 1
    assert fake.state["T1"] == "completed"
    assert things_sync.pending_count() == 0


def test_Things에서_지워진_할_일은_대기열에서_뺀다(client, fake):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    del fake.state["T1"]
    client.post(f"/slot/done/{s['id']}", data={"done": "1"})
    assert things_sync.pending_count() == 0
    assert _slot(s["id"])["done"] == 1, "슬롯 체크 자체는 그대로 저장된다"


def test_보내는_사이에_체크가_또_바뀌면_새_값을_지우지_않는다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    s = _slots(client)[0]
    _pin(client, s["id"], "T1")
    monkeypatch.setattr(things_sync, "flush_later", lambda: None)
    client.post(f"/slot/done/{s['id']}", data={"done": "1"})

    def slow_set(things_id, done):
        # AppleScript 가 도는 동안 사용자가 체크를 다시 푼 상황
        with db.get_conn() as conn:
            conn.execute("UPDATE things_link SET want_done = 0 WHERE things_id = ?", (things_id,))
        return fake.set_completed(things_id, done)

    monkeypatch.setattr(things, "set_completed", slow_set)
    things_sync.flush(force=True)
    assert _link("T1")["want_done"] == 0, "나중 값이 남아 다음 차례에 보내진다"


# -- Things3 → 6block ---------------------------------------------------------


def test_Things에서_완료하면_이미_시작한_칸만_체크된다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    b1 = _slots(client, "B1")       # 07:30~
    b6 = _slots(client, "B6")       # 21:00~
    _pin(client, b1[0]["id"], "T1")
    _pin(client, b6[0]["id"], "T1")
    _at(monkeypatch, "12:00")
    fake.state["T1"] = "completed"
    assert things_sync.pull(today_str(), force=True) == 1
    assert _slot(b1[0]["id"])["done"] == 1
    assert _slot(b6[0]["id"])["done"] == 0, "아직 오지 않은 칸은 두어야 한다"
    assert fake.calls == [], "받아 온 완료를 Things 로 되돌려 보내지 않는다"


def test_풀어_둔_체크를_폴링이_되돌리지_않는다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    b1 = _slots(client, "B1")
    b6 = _slots(client, "B6")
    _pin(client, b1[0]["id"], "T1")
    _pin(client, b6[0]["id"], "T1")
    _at(monkeypatch, "12:00")
    fake.state["T1"] = "completed"
    things_sync.pull(today_str(), force=True)
    client.post(f"/slot/done/{b1[0]['id']}", data={"done": "0"})
    assert fake.state["T1"] == "completed", "전부 완료였던 적이 없으니 Things 는 그대로다"
    assert things_sync.pull(today_str(), force=True) == 0
    assert _slot(b1[0]["id"])["done"] == 0


def test_이미_완료된_할_일을_꽂아도_칸이_저절로_체크되지_않는다(client, fake, monkeypatch):
    fake.state["T1"] = "completed"
    s = _slots(client, "B1")[0]
    _pin(client, s["id"], "T1")
    _at(monkeypatch, "12:00")
    assert things_sync.pull(today_str(), force=True) == 0
    assert _slot(s["id"])["done"] == 0


def test_아직_못_보낸_것이_있으면_받아_오기를_미룬다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    a, b = _slots(client, "B1")[:2]
    _pin(client, a["id"], "T1")
    _pin(client, b["id"], "T1")
    with db.get_conn() as conn:
        conn.execute("UPDATE things_link SET want_done = 0, retry_at = 9999999999 "
                     "WHERE things_id = 'T1'")
    _at(monkeypatch, "12:00")
    fake.state["T1"] = "completed"
    assert things_sync.pull(today_str(), force=True) == 0
    assert _slot(a["id"])["done"] == 0


def test_Things를_못_부르면_아무것도_바꾸지_않는다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    s = _slots(client, "B1")[0]
    _pin(client, s["id"], "T1")
    monkeypatch.setattr(things, "statuses", lambda ids: None)
    assert things_sync.pull(today_str(), force=True) == 0
    assert _link("T1")["seen_done"] == 0


def test_폴링_응답에_꽂은_칸의_완료_상태가_실린다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    s = _slots(client, "B1")[0]
    _pin(client, s["id"], "T1")
    _at(monkeypatch, "12:00")
    fake.state["T1"] = "completed"
    data = client.get(f"/api/day/{today_str()}").json()
    assert data["pinned"] == [{"id": s["id"], "done": 1}]


def test_자주_불러도_Things는_20초에_한_번만_부른다(client, fake, monkeypatch):
    fake.state["T1"] = "open"
    s = _slots(client, "B1")[0]
    _pin(client, s["id"], "T1")
    asked = []
    monkeypatch.setattr(things, "statuses", lambda ids: asked.append(ids) or fake.statuses(ids))
    client.get(f"/api/day/{today_str()}")
    client.get(f"/api/day/{today_str()}")
    assert len(asked) == 1


def test_오늘이_아닌_날은_맞추기를_돌리지_않는다(client, fake, monkeypatch):
    asked = []
    monkeypatch.setattr(things_sync, "sync_today", lambda d: asked.append(d))
    assert client.get("/api/day/2026-01-05").json()["pinned"] == []
    assert asked == []


def test_맞추기가_터져도_폴링_응답은_나간다(client, fake, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("osascript 폭발")

    monkeypatch.setattr(things_sync, "flush", boom)
    assert client.get(f"/api/day/{today_str()}").status_code == 200


# -- 태그로 블록 지정 ---------------------------------------------------------


def test_블록_이름과_같은_태그만_고른다():
    labels = {"b1": "B1", "b2": "B2", "b3": "B3"}
    assert day._task_blocks(["업무", "b2", " B3 "], labels) == ["B2", "B3"]
    assert day._task_blocks(["업무"], labels) == []


def test_태그가_붙은_할_일은_그_블록에만_센다(client, fake, monkeypatch):
    tasks = [
        {"title": "태그 없음", "time": None, "time_min": None, "deadline": None,
         "overdue": False, "tags": [], "id": "T1"},
        {"title": "B2 전용", "time": None, "time_min": None, "deadline": None,
         "overdue": False, "tags": ["B2", "업무"], "id": "T2"},
    ]
    monkeypatch.setattr(things, "today_tasks", lambda *a, **k: tasks)
    data = client.get(f"/api/day/{today_str()}").json()
    assert [t["blocks"] for t in data["tasks"]] == [[], ["B2"]]
    html = client.get("/today").text
    assert 'data-id="T2" data-blocks="B2"' in html
    assert 'data-things-pin="1"' in html
    with db.get_conn() as conn:
        blocks = conn.execute("SELECT * FROM blocks WHERE date = ?", (today_str(),)).fetchall()
    task_list = [{**t, "blocks": b} for t, b in zip(tasks, [[], ["B2"]])]
    counts = day._task_counts(blocks, task_list)
    assert counts["B2"] == 2 and counts["B1"] == 1 and "점심" not in counts


def test_Things가_꺼져_있으면_꽂기_버튼_표시가_꺼진다(client):
    assert 'data-things-pin="0"' in client.get("/today").text


# -- 구조 변경 · 연동 함수 ------------------------------------------------------


def test_옛_DB에_things_id_칸이_생긴다(fresh_db):
    with db.get_conn() as conn:
        conn.execute("ALTER TABLE slots DROP COLUMN things_id")
        conn.execute("DROP TABLE things_link")
        conn.execute("PRAGMA user_version = 9")
    db.init_db()
    with db.get_conn() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(slots)")}
        assert "things_id" in cols
        assert conn.execute("SELECT COUNT(*) FROM things_link").fetchone()[0] == 0
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION


class _Done:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout = returncode, stdout


def test_상태_읽기는_id마다_한_줄을_풀어_준다(monkeypatch, real_stubbed):
    # conftest 가 덮어 둔 스텁이 아니라 진짜 함수를 꺼내 쓰고, osascript 만 가짜로 바꾼다.
    statuses = real_stubbed["things.statuses"]
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return _Done(0, "A1\topen\nB2\tcompleted\nC3\tmissing\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert statuses(["A1", "B2", "A1", "", "C3"]) == {
        "A1": "open", "B2": "completed", "C3": "missing"}
    assert seen["cmd"][-3:] == ["A1", "B2", "C3"], "같은 id 는 한 번만, 빈 값은 빼고 넘긴다"


def test_상태_읽기가_실패하면_None(monkeypatch, real_stubbed):
    statuses = real_stubbed["things.statuses"]
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: _Done(1, ""))
    assert statuses(["A1"]) is None

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 8)

    monkeypatch.setattr(subprocess, "run", boom)
    assert statuses(["A1"]) is None
    assert statuses([]) == {}, "물어볼 것이 없으면 osascript 를 부르지 않는다"


def test_완료_보내기의_세_가지_결과(monkeypatch, real_stubbed):
    set_completed = real_stubbed["things.set_completed"]
    monkeypatch.setattr(things, "enabled", lambda: True)
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return _Done(0, "ok\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert set_completed("A1", True) == "ok"
    assert seen["cmd"][-2:] == ["A1", "1"]
    assert set_completed("A1", False) == "ok"
    assert seen["cmd"][-2:] == ["A1", "0"]
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: _Done(0, "missing\n"))
    assert set_completed("A1", True) == "missing"
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: _Done(1, ""))
    assert set_completed("A1", True) is None
    monkeypatch.setattr(things, "enabled", lambda: False)
    assert set_completed("A1", True) is None
