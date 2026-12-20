# 상담에서 정한 일을 배치안으로 보여 주고(--propose), 매킷이 확정하면 Things 할 일·프로젝트를 만들고 6블록 칸에 바로 넣는 명령(--commit)
"""어느 Claude 대화에서든 맥미니에서 부른다.

  cd ~/dev/6block && .venv/bin/python -m app.integrations.sync_consult --propose 입력.json   # 쓰지 않음
  cd ~/dev/6block && .venv/bin/python -m app.integrations.sync_consult --commit            # 마지막 배치안 그대로 씀

입력 JSON(할 일 하나 또는 프로젝트+하위 할 일)
  {"title": "보고서 초안", "dur": "1h", "date": "2026-12-22", "block": "B6", "notes": "...", "deadline": "2026-12-24"}
  {"project": "전기기사 회로 정리", "notes": "...", "deadline": "...",
   "items": [{"title": "1장 요약", "dur": "1h", "date": "2026-12-22"}, {"title": "기출 풀기", "dur": "3h"}]}
  dur 은 30m·1h·2h·90m·3h 처럼 쓴다. 한 할 일은 최대 2h(4칸): 넘거나 할 일이 둘 이상이면 Things 프로젝트로 만든다.
  block 을 주면 그 블록만, date 를 주면 그날부터(없으면 오늘부터) 연동 엔진의 허용 칸 규칙으로 찾는다.

--propose 는 ~/6block-data/consult_plan.json 에 배치안을 남기고 표로 보여 준다.
--commit 은 그 배치안을 그대로(--plan 으로 다른 파일 가능) 쓴다. 쓰기 직전 칸이 비었는지 다시 보고,
차 있으면 그 할 일은 '확정' 태그 없이 만들어 승인함으로 돌린다. 연동 5분 작업과 같은 잠금을 잡아 겹치지 않는다.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from app.integrations import sync_engine as se

DATA_DIR = Path.home() / "6block-data"
PLAN_FILE = DATA_DIR / "consult_plan.json"
TAG_OF = {1: "30m", 2: "1h", 4: "2h"}
WEEKDAY = "월화수목금토일"
MAX_SLOTS = 4                       # 한 할 일 최대 칸 수(2h)


# ---------------------------------------------------------------- 입력 → 할 일 목록
def _slots_of(dur) -> int:
    """'30m'·'1h'·'90m'·'1.5h'·'3h' → 30분 칸 수. 비면 1칸."""
    if dur in (None, "", 0):
        return 1
    t = str(dur).strip().lower()
    mins = float(t[:-1]) * 60 if t.endswith("h") else float(t[:-1]) if t.endswith("m") else float(t)
    return max(1, math.ceil(mins / 30))


def _chunks(n: int) -> list[int]:
    """칸 수를 Things 시간 태그(4·2·1칸)로 나눈다. 5칸 → [4, 1]."""
    out = []
    for size in (4, 2, 1):
        while n >= size:
            out.append(size)
            n -= size
    return out


def normalize(spec: dict) -> dict:
    """입력을 {project, notes, deadline, items:[{title, notes, deadline, slots, tag, btag, date}]} 로 편다."""
    items_in = spec.get("items") or [spec]
    items = []
    for it in items_in:
        title = (it.get("title") or "").strip()
        if not title:
            raise ValueError("할 일 제목이 비었습니다")
        block = (it.get("block") or "").strip().upper()
        if block and block not in se.CORE:
            raise ValueError(f"블록은 B1~B6 중 하나: {block}")
        parts = _chunks(_slots_of(it.get("dur")))
        for i, n in enumerate(parts, 1):
            items.append({"title": title if len(parts) == 1 else f"{title} ({i}/{len(parts)})",
                          "notes": it.get("notes") or "", "deadline": it.get("deadline") or "",
                          "slots": n, "tag": TAG_OF[n], "btag": block, "date": it.get("date") or ""})
    project = (spec.get("project") or "").strip()
    if not project and len(items) > 1:
        project = (spec.get("title") or items_in[0].get("title") or "").strip()   # 2h 넘는 할 일 하나 → 그 제목의 프로젝트
    return {"project": project, "notes": spec.get("notes", "") if spec.get("items") else "",
            "deadline": spec.get("deadline", "") if spec.get("items") else "", "items": items}


# ---------------------------------------------------------------- 배치안
def propose(spec: dict, slots: list[dict], events: list[dict], now: datetime) -> dict:
    plan = normalize(spec)
    free = se.free_slots(slots, events, now)
    taken: set[str] = set()
    today = now.date().isoformat()
    for it in plan["items"]:
        first_day = max(it["date"] or today, today)
        got = se.plan_placement({"title": it["title"], "slots_needed": it["slots"], "btag": it["btag"]},
                                free, first_day, taken)
        it["plan"] = got or []
        if got:
            taken.update(p["slot"] for p in got)
            it["when"] = got[0]["slot"].split("/")[0]
            it["shifted"] = bool(it["date"]) and it["when"] != it["date"]
        else:
            it["when"] = first_day
            it["shifted"] = False
            it["short"] = (f"{first_day}부터 {se.SEARCH_DAYS}일 안에 빈 허용 칸이 모자람"
                           + (f"({it['btag']} 만)" if it["btag"] else ""))
    plan["made_at"] = now.isoformat(timespec="seconds")
    return plan


def _md(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.month}/{x.day}({WEEKDAY[x.weekday()]})"


def table(plan: dict) -> str:
    lines = [f"프로젝트: {plan['project']}" if plan["project"] else "단독 할 일"]
    for i, it in enumerate(plan["items"], 1):
        want = f", 원하는 날 {_md(it['date'])}" if it["date"] else ""
        blk = f", {it['btag']}" if it["btag"] else ""
        head = f"{i}. {it['title']} ({it['tag']}{want}{blk})"
        if it["plan"]:
            where = " · ".join(f"{p['slot'].split('/')[1]}-{p['slot'].split('/')[2]} {p['start']}"
                               for p in it["plan"])
            days = sorted({p["slot"].split("/")[0] for p in it["plan"]})
            lines.append(f"{head} → {', '.join(_md(d) for d in days)} {where}"
                         + (" (원하는 날에 자리가 없어 밀림)" if it["shifted"] else ""))
        else:
            lines.append(f"{head} → 자리 없음: {it['short']}. 확정하면 날짜만 넣고 승인함으로")
    return "\n".join(lines)


# ---------------------------------------------------------------- Things 쓰기(AppleScript)
MAKE = '''on run argv
set {kind, nm, nt, tg, w, dl, pid} to argv
tell application "Things3"
  if tg is not "" then
    set AppleScript's text item delimiters to ","
    set parts to text items of tg
    set AppleScript's text item delimiters to ""
    repeat with x in parts
      if not (exists tag (x as text)) then make new tag with properties {name:(x as text)}
    end repeat
  end if
  if kind is "project" then
    set obj to make new project with properties {name:nm, notes:nt}
  else if pid is not "" then
    -- 'at end of project' 는 Things 3.25 가 무시해 Inbox 로 간다. 만들 때 project 속성으로 바로 넣는다
    set obj to make new to do with properties {name:nm, notes:nt, tag names:tg, project:(project id pid)}
  else
    set obj to make new to do with properties {name:nm, notes:nt, tag names:tg}
  end if
  if w is not "" then schedule obj for my mkdate(w)
  if dl is not "" then set due date of obj to my mkdate(dl)
  return id of obj
end tell
end run
on mkdate(s)
  set d to current date
  set time of d to 0
  set day of d to 1
  set year of d to ((text 1 thru 4 of s) as integer)
  set month of d to ((text 6 thru 7 of s) as integer)
  set day of d to ((text 9 thru 10 of s) as integer)
  return d
end mkdate'''

SET_TAGS = '''on run argv
set {tid, tg} to argv
tell application "Things3" to set tag names of to do id tid to tg
end run'''


class ThingsMaker:
    def _osa(self, script, *args) -> str:
        r = subprocess.run(["osascript", "-e", script, *args], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"Things 쓰기 실패: {r.stderr.strip()[-200:]}")
        return r.stdout.strip()

    def project(self, name, notes, deadline) -> str:
        return self._osa(MAKE, "project", name, notes, "", "", deadline, "")

    def todo(self, name, notes, tags, when, deadline, project_id="") -> str:
        return self._osa(MAKE, "todo", name, notes, ",".join(tags), when, deadline, project_id)

    def set_tags(self, tid, tags):
        self._osa(SET_TAGS, tid, ", ".join(tags))


# ---------------------------------------------------------------- 확정 반영
def commit(plan: dict, slots: list[dict], sb, th) -> dict:
    """배치안대로 Things 에 만들고 칸에 넣는다. slots 는 쓰기 직전에 다시 읽은 칸."""
    from app.integrations import sync_apply as sa
    by_key = {se.slot_key(s): s for s in slots}
    out = {"project": None, "items": []}
    if plan["project"]:
        out["project"] = {"title": plan["project"], "id": th.project(plan["project"], plan["notes"], plan["deadline"])}
    pid = out["project"]["id"] if out["project"] else ""
    for it in plan["items"]:
        res = {"title": it["title"], "slots": [p["slot"] for p in it["plan"]]}
        out["items"].append(res)
        try:
            ok = bool(it["plan"])
            if ok:
                try:
                    sa._check_free(by_key, it["plan"])
                except sa.WriteError as ex:
                    ok, res["why"] = False, f"칸이 그사이 참: {ex}"
            elif it.get("short"):
                res["why"] = it["short"]
            base = [it["tag"]] + ([it["btag"]] if it["btag"] else [])
            # 확정 태그는 칸에 넣은 뒤에 붙인다. 중간에 멈춰도 '확정'만 남아 상담 없이 자동 배치되는 일이 없게
            res["id"] = tid = th.todo(it["title"], it["notes"], base, it["when"], it["deadline"], pid)
            if ok:
                try:
                    sa._place(sb, by_key, it["plan"], tid)
                except Exception as ex:
                    ok, res["why"] = False, f"칸 쓰기 실패: {ex}"
            if ok:
                th.set_tags(tid, base + [se.CONFIRM_TAG])
                res["result"] = "칸에 넣음"
            else:
                res["result"] = "승인함으로(5분 안에 제안이 올라옴)"
        except Exception as ex:      # 한 할 일이 실패해도 나머지는 계속, 무엇이 만들어졌는지는 결과에 남긴다
            res["result"], res["why"] = "실패", str(ex)[:300]
    return out


# ---------------------------------------------------------------- 명령
def _read_world(now: datetime, days: int, use_cal: bool, blocks_db):
    start = now.date()
    end = start + timedelta(days=days + se.SEARCH_DAYS)
    se.read_forbidden(blocks_db)
    slots = se.read_slots(blocks_db, start, end)
    events = (se.read_events(start, end) + se.read_work_events(start, end)) if use_cal else []
    return slots, events


def main(argv=None):
    p = argparse.ArgumentParser(description="상담 확정 배치(배치안 보기·확정 반영)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--propose", metavar="입력.json", help="배치안만 계산(쓰지 않음). '-' 면 표준입력")
    g.add_argument("--commit", action="store_true", help="배치안을 Things·6블록에 씀")
    p.add_argument("--plan", default=str(PLAN_FILE), help="배치안 파일(propose 가 쓰고 commit 이 읽음)")
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--blocks-db")
    p.add_argument("--sync-db", default=str(se.DEFAULT_SYNC_DB))
    p.add_argument("--no-cal", action="store_true")
    p.add_argument("--now", help="시험용 기준 시각(ISO, KST)")
    a = p.parse_args(argv)
    from app import config
    from app.common import KST
    now = datetime.fromisoformat(a.now).replace(tzinfo=KST) if a.now else datetime.now(KST)
    blocks_db = a.blocks_db or config.DB_PATH
    plan_path = Path(a.plan)
    if a.propose:
        spec = json.load(sys.stdin if a.propose == "-" else open(a.propose, encoding="utf-8"))
        want = [it.get("date") for it in (spec.get("items") or [spec]) if it.get("date")]
        days = max([(date.fromisoformat(d) - now.date()).days for d in want] + [0]) + 1
        slots, events = _read_world(now, days, not a.no_cal, blocks_db)
        plan = propose(spec, slots, events, now)
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        print(table(plan))
        if not se._work_ok and not a.no_cal:
            print("주의: '업무' 캘린더를 못 읽어 평일 B2~B4 는 이번 배치안에서 뺐습니다")
        print(f"\n배치안 파일: {plan_path}")
        return 0
    from app.integrations import sync_apply as sa
    lock = open(Path(a.sync_db).with_suffix(".lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)          # 연동 5분 회차·다른 확정이 도는 중이면 끝날 때까지 기다린다
    try:
        if not plan_path.exists():
            print("확정할 배치안이 없습니다(이미 반영했거나 --propose 를 먼저 하세요)", file=sys.stderr)
            return 1
        running = plan_path.with_suffix(".running.json")
        plan_path.rename(running)             # 잠금 안에서 먼저 치워 같은 배치안을 두 번 쓰지 않게
        try:
            plan = json.loads(running.read_text(encoding="utf-8"))
            last = max([p["slot"].split("/")[0] for it in plan["items"] for p in it["plan"]]
                       + [now.date().isoformat()])
            slots = se.read_slots(blocks_db, now.date(), date.fromisoformat(last))
            res = commit(plan, slots, sa.SixblockWriter(a.base_url), ThingsMaker())
        finally:
            # 실패한 할 일이 있어도 다시 쓰지 않는다(이미 만든 것이 겹쳐 생김). 결과의 '실패'를 보고 새 배치안으로
            running.rename(plan_path.with_suffix(".done.json"))
    finally:
        lock.close()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
