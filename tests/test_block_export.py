# 코어 블록을 구글 '블록' 캘린더로 내보내는 흐름 테스트. 구글은 부르지 않고 가짜 캘린더를 끼워 쓴다.
import json
from datetime import date, timedelta

import pytest

import app.db as db
import app.integrations.block_export as block_export
import app.integrations.gcal_write as gcal_write
from app.common import today_str

CAL = "blocks@test"


class _HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.resp = type("R", (), {"status": status})()


class _Call:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeCalendar:
    """캘린더 id → {이벤트 id: 내용}. update·insert·delete 만 흉내 낸다."""

    def __init__(self):
        self.cals: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.fail = False

    def events(self):
        return self

    def _store(self, cal):
        return self.cals.setdefault(cal, {})

    def update(self, calendarId, eventId, body):
        def run():
            self.calls.append(("update", calendarId, eventId))
            if self.fail:
                raise _HttpError(500)
            store = self._store(calendarId)
            if eventId not in store:
                raise _HttpError(404)
            store[eventId] = body
            return body
        return _Call(run)

    def insert(self, calendarId, body):
        def run():
            self.calls.append(("insert", calendarId, body["id"]))
            store = self._store(calendarId)
            if body["id"] in store:
                raise _HttpError(409)
            store[body["id"]] = body
            return body
        return _Call(run)

    def delete(self, calendarId, eventId):
        def run():
            self.calls.append(("delete", calendarId, eventId))
            if self.fail:
                raise _HttpError(500)
            if self._store(calendarId).pop(eventId, None) is None:
                raise _HttpError(410)
        return _Call(run)


@pytest.fixture
def cal(monkeypatch, client):
    fake = FakeCalendar()
    current = {"id": CAL}
    monkeypatch.setattr(gcal_write, "write_enabled", lambda which: which == "blocks" and bool(current["id"]))
    monkeypatch.setattr(gcal_write, "calendar_id", lambda which: current["id"])
    monkeypatch.setattr(gcal_write, "_svc", lambda: fake)
    monkeypatch.setattr(block_export, "sync_soon", lambda d: None)   # 뒤 타이머는 끄고 직접 부른다
    monkeypatch.setattr(block_export, "tick", lambda: None)
    fake.current = current
    return fake


def _day(client, d=None):
    d = d or today_str()
    client.get(f"/day/{d}")
    with db.get_conn() as conn:
        return {
            r["block_label"]: r for r in conn.execute(
                "SELECT * FROM blocks WHERE date = ? ORDER BY block_order", (d,))
        }


def _slots(block_id):
    with db.get_conn() as conn:
        return conn.execute("SELECT * FROM slots WHERE block_id = ? ORDER BY slot_index",
                            (block_id,)).fetchall()


def _save(client, entity, rid, field, value):
    r = client.post("/save/field", data={"entity": entity, "id": rid, "field": field, "value": value})
    assert r.json()["ok"], r.text


def _events(fake, cal=CAL):
    return {ev["extendedProperties"]["private"]["label"]: ev for ev in fake._store(cal).values()}


def test_적은_것이_있는_코어_블록만_이벤트가_된다(client, cal):
    blocks = _day(client)
    _save(client, "block", blocks["B2"]["id"], "plan_text", "논문 2장\n그림 정리")
    _save(client, "slot", _slots(blocks["B2"]["id"])[1]["id"], "do_text", "서론 고치기")
    _save(client, "block", blocks["B5"]["id"], "bname", "운동")
    with db.get_conn() as conn:
        conn.execute("UPDATE blocks SET plan_text = '점심 약속' WHERE date = ? AND block_label = '점심'",
                     (today_str(),))
    r = block_export.sync_date(today_str())
    assert r == {"put": 2, "deleted": 0, "failed": 0}
    evs = _events(cal)
    assert set(evs) == {"B2", "B5"}, "빈 블록과 버퍼(점심)는 내보내지 않는다"
    b2 = evs["B2"]
    assert b2["summary"] == "B2 논문 2장"
    assert "계획\n논문 2장\n그림 정리" in b2["description"]
    assert "· 10:00 서론 고치기" in b2["description"]
    assert b2["start"]["dateTime"] == f"{today_str()}T09:30:00"
    assert b2["end"]["dateTime"] == f"{today_str()}T11:30:00"
    assert b2["reminders"] == {"useDefault": False, "overrides": []}
    assert evs["B5"]["summary"] == "B5 운동"


def test_내용이_같으면_다시_부르지_않는다(client, cal):
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 독서")
    block_export.sync_date(today_str())
    cal.calls.clear()
    assert block_export.sync_date(today_str()) == {"put": 0, "deleted": 0, "failed": 0}
    assert cal.calls == []


def test_고치면_같은_이벤트를_바꾸고_비우면_지운다(client, cal):
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 독서")
    block_export.sync_date(today_str())
    event_id = next(iter(cal._store(CAL)))
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 산책")
    block_export.sync_date(today_str())
    assert list(cal._store(CAL)) == [event_id], "새로 만들지 않고 같은 id 를 고친다"
    assert _events(cal)["B1"]["summary"] == "B1 아침 산책"
    _save(client, "block", blocks["B1"]["id"], "plan_text", "")
    assert block_export.sync_date(today_str())["deleted"] == 1
    assert cal._store(CAL) == {}
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM block_export").fetchone()[0] == 0


