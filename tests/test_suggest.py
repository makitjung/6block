# 제안 시험: suggest_store 중복·거절 기억, GTD 탭 제안 묶음의 넣기·안 함·되돌리기·통계, 옛 /suggest 주소 이동
import pytest

import app.config as cfg
import app.integrations.gtd as gtd
from app import suggest_store


def _db():
    return suggest_store.connect(cfg.DB_PATH.parent / "suggest.db")


def _seed(title="회로 기출 풀기", when=""):
    conn = _db()
    conn.execute("DELETE FROM suggestion")
    conn.commit()
    suggest_store.add(conn, "2026-12-18", [{"title": title, "reason": "시험이 다가옴", "source": "장기표", "when": when}])
    sid = conn.execute("SELECT id FROM suggestion").fetchone()[0]
    conn.close()
    return sid


def _status(sid):
    conn = _db()
    try:
        return conn.execute("SELECT status FROM suggestion WHERE id = ?", (sid,)).fetchone()[0]
    finally:
        conn.close()


@pytest.fixture
def things(monkeypatch, client):
    """가짜 Things: add 는 새 id 를 주고, 넣은 할 일을 기억한다."""
    st, calls = {}, []

    def cmd(*args):
        calls.append(args)
        if args[0] == "add":
            if "--to" in args and args[args.index("--to") + 1] == "없는곳":
                raise gtd.GtdError("Things 쓰기 실패: 없는 프로젝트")
            nid = f"NewTodo{len(st) + 1:06d}"
            st[nid] = {"id": nid, "name": args[1], "status": "open", "list": "Inbox"}
            return {"ok": True, "id": nid}
        if args[0] == "trash":
            st[args[1]]["list"] = "Trash"
        return {"ok": True}

    monkeypatch.setattr(gtd, "things_cmd", cmd)
    monkeypatch.setattr(gtd, "snapshot", lambda tid: dict(st[tid]) if tid in st else None)
    monkeypatch.setattr(gtd, "projects_and_areas", lambda: {"projects": ["U10", "U30"], "areas": ["🔝다음행동"]})
    return st, calls


def test_add_skips_duplicate_and_rejected():
    sid = _seed("회로 기출 풀기")
    conn = _db()
    assert suggest_store.decide(conn, sid, "rejected")
    # 띄어쓰기만 다른 같은 제목은 다시 들어오지 않는다
    assert suggest_store.add(conn, "2026-12-19", [{"title": "회로기출 풀기!"}]) == 0
    assert suggest_store.add(conn, "2026-12-19", [{"title": "제어 1장 읽기"}, {"title": ""}]) == 1
    assert not suggest_store.decide(conn, sid, "accepted")   # 이미 처리된 것은 못 바꾼다
    assert suggest_store.restore(conn, sid) and not suggest_store.restore(conn, sid)
    conn.close()


def test_old_address_goes_to_gtd(client):
    _seed()
    r = client.get("/suggest", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/gtd?g=suggest"
    page = client.get("/gtd").text
    assert 'data-g="suggest"' in page and 'href="/suggest"' not in page


def test_candidates_include_suggestions(client, things):
    sid = _seed(when="2099-01-02")
    d = client.get("/gtd/api/candidates").json()
    assert d["counts"]["suggest"] == 1
    card = d["suggest"][0]
    assert card["id"] == f"sg{sid}" and card["rule"] == "suggest" and card["when_hint"] == "2099-01-02"
    it = client.get(f"/gtd/api/item/sg{sid}").json()
    assert it["item"]["kind"] == "suggest" and it["item"]["notes"] == "시험이 다가옴"


def test_accept_to_inbox_with_date_then_undo(client, things):
    st, calls = things
    sid = _seed(when="2099-01-02")
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "to": "inbox",
                                          "date": "2099-01-02"}).json()
    assert r["ok"] and r["action"]["action"] == "accept"
    add = calls[0]
    assert add[1] == "회로 기출 풀기" and "--when" in add and "2099-01-02" in add and "--to" not in add
    assert "시험이 다가옴" in add[add.index("--notes") + 1]
    assert _status(sid) == "accepted"
    assert client.get("/gtd/api/candidates").json()["counts"]["suggest"] == 0
    # 같은 제안을 또 누르면 거절(두 번 들어가지 않음)
    assert client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept"}).status_code == 409
    stats = client.get("/gtd/api/stats").json()
    assert stats["weeks"][-1]["suggest"] == 1 and "suggest" in stats["kinds"]
    hist = client.get("/gtd/api/history?kind=suggest").json()["items"]
    assert len(hist) == 1 and hist[0]["kind"] == "제안 → Things"
    u = client.post(f"/gtd/api/undo/{r['action']['id']}").json()
    assert u["ok"] and _status(sid) == "new"
    assert ("trash", "NewTodo000001") in calls


def test_accept_to_area_moves_and_renames(client, things):
    st, calls = things
    sid = _seed()
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "to": "area:🔝다음행동",
                                          "title": "회로 기출 3회분 풀기"}).json()
    assert r["ok"]
    assert calls[0][1] == "회로 기출 3회분 풀기"
    assert calls[1] == ("move", "NewTodo000001", "area:🔝다음행동")


def test_accept_past_date_dropped_and_failure_keeps_new(client, things):
    st, calls = things
    sid = _seed()
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "to": "project:없는곳"})
    assert r.status_code == 502 and _status(sid) == "new"
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "to": "project:U10",
                                          "date": "2000-01-01"}).json()
    assert r["ok"] and "--when" not in calls[-1] and calls[-1][-2:] == ("--to", "U10")


