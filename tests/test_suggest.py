# 제안함(suggest_store·/suggest 탭) 시험: 중복·거절 기억, 수락 시 Things 실패면 제안 유지
import app.config as cfg
from app import suggest_store
from app.integrations import things


def _db():
    return suggest_store.connect(cfg.DB_PATH.parent / "suggest.db")


def _seed(title="회로 기출 풀기"):
    conn = _db()
    conn.execute("DELETE FROM suggestion")
    conn.commit()
    suggest_store.add(conn, "2026-12-18", [{"title": title, "reason": "r", "source": "장기표", "when": ""}])
    sid = conn.execute("SELECT id FROM suggestion").fetchone()[0]
    conn.close()
    return sid


def test_add_skips_duplicate_and_rejected():
    sid = _seed("회로 기출 풀기")
    conn = _db()
    assert suggest_store.decide(conn, sid, "rejected")
    # 띄어쓰기만 다른 같은 제목은 다시 들어오지 않는다
    assert suggest_store.add(conn, "2026-12-19", [{"title": "회로기출 풀기!"}]) == 0
    assert suggest_store.add(conn, "2026-12-19", [{"title": "제어 1장 읽기"}, {"title": ""}]) == 1
    assert not suggest_store.decide(conn, sid, "accepted")   # 이미 처리된 것은 못 바꾼다
    conn.close()


def test_page_and_reject(client):
    sid = _seed()
    r = client.get("/suggest")
    assert r.status_code == 200 and "회로 기출 풀기" in r.text
    r = client.post(f"/suggest/{sid}/reject", follow_redirects=False)
    assert r.status_code == 303
    conn = _db()
    assert conn.execute("SELECT status FROM suggestion WHERE id = ?", (sid,)).fetchone()[0] == "rejected"
    conn.close()


def test_accept_keeps_new_when_things_fails(client, monkeypatch):
    sid = _seed()
    monkeypatch.setattr(things, "add_todo", lambda t: False)
    client.post(f"/suggest/{sid}/accept", follow_redirects=False)
    conn = _db()
    assert conn.execute("SELECT status FROM suggestion WHERE id = ?", (sid,)).fetchone()[0] == "new"
    conn.close()
    monkeypatch.setattr(things, "add_todo", lambda t: True)
    client.post(f"/suggest/{sid}/accept", follow_redirects=False)
    conn = _db()
    assert conn.execute("SELECT status FROM suggestion WHERE id = ?", (sid,)).fetchone()[0] == "accepted"
    conn.close()
