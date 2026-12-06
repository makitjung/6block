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
