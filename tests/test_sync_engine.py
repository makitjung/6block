# 6블록 연동 엔진(그림자 모드)의 날짜 해석·허용 칸·배치·에코 차단·충돌 우선순위·차단기 시험
import json
import sqlite3
from datetime import datetime

from app.common import KST
from app.integrations import sync_engine as se

NOW = datetime(2026, 12, 18, 8, 0, tzinfo=KST)   # 금요일 08:00
TIMES = {"B1": "07:30", "B2": "09:40", "B3": "12:30", "B4": "14:40", "B5": "18:50", "B6": "21:00"}


def _m(t):
    return f"{t // 60:02d}:{t % 60:02d}"


def day(ds, filled=None, things=None, done=None):
    """하루 코어 칸 24개. filled/things/done 는 'B5/1' 같은 키 → 값."""
    out, idx = [], 0
    for label, st in TIMES.items():
        base = se._min(st)
        for pos in range(1, 5):
            k = f"{label}/{pos}"
            out.append({"id": idx + 1000 * int(ds[-2:]), "date": ds, "block_id": 1, "slot_index": idx,
                        "label": label, "pos": pos, "start": _m(base + 30 * (pos - 1)),
                        "end": _m(base + 30 * pos), "text": (filled or {}).get(k, ""),
                        "done": bool((done or {}).get(k)), "routine": False,
                        "things_id": (things or {}).get(k, "")})
            idx += 1
    return out


def task(uuid="T1", title="보고서", d="2026-12-19", btag="", n=0, done=False, inbox=False):
    return {"uuid": uuid, "title": title, "date": d, "deadline": None, "btag": btag, "slots_needed": n,
            "inbox": inbox, "done": done, "gone": False}


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _default_forbid():
    se.set_forbidden(None)
    yield
    se.set_forbidden(None)


def kinds(acts):
    return [a["kind"] for a in acts]


# ---------------------------------------------------------------- 날짜 비트
def test_things_date_bits():
    assert se.decode_things_date(132827392) == "2026-12-18"
    assert se.decode_things_date(None) is None and se.decode_things_date(0) is None
    for s in ("2026-01-01", "2027-02-28", "2026-12-31"):
        assert se.decode_things_date(se.encode_things_date(s)) == s


# ---------------------------------------------------------------- 허용 칸
def test_allowed_slots_follow_rules():
    fri = {s["label"] + "/" + str(s["pos"]): se.allowed(s) for s in day("2026-12-18")}
    assert fri["B1/2"] and not fri["B1/1"] and not fri["B1/3"]
    assert all(fri[f"{b}/{p}"] for b in ("B2", "B3", "B4") for p in range(1, 5))   # 2026-12-20 부터 후순위 허용
    se._work_ok = False                                            # '업무' 캘린더를 못 읽은 회차엔 막는다
    try:
        assert not any(se.allowed(s) for s in day("2026-12-18") if s["label"] in ("B2", "B3", "B4"))
        assert all(se.allowed(s) for s in day("2026-12-19"))       # 주말은 상관없음
    finally:
        se._work_ok = True
    assert not any(fri[f"B5/{p}"] for p in range(1, 5))        # 평일 B5 는 공부 전용(2026-12-18)
    assert all(fri[f"B6/{p}"] for p in range(1, 5))
    sat = [se.allowed(s) for s in day("2026-12-19")]
    assert all(sat)