def test_칸을_완료하면_설명에_체크가_붙는다(client, cal):
    blocks = _day(client)
    slot = _slots(blocks["B1"]["id"])[0]
    _save(client, "slot", slot["id"], "do_text", "메일 정리")
    block_export.sync_date(today_str())
    client.post(f"/slot/done/{slot['id']}", data={"done": "1"})
    assert block_export.sync_date(today_str())["put"] == 1
    assert "✓ 07:30 메일 정리" in _events(cal)["B1"]["description"]


def test_주간_블록_이름을_따른다(client, cal):
    blocks = _day(client)
    from app.common import week_start
    ws = week_start(date.today()).isoformat()
    client.post("/save/field", data={"entity": "theme", "id": ws, "label": "B3", "value": "깊은 작업"})
    block_export.sync_date(today_str())
    assert _events(cal)["B3"]["summary"] == "B3 깊은 작업"
    assert blocks  # 골격이 있어야 내보낸다


def test_골격이_없는_날은_건드리지_않는다(client, cal):
    far = (date.today() + timedelta(days=5)).isoformat()
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO block_export (date, block_label, calendar_id, event_id, hash, updated_at) "
            "VALUES (?, 'B1', ?, 'b6old', 'x', 'now')", (far, CAL))
    assert block_export.sync_date(far) == {"put": 0, "deleted": 0, "failed": 0}
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM block_export").fetchone()[0] == 1


def test_실패하면_남겨_두었다가_다음에_다시_보낸다(client, cal):
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 독서")
    cal.fail = True
    assert block_export.sync_date(today_str())["failed"] == 1
    assert block_export.status()["failed"] == 1
    cal.fail = False
    assert block_export.sync_date(today_str())["put"] == 1
    assert block_export.status() == {"enabled": True, "calendar": CAL, "events": 1, "failed": 0}


def test_캘린더에서_지운_이벤트도_되살린다(client, cal):
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 독서")
    block_export.sync_date(today_str())
    cal._store(CAL).clear()
    assert block_export.sync_date(today_str(), force=True)["put"] == 1
    assert "B1" in _events(cal)


def test_캘린더를_바꾸면_옛_것은_지우고_새_곳에_만든다(client, cal):
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 독서")
    block_export.sync_date(today_str())
    cal.current["id"] = "other@test"
    r = block_export.sync_date(today_str())
    assert r == {"put": 1, "deleted": 1, "failed": 0}
    assert cal._store(CAL) == {}
    assert "B1" in _events(cal, "other@test")


def test_두_주_범위만_맞춘다(client, cal):
    for i in (0, 13, 14):
        d = (date.today() + timedelta(days=i)).isoformat()
        blocks = _day(client, d)
        _save(client, "block", blocks["B1"]["id"], "plan_text", f"{i}일 뒤")
    r = block_export.sync_window()
    assert (r["put"], r["days"]) == (2, 14)
    assert block_export.in_window(today_str())
    assert not block_export.in_window((date.today() - timedelta(days=1)).isoformat())
    assert not block_export.in_window((date.today() + timedelta(days=14)).isoformat())
    assert not block_export.in_window("엉뚱한 값")


def test_꺼져_있으면_아무것도_하지_않는다(client):
    assert block_export.sync_date(today_str()) == {"put": 0, "deleted": 0, "failed": 0}
    assert block_export.sync_window()["days"] == 0


def test_이벤트_id_는_구글이_받는_글자만_쓴다():
    eid = block_export._event_id(CAL, "2026-12-04", "B1")
    assert eid == block_export._event_id(CAL, "2026-12-04", "B1"), "같은 블록은 늘 같은 id"
    assert eid != block_export._event_id(CAL, "2026-12-04", "B2")
    assert 5 <= len(eid) <= 1024 and set(eid) <= set("0123456789abcdefghijklmnopqrstuv")


def test_자정을_넘긴_종료_시각은_다음_날로():
    assert block_export._datetime("2026-12-31", "24:00") == "2027-01-01T00:00:00"
    assert block_export._datetime("2026-12-04", "09:30") == "2026-12-04T09:30:00"


def test_저장하면_그날을_곧_보낸다(client, cal, monkeypatch):
    asked = []
    monkeypatch.setattr(block_export, "sync_soon", lambda d: asked.append(d))
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "x")
    client.post(f"/slot/done/{_slots(blocks['B1']['id'])[0]['id']}", data={"done": "1"})
    assert asked == [today_str(), today_str()]


def test_설정_화면과_경로(client, cal):
    html = client.get("/settings").text
    assert 'id="set-blocks-cal"' in html and "블록 캘린더 켜짐" in html
    blocks = _day(client)
    _save(client, "block", blocks["B1"]["id"], "plan_text", "아침 독서")
    r = client.post("/settings/blocks-calendar/export").json()
    assert r["ok"] and r["put"] == 1
    health = client.get("/api/health").json()
    assert health["blocks"]["events"] == 1
    # 저장 경로는 설정값만 바꾼다(이 테스트는 calendar_id 를 가짜로 덮어 두어 설정값을 직접 본다).
    assert client.post("/settings/blocks-calendar", data={"value": " new@test "}).json()["ok"]
    assert db.get_settings()["gcal_blocks_calendar_id"] == "new@test"
    cal.current["id"] = ""
    assert client.post("/settings/blocks-calendar/export").status_code == 400


def test_설명_내용은_JSON으로_지문을_만든다():
    a = {"summary": "B1 x", "description": "한글"}
    assert block_export._fingerprint(a) == block_export._fingerprint(json.loads(json.dumps(a)))
