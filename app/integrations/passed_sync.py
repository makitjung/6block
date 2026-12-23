# 이관 처리(aihub passed-done)가 끝난 Things 할 일을 6블록 칸·구글 캘린더 일정에도 처리됨으로 맞추는 모듈
"""AIHub 의 passed_done 이 Things 반영 뒤에 부른다(6block/.venv/bin/python -m app.integrations.passed_sync ID ACTION).

곳별로 따로 실행하고 하나가 실패해도 나머지는 진행한다. 같은 건을 두 번 불러도 결과가 같다. 출력은 JSON 한 줄.
- 6블록: complete → things_sync.pull(오늘, force) 한 번(기존 완료 맞추기 경로 그대로: 이미 시작한 오늘 칸만 체크, 아직 오지 않은 칸은 둠),
         drop → 오늘 이후 칸의 Things 연결만 풂(칸 글은 둠), when → 기존 5분 연동에 맡김.
- 캘린더: sync_links.things_uuid 로 gcal_event_id 를 찾아 complete 일 때만 제목 앞에 '✓ '. 연결이 없으면 '연결 없음'.
"""
import json
import os
import sqlite3
import sys
from datetime import datetime

from app.common import KST
from app.db import get_conn
from app.integrations import gcal_write, things_sync
from app.integrations.sync_engine import DEFAULT_SYNC_DB


def _linked_event(things_id: str, sync_db=None):
    path = sync_db or DEFAULT_SYNC_DB
    if not os.path.exists(path):
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT gcal_event_id FROM sync_links WHERE things_uuid = ? AND gcal_event_id IS NOT NULL",
                          (things_id,)).fetchone()
    finally:
        con.close()
    return row[0] if row else None


def sync_sixblock(things_id: str, action: str, today: str) -> dict:
    with get_conn() as conn:
        rows = conn.execute("SELECT date, start_time, done FROM slots WHERE things_id = ? AND date >= ? ORDER BY date, start_time",
                            (things_id, today)).fetchall()
    if not rows:
        return {"ok": True, "status": "연결 없음", "slots": 0}
    if action == "drop":
        with get_conn() as conn:
            n = conn.execute("UPDATE slots SET things_id = NULL, updated_at = ? WHERE things_id = ? AND date >= ?",
                             (datetime.now(KST).isoformat(timespec="seconds"), things_id, today)).rowcount
        return {"ok": True, "status": "연결 풀림", "slots": n}
    if action == "when":
        return {"ok": True, "status": "날짜는 5분 연동이 옮김", "slots": len(rows)}
    checked = things_sync.pull(today, force=True)
    with get_conn() as conn:
        done = conn.execute("SELECT COUNT(*) FROM slots WHERE things_id = ? AND date = ? AND done = 1", (things_id, today)).fetchone()[0]
    return {"ok": True, "status": "완료 반영(이미 시작한 오늘 칸만 체크, 앞으로의 칸은 그대로)", "slots": len(rows),
            "checked_now": checked, "done_today": done}


def sync_calendar(things_id: str, action: str, sync_db=None) -> dict:
    if action != "complete":
        return {"ok": True, "status": "해당 없음(완료일 때만 ✓)"}
    ev = _linked_event(things_id, sync_db)
    if not ev:
        return {"ok": True, "status": "연결 없음"}
    r = gcal_write.mark_event_done(ev)
    return {"ok": r["ok"], "status": ("✓ 붙임" if r["changed"] else r["why"] or "이미 처리됨") if r["ok"] else "실패", "why": r["why"]}


def run(things_id: str, action: str, sync_db=None, today=None) -> dict:
    today = today or datetime.now(KST).strftime("%Y-%m-%d")
    out = {}
    for name, fn in (("6블록", lambda: sync_sixblock(things_id, action, today)),
                     ("캘린더", lambda: sync_calendar(things_id, action, sync_db))):
        try:
            out[name] = fn()
        except Exception as e:      # 한 곳이 실패해도 나머지는 진행한다
            out[name] = {"ok": False, "status": "실패", "why": f"{type(e).__name__}: {str(e)[:120]}"}
    return out


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "complete"), ensure_ascii=False))