def test_free_slots_skip_past_filled_and_appointments():
    slots = day("2026-12-18", filled={"B5/1": "공부"})
    ev = [{"date": "2026-12-18", "all_day": False, "start": "21:00", "end": "22:00", "title": "약속"}]
    keys = [se.slot_key(s) for s in se.free_slots(slots, ev, datetime(2026, 12, 18, 8, 30, tzinfo=KST))]
    assert "2026-12-18/B1/2" not in keys            # 08:00 시작 칸은 이미 지남
    assert "2026-12-18/B5/1" not in keys            # 적힌 칸
    assert "2026-12-18/B6/1" not in keys and "2026-12-18/B6/2" not in keys   # 약속과 겹침
    # 같은 날 안에서 평일 B2~B4 는 B6 뒤 후보
    assert keys[:2] == ["2026-12-18/B6/3", "2026-12-18/B6/4"]
    assert {k.split("/")[1] for k in keys[2:]} == {"B2", "B3", "B4"}
    work = [{"date": "2026-12-18", "all_day": False, "start": "09:00", "end": "18:00", "title": "회의", "cal": "업무"}]
    keys = [se.slot_key(s) for s in se.free_slots(slots, ev + work, datetime(2026, 12, 18, 8, 30, tzinfo=KST))]
    assert keys == ["2026-12-18/B6/3", "2026-12-18/B6/4"]   # 업무 일정과 겹치는 근무 블록은 빠진다


# ---------------------------------------------------------------- 배치 제안
def test_place_task_needs_approval_and_uses_allowed_slots_only():
    acts = se.diff([], {"T1": task(d="2026-12-18", n=2)}, day("2026-12-18"), [], NOW)
    assert kinds(acts) == ["place_task"] and acts[0]["needs_approval"]
    got = [p["slot"] for p in acts[0]["detail"]["slots"]]
    assert got == ["2026-12-18/B1/2", "2026-12-18/B6/1"]   # 08:00 시작 칸은 아직 안 지남, B2~B5 는 건너뜀
    assert [p["text"] for p in acts[0]["detail"]["slots"]] == ["보고서 (1/2)", "보고서 (2/2)"]


def test_big_task_spread_over_days_and_no_checklist_split():
    slots = day("2026-12-19") + day("2026-12-20")
    acts = se.diff([], {"T1": task(n=4)}, slots, [], NOW)
    plan = acts[0]["detail"]["slots"]
    assert [p["text"] for p in plan] == [f"보고서 ({i}/4)" for i in range(1, 5)]
    days = [p["slot"].split("/")[0] for p in plan]
    assert days.count("2026-12-19") == 2 and days.count("2026-12-20") == 2   # 하루 2칸까지


def test_forbidden_weekday_blocks_from_setting():
    fri = day("2026-12-18")
    se.set_forbidden(["B3"])        # 설정으로 근무 블록을 더 막을 수 있다. B5(공부)는 늘 붙는다
    assert {s["label"] for s in fri if se.allowed(s)} == {"B1", "B2", "B4", "B6"}
    se.set_forbidden([])            # 빈 값 → 기본값(B5 만)
    assert se._forbid == {"B5"}
    assert {s["label"] for s in fri if se.allowed(s)} == {"B1", "B2", "B3", "B4", "B6"}


def test_btag_pins_block_and_weekday_forbidden_block():
    slots = day("2026-12-19")
    acts = se.diff([], {"T1": task(btag="B3")}, slots, [], NOW)   # 토요일 B3 는 허용
    assert {p["slot"].split("/")[1] for p in acts[0]["detail"]["slots"]} == {"B3"}
    # 평일 B3 태그는 이제 그날 B3 에 놓인다(2026-12-20)
    acts = se.diff([], {"T1": task(d="2026-12-18", btag="B3")}, day("2026-12-18") + day("2026-12-19"), [], NOW)
    assert acts[0]["detail"]["slots"][0]["slot"] == "2026-12-18/B3/1"
    # 평일 B5 태그: 평일 B5 는 못 쓰고 주말 B5 로, 주말 칸도 없으면 forbidden
    acts = se.diff([], {"T1": task(d="2026-12-18", btag="B5")}, day("2026-12-18") + day("2026-12-19"), [], NOW)
    assert acts[0]["detail"]["slots"][0]["slot"] == "2026-12-19/B5/1"
    acts = se.diff([], {"T1": task(d="2026-12-18", btag="B5")}, day("2026-12-18"), [], NOW)
    assert kinds(acts) == ["forbidden"]


def test_confirmed_tag_skips_approval():
    t = task(d="2026-12-18")
    t["confirmed"] = True
    acts = se.diff([], {"T1": t}, day("2026-12-18"), [], NOW)
    assert kinds(acts) == ["place_task"] and not acts[0]["needs_approval"]