def test_reject_and_undo(client, things):
    st, calls = things
    sid = _seed()
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "reject"}).json()
    assert r["ok"] and _status(sid) == "rejected" and not calls
    assert client.post(f"/gtd/api/undo/{r['action']['id']}").json()["ok"]
    assert _status(sid) == "new"


def test_undo_refuses_when_todo_completed(client, things):
    st, calls = things
    sid = _seed()
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept"}).json()
    st["NewTodo000001"]["status"] = "completed"
    u = client.post(f"/gtd/api/undo/{r['action']['id']}")
    assert u.status_code == 502 and _status(sid) == "accepted"


def test_bad_suggestion_action_rejected(client, things):
    sid = _seed()
    # Things 할 일용 처리(complete 등)는 제안에 쓸 수 없다
    assert client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "complete"}).status_code == 400
    assert client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept",
                                             "to": "list:Someday"}).status_code == 400


def test_suggestion_chat_uses_suggest_prompt(client, things, monkeypatch):
    sid = _seed()
    seen = {}

    def fake_claude(prompt, model, timeout=150, system=gtd.SYSTEM):
        seen["system"], seen["prompt"] = system, prompt
        return ('넣는 게 좋겠습니다.\n```json\n{"recs":[{"action":"accept","label":"U30","to":"project:U30"},'
                '{"action":"complete"}],"summary":"넣기"}\n```')
    monkeypatch.setattr(gtd, "claude", fake_claude)
    d = client.post("/gtd/api/chat", json={"id": f"sg{sid}"}).json()
    assert d["ok"] and seen["system"] is gtd.SYSTEM_SUGGEST and "제안(JSON 자료)" in seen["prompt"]
    recs = d["chat"][-1]["recs"]["recs"]
    assert recs == [{"action": "accept", "label": "U30", "to": "project:U30"}]   # complete 는 걸러진다


def test_accept_with_summary_puts_line_in_new_notes(client, things):
    st, calls = things
    sid = _seed()
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "to": "project:U30",
                                          "summary": "30분짜리라 U30 에 넣음"}).json()
    assert r["ok"] and r["action"]["summary"] == "30분짜리라 U30 에 넣음"
    notes = calls[0][calls[0].index("--notes") + 1]
    assert notes.startswith("시험이 다가옴\n(6블록 제안") and notes.endswith("처리] 30분짜리라 U30 에 넣음")


def test_undo_refuses_when_title_changed_and_no_id_blocks_duplicate(client, things, monkeypatch):
    st, calls = things
    sid = _seed()
    r = client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept"}).json()
    st["NewTodo000001"]["name"] = "내가 고친 제목"
    assert client.post(f"/gtd/api/undo/{r['action']['id']}").status_code == 502
    assert _status(sid) == "accepted" and ("trash", "NewTodo000001") not in calls
    # 새 id 를 못 받아도 제안은 수락으로 적혀 다시 넣을 수 없다
    sid2 = _seed("제어 1장 읽기")
    monkeypatch.setattr(gtd, "things_cmd", lambda *a: {"ok": True})
    r2 = client.post("/gtd/api/act", json={"id": f"sg{sid2}", "action": "accept"}).json()
    assert r2["ok"] and _status(sid2) == "accepted"
    assert client.post(f"/gtd/api/undo/{r2['action']['id']}").status_code == 502


def test_impossible_date_rejected(client, things):
    sid = _seed()
    assert client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept",
                                             "date": "2026-99-99"}).status_code == 400


def _seed_check(check):
    conn = _db()
    conn.execute("DELETE FROM suggestion")
    conn.commit()
    suggest_store.add(conn, "2026-12-18", [{"title": "반납일 확인", "check": check}])
    sid = conn.execute("SELECT id FROM suggestion").fetchone()[0]
    conn.close()
    return sid


def _tagged(calls):
    add = [a for a in calls if a[0] == "add"][-1]
    return "--tags" in add and add[add.index("--tags") + 1] == "확인용"


def test_check_only_tag_follows_engine_or_choice(client, things):
    """엔진이 '확실'이면 '확인용' 태그, '애매'면 카드에 묻고(기본 태그 없음), 매킷이 고른 값이 먼저다(2026-12-20)."""
    st, calls = things
    sid = _seed_check("확실")
    card = next(x for x in client.get("/gtd/api/candidates").json()["suggest"] if x["id"] == f"sg{sid}")
    assert card["check_only"] == "yes"
    assert client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept"}).json()["ok"] and _tagged(calls)
    sid = _seed_check("애매")
    assert client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept"}).json()["ok"] and not _tagged(calls)
    sid = _seed_check("애매")
    client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "check_only": True})
    assert _tagged(calls)
    sid = _seed_check("확실")
    client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "check_only": False})
    assert not _tagged(calls)
    sid = _seed_check("아님")
    client.post("/gtd/api/act", json={"id": f"sg{sid}", "action": "accept", "check_only": "yes"})  # 참·거짓만 받는다
    assert not _tagged(calls)


def test_old_suggest_db_gets_check_column(tmp_path):
    import sqlite3
    p = tmp_path / "s.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE suggestion (id INTEGER PRIMARY KEY, made_date TEXT NOT NULL, title TEXT NOT NULL, reason TEXT,"
              " source TEXT, when_hint TEXT, status TEXT NOT NULL DEFAULT 'new', decided_at TEXT, key TEXT NOT NULL UNIQUE)")
    c.execute("INSERT INTO suggestion (made_date, title, key) VALUES ('2026-12-01', 'a', 'a')")
    c.commit(); c.close()
    conn = suggest_store.connect(p)
    assert conn.execute("SELECT check_only FROM suggestion").fetchone()[0] == ""
    conn.close()
