# 상담 확정 배치 시험: 입력 펴기(프로젝트·2h 넘는 일 나누기), 배치안(허용 칸·밀림·자리 없음), 확정 반영(칸 재확인·확정 태그)
from datetime import datetime

import pytest

from app.common import KST
from app.integrations import sync_consult as sc
from app.integrations import sync_engine as se
from tests.test_sync_apply import FakeSB
from tests.test_sync_engine import day

NOW = datetime(2026, 12, 21, 8, 0, tzinfo=KST)    # 월요일 08:00


class FakeMaker:
    def __init__(self):
        self.calls, self.n = [], 0

    def project(self, name, notes, deadline):
        self.calls.append(("project", name))
        return "P1"

    def todo(self, name, notes, tags, when, deadline, project_id=""):
        self.n += 1
        self.calls.append(("todo", name, tuple(tags), when, project_id))
        return f"T{self.n}"

    def set_tags(self, tid, tags):
        self.calls.append(("set_tags", tid, tuple(tags)))


def test_normalize_single_and_project_rules():
    one = sc.normalize({"title": "보고서", "dur": "1h"})
    assert one["project"] == "" and one["items"][0]["slots"] == 2 and one["items"][0]["tag"] == "1h"
    big = sc.normalize({"title": "회로 정리", "dur": "3h"})          # 2h 넘으면 그 제목의 프로젝트로 나눔
    assert big["project"] == "회로 정리" and [i["slots"] for i in big["items"]] == [4, 2]
    assert big["items"][0]["title"] == "회로 정리 (1/2)"
    multi = sc.normalize({"project": "P", "items": [{"title": "가"}, {"title": "나", "dur": "90m"}]})
    assert [i["slots"] for i in multi["items"]] == [1, 2, 1]
    with pytest.raises(ValueError):
        sc.normalize({"title": "x", "block": "B9"})


def test_propose_uses_rules_and_marks_shift_and_short():
    slots = day("2026-12-21") + day("2026-12-22")
    plan = sc.propose({"project": "P", "items": [
        {"title": "가", "dur": "1h", "date": "2026-12-21"},
        {"title": "나", "dur": "30m", "date": "2026-12-21", "block": "B3"},
        {"title": "다", "dur": "30m", "block": "B5"}]}, slots, [], NOW)
    a, b, c = plan["items"]
    assert [p["slot"] for p in a["plan"]] == ["2026-12-21/B1/2", "2026-12-21/B6/1"]   # B1 둘째·B6 먼저
    assert b["plan"][0]["slot"] == "2026-12-21/B3/1"                                 # 평일 B3 도 이제 가능
    assert not c["plan"] and "B5" in c["short"]                                      # 평일 B5 는 공부 전용
    assert "자리 없음" in sc.table(plan)


def test_commit_places_and_falls_back_when_slot_filled():
    slots = day("2026-12-21")
    plan = sc.propose({"project": "P", "items": [{"title": "가"}, {"title": "나"}]}, slots, [], NOW)
    # 그사이 둘째 할 일의 칸을 사람이 채움
    k = plan["items"][1]["plan"][0]["slot"]
    for s in slots:
        if se.slot_key(s) == k:
            s["text"] = "사람이 씀"
    sb, th = FakeSB(slots), FakeMaker()
    res = sc.commit(plan, slots, sb, th)
    assert th.calls[0] == ("project", "P")
    assert th.calls[1][2] == ("30m",) and th.calls[1][4] == "P1"               # 프로젝트 안에 만들고
    assert th.calls[2] == ("set_tags", "T1", ("30m", "확정"))                    # 칸에 넣은 뒤에 확정
    assert th.calls[3][2] == ("30m",) and len(th.calls) == 4                     # 칸이 찬 것은 확정 없이
    assert res["items"][0]["result"] == "칸에 넣음" and "승인함" in res["items"][1]["result"]
    assert sb.slots[plan["items"][0]["plan"][0]["slot"]]["things_id"] == "T1"
    assert sb.slots[k]["text"] == "사람이 씀"                                     # 덮어쓰지 않음


def test_commit_write_failure_removes_confirm_tag():
    slots = day("2026-12-21")
    plan = sc.propose({"title": "가"}, slots, [], NOW)

    class Boom(FakeSB):
        def pin(self, s, uuid, title):
            raise RuntimeError("server down")

    th = FakeMaker()
    res = sc.commit(plan, slots, Boom(slots), th)
    assert not [c for c in th.calls if c[0] == "set_tags"] and "실패" in res["items"][0]["why"]
    assert "승인함" in res["items"][0]["result"]


def test_commit_continues_after_one_item_error():
    slots = day("2026-12-21")
    plan = sc.propose({"project": "P", "items": [{"title": "가"}, {"title": "나"}]}, slots, [], NOW)

    class Flaky(FakeMaker):
        def todo(self, name, *a, **k):
            if name == "가":
                raise RuntimeError("Things 응답 없음")
            return super().todo(name, *a, **k)

    res = sc.commit(plan, slots, FakeSB(slots), Flaky())
    assert res["items"][0]["result"] == "실패" and res["items"][1]["result"] == "칸에 넣음"


def test_work_calendar_pages_and_overnight(monkeypatch):
    from datetime import date
    from app.integrations import gcal_write
    pages = [{"items": [{"start": {"dateTime": "2026-12-21T22:00:00+09:00"},
                         "end": {"dateTime": "2026-12-22T10:00:00+09:00"}, "summary": "야간"}],
              "nextPageToken": "n"},
             {"items": [{"start": {"date": "2026-12-23"}, "end": {"date": "2026-12-24"}, "summary": "기한"}]}]

    class Svc:
        def events(self):
            return self

        def list(self, **kw):
            self.kw = kw
            return self

        def execute(self):
            return pages.pop(0)

    monkeypatch.setattr(gcal_write, "_svc", lambda: Svc())
    ev = se.read_work_events(date(2026, 12, 21), date(2026, 12, 23))
    assert [(e["date"], e["start"], e["end"]) for e in ev] == [("2026-12-21", "22:00", "23:59"),
                                                              ("2026-12-22", "00:00", "10:00")]
    assert se._work_ok

    def boom():
        raise RuntimeError("권한 없음")
    monkeypatch.setattr(gcal_write, "_svc", boom)
    assert se.read_work_events(date(2026, 12, 21), date(2026, 12, 23)) == [] and not se._work_ok
    se._work_ok = True
