# GTD 검토 탭 시험: 메모리 안의 가짜 Things·가짜 Claude 로 후보·상담·처리·되돌리기·통계·내역을 밟는다
import json
import time
from datetime import timedelta

import pytest

import app.integrations.gtd as gtd
from app.routes import gtd as gtd_routes

TID = "AbCdEf1234567890"
PID = "PrOj1234567890ab"


@pytest.fixture
def fake(monkeypatch, client):
    """할 일 하나(Inbox)와 프로젝트 하나를 가진 가짜 Things. things.py 호출을 기록한다."""
    now = time.time()
    st = {
        TID: {"ok": True, "id": TID, "kind": "todo", "name": "치과 예약", "notes": "", "status": "open",
              "tags": "", "project": None, "area": None, "list": "Inbox"},
        PID: {"ok": True, "id": PID, "kind": "project", "name": "이사 준비", "notes": "", "status": "open",
              "tags": "", "project": None, "area": "📆 Project", "list": None},
    }
    calls = []

    def cmd(*args):
        calls.append(args)
        op = args[0]
        if op == "move" and args[2] == "project:없는곳":
            raise gtd.GtdError("Things 쓰기 실패: 없는 프로젝트")
        if op == "add":
            return {"ok": True, "id": "NewTodo123456"}
        it = st.get(args[1])
        if op == "complete":
            it["status"] = "completed"
        elif op == "set-when":
            it.update(activation=args[2] + "T00:00:00+09:00")
        elif op == "rename":
            it["name"] = args[2]
        elif op == "set-notes":
            it["notes"] = args[2]
        elif op == "trash" and it:
            it["list"] = "Trash"
        elif op == "move":
            k, _, v = args[2].partition(":")
            it.update(list=v if k == "list" else None, project=v if k == "project" else None,
                      area=v if k == "area" else None)
        return {"ok": True}

    def reopen(tid, also=()):
        calls.append(("reopen", tid, *also))
        for t in (tid, *also):
            if t in st:
                st[t]["status"] = "open"

    groups = {"inbox": [{"rule": "inbox", "id": TID, "title": "치과 예약", "where": "Inbox",
                         "notes": "", "cts": now - 5 * 86400, "mts": now}],
              "stalled": [{"rule": "stalled", "id": PID, "title": "이사 준비", "where": "영역:📆 Project",
                           "notes": "", "cts": now, "mts": now - 40 * 86400}],
              "stale": [],
              "today": [{"rule": "today", "id": TID, "title": "치과 예약", "where": "Inbox", "notes": "",
                         "cts": now - 5 * 86400, "mts": now},
                        {"rule": "today", "id": "ToDay1234567", "title": "오늘 할 일", "where": "Today", "notes": "",
                         "cts": now, "mts": now},
                        {"rule": "today", "id": "LiBr12345678", "title": "책 반납일정", "where": "Today", "notes": "",
                         "cts": now, "mts": now}],
              "recurring": [{"rule": "recurring", "id": f"ReCu{i:08d}", "title": f"수시 {i}", "where": "🔁 수시",
                             "notes": "", "cts": now, "mts": now} for i in range(3)],
              "projects": [{"rule": "project", "id": PID, "title": "이사 준비", "where": "영역:📆 Project", "notes": "",
                            "cts": now, "mts": now, "open_n": 0, "open_todos": []}]}
    monkeypatch.setattr(gtd, "candidates", lambda force=False: {"groups": groups, "source": "db", "at": "09:00"})
    monkeypatch.setattr(gtd, "snapshot", lambda tid: dict(st[tid]) if tid in st else None)
    monkeypatch.setattr(gtd, "things_cmd", cmd)
    monkeypatch.setattr(gtd, "reopen", reopen)
    reply = ('치과는 전화 한 통이면 됩니다. 다음 행동으로 바꾸길 권합니다.\n```json\n'
             '{"recs": [{"action": "next_action", "label": "전화하기", "title": "치과에 전화해 예약하기", '
             '"to": "project:U10"}, {"action": "nope"}, {"action": "set_when", "date": "2026-13"}], '
             '"summary": "전화 한 통짜리"}\n```')
    prompts = []
    monkeypatch.setattr(gtd, "claude", lambda p, m: prompts.append((p, m)) or reply)
    return {"st": st, "calls": calls, "prompts": prompts, "client": client, "groups": groups}


