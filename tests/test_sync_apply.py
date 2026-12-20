# 연동 실행기(2단계) 시험: 쓰기 잠금, 승인 대기열, 자동 반영·승인 반영·반영 뒤 에코 없음, 승인함 화면
import json

import pytest

import app.config as cfg
from app.integrations import sync_apply as sa
from app.integrations import sync_engine as se
from tests.test_sync_engine import NOW, day, task


class FakeSB:
    """서버 대신 칸 dict 를 직접 고친다. 서버와 같이 expected_value 가 다르면 409 처럼 멈춘다."""

    def __init__(self, slots):
        self.slots = {se.slot_key(s): s for s in slots}
        self.calls = []

    def put_text(self, s, text, expected):
        cur = self.slots[se.slot_key(s)]
        if cur["text"] != expected:
            raise sa.WriteError("edit-conflict")
        cur["text"] = text
        if not text:
            cur["things_id"] = ""
        self.calls.append(("text", se.slot_key(s), text))

    def pin(self, s, uuid, title):
        self.slots[se.slot_key(s)]["things_id"] = uuid
        self.calls.append(("pin", se.slot_key(s), uuid))


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Things 1건 + 토요일 칸. collect·SixblockWriter 를 가짜로 바꿔 끝에서 끝까지 돌린다."""
    st = {"things": {"T1": task(n=2)}, "slots": day("2026-12-19")}
    sb = FakeSB(st["slots"])
    monkeypatch.setattr(se, "collect", lambda **kw: (st["things"], st["slots"], []))
    monkeypatch.setattr(sa, "SixblockWriter", lambda base: sb)
    monkeypatch.setenv(sa.WRITE_ENV, "1")
    st["sb"], st["db"] = sb, tmp_path / "sync.db"
    return st


def _run(world, th=None, log_path=None):
    return sa.run_apply(blocks_db="x", things_db="y", sync_db=world["db"], base_url="http://t",
                        things_writer=th or sa.FakeThings(), now=NOW, log_path=log_path)


def test_write_gate_off_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv(sa.WRITE_ENV, raising=False)
    with pytest.raises(SystemExit):
        sa.run_apply(blocks_db="x", things_db="y", sync_db=tmp_path / "s.db", base_url="http://t", now=NOW)
    assert se.main(["--apply", "--once", "--things-db", "x"]) == 3
    assert not (tmp_path / "s.db").exists()


def test_enqueue_dedupes_and_marks_stale(tmp_path):
    c = sa.pending_conn(tmp_path / "sync.db")
    a = se._act("place_task", "T1", "보고서", approval=True, reason="r", slots=[])
    b = se._act("place_task", "T2", "나", approval=True, reason="r", slots=[])
    auto = se._act("adopt", "T3", "다", approval=False, reason="r")
    assert sa.enqueue(c, [a, b, auto]) == 2
    assert sa.enqueue(c, [a]) == 0                 # 같은 제안은 다시 안 들어간다
    st = dict(c.execute("SELECT key, status FROM sync_pending").fetchall())
    assert st == {"T1": "new", "T2": "stale"}      # 더는 안 나오는 제안은 낡음으로 닫는다


def test_full_flow_queue_approve_apply_then_no_echo(world):
    rep = _run(world)
    assert rep["queued"] == 1 and rep["auto"] == [] and world["sb"].calls == []   # 승인 전에는 안 쓴다
    c = sa.pending_conn(world["db"])
    pid = c.execute("SELECT id FROM sync_pending").fetchone()[0]
    c.execute("UPDATE sync_pending SET status = 'approved' WHERE id = ?", (pid,))
    c.commit()
    rep = _run(world)
    assert len(rep["approved"]) == 1 and not rep["errors"]
    pinned = [k for k, s in world["sb"].slots.items() if s["things_id"] == "T1"]
    assert len(pinned) == 2 and all(k.split("/")[1] in ("B1", "B2") for k in pinned)
    assert c.execute("SELECT status FROM sync_pending WHERE id = ?", (pid,)).fetchone()[0] == "done"
    # 반영 뒤 장부가 새 모습을 알고 있으므로 다음 회차에는 할 일이 없다(에코 없음)
    n = len(world["sb"].calls)
    rep = _run(world)
    assert rep["auto"] == [] and rep["queued"] == 0 and len(world["sb"].calls) == n


def test_auto_propagation_slot_move_to_things(world):
    th = sa.FakeThings()
    # 이미 꽂혀 있는 칸을 장부에 적고(adopt), 사람이 칸을 일요일로 옮긴 상황
    world["slots"][:] = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    world["sb"].__init__(world["slots"])
    world["things"]["T1"] = task(btag="B5")
    rep = _run(world, th)
    assert rep["auto"] == ["adopt 보고서"]
    world["slots"][:] = day("2026-12-19") + day("2026-12-20", filled={"B6/2": "보고서"}, things={"B6/2": "T1"})
    world["sb"].__init__(world["slots"])
    rep = _run(world, th)
    assert rep["auto"] == ["things_set_when 보고서"]
    assert th.calls == [("set_when", "T1", "2026-12-20"), ("set_btag", "T1", "B6")]


def test_inbox_task_date_untouched(world):
    th = sa.FakeThings()
    world["slots"][:] = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    world["things"]["T1"] = task(btag="B5", inbox=True)
    _run(world, th)
    world["slots"][:] = day("2026-12-19") + day("2026-12-20", filled={"B6/2": "보고서"}, things={"B6/2": "T1"})
    _run(world, th)
    assert th.calls == [("set_btag", "T1", "B6")]      # Inbox 할 일은 날짜를 넣지 않는다(Todoist 삭제 방지)


def test_approved_but_slot_filled_meanwhile_fails_safely(world):
    _run(world)
    c = sa.pending_conn(world["db"])
    c.execute("UPDATE sync_pending SET status = 'approved'")
    c.commit()
    act = json.loads(c.execute("SELECT action FROM sync_pending").fetchone()[0])
    first = act["detail"]["slots"][0]["slot"]
    world["sb"].slots[first]["text"] = "사람이 적음"          # 승인과 반영 사이에 사람이 칸을 씀
    rep = _run(world)
    # 제안 내용이 달라졌으므로 낡은 승인으로 보고 쓰지 않는다(사람이 적은 칸은 그대로)
    assert rep["approved"] == [] and c.execute("SELECT status FROM sync_pending ORDER BY id LIMIT 1").fetchone()[0] == "stale"
    assert world["sb"].slots[first]["text"] == "사람이 적음"


def test_breaker_blocks_auto_actions(world):
    led = se.Ledger(world["db"])
    for i in range(4):
        led.note_action("T1")
    world["slots"][:] = day("2026-12-19", filled={"B5/1": "보고서"}, things={"B5/1": "T1"})
    rep = _run(world)
    assert rep["blocked"] == ["T1"] and rep["auto"] == []


def test_cal_todo_creates_things_and_links_event(world, monkeypatch):
    ev = [{"date": "2026-12-19", "all_day": False, "start": "21:00", "end": "21:30", "title": "할: 세금 신고",
           "uid": "u1"}]
    world["things"].clear()
    monkeypatch.setattr(se, "collect", lambda **kw: (world["things"], world["slots"], ev))
    th = sa.FakeThings()
    _run(world, th)
    c = sa.pending_conn(world["db"])
    c.execute("UPDATE sync_pending SET status = 'approved' WHERE kind = 'cal_todo'")
    c.commit()
    rep = _run(world, th)
    assert th.calls[0][0] == "add" and not rep["errors"]
    link = se.Ledger(world["db"]).links()[0]
    assert link["gcal_event_id"] == "u1@2026-12-19" and link["things_uuid"].startswith("FAKE")


# ---------------------------------------------------------------- 승인함 화면
def _seed_pending():
    c = sa.pending_conn(cfg.DB_PATH.parent / "sync.db")
    c.execute("DELETE FROM sync_pending")
    c.commit()
    sa.enqueue(c, [se._act("place_task", "T1", "보고서", approval=True, reason="2칸 필요",
                           slots=[{"slot": "2026-12-19/B1/1", "start": "07:30", "end": "08:00", "text": "보고서"}])])
    pid = c.execute("SELECT id FROM sync_pending").fetchone()[0]
    c.close()
    return pid


def test_sync_page_and_approve(client):
    pid = _seed_pending()
    r = client.get("/sync")
    assert r.status_code == 200 and "보고서" in r.text and "2026-12-19/B1/1" in r.text
    assert "쓰기가 지금 돌고 있지 않습니다" in r.text
    page = client.get("/suggest").text     # 옛 제안함 주소는 GTD 탭으로 간다(오른쪽 위 작은 '칸 승인함' 링크에 대기 수)
    assert 'class="gtd-synclink"' in page and "칸 승인함 <b>1</b>" in page
    r = client.post(f"/sync/approve/{pid}", follow_redirects=False)
    assert r.status_code == 303
    r = client.post(f"/sync/reject/{pid}", follow_redirects=False)     # 이미 승인한 것은 못 바꾼다
    assert "이미" in r.headers["location"] or "%EC%9D%B4%EB%AF%B8" in r.headers["location"]
    c = sa.pending_conn(cfg.DB_PATH.parent / "sync.db")
    assert c.execute("SELECT status FROM sync_pending WHERE id = ?", (pid,)).fetchone()[0] == "approved"


def test_partial_failure_rolls_back_written_slots(world):
    """두 칸 중 둘째 칸 연결이 실패하면 첫 칸에 쓴 글을 되돌린다."""
    _run(world)
    c = sa.pending_conn(world["db"])
    c.execute("UPDATE sync_pending SET status = 'approved'")
    c.commit()
    sb = world["sb"]
    orig_pin = sb.pin
    calls = {"n": 0}

    def flaky_pin(s, uuid, title):
        calls["n"] += 1
        if calls["n"] == 2:
            raise sa.WriteError("연결 실패")
        orig_pin(s, uuid, title)
    sb.pin = flaky_pin
    rep = _run(world)
    assert rep["errors"] and "되돌린 칸" in rep["errors"][0]
    assert not any(s["text"] or s["things_id"] for s in sb.slots.values())


def test_stale_approval_is_not_applied(world):
    _run(world)
    c = sa.pending_conn(world["db"])
    c.execute("UPDATE sync_pending SET status = 'approved'")
    c.commit()
    world["things"]["T1"] = task(n=2, d="2026-12-20")   # 승인 뒤 Things 날짜가 바뀜 → 제안 내용이 달라짐
    world["slots"][:] = day("2026-12-19") + day("2026-12-20")
    world["sb"].__init__(world["slots"])
    rep = _run(world)
    assert rep["approved"] == [] and world["sb"].calls == []
    assert c.execute("SELECT status FROM sync_pending ORDER BY id LIMIT 1").fetchone()[0] == "stale"


def test_live_mode_and_apply_report(tmp_path, world):
    latest = tmp_path / "sync_shadow_latest.json"
    assert sa.live_mode(latest) == ""                       # 파일 없음
    _run(world, sa.FakeThings(), log_path=tmp_path / "sync_shadow.log")
    assert sa.live_mode(latest) == "apply"
    import os, time
    old = time.time() - 3600
    os.utime(latest, (old, old))
    assert sa.live_mode(latest) == ""                       # 20분 넘게 안 돌면 꺼진 것으로 본다


def test_apply_runs_one_at_a_time(tmp_path, monkeypatch):
    """쓰기 회차가 이미 잠금을 잡고 있으면 새 회차는 아무것도 안 하고 끝난다."""
    import fcntl
    monkeypatch.setenv(sa.WRITE_ENV, "1")
    db = tmp_path / "sync.db"
    held = open(db.with_suffix(".lock"), "w")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    called = []
    monkeypatch.setattr(sa, "run_apply", lambda **k: called.append(k) or {})
    rc = se.main(["--apply", "--once", "--quiet", "--no-cal", "--sync-db", str(db), "--things-db", "x",
                  "--log", str(tmp_path / "l.log")])
    assert rc == 0 and not called
    held.close()


def test_place_on_other_day_moves_things_date():
    """할 일 날짜(지난 날 등)와 다른 날 칸에 놓으면 Things 날짜를 그 칸 날짜로 맞춘다. 같은 날이면 건드리지 않는다."""
    slots = day("2026-12-19")
    sb, th = FakeSB(slots), sa.FakeThings()
    free = [s for s in slots if s["text"] == ""][:1]
    a = se._act("place_task", "T1", "보고서", approval=True, reason="r", date="2026-12-09",
                slots=[{"slot": se.slot_key(free[0]), "slot_id": free[0]["id"], "start": "", "end": "",
                        "text": "보고서"}])
    sa.execute(a, sb, th, slots, NOW, {})
    assert ("set_when", "T1", "2026-12-19") in [c[:3] for c in th.calls]
    th2 = sa.FakeThings()
    a["detail"]["date"] = "2026-12-19"
    a["detail"]["slots"][0]["slot"] = se.slot_key([s for s in slots if s["text"] == ""][0])
    sa.execute(a, FakeSB(day("2026-12-19")), th2, day("2026-12-19"), NOW, {})
    assert not [c for c in th2.calls if c[0] == "set_when"]


def test_same_btag_not_rewritten_and_no_echo(world):
    """칸을 같은 블록의 다른 날로 옮기면 날짜만 바꾸고(B 태그는 그대로라 안 건드림), 다음 회차는 조용하다."""
    th = sa.FakeThings()
    world["slots"][:] = day("2026-12-19", filled={"B6/1": "보고서"}, things={"B6/1": "T1"})
    world["sb"].__init__(world["slots"])
    world["things"]["T1"] = task(btag="B6")
    _run(world, th)
    world["slots"][:] = day("2026-12-19") + day("2026-12-20", filled={"B6/2": "보고서"}, things={"B6/2": "T1"})
    world["sb"].__init__(world["slots"])
    rep = _run(world, th)
    assert rep["auto"] == ["things_set_when 보고서"] and th.calls == [("set_when", "T1", "2026-12-20")]
    world["things"]["T1"] = task(btag="B6", d="2026-12-20")      # Things 가 바뀐 모습을 다시 읽음
    rep = _run(world, th)
    assert rep["auto"] == [] and len(th.calls) == 1


def test_both_sides_already_agree_only_relinks(world):
    """지난 회차에 Things 를 고쳤는데 장부를 못 고친 상태(또는 사람이 양쪽을 다 옮김): 쓰지 않고 장부만 새로, 그다음은 조용."""
    th = sa.FakeThings()
    world["slots"][:] = day("2026-12-19", filled={"B6/1": "보고서"}, things={"B6/1": "T1"})
    world["sb"].__init__(world["slots"])
    world["things"]["T1"] = task(btag="B6")
    _run(world, th)
    world["slots"][:] = day("2026-12-19") + day("2026-12-20", filled={"B6/2": "보고서"}, things={"B6/2": "T1"})
    world["sb"].__init__(world["slots"])
    world["things"]["T1"] = task(btag="B6", d="2026-12-20")
    rep = _run(world, th)
    assert rep["auto"] == ["adopt 보고서"] and th.calls == [] and world["sb"].calls == []
    rep = _run(world, th)
    assert rep["auto"] == []


def test_things_py_output_with_u2028_in_notes(monkeypatch):
    """things.py 결과 JSON 의 메모에 U+2028 이 있어도 성공으로 읽는다(splitlines 는 그 글자에서 잘랐다)."""
    import subprocess
    out = 'log line\n{"ok": true, "id": "X", "value": "첫 줄 둘째 줄"}\n'
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    assert sa.ThingsWriter()._things_py("set-when", "X", "2026-12-21")["id"] == "X"
    bad = '{"ok": false, "error": "없는 할 일\u2028메모"}\n'
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, bad, ""))
    with pytest.raises(sa.WriteError, match="없는 할 일"):
        sa.ThingsWriter()._things_py("set-when", "X", "2026-12-21")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "망가짐", "err"))
    with pytest.raises(sa.WriteError):
        sa.ThingsWriter()._things_py("set-when", "X", "2026-12-21")
