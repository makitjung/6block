# 연동 엔진의 행동을 실제로 반영하는 실행기(2단계, 기본 꺼짐): 자동 행동은 바로, 새 배치·쪼개기는 승인 대기열을 거친다
"""켜는 조건은 둘이다. 환경값 SIXBLOCK_SYNC_WRITE=1 과 명령 --apply. 하나라도 없으면 아무것도 쓰지 않는다.

쓰는 길
1. 6블록: 운영 서버의 저장 API 로만 쓴다(/save/field 에 expected_value, /slot/things/{id}).
   DB 를 직접 열어 쓰지 않으므로 화면·자동 규칙·피클과 같은 잠금·충돌 검사를 지난다.
   빈 칸에 쓸 때는 expected_value="" 를 주어, 그 사이 사람이 적은 칸이면 409 로 멈춘다.
2. Things: (CWK)일상/bin/things.py(add·set-when)와 B 태그 바꾸기 AppleScript 만 쓴다(Things DB 에는 쓰지 않는다).
3. 승인 대기열: sync.db 의 sync_pending. 화면(/sync)의 단추는 상태만 approved 로 바꾸고,
   실제 반영은 다음 회차의 이 실행기가 한다(쓰는 길을 하나로 모으고, 서버가 자기 API 를 부르다 막히는 일을 피한다).
4. 반영할 때마다 Ledger.note_action 으로 횟수를 세어 10분에 3번을 넘으면 그 항목을 차단한다.
5. 반영한 뒤 세 쪽을 다시 읽어 장부 지문을 새로 적는다. 그래야 다음 회차에 내가 쓴 것을 '바뀜'으로 보지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from app.integrations import sync_engine as se

WRITE_ENV = "SIXBLOCK_SYNC_WRITE"
THINGS_PY = (Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/(CWK)일상/bin/things.py")
APPROVAL_KINDS_EXEC = {"place_task", "cal_todo", "cal_conflict"}   # 승인하면 실제로 쓰는 것
# 나머지 승인 행동(unplaceable·forbidden·blocked·error)은 알림이라, 승인은 '확인함'으로만 닫는다

PENDING_DDL = """
CREATE TABLE IF NOT EXISTS sync_pending (
    id INTEGER PRIMARY KEY,
    digest TEXT NOT NULL UNIQUE,      -- (종류, 키, 내용) 지문. 같은 제안은 한 줄만
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    title TEXT,
    reason TEXT,
    action TEXT NOT NULL,             -- 행동 JSON
    status TEXT NOT NULL DEFAULT 'new',   -- new | approved | rejected | done | failed | stale
    result TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS sync_pending_status ON sync_pending(status, id);
"""


def write_enabled() -> bool:
    return os.environ.get(WRITE_ENV, "").strip() == "1"


def live_mode(latest_path, now_ts: float | None = None, fresh_sec: int = 1200) -> str:
    """서버 화면용: 5분 작업이 최근(20분 안)에 어떤 모드로 돌았나. 'apply'·'shadow'·'' (없거나 오래됨)."""
    import time
    try:
        st = os.stat(latest_path)
        if abs((now_ts or time.time()) - st.st_mtime) > fresh_sec:   # 시계가 어긋난 미래 파일도 낡은 것으로
            return ""
        return json.loads(open(latest_path, encoding="utf-8").read()).get("mode", "shadow")
    except (OSError, ValueError):
        return ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def pending_conn(path):
    c = sqlite3.connect(str(path), timeout=5)
    c.row_factory = sqlite3.Row
    c.executescript(se.LINK_DDL + PENDING_DDL)
    return c


def act_digest(a: dict) -> str:
    raw = json.dumps([a["kind"], a["key"], a["detail"]], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()


def enqueue(conn, acts: list[dict]) -> int:
    """승인 행동을 대기열에 넣는다. 같은 지문은 한 번만. 지금 회차에 더는 안 나오는 새 제안은 stale 로 닫는다."""
    seen, n = set(), 0
    for a in acts:
        if not a["needs_approval"]:
            continue
        d = act_digest(a)
        seen.add(d)
        cur = conn.execute(
            "INSERT OR IGNORE INTO sync_pending (digest, kind, key, title, reason, action, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (d, a["kind"], a["key"], a["title"], a["reason"], json.dumps(a, ensure_ascii=False), _now()))
        n += cur.rowcount
    for r in conn.execute("SELECT id, digest FROM sync_pending WHERE status = 'new'").fetchall():
        if r["digest"] not in seen:
            conn.execute("UPDATE sync_pending SET status = 'stale', decided_at = ? WHERE id = ?", (_now(), r["id"]))
    conn.commit()
    return n


# ---------------------------------------------------------------- 쓰기 도구
class WriteError(RuntimeError):
    pass


class SixblockWriter:
    """운영 서버 API 로만 6블록에 쓴다. CSRF 검사를 지나도록 Origin 을 서버 자신으로 준다."""

    def __init__(self, base_url="http://127.0.0.1:8000"):
        self.base = base_url.rstrip("/")

    def _post(self, path: str, data: dict) -> tuple[int, dict]:
        body = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(self.base + path, data=body, method="POST",
                                     headers={"Origin": self.base,
                                              "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def _ident(self, s: dict) -> dict:
        return {"date": s["date"], "start_time": s["start"], "end_time": s["end"]}

    def put_text(self, s: dict, text: str, expected: str):
        if not s.get("id"):
            raise WriteError(f"{se.slot_key(s)} 칸이 아직 6블록에 없음(그 날 화면을 한 번 열어야 생김)")
        code, js = self._post("/save/field", {"entity": "slot", "id": s["id"], "field": "do_text", "value": text,
                                              "expected_value": expected, **self._ident(s)})
        if code != 200 or not js.get("ok"):
            raise WriteError(f"{se.slot_key(s)} 글 쓰기 실패 {code} {js.get('error', '')}")

    def pin(self, s: dict, uuid: str, title: str):
        code, js = self._post(f"/slot/things/{s['id']}", {"things_id": uuid, "title": title, **self._ident(s)})
        if code != 200 or not js.get("ok"):
            raise WriteError(f"{se.slot_key(s)} Things 연결 실패 {code} {js.get('error', '')}")


SET_BTAG = '''on run argv
set {tid, newtag} to argv
-- 태그 이름 글을 Things 밖에서 나눈다(tell 안에서 text items 를 부르면 Things 가 받아 -1700 오류)
tell application "Things3" to set tn to tag names of to do id tid
set AppleScript's text item delimiters to ", "
set parts to text items of tn
set keep to {}
repeat with x in parts
  set x to x as text
  if x is not "" and x is not in {"B1", "B2", "B3", "B4", "B5", "B6"} then set end of keep to x
end repeat
if newtag is not "" then set end of keep to newtag
set joined to keep as text
set AppleScript's text item delimiters to ""
tell application "Things3"
  if newtag is not "" and not (exists tag newtag) then make new tag with properties {name:newtag}
  set tag names of to do id tid to joined
  return name of to do id tid
end tell
end run'''


class ThingsWriter:
    """Things 쓰기는 기존 things.py 와 AppleScript 로만 한다."""

    def _things_py(self, *args) -> dict:
        r = subprocess.run(["/usr/bin/python3", str(THINGS_PY), *args], capture_output=True, text=True, timeout=30)
        from app.integrations.gtd import _last_json   # '\n' 으로만 나눠 읽는 공용 함수(메모 속 U+2028 대비)
        js = _last_json(r.stdout.strip())
        if not js:
            raise WriteError(f"things.py {args[0]} 실패: {(r.stderr or r.stdout)[-200:]}")
        if not js.get("ok"):
            raise WriteError(f"things.py {args[0]} 실패: {js.get('error')}")
        return js

    def set_when(self, uuid: str, d: str):
        self._things_py("set-when", uuid, d)

    def set_btag(self, uuid: str, tag: str):
        r = subprocess.run(["osascript", "-e", SET_BTAG, uuid, tag], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise WriteError(f"B 태그 바꾸기 실패: {r.stderr.strip()[-200:]}")

    def add(self, title: str, when: str) -> str:
        return self._things_py("add", title, "--when", when)["id"]


class FakeThings:
    """시험용. 부른 것을 적어 두기만 한다."""

    def __init__(self):
        self.calls = []

    def set_when(self, uuid, d):
        self.calls.append(("set_when", uuid, d))

    def set_btag(self, uuid, tag):
        self.calls.append(("set_btag", uuid, tag))

    def add(self, title, when):
        self.calls.append(("add", title, when))
        return "FAKE" + hashlib.sha1(title.encode()).hexdigest()[:18]


# ---------------------------------------------------------------- 행동 반영
def _check_free(by_key, plan):
    """쓰기 전에 계획한 칸이 모두 비었는지 먼저 본다(하나라도 차 있으면 아무것도 쓰지 않는다)."""
    for p in plan:
        s = by_key.get(p["slot"])
        if s is None or s["text"] or s["things_id"]:
            raise WriteError(f"{p['slot']} 칸이 그 사이 차서 멈춤(아무것도 쓰지 않음)")


def _place(sb, by_key, plan, uuid):
    """계획한 칸에 글을 쓰고(expected '') Things 할 일을 꽂는다. 도중에 실패하면 이번에 쓴 칸을 되돌린다."""
    _check_free(by_key, plan)
    done = []
    try:
        for p in plan:
            s = by_key[p["slot"]]
            sb.put_text(s, p["text"], "")
            done.append((s, p["text"]))
            sb.pin(s, uuid, p["text"])
    except Exception as ex:
        undone = []
        for s, text in reversed(done):
            try:
                sb.put_text(s, "", text)     # 글을 비우면 서버가 Things 연결도 함께 끊는다
                undone.append(se.slot_key(s))
            except Exception:
                pass
        raise WriteError(f"{ex} (되돌린 칸: {undone or '없음'})") from ex
    return [se.slot_key(s) for s, _ in done]


def execute(a: dict, sb, th, slots: list[dict], now, links_by_key: dict, events=()) -> dict:
    """행동 하나를 반영한다. 장부에 새로 적을 연결 정보를 돌려준다({things_uuid, gcal_event_id, origin})."""
    by_key = {se.slot_key(s): s for s in slots}
    k, d = a["kind"], a["detail"]
    if k in ("adopt", "unlink"):
        return {"things_uuid": a["key"] if k == "adopt" else None}
    if k == "slot_retitle":
        for key in d.get("slots", []):
            s = by_key.get(key)
            if s and s["text"] == d.get("old"):     # 사람이 칸 글을 따로 고쳤으면 두고 간다
                sb.put_text(s, a["title"], d["old"])
        return {"things_uuid": a["key"]}
    if k == "things_set_when":
        wrote = {}
        if d.get("date") and not d.get("inbox"):     # Inbox 할 일은 날짜를 넣지 않는다(엔진이 이미 빼지만 한 번 더)
            th.set_when(a["key"], d["date"])
            wrote["fp_tdate"] = d["date"]
        if d.get("btag"):
            th.set_btag(a["key"], d["btag"])
            wrote["fp_btag"] = d["btag"]
        return {"things_uuid": a["key"], "things_wrote": wrote}
    if k == "slot_move":
        link = links_by_key.get(a["key"], {})
        uuid = link.get("things_uuid") or a["key"]
        new = d["new"] if isinstance(d.get("new"), list) else []
        # 새 칸을 먼저 쓰고 나서 옛 칸을 비운다(중간에 실패해도 할 일이 칸에서 사라지지 않게)
        _place(sb, by_key, new, uuid)
        for s in slots:
            if s["things_id"] == uuid and se.slot_key(s) not in {p["slot"] for p in new}:
                sb.put_text(s, "", s["text"])
        return {"things_uuid": uuid, "gcal_event_id": d.get("event") or link.get("gcal_event_id")}
    if k == "place_task":
        _place(sb, by_key, d["slots"], a["key"])
        first = d["slots"][0]["slot"].split("/")[0] if d.get("slots") else None
        if first and d.get("date") and first != d["date"]:
            th.set_when(a["key"], first)      # 다른 날 칸에 놓았으면 Things 날짜도 그날로(그날 Today 에 뜨게)
            return {"things_uuid": a["key"], "origin": "things", "things_wrote": {"fp_tdate": first}}
        return {"things_uuid": a["key"], "origin": "things"}
    if k == "cal_todo":
        if not d.get("slots"):
            raise WriteError("놓을 칸이 없어 만들지 않음")
        _check_free(by_key, d["slots"])                  # 칸이 없으면 Things 할 일도 만들지 않는다
        uuid = th.add(a["title"], d["date"])
        try:
            _place(sb, by_key, d["slots"], uuid)
        except WriteError as ex:
            raise WriteError(f"{ex}. Things 에는 할 일이 만들어졌음(id {uuid}), 칸은 사람이 정해 주세요") from ex
        return {"things_uuid": uuid, "gcal_event_id": a["key"], "origin": "gcal"}
    if k == "cal_conflict":
        s = by_key.get(d["slot"])
        if not s or not s["things_id"]:
            raise WriteError("겹치던 칸이 이미 바뀜")
        free = se.free_slots(slots, list(events), now)
        plan = se.plan_placement({"title": s["text"], "slots_needed": 1, "btag": ""}, free,
                                 max(s["date"], now.date().isoformat()), set())
        if not plan:
            raise WriteError("옮길 빈 허용 칸이 없음")
        plan[0]["text"] = s["text"]
        uuid = s["things_id"]
        _place(sb, by_key, plan, uuid)                  # 새 칸 먼저, 그다음 겹치던 칸 비우기
        sb.put_text(s, "", s["text"])
        return {"things_uuid": uuid}
    return {}    # 알림 종류: 반영할 것이 없다


def _relink(ledger, info, things, slots, events, origin_default="sixblock"):
    """반영 뒤 지금 모습으로 장부 지문을 새로 적는다."""
    uuid = info.get("things_uuid")
    if not uuid and not info.get("gcal_event_id"):
        return
    cur = [s for s in slots if uuid and s["things_id"] == uuid]
    ev = next((e for e in events if se.event_uid(e) == info.get("gcal_event_id")), None)
    row = {"things_uuid": uuid, "gcal_event_id": info.get("gcal_event_id"),
           "origin": info.get("origin") or origin_default, "blocked": 0}
    row.update(se.snapshot(things.get(uuid), cur, ev))
    # Things 는 AppleScript 로 쓴 값이 DB 에 늦게 보일 수 있다. 방금 쓴 값을 지문으로 적어야 다음 회차에 되튀지 않는다
    if things.get(uuid):
        row.update(info.get("things_wrote") or {})
    ledger.upsert(row)


def run_apply(*, blocks_db, things_db, sync_db, base_url, things_writer=None, days=14, use_cal=True,
              now=None, log_path=None) -> dict:
    """자동 행동은 반영하고, 승인 행동은 대기열에, 승인된 것은 반영한다."""
    from app.common import KST
    if not write_enabled():
        raise SystemExit(f"쓰기가 꺼져 있다({WRITE_ENV}=1 이 아님). 그림자 모드(--shadow)를 쓰세요")
    now = now or datetime.now(KST)
    ledger = se.Ledger(sync_db)
    pc = pending_conn(sync_db)
    sb, th = SixblockWriter(base_url), (things_writer or ThingsWriter())
    report = {"auto": [], "approved": [], "queued": 0, "errors": [], "blocked": []}

    def reread():
        links = ledger.links()
        return (links,) + se.collect(blocks_db=blocks_db, things_db=things_db, links=links, days=days,
                                     use_cal=use_cal, now=now)

    links, things, slots, events = reread()
    acts = se.diff(links, things, slots, events, now)
    summary = se.summarize(things, slots, events, acts, now)
    by_key = {(l["things_uuid"] or l["gcal_event_id"]): l for l in links}
    touched = []
    for a in acts:
        if a["needs_approval"]:
            continue
        if ledger.note_action(a["key"]):
            report["blocked"].append(a["key"])
            continue
        try:
            info = execute(a, sb, th, slots, now, by_key, events)
            if a["kind"] == "unlink":
                l = by_key.get(a["key"])
                if l:
                    ledger.delete(l["link_id"])
            else:
                touched.append(info)
            report["auto"].append(f"{a['kind']} {a['title']}")
        except Exception as ex:
            report["errors"].append(f"{a['kind']} {a['title']}: {ex}")
    report["queued"] = enqueue(pc, acts)

    if touched:
        links, things, slots, events = reread()
        for info in touched:
            _relink(ledger, info, things, slots, events)

    # 승인된 것 반영. 매번 최신 모습으로 다시 읽고, 계획한 칸이 그 사이 찼으면 멈춘다
    for r in pc.execute("SELECT * FROM sync_pending WHERE status = 'approved' ORDER BY id").fetchall():
        a = json.loads(r["action"])
        links, things, slots, events = reread()
        # 승인한 뒤 상황이 바뀌었으면(같은 제안이 지금은 안 나옴) 낡은 승인으로 쓰지 않는다
        if a["kind"] in APPROVAL_KINDS_EXEC and act_digest(a) not in {
                act_digest(x) for x in se.diff(links, things, slots, events, now) if x["needs_approval"]}:
            pc.execute("UPDATE sync_pending SET status = 'stale', result = ?, decided_at = ? WHERE id = ?",
                       ("승인 뒤 상황이 바뀌어 다시 제안을 받아야 함", _now(), r["id"]))
            pc.commit()
            continue
        try:
            if ledger.note_action(a["key"]):
                raise WriteError(f"{a['key']} 는 10분 안에 너무 자주 오가 차단됨")
            info = execute(a, sb, th, slots, now, {(l["things_uuid"] or l["gcal_event_id"]): l for l in links},
                           events)
            if info:
                links, things, slots, events = reread()
                _relink(ledger, info, things, slots, events)
            status, result = "done", "반영함" if a["kind"] in APPROVAL_KINDS_EXEC else "확인함"
            report["approved"].append(f"{a['kind']} {a['title']}")
        except Exception as ex:
            status, result = "failed", str(ex)[:300]
            report["errors"].append(f"승인 {a['kind']} {a['title']}: {ex}")
        pc.execute("UPDATE sync_pending SET status = ?, result = ?, decided_at = ? WHERE id = ?",
                   (status, result, _now(), r["id"]))
        pc.commit()
    pc.close()
    if log_path:
        se.write_report(log_path, summary, acts, "apply", report)
    return report