def test_후보는_묶음별로_나오고_오늘_처리한_것은_빠진다(fake):
    c = fake["client"]
    d = c.get("/gtd/api/candidates").json()
    assert [x["id"] for x in d["inbox"]] == [TID]
    assert d["inbox"][0]["age"] == 5 and "stalled" not in d and "stale" not in d
    assert d["daily"][0]["state"] == "open"
    # 회차 = Things Today(책 반납일정은 뺀다)
    assert [x["id"] for x in d["daily"]] == [TID, "ToDay1234567"]
    assert d["projects"][0]["open_n"] == 0 and d["counts"]["recurring"] == 3
    assert c.post("/gtd/api/act", json={"id": TID, "action": "complete", "grp": "daily"}).json()["ok"]
    d = c.get("/gtd/api/candidates").json()
    assert d["inbox"] == [] and d["done_today"] == 1
    # 처리한 것은 목록에서 빠지고 done_list 로 온다(화면이 그 묶음 맨 아래에 흐리게)
    assert [x["id"] for x in d["daily"]] == ["ToDay1234567"]
    dl = d["done_list"]
    assert len(dl) == 1 and dl[0]["things_id"] == TID and dl[0]["grp"] == "daily" and dl[0]["undoable"]
    # 이상한 grp 는 버리고 규칙으로 짐작한다
    c.post(f"/gtd/api/undo/{dl[0]['id']}")
    c.post("/gtd/api/act", json={"id": TID, "action": "skip", "rule": "inbox", "grp": "x/../y"})
    assert c.get("/gtd/api/candidates").json()["done_list"][-1]["grp"] == "inbox"


def test_상담은_추천을_검사해_저장하고_다시_열면_이어진다(fake):
    c = fake["client"]
    r = c.post("/gtd/api/chat", json={"id": TID, "text": "", "rule": "inbox", "age": 5}).json()
    assert r["ok"]
    last = r["chat"][-1]
    assert last["role"] == "assistant" and "```" not in last["text"]
    # 모르는 action·틀린 날짜는 버리고 쓸 수 있는 것만 남는다
    assert last["recs"]["recs"] == [{"action": "next_action", "label": "전화하기",
                                      "title": "치과에 전화해 예약하기", "to": "project:U10"}]
    assert last["recs"]["summary"] == "전화 한 통짜리"
    c.post("/gtd/api/chat", json={"id": TID, "text": "이번 주 안에 할래요"})
    p, model = fake["prompts"][-1]
    assert model == "sonnet" and "이번 주 안에 할래요" in p and "치과에 전화" not in p.split("지금까지 대화")[0]
    item = c.get(f"/gtd/api/item/{TID}").json()
    assert [m["role"] for m in item["chat"]] == ["assistant", "user", "assistant"]


def test_모델_설정은_허용값만_쓴다(fake):
    c = fake["client"]
    c.post("/settings/save", data={"gtd_model": "opus"})
    c.post("/gtd/api/chat", json={"id": TID})
    assert fake["prompts"][-1][1] == "opus"
    c.post("/settings/save", data={"gtd_model": "gpt-9"})
    c.post("/gtd/api/chat", json={"id": TID})
    assert fake["prompts"][-1][1] == "sonnet"


def test_다음_행동은_제목을_바꾸고_옮기며_되돌리면_원래대로(fake):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": TID, "action": "next_action", "title": "치과에 전화하기",
                                     "to": "project:U10"}).json()
    assert r["ok"] and fake["st"][TID]["name"] == "치과에 전화하기" and fake["st"][TID]["project"] == "U10"
    u = c.post(f"/gtd/api/undo/{r['action']['id']}").json()
    assert u["ok"] and u["action"]["undone"]
    assert fake["st"][TID]["name"] == "치과 예약" and fake["st"][TID]["list"] == "Inbox"
    # 같은 처리를 두 번 되돌리지 않는다
    assert c.post(f"/gtd/api/undo/{r['action']['id']}").status_code == 404


def test_옮기기에_실패하면_바꾼_제목도_되돌리고_기록하지_않는다(fake):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": TID, "action": "next_action", "title": "새 제목",
                                     "to": "project:없는곳"})
    assert r.status_code == 502 and "없는 프로젝트" in r.json()["error"]
    assert fake["st"][TID]["name"] == "치과 예약"
    assert c.get("/gtd/api/history").json()["items"] == []


def test_완료_되돌리기는_다시_연다(fake):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": TID, "action": "complete"}).json()
    assert fake["st"][TID]["status"] == "completed"
    # 이미 완료된 것은 다시 처리하지 않는다
    assert c.post("/gtd/api/act", json={"id": TID, "action": "someday"}).status_code == 409
    c.post(f"/gtd/api/undo/{r['action']['id']}")
    assert fake["st"][TID]["status"] == "open" and ("reopen", TID) in fake["calls"]


def test_다음_행동_추가는_프로젝트에만_되고_되돌리면_새_할_일을_버린다(fake):
    c = fake["client"]
    assert c.post("/gtd/api/act", json={"id": TID, "action": "add_next", "title": "x"}).status_code == 502
    r = c.post("/gtd/api/act", json={"id": PID, "action": "add_next", "title": "상자 사기"}).json()
    assert ("add", "상자 사기", "--to", "이사 준비") in fake["calls"]
    c.post(f"/gtd/api/undo/{r['action']['id']}")
    assert ("trash", "NewTodo123456") in fake["calls"]


