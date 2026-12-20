# 2026-12-06 변경 확인: 버퍼 한 칸, 캘린더 칸 줄(계획→한 일), 자동 규칙의 계획 줄 넣고 빼기
from app.config import slots_for_day
from app.integrations import auto_rules
from app.integrations.block_export import _slot_line


def test_버퍼_블록은_한_칸이고_코어는_30분이다():
    blocks = [("B4", True, "14:40", "16:40"), ("저녁", False, "16:40", "18:50")]
    assert slots_for_day(blocks)[-1] == (4, "저녁", "16:40", "18:50")
    assert len(slots_for_day(blocks)) == 5


def test_계획과_한_일이_다르면_둘_다_남긴다():
    row = {"do_text": "회로 3장", "did_text": "수학 기초", "done": 1, "start_time": "18:50"}
    assert _slot_line(row) == "✓ 18:50 회로 3장 → 한 일: 수학 기초"
    row = {"do_text": "회로 3장", "did_text": "회로 3장", "done": 0, "start_time": "18:50"}
    assert _slot_line(row) == "· 18:50 회로 3장"


def test_모임_줄은_넣었다가_그대로_뺀다():
    plan = auto_rules._with_line("기존 계획", "[모임] 19:00~20:00 인성이")
    assert plan == "[모임] 19:00~20:00 인성이\n기존 계획"
    assert auto_rules._strip_line(plan, "[모임] 19:00~20:00 인성이") == "기존 계획"


def test_목요일_저녁_약속은_B5_B6를_다_쓴다(monkeypatch):
    from datetime import date
    from app.db import get_conn
    from app.common import ensure_day_skeleton
    thu = date(2026, 12, 17)
    ev = {"cal": "모임/여행", "all_day": False, "start": "19:00", "end": "20:00", "title": "인성이"}
    monkeypatch.setattr(auto_rules.gcal, "events_for_range", lambda s, e: {thu.isoformat(): [ev]})
    with get_conn() as c:
        ensure_day_skeleton(c, thu.isoformat())
        want = auto_rules._desired(c, thu, thu)
    assert want[(thu.isoformat(), "B5")]["name"] == "인성이"
    assert want[(thu.isoformat(), "B6")]["name"] == "인성이"


def test_모임_블록은_계획_캘린더에_올리지_않는다():
    from datetime import date
    from app.db import get_conn
    from app.common import ensure_day_skeleton
    from app.integrations.block_export import build_events
    d = date(2026, 12, 10).isoformat()
    with get_conn() as c:
        ensure_day_skeleton(c, d)
        meet = c.execute("SELECT id FROM categories WHERE name IN ('모임','약속') LIMIT 1").fetchone()["id"]
        c.execute("UPDATE categories SET name='모임' WHERE id=?", (meet,))
        c.execute("UPDATE blocks SET name='지영', category_id=? WHERE date=? AND block_label IN ('B5','B6')", (meet, d))
        c.execute("UPDATE blocks SET name='공부' WHERE date=? AND block_label='B1'", (d,))
        out = build_events(c, d)
    assert "B5" not in out and "B6" not in out and "B1" in out


def test_B1은_코어이고_포모마다_고정_할일이_들어간다(monkeypatch):
    from datetime import datetime, timedelta
    from app.db import get_conn
    from app.common import KST
    monkeypatch.setattr(auto_rules.gcal, "events_for_range", lambda s, e: {})
    auto_rules.run(days=1)
    d = datetime.now(KST).date().isoformat()
    with get_conn() as c:
        b = c.execute("SELECT b.id, k.name FROM blocks b LEFT JOIN categories k ON k.id = b.category_id "
                      "WHERE b.date = ? AND b.block_label = 'B1'", (d,)).fetchone()
        texts = [r[0] for r in c.execute("SELECT do_text FROM slots WHERE block_id = ? ORDER BY slot_index", (b["id"],))]
    assert b["name"] == "코어"
    assert texts == ["글쓰기", "이미지", "주식", "주식"]


def test_클로징과_일요일_점검이_빈_칸에만_들어간다(monkeypatch):
    from datetime import datetime, timedelta
    from app.db import get_conn
    from app.common import KST
    from app.integrations.block_export import build_events
    monkeypatch.setattr(auto_rules.gcal, "events_for_range", lambda s, e: {})
    auto_rules.run(days=7)
    today = datetime.now(KST).date()
    days = [today + timedelta(days=i) for i in range(8)]
    sun = next(d for d in days if d.weekday() == 6).isoformat()
    wkd = next(d for d in days if d.weekday() < 5).isoformat()

    def texts(c, d, label):
        b = c.execute("SELECT id FROM blocks WHERE date = ? AND block_label = ?", (d, label)).fetchone()
        return [r[0] or "" for r in c.execute(
            "SELECT do_text FROM slots WHERE block_id = ? ORDER BY slot_index", (b["id"],))]
    with get_conn() as c:
        assert texts(c, sun, "B2")[:2] == ["주간 점검", "주간 점검"]
        assert texts(c, sun, "B2")[2:] == ["", ""]          # 시험 전에는 뒤 2포모를 비워 둔다(전기기사)
        assert texts(c, sun, "B6")[-1] == ""                 # 주식모임(모임) 블록에는 클로징을 넣지 않는다
        b4 = texts(c, wkd, "B4")
        assert b4[-1] == auto_rules.CLOSE_WEEKDAY["B4"] and b4[0] == ""
        assert texts(c, wkd, "B6")[-1] == auto_rules.NIGHT
        out = build_events(c, wkd)
    assert "B4" not in out                                   # 클로징만 있는 블록은 계획 캘린더에 안 올린다


def test_일요일_B2는_시험일_당일까지_전기_자리를_비우고_다음날부터_독서():
    # 2027-05-26 은 전기기사 필기 2회 마지막 날(임시 EXAM_END)
    assert auto_rules.EXAM_END == "2027-05-26"
    assert auto_rules.sun_b2_plan("2027-05-23") == ["주간 점검", "주간 점검"]
    assert auto_rules.sun_b2_plan("2027-05-26") == ["주간 점검", "주간 점검"]
    assert auto_rules.sun_b2_plan("2027-05-27") == ["주간 점검", "주간 점검", "독서", "독서"]
    assert auto_rules.sun_b2_plan("2027-02-28") == ["주간 점검", "주간 점검"]   # 1회 기준일이던 날도 이제 전기 구간