def test_two_tasks_do_not_take_same_slot():
    acts = se.diff([], {"A": task("A", "가", "2026-12-18"), "B": task("B", "나", "2026-12-18")},
                   day("2026-12-18"), [], NOW)
    slots = [p["slot"] for a in acts for p in a["detail"]["slots"]]
    assert len(slots) == len(set(slots)) == 2


# ---------------------------------------------------------------- 장부·에코
def _linked(t, slots):
    cur = [s for s in slots if s["things_id"] == t["uuid"]]
    row = {"link_id": 1, "things_uuid": t["uuid"], "gcal_event_id": None, "origin": "things", "blocked": 0}
    row.update(se.snapshot(t, cur))
    return row


def test_echo_no_actions_when_state_matches_ledger():
    t = task(d="2026-12-19")
    slots = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    assert se.diff([_linked(t, slots)], {"T1": t}, slots, [], NOW) == []


def test_after_apply_ledger_update_stops_repeats(tmp_path):
    """행동을 반영한 뒤 장부에 새 모습을 적으면 같은 행동이 다시 나오지 않는다(무한 왕복 방지)."""
    led = se.Ledger(tmp_path / "sync.db")
    t = task(d="2026-12-19")
    slots = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    led.upsert({k: v for k, v in _linked(t, slots).items() if k != "link_id"})
    t2 = dict(t, title="보고서 v2")
    acts = se.diff(led.links(), {"T1": t2}, slots, [], NOW)
    assert kinds(acts) == ["slot_retitle"]
    slots2 = day("2026-12-19", filled={"B5/1": "보고서 v2"}, things={"B5/1": "T1"})   # 반영됐다고 치고
    led.upsert({k: v for k, v in _linked(t2, slots2).items() if k != "link_id"})
    assert se.diff(led.links(), {"T1": t2}, slots2, [], NOW) == []


def test_adopt_existing_pinned_slot():
    slots = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    assert kinds(se.diff([], {"T1": task()}, slots, [], NOW)) == ["adopt"]


# ---------------------------------------------------------------- 충돌 우선순위
def test_slot_move_updates_things_date():
    t = task(d="2026-12-19")
    old = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    link = _linked(t, old)
    new = day("2026-12-19") + day("2026-12-20", things={"B6/2": "T1"}, filled={"B6/2": "보고서"})
    acts = se.diff([link], {"T1": t}, new, [], NOW)
    assert kinds(acts) == ["things_set_when"] and not acts[0]["needs_approval"]
    assert acts[0]["detail"]["date"] == "2026-12-20"


def test_both_moved_sixblock_wins_for_time():
    t = task(d="2026-12-19")
    old = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    link = _linked(t, old)
    new = day("2026-12-19") + day("2026-12-20", things={"B6/2": "T1"}, filled={"B6/2": "보고서"})
    acts = se.diff([link], {"T1": task(d="2026-12-21")}, new, [], NOW)
    assert kinds(acts) == ["things_set_when"]
    assert acts[0]["detail"]["date"] == "2026-12-20" and "6블록 우선" in acts[0]["reason"]


def test_things_date_change_moves_slot():
    t = task(d="2026-12-19")
    slots = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"}) + day("2026-12-20")
    acts = se.diff([_linked(t, slots)], {"T1": task(d="2026-12-20")}, slots, [], NOW)
    assert kinds(acts) == ["slot_move"] and acts[0]["detail"]["new"][0]["slot"].startswith("2026-12-20")


def test_completion_left_to_things_sync():
    """완료는 기존 things_sync.py 가 맡으므로 엔진은 완료 행동을 만들지 않는다(이중 처리 방지)."""
    t = task(d="2026-12-19")
    slots = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    link = _linked(t, slots)
    assert se.diff([link], {"T1": task(d="2026-12-19", done=True)}, slots, [], NOW) == []
    done_slots = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"}, done={"B5/1": 1})
    assert se.diff([link], {"T1": t}, done_slots, [], NOW) == []