def test_넘김은_Things_를_건드리지_않는다(fake):
    c = fake["client"]
    assert c.post("/gtd/api/act", json={"id": TID, "action": "skip"}).json()["ok"]
    assert fake["calls"] == []


def test_잘못된_요청은_400(fake):
    c = fake["client"]
    assert c.post("/gtd/api/act", json={"id": "../x", "action": "complete"}).status_code == 400
    assert c.post("/gtd/api/act", json={"id": TID, "action": "rm -rf"}).status_code == 400
    assert c.post("/gtd/api/act", json={"id": TID, "action": "move", "to": "어디"}).status_code == 400
    assert c.post("/gtd/api/act", json={"id": TID, "action": "set_when", "date": "내일"}).status_code == 400
    assert c.post("/gtd/api/act", content=b"[1,2]", headers={"Content-Type": "application/json"}).status_code == 400
    assert c.get("/gtd/api/item/..%2F..").status_code in (400, 404)


def test_어제_처리는_되돌릴_수_없다(fake, conn):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": TID, "action": "someday"}).json()
    conn.execute("UPDATE gtd_action SET day = '2020-01-01' WHERE id = ?", (r["action"]["id"],))
    conn.commit()
    assert c.post(f"/gtd/api/undo/{r['action']['id']}").status_code == 409


def test_통계는_Logbook_완료와_탭_처리를_주별로_묶는다(fake, monkeypatch):
    c = fake["client"]
    now = gtd.now_kst()
    monday = now - timedelta(days=now.weekday())
    last_week = (monday - timedelta(days=3)).replace(hour=0, minute=30)   # 한국 시각 새벽(UTC 로는 전날)
    rows = [("L1", "책 반납", monday.timestamp(), "completed"),
            ("L2", "보고서", last_week.timestamp(), "completed"),
            ("L3", "취소한 일", monday.timestamp(), "canceled")]
    monkeypatch.setattr(gtd, "logbook", lambda: (rows, "db"))
    gtd_routes._log_state["at"] = 0.0
    c.post("/gtd/api/act", json={"id": TID, "action": "someday"})
    d = c.get("/gtd/api/stats?refresh=1").json()
    assert d["ok"] and len(d["weeks"]) == 12
    this, prev = d["weeks"][-1], d["weeks"][-2]
    assert this["complete"] == 1 and this["someday"] == 1 and this["total"] == 2
    assert prev["complete"] == 1, "한국 시각 기준 주로 묶어야 한다"
    assert d["this_week"] == 2 and d["last_week"] == 1
    assert d["inbox"] == [] or isinstance(d["inbox"], list)


def test_내역은_검색_종류_걸러내기와_완료_중복_제거(fake, monkeypatch):
    c = fake["client"]
    rows = [(TID, "치과 예약", time.time(), "completed"), ("L9", "우유 사기", time.time(), "completed")]
    monkeypatch.setattr(gtd, "logbook", lambda: (rows, "db"))
    gtd_routes._log_state["at"] = 0.0
    c.post("/gtd/api/act", json={"id": TID, "action": "complete"})
    gtd_routes._log_state["at"] = 0.0
    items = c.get("/gtd/api/history").json()["items"]
    assert sorted((x["src"], x["title"]) for x in items) == [("gtd", "치과 예약"), ("things", "우유 사기")]
    assert [x["title"] for x in c.get("/gtd/api/history?q=우유").json()["items"]] == ["우유 사기"]
    assert c.get("/gtd/api/history?kind=someday").json()["items"] == []
    assert c.get("/gtd/api/history?q=%25").json()["items"] == []


def test_split_reply_JSON_없으면_본문만():
    body, recs, summary = gtd.split_reply("그냥 넘어가셔도 됩니다.")
    assert body == "그냥 넘어가셔도 됩니다." and recs == [] and summary == ""
    body, recs, _ = gtd.split_reply('끝 {"recs": [{"action": "trash", "label": "버리기"}]}')
    assert body == "끝" and recs == [{"action": "trash", "label": "버리기"}]


def test_location_of():
    assert gtd.location_of({"project": "U10", "list": "Anytime"}) == "project:U10"
    assert gtd.location_of({"list": "Inbox", "area": None}) == "list:Inbox"
    assert gtd.location_of({"list": "Anytime", "area": "2. Area"}) == "area:2. Area"
    assert gtd.location_of({"list": "Upcoming"}) == "list:Anytime"


def test_화면이_뜬다(fake):
    r = fake["client"].get("/gtd")
    assert r.status_code == 200 and "gtd.js?v=" in r.text and 'href="/gtd"' in r.text


def test_뒤에_또_처리했으면_앞의_것은_되돌리지_않는다(fake):
    c = fake["client"]
    a1 = c.post("/gtd/api/act", json={"id": TID, "action": "someday"}).json()["action"]["id"]
    a2 = c.post("/gtd/api/act", json={"id": TID, "action": "move", "to": "project:U30"}).json()["action"]["id"]
    assert c.post(f"/gtd/api/undo/{a1}").status_code == 409
    assert c.post(f"/gtd/api/undo/{a2}").json()["ok"]
    assert c.post(f"/gtd/api/undo/{a1}").json()["ok"]
    assert fake["st"][TID]["list"] == "Inbox"


