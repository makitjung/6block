# 이관 처리됨 연동(passed_sync, gcal_write.mark_event_done) 시험. 구글·Things 는 부르지 않고 가짜로 끼운다.
import sqlite3

import pytest

import app.db as db
import app.integrations.gcal_write as gcal_write
import app.integrations.passed_sync as ps
import app.integrations.things_sync as things_sync
from app.common import today_str

TID = "AbCdEf1234567890"


class _Http(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.resp = type("R", (), {"status": status})()


class FakeCal:
    def __init__(self, events):
        self.events_, self.patches = events, []

    def events(self):
        return self

    def get(self, calendarId, eventId):
        def run():
            if eventId not in self.events_:
                raise _Http(404)
            return dict(self.events_[eventId])
        return type("C", (), {"execute": staticmethod(run)})

    def patch(self, calendarId, eventId, body):
        def run():
            self.patches.append((eventId, body))
            self.events_[eventId].update(body)
        return type("C", (), {"execute": staticmethod(run)})


@pytest.fixture
def fake(monkeypatch, client):
    f = FakeCal({"evt12345": {"summary": "할: 청소"}, "rec12345": {"summary": "주간", "recurrence": ["RRULE:FREQ=WEEKLY"]}})
    monkeypatch.setattr(gcal_write, "write_enabled", lambda which: True)
    monkeypatch.setattr(gcal_write, "calendar_id", lambda which: "events@test")
    monkeypatch.setattr(gcal_write, "_svc", lambda: f)
    return f


def _sync_db(tmp_path, event_id):
    p = tmp_path / "sync.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE sync_links (things_uuid TEXT, gcal_event_id TEXT)")
    c.execute("INSERT INTO sync_links VALUES (?, ?)", (TID, event_id))
    c.commit(); c.close()
    return p


def test_캘린더_제목_앞에_체크를_붙이고_두_번째는_그대로(fake):
    assert gcal_write.mark_event_done("evt12345@google.com@2026-12-23")["changed"] is True
    assert fake.events_["evt12345"]["summary"] == "✓ 할: 청소"
    r = gcal_write.mark_event_done("evt12345@google.com@2026-12-23")
    assert r == {"ok": True, "changed": False, "why": "이미 처리됨 표시"}
    assert len(fake.patches) == 1


def test_반복_일정과_없는_일정과_해시_id는_건드리지_않는다(fake):
    assert gcal_write.mark_event_done("rec12345@google.com@2026-12-23")["ok"] is False
    assert gcal_write.mark_event_done("nope1234@google.com@2026-12-23")["ok"] is False
    assert gcal_write.mark_event_done("h:0123456789abcdef")["ok"] is False
    assert fake.patches == []


def test_연결이_없으면_연결_없음(fake, tmp_path):
    r = ps.run(TID, "complete", sync_db=tmp_path / "없음.db")
    assert r["캘린더"]["status"] == "연결 없음" and r["6블록"]["status"] == "연결 없음"


def test_장부에_연결된_일정만_처리하고_두_번_해도_같다(fake, tmp_path):
    p = _sync_db(tmp_path, "evt12345@google.com@2026-12-23")
    a = ps.run(TID, "complete", sync_db=p)
    b = ps.run(TID, "complete", sync_db=p)
    assert a["캘린더"]["status"] == "✓ 붙임" and b["캘린더"]["status"] == "이미 처리됨 표시"
    assert fake.events_["evt12345"]["summary"] == "✓ 할: 청소"


def test_접기와_미루기는_캘린더를_건드리지_않는다(fake, tmp_path):
    p = _sync_db(tmp_path, "evt12345@google.com@2026-12-23")
    for act in ("drop", "when"):
        assert ps.run(TID, act, sync_db=p)["캘린더"]["status"].startswith("해당 없음")
    assert fake.patches == []


def test_한_곳이_실패해도_나머지는_진행(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "sync_sixblock", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    r = ps.run(TID, "complete", sync_db=_sync_db(tmp_path, "evt12345@google.com@2026-12-23"))
    assert r["6블록"]["ok"] is False and r["캘린더"]["status"] == "✓ 붙임"


def _slot_with_things(client):
    d = today_str()
    client.get(f"/day/{d}")
    with db.get_conn() as c:
        sid = c.execute("SELECT id FROM slots WHERE date = ? ORDER BY start_time LIMIT 1", (d,)).fetchone()[0]
        c.execute("UPDATE slots SET things_id = ? WHERE id = ?", (TID, sid))
    return sid


def test_6블록_완료는_기존_맞추기_경로를_부르고_접기는_연결만_푼다(client, monkeypatch, tmp_path):
    sid = _slot_with_things(client)
    calls = []
    monkeypatch.setattr(things_sync, "pull", lambda d, force=False: calls.append((d, force)) or 1)
    r = ps.sync_sixblock(TID, "complete", today_str())
    assert calls == [(today_str(), True)] and r["slots"] == 1
    r2 = ps.sync_sixblock(TID, "drop", today_str())
    assert r2["status"] == "연결 풀림"
    with db.get_conn() as c:
        assert c.execute("SELECT things_id FROM slots WHERE id = ?", (sid,)).fetchone()[0] is None
    assert ps.sync_sixblock(TID, "drop", today_str())["status"] == "연결 없음"
