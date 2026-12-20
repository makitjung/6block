# GTD 상담창 칸 배치 시험: 빈 칸 후보(연동 엔진 규칙)·바로 넣기·처리 내역·칸 비우기 되돌리기·승인 대기 배치안 승인
import json
from datetime import datetime, timedelta

import pytest

import app.integrations.gtd as gtd
from app.common import KST
from app.integrations import gtd_place, sync_apply, sync_engine as se
from app.routes import gtd as gtd_routes

TID = "PlAcE1234567890a"


class ClientWriter(sync_apply.SixblockWriter):
    """SixblockWriter 그대로, 다만 HTTP 대신 시험 클라이언트로 같은 서버 API(/save/field·/slot/things)를 부른다."""

    def __init__(self, client):
        super().__init__("http://testserver")
        self.client = client

    def _post(self, path, data):
        r = self.client.post(path, data=data, headers={"Origin": "http://testserver"})
        return r.status_code, r.json()


@pytest.fixture
def world(monkeypatch, client):
    st = {TID: {"ok": True, "id": TID, "kind": "todo", "name": "보고서 초안 쓰기", "notes": "", "status": "open",
                "tags": "1h", "project": None, "area": None, "list": "Anytime"}}
    monkeypatch.setattr(gtd, "snapshot", lambda tid: dict(st[tid]) if tid in st else None)
    monkeypatch.setattr(se, "read_events", lambda a, b: [])
    monkeypatch.setattr(se, "read_work_events", lambda a, b: [])
    monkeypatch.setattr(gtd_routes, "_place_writer", lambda: ClientWriter(client))
    from app.integrations import things
    monkeypatch.setattr(things, "enabled", lambda: True)          # /slot/things 가 Things 연결을 요구한다
    monkeypatch.setattr(things, "statuses", lambda ids: {i: "open" for i in ids})
    return {"st": st, "client": client}


def _sat():
    d = datetime.now(KST).date() + timedelta(days=1)
    while d.weekday() != 5:
        d += timedelta(days=1)
    return d.isoformat()


def _slot(client, key):
    from app.db import get_conn
    d, b, pos = key.split("/")
    with get_conn() as c:
        rows = c.execute("SELECT s.do_text, s.things_id FROM slots s JOIN blocks bl ON bl.id = s.block_id "
                         "WHERE s.date = ? AND bl.block_label = ? ORDER BY s.slot_index", (d, b)).fetchall()
    r = rows[int(pos) - 1]
    return (r["do_text"] or ""), (r["things_id"] or "")


def test_후보를_골라_칸에_넣고_칸_비우기로_되돌린다(world):
    c = world["client"]
    day = _sat()
    d = c.get(f"/gtd/api/place/{TID}?day={day}").json()
    assert d["ok"] and d["need"] == 2 and 1 <= len(d["options"]) <= 3 and d["pending"] == []
    assert len({o[0]["slot"] for o in d["options"]}) == len(d["options"])       # 후보마다 첫 칸이 다르다
    keys = [p["slot"] for p in d["options"][0]]
    assert all(k.startswith(day) for k in keys)
    r = c.post("/gtd/api/place", json={"id": TID, "slots": keys, "grp": "inbox"}).json()
    assert r["ok"] and r["action"]["action"] == "place" and r["action"]["kind"] == "칸 배치"
    assert [_slot(c, k) for k in keys] == [("보고서 초안 쓰기 (1/2)", TID), ("보고서 초안 쓰기 (2/2)", TID)]
    # 칸 배치는 할 일 처리가 아니라 목록·배지에서 빠지지 않는다
    assert TID not in gtd_routes._done_today(gtd_routes._today())
    # 같은 칸에 또 넣으면 아무것도 쓰지 않고 거절
    again = c.post("/gtd/api/place", json={"id": TID, "slots": keys})
    assert again.status_code == 409
    u = c.post(f"/gtd/api/undo/{r['action']['id']}").json()
    assert u["ok"] and u["action"]["undone"]
    assert [_slot(c, k) for k in keys] == [("", ""), ("", "")]


def test_칸_수가_맞지_않거나_허용_칸이_아니면_거절(world):
    c = world["client"]
    day = _sat()
    assert c.post("/gtd/api/place", json={"id": TID, "slots": [f"{day}/B3/1"]}).status_code == 409   # 1h 인데 1칸
    assert c.post("/gtd/api/place", json={"id": TID, "slots": ["2026-12-21/B9/1", "x"]}).status_code == 400
    world["st"][TID]["tags"] = ""
    mon = (datetime.now(KST).date() + timedelta(days=7 - datetime.now(KST).date().weekday())).isoformat()
    r = c.post("/gtd/api/place", json={"id": TID, "slots": [f"{mon}/B5/1"]})          # 평일 B5 는 금지 블록
    assert r.status_code == 409 and "넣을 수 있는 칸이 아닙니다" in r.json()["error"]
    world["st"][TID]["tags"] = "확인용"
    r = c.post("/gtd/api/place", json={"id": TID, "slots": [f"{day}/B3/1"]})
    assert r.status_code == 409 and "확인용" in r.json()["error"]
    assert c.get(f"/gtd/api/place/{TID}").json()["check_only"]


def test_승인_대기_배치안을_상담창에서_승인하고_다른_칸을_고르면_대기안은_안_함(world):
    from app import config
    c = world["client"]
    conn = sync_apply.pending_conn(config.DB_PATH.parent / "sync.db")
    act = {"kind": "place_task", "key": TID, "title": "보고서 초안 쓰기", "needs_approval": True, "reason": "2칸",
           "detail": {"date": _sat(), "slots": [{"slot": f"{_sat()}/B6/1", "start": "21:00", "end": "21:30"}]}}
    sync_apply.enqueue(conn, [act])
    conn.close()
    d = c.get(f"/gtd/api/place/{TID}").json()
    assert len(d["pending"]) == 1 and "options" not in d          # 후보는 '칸에 넣기…'를 누를 때만 계산
    pid = d["pending"][0]["pid"]
    r = c.post(f"/gtd/api/place/pending/{pid}", json={"decision": "approve"}).json()
    assert r["ok"] and "들어갑니다" in r["msg"]
    assert c.post(f"/gtd/api/place/pending/{pid}", json={"decision": "reject"}).status_code == 409
    # 다시 대기안을 넣고 다른 칸을 고르면 그 대기안은 안 함으로
    conn = sync_apply.pending_conn(config.DB_PATH.parent / "sync.db")
    act["detail"] = {"date": _sat(), "slots": [{"slot": f"{_sat()}/B6/2", "start": "21:30", "end": "22:00"}]}   # 다른 배치안
    sync_apply.enqueue(conn, [act])
    conn.close()
    assert len(c.get(f"/gtd/api/place/{TID}").json()["pending"]) == 1
    o = c.get(f"/gtd/api/place/{TID}?opts=1").json()["options"][0]
    assert c.post("/gtd/api/place", json={"id": TID, "slots": [p["slot"] for p in o]}).json()["ok"]
    assert c.get(f"/gtd/api/place/{TID}").json()["pending"] == []


def test_추천의_칸_배치는_단추로만_오고_act_로는_처리하지_않는다(world):
    assert gtd.clean_rec({"action": "place", "date": "2026-12-22"}) == \
        {"action": "place", "label": "칸에 넣기", "date": "2026-12-22"}
    assert gtd.clean_rec({"action": "place", "date": "12/22"}) is None
    r = world["client"].post("/gtd/api/act", json={"id": TID, "action": "place"})
    assert r.status_code == 400