def test_처리_뒤_Things_에서_제목을_고쳤으면_되돌리지_않는다(fake):
    c = fake["client"]
    a = c.post("/gtd/api/act", json={"id": TID, "action": "next_action", "title": "전화하기",
                                     "to": "project:U10"}).json()["action"]["id"]
    fake["st"][TID]["name"] = "손으로 고친 제목"
    assert c.post(f"/gtd/api/undo/{a}").status_code == 409
    assert fake["st"][TID]["name"] == "손으로 고친 제목"


def test_날짜가_잡혀_있던_것은_되돌릴_때_날짜도_되살린다(fake):
    c = fake["client"]
    future = (gtd.now_kst() + timedelta(days=3)).date()
    fake["st"][TID].update(list="Upcoming", activation=f"{(future - timedelta(days=1)).isoformat()}T15:00:00.000Z")
    a = c.post("/gtd/api/act", json={"id": TID, "action": "someday"}).json()["action"]["id"]
    c.post(f"/gtd/api/undo/{a}")
    assert ("set-when", TID, future.isoformat()) in fake["calls"]


def test_완료된_할_일은_휴지통으로도_보내지_않는다(fake):
    fake["st"][TID]["status"] = "completed"
    assert fake["client"].post("/gtd/api/act", json={"id": TID, "action": "trash"}).status_code == 409


def test_새_할_일_id_를_모르면_되돌렸다고_적지_않는다(fake, monkeypatch):
    c = fake["client"]
    orig = gtd.things_cmd
    monkeypatch.setattr(gtd, "things_cmd", lambda *a: {"ok": True} if a[0] == "add" else orig(*a))
    a = c.post("/gtd/api/act", json={"id": PID, "action": "add_next", "title": "상자 사기"}).json()["action"]["id"]
    r = c.post(f"/gtd/api/undo/{a}")
    assert r.status_code == 502 and "직접 지워" in r.json()["error"]


def test_같은_이름_프로젝트가_둘이면_옮기지_않는다(fake, monkeypatch):
    monkeypatch.setattr(gtd, "projects_and_areas", lambda: {"projects": ["집", "집"], "areas": []})
    r = fake["client"].post("/gtd/api/act", json={"id": TID, "action": "move", "to": "project:집"})
    assert r.status_code == 502 and fake["calls"] == []


def test_기록_저장에_실패하면_Things_를_원래대로_돌린다(fake, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(gtd_routes, "_record", boom)
    r = fake["client"].post("/gtd/api/act", json={"id": TID, "action": "complete"})
    assert r.status_code == 500 and "원래대로 돌렸습니다" in r.json()["error"]
    assert fake["st"][TID]["status"] == "open"


def test_처리_뒤_Things_에서_옮겼으면_되돌리지_않는다(fake):
    c = fake["client"]
    a = c.post("/gtd/api/act", json={"id": TID, "action": "someday"}).json()["action"]["id"]
    fake["st"][TID].update(list="Anytime")
    assert c.post(f"/gtd/api/undo/{a}").status_code == 409
    assert fake["st"][TID]["list"] == "Anytime"


def test_상담_요약은_기록과_Things_메모_끝에_남고_되돌리면_메모도_원래대로(fake):
    c = fake["client"]
    fake["st"][TID]["notes"] = "원래 메모"
    r = c.post("/gtd/api/act", json={"id": TID, "action": "complete",
                                     "summary": "전화로 바로 예약해서  완료\n처리"}).json()
    assert r["ok"] and not r["warn"]
    notes = fake["st"][TID]["notes"]
    assert notes.startswith("원래 메모\n[") and notes.endswith("처리] 전화로 바로 예약해서 완료 처리")
    # 요약은 처리 내역에 보이고 검색된다
    h = c.get("/gtd/api/history?q=바로 예약").json()["items"]
    assert len(h) == 1 and h[0]["summary"] == "전화로 바로 예약해서 완료 처리"
    c.post(f"/gtd/api/undo/{r['action']['id']}")
    assert fake["st"][TID]["notes"] == "원래 메모" and fake["st"][TID]["status"] == "open"


def test_요약_없이_직접_처리하거나_휴지통이면_메모를_건드리지_않는다(fake):
    c = fake["client"]
    c.post("/gtd/api/act", json={"id": TID, "action": "someday"})
    c.post("/gtd/api/act", json={"id": PID, "action": "trash", "summary": "필요 없어 버림"})
    assert not [x for x in fake["calls"] if x[0] == "set-notes"]


def test_처리_뒤_메모를_고쳤으면_되돌릴_때_메모는_두고_처리만_되돌린다(fake):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": TID, "action": "move", "to": "project:U30",
                                     "summary": "30분 일로 옮김"}).json()
    fake["st"][TID]["notes"] += "\n내가 더 적음"
    assert c.post(f"/gtd/api/undo/{r['action']['id']}").json()["ok"]
    assert fake["st"][TID]["notes"].endswith("내가 더 적음") and fake["st"][TID]["list"] == "Inbox"