def test_inbox_task_gets_only_btag_not_date():
    """Inbox 할 일에 날짜를 넣으면 Todoist 데몬이 Todoist 에서 지우므로, 칸을 옮겨도 B 태그만 바꾼다."""
    t = task(d="2026-12-19", btag="B5", inbox=True)
    old = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    new = day("2026-12-19") + day("2026-12-20", things={"B6/2": "T1"}, filled={"B6/2": "보고서"})
    acts = se.diff([_linked(t, old)], {"T1": t}, new, [], NOW)
    assert kinds(acts) == ["things_set_when"]
    assert acts[0]["detail"]["date"] is None and acts[0]["detail"]["btag"] == "B6"


def test_cal_todo_prefers_slot_near_event_time():
    ev = [{"date": "2026-12-19", "all_day": False, "start": "21:00", "end": "21:30", "title": "할: 세금 신고",
           "uid": "u1"}]
    acts = se.diff([], {}, day("2026-12-19"), ev, NOW)
    # 21:00 칸은 일정 자신과 겹쳐 빠지고, 그 시각에 가장 가까운 빈 칸을 고른다
    assert acts[0]["detail"]["slots"][0]["slot"] in ("2026-12-19/B6/2", "2026-12-19/B5/4")


def test_recurring_occurrence_moved_is_not_unlinked():
    ev = [{"date": "2026-12-20", "all_day": False, "start": "10:00", "end": "10:30", "title": "할: 운동",
           "uid": "r1"}]
    link = {"link_id": 3, "things_uuid": None, "gcal_event_id": "r1@2026-12-19", "origin": "gcal", "blocked": 0}
    link.update(se.snapshot(None, []))
    link.update({"fp_title": "운동", "fp_evtitle": "할: 운동", "fp_slots": json.dumps(["2026-12-19/B2/1"]),
                 "fp_evtime": "2026-12-19 10:00-10:30"})
    acts = se.diff([link], {}, day("2026-12-19") + day("2026-12-20"), ev, NOW)
    assert kinds(acts) == ["slot_move"] and acts[0]["detail"]["event"] == "r1@2026-12-20"


def test_shadow_log_dedupes_and_rotates(tmp_path, monkeypatch):
    log = tmp_path / "sync_shadow.log"
    acts = [se._act("place_task", "T1", "보고서", approval=True, reason="x", slots=[])]
    monkeypatch.setattr(se, "collect", lambda **kw: ({}, [], []))
    monkeypatch.setattr(se, "diff", lambda *a, **kw: acts)
    kw = dict(blocks_db="x", things_db="y", sync_db=tmp_path / "sync.db", log_path=log, now=NOW)
    assert se.run_shadow(**kw)["logged"] is True
    assert se.run_shadow(**kw)["logged"] is False          # 같은 결과는 다시 안 쓴다
    assert len(log.read_text().splitlines()) == 2           # 요약 1줄 + 행동 1줄
    assert not (tmp_path / "sync.db").exists()              # 그림자 모드는 장부 파일도 만들지 않는다
    monkeypatch.setattr(se, "LOG_MAX", 10)
    acts.append(se._act("adopt", "T2", "나", approval=False, reason="y"))
    se.run_shadow(**kw)
    assert (tmp_path / "sync_shadow.log.1").exists()
    latest = json.loads((tmp_path / "sync_shadow_latest.json").read_text())
    assert latest["actions"][1]["key"] == "T2"


def test_appointment_conflict_and_cal_todo():
    t = task(d="2026-12-19")
    slots = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    ev = [{"date": "2026-12-19", "all_day": False, "start": "19:00", "end": "20:00", "title": "저녁 약속"},
          {"date": "2026-12-19", "all_day": True, "start": None, "end": None, "title": "할: 세금 신고",
           "uid": "u1"}]
    acts = se.diff([_linked(t, slots)], {"T1": t}, slots, ev, NOW)
    assert sorted(kinds(acts)) == ["cal_conflict", "cal_todo"]
    todo = next(a for a in acts if a["kind"] == "cal_todo")
    assert todo["title"] == "세금 신고" and todo["key"] == "u1@2026-12-19" and todo["needs_approval"]