def test_메모를_고쳐_되돌리기에서_남기면_알려_준다(fake):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": TID, "action": "someday", "summary": "언젠가로"}).json()
    fake["st"][TID]["notes"] = "다르게 고침"
    u = c.post(f"/gtd/api/undo/{r['action']['id']}").json()
    assert u["ok"] and "요약 줄은 그대로" in u["warn"] and fake["st"][TID]["notes"] == "다르게 고침"



def test_수시는_Things_순서대로_보이고_했음_처리는_없다(fake):
    c = fake["client"]
    rec = c.get("/gtd/api/candidates").json()["recurring"]
    assert [x["id"] for x in rec] == [f"ReCu{i:08d}" for i in range(3)] and "last_done" not in rec[0]
    assert c.post("/gtd/api/act", json={"id": "ReCu00000001", "action": "recurring_done"}).status_code == 400
    assert "recurring" not in c.get("/gtd/api/stats").json()["kinds"]


def test_수시_목록을_추가_고치기_삭제한다(fake):
    c = fake["client"]
    rid = "ReCu00000001"
    fake["st"][rid] = {"ok": True, "id": rid, "kind": "todo", "name": "글감정리", "notes": "옛 메모", "status": "open",
                       "tags": "", "project": "🔁 수시", "area": None, "list": "Someday"}
    r = c.post("/gtd/api/recurring", json={"op": "add", "title": "  영어 듣기 ", "notes": "출퇴근"}).json()
    assert r["ok"] and r["item"]["title"] == "영어 듣기"
    assert fake["calls"][-1] == ("add", "영어 듣기", "--to", "🔁 수시", "--notes", "출퇴근")
    r = c.post("/gtd/api/recurring", json={"op": "edit", "id": rid, "title": "글감 정리", "notes": "옛 메모"}).json()
    assert r["ok"] and ("rename", rid, "글감 정리") in fake["calls"]
    assert not any(x[0] == "set-notes" for x in fake["calls"])       # 메모가 그대로면 쓰지 않는다
    assert c.post("/gtd/api/recurring", json={"op": "trash", "id": rid}).json()["ok"]
    assert fake["calls"][-1] == ("trash", rid)
    # 수시가 아닌 할 일, 빈 제목, '-' 로 시작하는 제목, 모르는 op 는 거절
    assert c.post("/gtd/api/recurring", json={"op": "trash", "id": TID}).status_code == 409
    assert c.post("/gtd/api/recurring", json={"op": "add", "title": " "}).status_code == 400
    assert c.post("/gtd/api/recurring", json={"op": "add", "title": "--to x"}).status_code == 400
    assert c.post("/gtd/api/recurring", json={"op": "done", "id": rid}).status_code == 400


def test_후보는_마지막_자료를_바로_주고_force_일_때만_새로_읽는다(monkeypatch, real_stubbed, fresh_db):
    n = {"pick": 0}

    def pick():
        n["pick"] += 1
        return {"inbox": [{"id": "A" * 22}], "stalled": [], "stale": []}, "db"
    monkeypatch.setattr(gtd, "_load_pick", pick)
    monkeypatch.setattr(gtd, "_load_extra", lambda: {"today": [], "projects": [], "recurring": [
        {"rule": "recurring", "id": "R" * 22, "title": "글감", "where": "🔁 수시", "notes": "", "cts": 0, "mts": 0}]})
    monkeypatch.setattr(gtd, "_cand_cache", {"at": 0.0, "data": None})
    real = real_stubbed["gtd.candidates"]
    assert real()["age"] == 0 and n["pick"] == 1          # 처음 한 번은 읽는다
    assert real()["age"] <= 1 and n["pick"] == 1          # 다음은 읽지 않고 바로
    gtd.drop_cache()
    assert real()["age"] > 600 and n["pick"] == 1         # Things 에 쓴 뒤엔 '오래됨' 표시만(화면이 뒤에서 force)
    gtd.patch_recurring(lambda L: L.append({"id": "N" * 22, "title": "새 일"}))
    assert [x["id"] for x in real()["groups"]["recurring"]] == ["R" * 22, "N" * 22]
    # 서버를 다시 켜도 파일에서 바로 보인다
    monkeypatch.setattr(gtd, "_cand_cache", {"at": 0.0, "data": None})
    assert len(real()["groups"]["recurring"]) == 2 and n["pick"] == 1
    assert real(force=True)["age"] == 0 and n["pick"] == 2


def test_도서_반납은_앱이_기억한_id_로도_뺀다(fake, monkeypatch):
    monkeypatch.setattr(gtd_routes, "_library_ids", lambda: {"ToDay1234567"})
    d = fake["client"].get("/gtd/api/candidates").json()
    assert [x["id"] for x in d["daily"]] == [TID]


def test_프로젝트_남은_할_일을_target_으로_처리하고_되돌린다(fake):
    c = fake["client"]
    kid = "KiDs12345678"
    fake["st"][kid] = {"ok": True, "id": kid, "kind": "todo", "name": "상자 사기", "notes": "", "status": "open",
                       "tags": "", "project": "이사 준비", "area": None, "list": "Anytime"}
    fake["st"][PID]["open_todos"] = [{"id": kid, "name": "상자 사기"}]
    r = c.post("/gtd/api/act", json={"id": PID, "action": "set_when", "date": "2099-01-05", "target": kid}).json()
    assert r["ok"] and r["action"]["things_id"] == kid and r["action"]["title"] == "상자 사기"
    assert fake["st"][kid]["activation"].startswith("2099-01-05")
    # 그 프로젝트의 할 일이 아니면 거절
    assert c.post("/gtd/api/act", json={"id": PID, "action": "complete", "target": TID}).status_code == 409
    assert c.post(f"/gtd/api/undo/{r['action']['id']}").json()["ok"]


def test_프로젝트에_날짜_붙여_할_일_추가(fake):
    c = fake["client"]
    r = c.post("/gtd/api/act", json={"id": PID, "action": "add_next", "title": "견적 받기", "date": "2099-02-01"}).json()
    assert r["ok"] and ("add", "견적 받기", "--to", "이사 준비", "--when", "2099-02-01") in fake["calls"]
    assert c.post("/gtd/api/act", json={"id": PID, "action": "add_next", "title": "x",
                                        "date": "2099-02-31"}).status_code == 400


def test_메뉴_배지는_회차에서_처리_안_한_수(fake):
    c = fake["client"]
    c.get("/gtd/api/candidates")             # 후보를 읽으면 배지 자료도 새로
    assert gtd_routes.gtd_today_count() == 2   # 치과 예약 + 오늘 할 일(책 반납일정 제외)
    assert c.post("/gtd/api/act", json={"id": TID, "action": "complete"}).json()["ok"]
    assert gtd_routes.gtd_today_count() == 1   # 처리하면 바로 준다
    page = c.get("/gtd").text
    assert 'class="nav-badge gtd-badge"' in page and "오늘 처리할 일 1건" in page


def test_대화_처리는_chat_으로_남고_배지와_요약_숫자가_같이_준다(fake):
    c = fake["client"]
    c.get("/gtd/api/candidates")
    assert c.get("/gtd/api/summary").json()["today"] == 2
    r = c.post("/gtd/api/act", json={"id": TID, "action": "complete", "source": "chat",
                                     "summary": "대화에서 끝냄"}).json()
    assert r["ok"] and r["action"]["source"] == "chat"
    assert c.get("/gtd/api/summary").json()["today"] == 1
    h = c.get("/gtd/api/history").json()["items"]
    assert h[0]["src"] == "chat" and h[0]["undoable"]
    # 모르는 source 는 tab 으로 본다
    c.post(f"/gtd/api/undo/{r['action']['id']}")
    r2 = c.post("/gtd/api/act", json={"id": TID, "action": "complete", "source": "x"}).json()
    assert r2["action"]["source"] == "tab"