def test_unlink_when_things_trashed():
    t = task(d="2026-12-19")
    slots = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    acts = se.diff([_linked(t, slots)], {"T1": dict(t, gone=True)}, slots, [], NOW)
    assert kinds(acts) == ["unlink"]


# ---------------------------------------------------------------- 차단기
def test_flap_breaker_blocks_after_three(tmp_path):
    led = se.Ledger(tmp_path / "sync.db")
    t = task(d="2026-12-19")
    slots = day("2026-12-19", things={"B5/1": "T1"}, filled={"B5/1": "보고서"})
    led.upsert({k: v for k, v in _linked(t, slots).items() if k != "link_id"})
    assert [led.note_action("T1", now=1000 + i) for i in range(4)] == [False, False, False, True]
    assert not led.note_action("X", now=1000 + 700)          # 다른 항목·10분 밖은 상관없음
    acts = se.diff(led.links(), {"T1": dict(t, title="바뀜")}, slots, [], NOW)
    assert kinds(acts) == ["blocked"]


# ---------------------------------------------------------------- 읽기기
def test_read_things_from_db(tmp_path):
    p = tmp_path / "things.sqlite"
    c = sqlite3.connect(p)
    c.executescript("""
    CREATE TABLE TMTask (uuid TEXT, title TEXT, type INT, status INT, trashed INT, start INT, startDate INT,
                         deadline INT);
    CREATE TABLE TMTag (uuid TEXT, title TEXT);
    CREATE TABLE TMTaskTag (tasks TEXT, tags TEXT);
    CREATE TABLE TMChecklistItem (task TEXT, title TEXT, status INT, "index" INT);
    """)
    d = se.encode_things_date("2026-12-19")
    c.executemany("INSERT INTO TMTask VALUES (?,?,?,?,?,?,?,?)", [
        ("A", "보고서", 0, 0, 0, 1, d, None), ("B", "먼 일", 0, 0, 0, 1, se.encode_things_date("2027-03-01"), None),
        ("C", "끝난 일", 0, 3, 0, 1, d, None), ("P", "프로젝트", 1, 0, 0, 1, d, None)])
    c.executemany("INSERT INTO TMTag VALUES (?,?)", [("g1", "B5"), ("g2", "1h")])
    c.executemany("INSERT INTO TMTaskTag VALUES (?,?)", [("A", "g1"), ("A", "g2")])
    c.commit()
    c.close()
    from datetime import date
    got = se.read_things(p, date(2026, 12, 18), date(2026, 12, 31), extra_uuids=["C"])
    assert set(got) == {"A", "C"}
    a = got["A"]
    assert (a["date"], a["btag"], a["slots_needed"], a["inbox"]) == ("2026-12-19", "B5", 2, False)
    assert got["C"]["done"]


def test_read_slots_positions(tmp_path):
    p = tmp_path / "blocks.db"
    c = sqlite3.connect(p)
    c.executescript("""
    CREATE TABLE blocks (id INT, date TEXT, block_label TEXT, is_core INT);
    CREATE TABLE slots (id INT, date TEXT, block_id INT, slot_index INT, start_time TEXT, end_time TEXT,
                        do_text TEXT, done INT, is_routine INT, things_id TEXT);
    CREATE TABLE app_settings (key TEXT, value TEXT);
    CREATE TABLE day_block_time (date TEXT, times TEXT);
    CREATE TABLE week_block_time (week_start TEXT, times TEXT);
    """)
    c.executemany("INSERT INTO blocks VALUES (?,?,?,?)", [(1, "2026-12-18", "B1", 1), (2, "2026-12-18", "점심", 0)])
    c.executemany("INSERT INTO slots VALUES (?,?,?,?,?,?,?,?,?,?)", [
        (10, "2026-12-18", 1, 0, "07:30", "08:00", "글쓰기", 0, 1, None),
        (11, "2026-12-18", 1, 1, "08:00", "08:30", None, 0, 0, None),
        (12, "2026-12-18", 2, 4, "11:40", "12:30", None, 0, 0, None)])
    c.execute("INSERT INTO app_settings VALUES ('day_blocks_times_wd', ?)",
              (json.dumps({"5": [{"start": "08:00", "end": "10:00"}] + [{}] * 7}),))
    c.commit()
    c.close()
    from datetime import date
    got = se.read_slots(p, date(2026, 12, 18), date(2026, 12, 19))
    fri = [s for s in got if s["date"] == "2026-12-18"]
    assert [(s["label"], s["pos"], s["text"]) for s in fri] == [("B1", 1, "글쓰기"), ("B1", 2, "")]
    sat = [s for s in got if s["date"] == "2026-12-19"]      # 골격 없음 → 설정 시간표(토요일 덮어쓰기)
    assert len(sat) == 24 and sat[0]["start"] == "08:00" and sat[0]["id"] is None


def test_cli_refuses_without_shadow(capsys):
    assert se.main(["--once"]) == 2


def _cal_link(slots, evtime):
    row = {"link_id": 2, "things_uuid": None, "gcal_event_id": "u9@2026-12-19", "origin": "gcal", "blocked": 0}
    row.update(se.snapshot(None, []))
    row.update({"fp_title": "세금 신고", "fp_slots": json.dumps(["2026-12-19/B5/1"]), "fp_evtime": evtime})
    return row


def test_calendar_move_respects_allowed_slots():
    """캘린더 일정이 평일로 옮겨져도 새 자리는 허용 칸(평일 B2~B4 아님)에서만 고른다."""
    ev = [{"date": "2026-12-19", "all_day": False, "start": "10:00", "end": "11:00", "title": "할: 세금 신고",
           "uid": "u9"}]
    link = _cal_link(day("2026-12-19"), "2026-12-19 09:00-10:00")
    acts = se.diff([link], {}, day("2026-12-19"), ev, NOW)
    assert kinds(acts) == ["slot_move"]
    assert all(se.allowed({"date": p["slot"].split("/")[0], "label": p["slot"].split("/")[1],
                           "pos": int(p["slot"].split("/")[2])}) for p in acts[0]["detail"]["new"])


def test_linked_event_does_not_conflict_with_itself():
    ev = [{"date": "2026-12-19", "all_day": False, "start": "18:50", "end": "19:20", "title": "할: 세금 신고",
           "uid": "u9"}]
    slots = day("2026-12-19")
    link = _cal_link(slots, "2026-12-19 18:50-19:20")
    assert se.diff([link], {}, slots, ev, NOW) == []


def test_broken_ledger_row_does_not_stop_others():
    t = task(d="2026-12-19")
    slots = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    bad = dict(_linked(t, slots), things_uuid="BAD", fp_slots="{망가짐")
    acts = se.diff([bad, _linked(t, slots)], {"T1": t, "BAD": task("BAD")}, slots, [], NOW)
    assert kinds(acts) == ["error"]


def test_check_only_tasks_are_not_placed(monkeypatch):
    """반납일 알림('책 반납일정' 또는 library-loans 가 기억한 id)과 '확인용' 태그는 칸 배치 제안에서 빠진다."""
    from app.integrations import check_only
    monkeypatch.setattr(check_only, "library_ids", lambda: {"LIB"})
    lib = task("A", "책 반납일정", "2026-12-18")
    by_id = task("LIB", "도서관 반납 3권", "2026-12-18")
    tagged = task("C", "통장 입금 확인", "2026-12-18")
    tagged["tags"] = ["확인용"]
    normal = task("D", "보고서", "2026-12-18")
    acts = se.diff([], {"A": lib, "LIB": by_id, "C": tagged, "D": normal}, day("2026-12-18"), [], NOW)
    assert [a["key"] for a in acts] == ["D"]
    assert check_only.is_check_only({"title": "x", "tags": "1h, 확인용"}, set())   # GTD 쪽 쉼표 글 태그