def test_CLI_는_같은_API_로_목록_처리_되돌리기를_한다(fake, monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "gtd_cli", Path(__file__).resolve().parent.parent / "scripts" / "gtd_cli.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    c = fake["client"]

    def call(method, path, body=None, timeout=150):
        r = c.request(method, path, json=body)
        d = r.json()
        if r.status_code >= 400 or not d.get("ok", True):
            raise cli.CliError(d.get("error") or f"HTTP {r.status_code}")
        return d
    monkeypatch.setattr(cli, "call", call)
    out = cli.cmd_list(["회차"], {})
    assert out.startswith("[회차] 남은 2건") and TID in out and "책 반납일정" not in out
    assert "[프로젝트]" in cli.cmd_list(["all"], {})
    msg = cli.cmd_act([TID, "완료"], {"summary": "대화에서 처리"})
    assert msg.startswith("성공 #") and fake["st"][TID]["status"] == "completed"
    aid = int(msg.split("#")[1].split()[0])
    assert "대화" in cli.cmd_today([], {})
    # 회차에서 찾은 할 일이라 회차 묶음으로 남고, 목록에서는 빠진다
    assert c.get("/gtd/api/candidates").json()["done_list"][-1]["grp"] == "daily"
    assert cli.cmd_list(["회차"], {}).startswith("[회차] 남은 1건 · 오늘 처리 1건")
    assert cli.cmd_undo([str(aid)], {}).startswith("되돌림")
    assert fake["st"][TID]["status"] == "open"
    with pytest.raises(cli.CliError):
        cli.cmd_act([TID, "없는처리"], {})
    assert cli.main(["list", "없는묶음"]) == 2
    cli.cmd_act([PID, "추가"], {"title": "반납일 보기", "check": True})
    add = [x for x in fake["calls"] if x[0] == "add"][-1]
    assert add[add.index("--tags") + 1] == "확인용"


def test_삭제된_할_일은_409_로_이미_삭제라고_알린다(fake):
    fake["st"][TID]["list"] = "Trash"
    r = fake["client"].post("/gtd/api/act", json={"id": TID, "action": "complete"})
    assert r.status_code == 409 and "삭제" in r.json()["error"]


def test_남은_할_일이_있는_프로젝트를_완료하면_되돌릴_때_할_일도_다시_연다(fake):
    c = fake["client"]
    kid = "KiDs12345678"
    fake["st"][kid] = {"ok": True, "id": kid, "kind": "todo", "name": "상자 사기", "notes": "", "status": "open",
                       "tags": "", "project": "이사 준비", "area": None, "list": None}
    fake["st"][PID]["open_todos"] = [{"id": kid, "name": "상자 사기"}]
    r = c.post("/gtd/api/act", json={"id": PID, "action": "complete", "grp": "projects"}).json()
    assert r["ok"] and "남은 할 일 1건도 완료" in r["action"]["detail"] and r["action"]["grp"] == "projects"
    fake["st"][kid]["status"] = "completed"          # Things 는 프로젝트와 함께 남은 할 일도 완료한다
    assert c.post(f"/gtd/api/undo/{r['action']['id']}").json()["ok"]
    assert ("reopen", PID, kid) in fake["calls"]
    assert fake["st"][PID]["status"] == "open" and fake["st"][kid]["status"] == "open"


def test_프로젝트_안_할_일_처리는_그_프로젝트_묶음으로_남는다(fake):
    c = fake["client"]
    kid = "KiDs12345678"
    fake["st"][kid] = {"ok": True, "id": kid, "kind": "todo", "name": "상자 사기", "notes": "", "status": "open",
                       "tags": "", "project": "이사 준비", "area": None, "list": None}
    fake["st"][PID]["open_todos"] = [{"id": kid, "name": "상자 사기"}]
    r = c.post("/gtd/api/act", json={"id": PID, "action": "complete", "target": kid}).json()
    assert r["action"]["grp"] == f"projects/{PID}" and r["action"]["things_id"] == kid


def test_확인용_체크는_새_할_일에_태그를_붙인다(fake):
    c = fake["client"]
    c.post("/gtd/api/act", json={"id": PID, "action": "add_next", "title": "반납일 보기", "check_only": True})
    add = [a for a in fake["calls"] if a[0] == "add"][-1]
    assert add[add.index("--tags") + 1] == "확인용"
    c.post("/gtd/api/act", json={"id": PID, "action": "add_next", "title": "짐 싸기"})
    assert "--tags" not in [a for a in fake["calls"] if a[0] == "add"][-1]
    c.post("/gtd/api/recurring", json={"op": "add", "title": "카드 결제일 보기", "check_only": True})
    add = [a for a in fake["calls"] if a[0] == "add"][-1]
    assert add[add.index("--tags") + 1] == "확인용"


def test_제안_묶음에_Inbox_오늘의_2건이_하루_고정으로_붙는다(fake, monkeypatch):
    import time as _t
    from app.db import get_conn
    now = _t.time()
    ib = fake["groups"]["inbox"]
    ib += [{"rule": "inbox", "id": f"InBx{i:08d}", "title": f"인박스 {i}", "where": "Inbox", "notes": "",
            "cts": now, "mts": now, "tags": ""} for i in range(4)]
    ib.append({"rule": "inbox", "id": "ChkOnly12345", "title": "카드 결제일", "where": "Inbox", "notes": "",
               "cts": now, "mts": now, "tags": "확인용"})
    c = fake["client"]
    today = gtd_routes._today()
    old = (gtd.now_kst().date() - timedelta(days=3)).isoformat()
    with get_conn() as conn:   # 3일 전에 뽑힌 것은 다시 안 뽑는다
        conn.executemany("INSERT INTO gtd_inbox_pick (day, things_id) VALUES (?, ?)",
                         [(old, TID), (old, "InBx00000000"), (old, "InBx00000001")])
    d = c.get("/gtd/api/candidates").json()
    picks = [x for x in d["suggest"] if x.get("pick")]
    assert {x["id"] for x in picks} == {"InBx00000002", "InBx00000003"}      # 확인용·최근 뽑힌 것 제외
    assert d["counts"]["suggest"] == len(d["suggest"])
    assert {x["id"] for x in d["inbox"] if x.get("pick")} == {"InBx00000002", "InBx00000003"}
    monkeypatch.setattr(gtd_routes.random, "sample", lambda pool, k: pytest.fail("그날은 다시 뽑지 않는다"))
    assert {x["id"] for x in c.get("/gtd/api/candidates").json()["suggest"] if x.get("pick")} == {x["id"] for x in picks}
    # 제안 묶음에서 처리하면 그 묶음 맨 아래(done_list grp=suggest), Inbox 목록에서도 빠진다
    fake["st"]["InBx00000002"] = dict(fake["st"][TID], id="InBx00000002", name="인박스 2")
    assert c.post("/gtd/api/act", json={"id": "InBx00000002", "action": "skip", "grp": "suggest"}).json()["ok"]
    d = c.get("/gtd/api/candidates").json()
    assert d["done_list"][-1]["grp"] == "suggest" and "InBx00000002" not in [x["id"] for x in d["inbox"]]
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM gtd_inbox_pick WHERE day = ?", (today,)).fetchone()[0] == 2


def test_끌어서_바꾼_순서가_저장되고_새_항목은_맨_아래_사라진_것은_정리(fake):
    import time as _t
    from app.db import get_conn
    c = fake["client"]
    ids = [x["id"] for x in c.get("/gtd/api/candidates").json()["recurring"]]
    assert ids == ["ReCu00000000", "ReCu00000001", "ReCu00000002"]
    new = [ids[2], ids[0], ids[1]]
    assert c.post("/gtd/api/order", json={"grp": "recurring", "ids": new}).json()["ok"]
    assert [x["id"] for x in c.get("/gtd/api/candidates").json()["recurring"]] == new
    # 새 항목은 맨 아래, 사라진 항목은 순서 표에서 지운다
    rec = fake["groups"]["recurring"]
    rec.insert(0, {"rule": "recurring", "id": "ReCuNEW00000", "title": "새 수시", "where": "🔁 수시", "notes": "",
                   "cts": _t.time(), "mts": _t.time()})
    rec[:] = [x for x in rec if x["id"] != ids[0]]
    assert [x["id"] for x in c.get("/gtd/api/candidates").json()["recurring"]] == [ids[2], ids[1], "ReCuNEW00000"]
    with get_conn() as conn:
        left = {r[0] for r in conn.execute("SELECT item_id FROM gtd_order WHERE grp = 'recurring'")}
    assert left == {ids[2], ids[1]}
    # 회차도 같은 방식(묶음마다 따로)
    c.post("/gtd/api/order", json={"grp": "daily", "ids": ["ToDay1234567", TID]})
    assert [x["id"] for x in c.get("/gtd/api/candidates").json()["daily"]] == ["ToDay1234567", TID]
    # 잘못된 묶음·id 는 거절
    assert c.post("/gtd/api/order", json={"grp": "x", "ids": []}).status_code == 400
    assert c.post("/gtd/api/order", json={"grp": "inbox", "ids": ["../x"]}).status_code == 400


def test_순서에_빈틈이_있어도_새_항목은_맨_아래(fake):
    from app.db import get_conn
    c = fake["client"]
    with get_conn() as conn:     # 지운 자리 때문에 pos 가 듬성듬성(0, 7)
        conn.executemany("INSERT INTO gtd_order (grp, item_id, pos) VALUES ('recurring', ?, ?)",
                         [("ReCu00000002", 0), ("ReCu00000000", 7)])
    assert [x["id"] for x in c.get("/gtd/api/candidates").json()["recurring"]] == \
        ["ReCu00000002", "ReCu00000000", "ReCu00000001"]


def test_things_py_결과_JSON_은_메모_속_줄_구분자에도_한_덩어리로_읽는다(monkeypatch):
    """U+2028·U+0085 가 든 메모를 set-notes 하면 성공 JSON 이 str.splitlines() 로 잘려 실패로 읽혔다(처리 #7)."""
    import json as _j
    import subprocess as _sp
    val = "첫 줄 둘째\u0085셋째\n넷째"
    ok_line = _j.dumps({"ok": True, "op": "set-notes", "id": "X", "value": val}, ensure_ascii=False)
    assert " " in ok_line          # ensure_ascii=False 는 이 글자를 이스케이프하지 않는다
    assert gtd._last_json(ok_line)["ok"] is True
    assert gtd._last_json("경고 한 줄\n" + ok_line)["ok"] is True          # 앞에 다른 줄이 있어도 마지막 줄
    assert gtd._last_json('{"ok": false, "error": "없음"}') == {"ok": False, "error": "없음"}
    assert gtd._last_json("execution error: 실패") == {}                   # JSON 이 아니면 실패로
    assert gtd._last_json("[1, 2]") == {} and gtd._last_json("") == {}
    # 진짜 things_cmd 로(subprocess 만 가짜) 성공 JSON 이 성공으로 읽히는지
    import sys as _sys
    REAL = _sys.modules["conftest"].REAL  # pytest 가 이미 올린 conftest (다시 import 하면 DB 경로 고정이 풀린다)

    class R:
        returncode, stderr = 0, ""
        stdout = ok_line + "\n"
    monkeypatch.setattr(_sp, "run", lambda *a, **k: R())
    monkeypatch.setattr(gtd, "drop_cache", lambda: None)
    assert REAL["gtd.things_cmd"]("set-notes", "X", val)["ok"] is True
