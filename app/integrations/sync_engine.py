# Things3·6블록·구글 캘린더를 연결 장부와 견줘 바뀐 쪽만 골라 '할 행동'을 만드는 동기화 엔진(1단계 그림자 모드: 쓰기 없음)
"""세 쪽을 6블록 중심으로 잇는다(2026-12-18 매킷 승인 A안). 실제 쓰기는 sync_apply.py(2단계, 기본 꺼짐).

원칙
1. 사람이 직접 고친 변경을 다른 쪽에 따라 맞추는 일(칸 이동 → Things 날짜, Things 제목 → 칸 글)은
   자동 행동(needs_approval=False), 새로 배치·쪼개기는 승인 행동(needs_approval=True)이다.
2. 연결 장부(sync.db 의 sync_links)에 마지막으로 맞춘 양쪽 모습(지문)을 적어 두고, 지금 모습과
   다른 쪽만 '바뀐 쪽'으로 본다. 내가 쓴 결과를 다시 읽어도 장부와 같으니 행동이 생기지 않는다(에코 차단).
3. 양쪽이 다 바뀌면 필드별로 이긴다. 시간·칸 = 6블록, 제목·완료 = Things, 약속 시각 = 캘린더.
4. 같은 항목에 10분 안에 행동이 3번 넘게 생기면 차단(blocked)하고 사람에게 넘긴다.
   세는 일(Ledger.note_action)은 실제로 쓰는 2단계 실행기가 행동을 반영할 때마다 부른다. 그림자 모드는
   반영하지 않아 같은 행동이 매번 다시 나오므로 세지 않는다. diff 는 차단 표시만 존중한다.
5. 배치는 지침의 허용 칸만 쓴다. 평일은 B1 둘째 칸·B6, 그다음 순위로 B2~B4(2026-12-20 매킷: 회사 일이
   없으면 가능 → 구글 '업무' 캘린더 시간 일정과 겹치는 칸은 빼고, 같은 날 B1·B6 이 찬 뒤에만 쓴다.
   '업무' 캘린더를 못 읽은 회차는 평일 B2~B4 를 쓰지 않는다). B5 는 공부 전용이라 평일엔 늘 금지.
   주말은 B1~B6, 비어 있는 칸만, 지나간 칸과 캘린더 시간 약속에 겹치는 칸은 뺀다.
   평일 금지 블록(기본 B5)은 6블록 설정 app_settings 의 sync_forbid_weekday(JSON 목록)로 늘릴 수 있다.
8. Things 에 '확정' 태그가 붙은 할 일(상담에서 매킷이 정한 일)은 배치에 승인을 받지 않는다(sync_consult.py).
6. 쪼개기는 30m·1h·2h 태그로만 한다(체크리스트는 책 목록처럼 작업 조각이 아닌 경우가 있어 쓰지 않는다).
7. 완료 맞추기는 기존 things_sync.py 하나가 맡는다(이중 처리 방지). 이 엔진은 완료를 다루지 않는다.

그림자 모드(--shadow)는 세 쪽을 모두 읽기 전용으로 열고, 행동은 sync_shadow.log 에 JSON 한 줄씩
'했을 행동'으로만 남긴다(지난 회차와 같으면 안 씀, 5MB 에서 회전). 마지막 결과는 sync_shadow_latest.json 에
통째로 두어 gtd_daily·sixblock.py 가 표시에 쓴다. sync.db 는 이 엔진 전용 파일이라 운영 blocks.db 에는 표를 만들지 않는다.

  python -m app.integrations.sync_engine --shadow --once [--blocks-db 사본] [--things-db 사본]
         [--sync-db P] [--log P] [--env ~/dev/6block/.env] [--days 14] [--no-cal] [--now ISO]
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

DATA_DIR = Path.home() / "6block-data"
DEFAULT_SYNC_DB = DATA_DIR / "sync.db"
DEFAULT_LOG = DATA_DIR / "sync_shadow.log"
THINGS_GLOB = ("~/Library/Group Containers/JLMPQHK86H.com.culturedcode.ThingsMac/"
               "ThingsData-*/Things Database.thingsdatabase/main.sqlite")

CORE = ("B1", "B2", "B3", "B4", "B5", "B6")
FORBID_WEEKDAY_DEFAULT = ("B5",)   # 평일 배치 금지: 공부 B5(2026-12-18). B2~B4 는 2026-12-20 부터 후순위 허용
WORK_HOURS = ("B2", "B3", "B4")    # 평일 근무 시간대 블록: '업무' 캘린더와 겹치면 빼고, 같은 날 마지막 순위
WORK_CAL_DEFAULT = "89fa84449b2f3a8758f44a70a7407a35bc8059a5888c7728586bf0c42d8e0bdb@group.calendar.google.com"
CONFIRM_TAG = "확정"               # 상담에서 정한 일: 배치 승인 생략
_work_ok = True                    # 이번 회차에 '업무' 캘린더를 읽었나(못 읽으면 평일 B2~B4 를 쓰지 않는다)
FORBID_KEY = "sync_forbid_weekday"                  # app_settings 에 JSON 목록으로 두면 이 값을 쓴다
_forbid = set(FORBID_WEEKDAY_DEFAULT)
DUR_TAGS = {"30m": 1, "1h": 2, "2h": 4}   # Things 태그 → 30분 칸 수
TODO_PREFIX = "할:"                        # 캘린더에서 이 머리로 시작하는 일정은 할 일로 본다
SPLIT_FROM = 4                            # 이 칸 수 이상이면 하루 2칸씩 이틀 이상에 나눈다
PER_DAY_WHEN_SPLIT = 2
SEARCH_DAYS = 7                           # 원래 날짜에 자리가 없으면 며칠 뒤까지 찾나
FLAP_WINDOW = 600                         # 초
FLAP_LIMIT = 3                            # 이 횟수를 넘으면 차단

LINK_DDL = """
CREATE TABLE IF NOT EXISTS sync_links (
    link_id INTEGER PRIMARY KEY,
    things_uuid TEXT UNIQUE,
    slot_date TEXT, block_id INTEGER, slot_index INTEGER,   -- 첫 칸(여러 칸이면 fp_slots 에 전부)
    gcal_event_id TEXT UNIQUE,
    fp_title TEXT, fp_tdate TEXT, fp_btag TEXT, fp_done INTEGER,
    fp_slots TEXT,        -- 칸 위치 목록 JSON ["2026-12-19/B5/1", ...] (블록 안 순번은 1부터)
    fp_slot_done INTEGER, -- 그 칸들이 모두 완료였나
    fp_evtime TEXT,       -- 이어진 캘린더 일정의 'YYYY-MM-DD HH:MM-HH:MM'
    fp_evtitle TEXT,      -- 이어진 캘린더 일정 제목(반복 일정 회차를 옮겼을 때 알아보는 데 씀)
    origin TEXT NOT NULL, -- things | sixblock | gcal (처음 만든 쪽)
    blocked INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_flaps (
    link_key TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sync_flaps_key ON sync_flaps(link_key, at);
"""


# ---------------------------------------------------------------- 공통 도우미
def decode_things_date(v) -> str | None:
    """Things 의 startDate·deadline 정수(year<<16 | month<<12 | day<<7)를 'YYYY-MM-DD' 로."""
    if v is None or v == 0:
        return None
    v = int(v)
    y, m, d = v >> 16, (v >> 12) & 0xF, (v >> 7) & 0x1F
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def encode_things_date(s: str) -> int:
    d = date.fromisoformat(s)
    return (d.year << 16) | (d.month << 12) | (d.day << 7)


def _ro(path) -> sqlite3.Connection:
    # 서버가 WAL 을 정리하는 순간 읽기 전용 열기가 드물게 실패한다(2026-12-20 확인): 잠깐 쉬고 다시 연다
    for i in range(3):
        try:
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            c.execute("SELECT 1 FROM sqlite_master LIMIT 1")
            break
        except sqlite3.OperationalError:
            if i == 2:
                raise
            time.sleep(0.5)
    c.row_factory = sqlite3.Row
    return c


def _min(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def set_forbidden(labels) -> set[str]:
    """평일 금지 블록을 바꾼다. 비었거나 잘못된 값이면 기본값. B5(공부)는 늘 포함한다."""
    global _forbid
    got = {x for x in (labels or []) if x in CORE}
    _forbid = (got or set(FORBID_WEEKDAY_DEFAULT)) | {"B5"}
    return _forbid


def read_forbidden(blocks_db) -> set[str]:
    c = _ro(blocks_db)
    try:
        r = c.execute("SELECT value FROM app_settings WHERE key = ?", (FORBID_KEY,)).fetchone()
    finally:
        c.close()
    try:
        return set_forbidden(json.loads(r[0]) if r else None)
    except (ValueError, TypeError):
        return set_forbidden(None)


def slot_key(s: dict) -> str:
    return f"{s['date']}/{s['label']}/{s['pos']}"


# ---------------------------------------------------------------- 읽기: Things
def find_things_db() -> str | None:
    paths = glob.glob(os.path.expanduser(THINGS_GLOB))
    return paths[0] if paths else None


def read_things(db_path, start: date, end: date, extra_uuids=()) -> dict[str, dict]:
    """열린 할 일 중 시작일이 end 이전인 것(지난 것은 오늘 목록에 있으므로 포함) + 장부에 있는 것."""
    c = _ro(db_path)
    try:
        tags: dict[str, list[str]] = {}
        for r in c.execute("SELECT tt.tasks, t.title FROM TMTaskTag tt JOIN TMTag t ON t.uuid = tt.tags"):
            tags.setdefault(r[0], []).append(r[1])
        rows = list(c.execute(
            "SELECT uuid, title, status, trashed, start, startDate, deadline FROM TMTask "
            "WHERE type = 0 AND trashed = 0 AND status = 0 AND startDate IS NOT NULL AND startDate <= ?",
            (encode_things_date(end.isoformat()),)))
        extra = [u for u in extra_uuids if u]
        for i in range(0, len(extra), 500):
            part = extra[i:i + 500]
            rows += list(c.execute(
                "SELECT uuid, title, status, trashed, start, startDate, deadline FROM TMTask "
                f"WHERE uuid IN ({','.join('?' * len(part))})", part))
    finally:
        c.close()
    out = {}
    for r in rows:
        tg = tags.get(r["uuid"], [])
        btags = [t for t in tg if t in CORE]
        dur = max([DUR_TAGS[t] for t in tg if t in DUR_TAGS], default=0)
        out[r["uuid"]] = {
            "uuid": r["uuid"], "title": (r["title"] or "").strip(),
            "date": decode_things_date(r["startDate"]),
            "deadline": decode_things_date(r["deadline"]),
            "btag": btags[0] if btags else "",
            "slots_needed": dur,               # 0 이면 태그 없음 → 1칸
            "inbox": r["start"] == 0,          # Inbox 할 일. 날짜를 넣으면 Inbox 를 벗어나 Todoist 에서 지워진다
            "done": r["status"] == 3, "gone": bool(r["trashed"]) or r["status"] == 2,
            "confirmed": CONFIRM_TAG in tg,
            "tags": tg,
        }
    return out


# ---------------------------------------------------------------- 읽기: 6블록
def _times_for(c, d: str):
    """골격이 아직 없는 날의 시간표. db.get_day_blocks 와 같은 차례(그 날 → 그 주 → 요일 → 공통)."""
    from app.config import DAY_BLOCKS, slots_for_day
    from app.db import _apply_times, _parse_times

    def setting(key):
        r = c.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    dd = date.fromisoformat(d)
    r = c.execute("SELECT times FROM day_block_time WHERE date = ?", (d,)).fetchone()
    t = _parse_times(r[0]) if r else None
    if not t:
        ws = (dd - timedelta(days=dd.weekday())).isoformat()
        r = c.execute("SELECT times FROM week_block_time WHERE week_start = ?", (ws,)).fetchone()
        if r:
            try:
                t = _parse_times(json.loads(r[0]).get(str(dd.weekday())))
            except Exception:
                t = None
    if t:
        blocks = _apply_times(DAY_BLOCKS, t)
    else:
        base = _apply_times(DAY_BLOCKS, _parse_times(setting("day_blocks_times")))
        try:
            wd = json.loads(setting("day_blocks_times_wd") or "{}").get(str(dd.weekday()))
        except Exception:
            wd = None
        blocks = _apply_times(base, _parse_times(wd))
    return slots_for_day(blocks)


def read_slots(db_path, start: date, end: date) -> list[dict]:
    """[start, end] 의 코어 칸. pos 는 블록 안 순번(1부터). 골격이 없는 날은 설정 시간표로 빈 칸을 만든다."""
    c = _ro(db_path)
    out = []
    try:
        d = start
        while d <= end:
            ds = d.isoformat()
            rows = list(c.execute(
                "SELECT s.id, s.date, s.block_id, s.slot_index, s.start_time, s.end_time, s.do_text, "
                "s.done, s.is_routine, s.things_id, b.block_label FROM slots s JOIN blocks b ON b.id = s.block_id "
                "WHERE s.date = ? AND b.is_core = 1 ORDER BY s.slot_index", (ds,)))
            if rows:
                pos: dict[str, int] = {}
                for r in rows:
                    pos[r["block_label"]] = pos.get(r["block_label"], 0) + 1
                    out.append({"id": r["id"], "date": ds, "block_id": r["block_id"],
                                "slot_index": r["slot_index"], "label": r["block_label"],
                                "pos": pos[r["block_label"]], "start": r["start_time"], "end": r["end_time"],
                                "text": (r["do_text"] or "").strip(), "done": bool(r["done"]),
                                "routine": bool(r["is_routine"]), "things_id": r["things_id"] or ""})
            else:
                pos = {}
                for idx, label, s, e in _times_for(c, ds):
                    if label not in CORE:
                        continue
                    pos[label] = pos.get(label, 0) + 1
                    out.append({"id": None, "date": ds, "block_id": None, "slot_index": idx, "label": label,
                                "pos": pos[label], "start": s, "end": e, "text": "", "done": False,
                                "routine": False, "things_id": ""})
            d += timedelta(days=1)
    finally:
        c.close()
    return out


# ---------------------------------------------------------------- 읽기: 캘린더
def read_events(start: date, end: date) -> list[dict]:
    """기존 gcal.py 의 iCal 읽기 길을 그대로 쓴다(블록 내보내기 일정은 거기서 이미 걸러진다)."""
    from app.integrations import gcal
    out = []
    for ds, evs in gcal.events_for_range(start, end).items():
        out += evs
    return out


def read_work_events(start: date, end: date) -> list[dict]:
    """구글 '업무' 캘린더의 시간 일정(서비스계정 읽기). 못 읽으면 _work_ok=False 로 두고 빈 목록."""
    global _work_ok
    from app.integrations import gcal_write
    cid = os.environ.get("SYNC_WORK_CALENDAR_ID", "").strip() or WORK_CAL_DEFAULT
    items, token = [], None
    try:
        while True:       # 쪽이 넘어가도 끝까지 읽는다(일부만 읽고 '성공'이라 하지 않게)
            r = gcal_write._svc().events().list(
                calendarId=cid, timeMin=f"{start.isoformat()}T00:00:00+09:00",
                timeMax=f"{(end + timedelta(days=1)).isoformat()}T00:00:00+09:00",
                singleEvents=True, orderBy="startTime", maxResults=250, pageToken=token).execute()
            items += r.get("items", [])
            token = r.get("nextPageToken")
            if not token:
                break
    except Exception:
        _work_ok = False
        return []
    _work_ok = True
    out = []
    for e in items:
        a, b = e.get("start", {}).get("dateTime"), e.get("end", {}).get("dateTime")
        if not a or not b:
            continue        # 종일 일정(기한 표시 등)은 시간을 막지 않는다
        d0, d1 = date.fromisoformat(a[:10]), date.fromisoformat(b[:10])
        d = d0
        while d <= d1:      # 날을 넘기는 일정은 날마다 그 구간을 막는다
            st = a[11:16] if d == d0 else "00:00"
            en = b[11:16] if d == d1 else "23:59"
            if en > st:
                out.append({"date": d.isoformat(), "title": e.get("summary", ""), "all_day": False,
                            "start": st, "end": en, "cal": "업무", "uid": ""})
            d += timedelta(days=1)
    return out


# ---------------------------------------------------------------- 허용 칸·배치
def allowed(s: dict) -> bool:
    """지침의 허용 칸인가. 평일은 금지 블록(기본 B5)을 빼고 B1 은 둘째 칸만, B2~B4 는 '업무' 캘린더를
    읽은 회차에만(겹치는 칸은 free_slots 가 뺀다), 주말 B1~B6."""
    weekend = date.fromisoformat(s["date"]).weekday() >= 5
    if s["label"] not in CORE:
        return False
    if weekend:
        return True
    if s["label"] in _forbid:
        return False
    if s["label"] in WORK_HOURS and not _work_ok:
        return False
    if s["label"] == "B1":
        return s["pos"] == 2
    return True


def _busy(events: list[dict]) -> dict[str, list[tuple[int, int]]]:
    out: dict[str, list[tuple[int, int]]] = {}
    for e in events:
        if e.get("all_day") or not e.get("start"):
            continue
        s, en = _min(e["start"]), _min(e["end"] or e["start"])
        out.setdefault(e["date"], []).append((s, max(en, s + 1)))
    return out


def free_slots(slots: list[dict], events: list[dict], now: datetime) -> list[dict]:
    """허용 칸 중 비었고, 지나지 않았고, 캘린더 시간 약속과 겹치지 않는 칸. 날짜·시각 순."""
    busy = _busy(events)
    today, nowm = now.date().isoformat(), now.hour * 60 + now.minute
    out = []
    for s in slots:
        if not allowed(s) or s["text"] or s["things_id"]:
            continue
        if s["date"] < today or (s["date"] == today and _min(s["start"]) < nowm):
            continue
        a, b = _min(s["start"]), _min(s["end"])
        if any(a < be and bs < b for bs, be in busy.get(s["date"], [])):
            continue
        out.append(s)
    # 같은 날 안에서 평일 근무 블록(B2~B4)은 맨 뒤 후보
    out.sort(key=lambda s: (s["date"], _late(s), s["start"]))
    return out


def _late(s: dict) -> int:
    return int(s["label"] in WORK_HOURS and date.fromisoformat(s["date"]).weekday() < 5)


def pieces_of(task: dict) -> list[str]:
    """할 일을 30분 칸 글로 쪼갠다. 30m·1h·2h 태그의 칸 수만큼 (i/n), 태그가 없으면 1칸."""
    n = task["slots_needed"] or 1
    return [task["title"]] if n == 1 else [f"{task['title']} ({i}/{n})" for i in range(1, n + 1)]


def plan_placement(task: dict, free: list[dict], first_day: str, taken: set[str], near: int | None = None):
    """빈 허용 칸에 조각을 놓는다. 큰 일(4칸 이상)은 하루 2칸까지만 써서 이틀 이상에 나눈다.
    B 태그가 있으면 그 블록만 쓴다. near(분)를 주면 첫날은 그 시각에 가까운 칸부터 쓴다. 자리가 모자라면 None."""
    if near is not None:
        free = sorted(free, key=lambda s: (s["date"], abs(_min(s["start"]) - near) if s["date"] == first_day
                                           else _min(s["start"])))
    pieces = pieces_of(task)
    per_day = PER_DAY_WHEN_SPLIT if len(pieces) >= SPLIT_FROM else len(pieces)
    last = (date.fromisoformat(first_day) + timedelta(days=SEARCH_DAYS)).isoformat()
    used: dict[str, int] = {}
    chosen = []
    for s in free:
        if len(chosen) == len(pieces):
            break
        k = slot_key(s)
        if k in taken or s["date"] < first_day or s["date"] > last:
            continue
        if task["btag"] and s["label"] != task["btag"]:
            continue
        if used.get(s["date"], 0) >= per_day:
            continue
        used[s["date"]] = used.get(s["date"], 0) + 1
        chosen.append(s)
    if len(chosen) < len(pieces):
        return None
    return [{"slot": slot_key(s), "slot_id": s["id"], "start": s["start"], "end": s["end"], "text": p}
            for s, p in zip(chosen, pieces)]


# ---------------------------------------------------------------- 장부
class Ledger:
    def __init__(self, path, *, readonly=False):
        self.path = str(path)
        if readonly and not os.path.exists(self.path):
            self.c = sqlite3.connect(":memory:")
        else:
            self.c = sqlite3.connect(self.path)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(LINK_DDL)

    def links(self) -> list[dict]:
        return [dict(r) for r in self.c.execute("SELECT * FROM sync_links")]

    def upsert(self, row: dict):
        row = dict(row)
        row["updated_at"] = datetime.now().isoformat(timespec="seconds")
        cols = [k for k in row if k != "link_id"]
        key = "things_uuid" if row.get("things_uuid") else "gcal_event_id"
        self.c.execute(
            f"INSERT INTO sync_links ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
            f"ON CONFLICT({key}) DO UPDATE SET " + ",".join(f"{k}=excluded.{k}" for k in cols if k != key),
            [row[k] for k in cols])
        self.c.commit()

    def delete(self, link_id: int):
        self.c.execute("DELETE FROM sync_links WHERE link_id = ?", (link_id,))
        self.c.commit()

    def note_action(self, link_key: str, now: float | None = None) -> bool:
        """행동 하나를 적고, 10분 안에 FLAP_LIMIT 번을 넘었으면 True(차단해야 함)."""
        now = time.time() if now is None else now
        self.c.execute("DELETE FROM sync_flaps WHERE at < ?", (now - FLAP_WINDOW,))
        self.c.execute("INSERT INTO sync_flaps (link_key, at) VALUES (?, ?)", (link_key, now))
        n = self.c.execute("SELECT COUNT(*) FROM sync_flaps WHERE link_key = ? AND at >= ?",
                           (link_key, now - FLAP_WINDOW)).fetchone()[0]
        self.c.commit()
        if n > FLAP_LIMIT:
            self.c.execute("UPDATE sync_links SET blocked = 1 WHERE things_uuid = ? OR gcal_event_id = ?",
                           (link_key, link_key))
            self.c.commit()
            return True
        return False


def snapshot(task: dict | None, slots: list[dict], event: dict | None = None) -> dict:
    """지금 양쪽 모습을 장부 지문 칸으로. 맞춘 직후 이 값을 장부에 적으면 다음 회차에 에코가 생기지 않는다."""
    slots = sorted(slots, key=lambda s: (s["date"], s["start"]))
    first = slots[0] if slots else {}
    return {
        "fp_title": task["title"] if task else None,
        "fp_tdate": task["date"] if task else None,
        "fp_btag": task["btag"] if task else None,
        "fp_done": int(task["done"]) if task else None,
        "fp_slots": json.dumps([slot_key(s) for s in slots], ensure_ascii=False),
        "fp_slot_done": int(bool(slots) and all(s["done"] for s in slots)),
        "fp_evtime": _evtime(event) if event else None,
        "fp_evtitle": (event.get("title") or "").strip() if event else None,
        "slot_date": first.get("date"), "block_id": first.get("block_id"), "slot_index": first.get("slot_index"),
    }


def _evtime(e: dict) -> str:
    return f"{e['date']} {e.get('start') or ''}-{e.get('end') or ''}"


def event_uid(e: dict) -> str:
    """iCal UID+날짜(반복 일정은 회차마다 UID 가 같으므로 날짜를 붙인다), 없으면 (캘린더, 제목, 날짜)의 해시."""
    if e.get("uid"):
        return f"{e['uid']}@{e['date']}"
    raw = f"{e.get('cal')}|{e.get('title')}|{e.get('date')}"
    return "h:" + hashlib.sha1(raw.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- 비교 엔진
def _act(kind, key, title, *, approval, reason, **detail):
    return {"kind": kind, "key": key, "title": title, "needs_approval": approval,
            "reason": reason, "detail": detail}


def diff(links: list[dict], things: dict[str, dict], slots: list[dict], events: list[dict],
         now: datetime) -> list[dict]:
    """장부·세 쪽의 지금 모습을 견줘 '할 행동' 목록을 만든다. 아무것도 쓰지 않는다."""
    acts: list[dict] = []
    by_things: dict[str, list[dict]] = {}
    for s in slots:
        if s["things_id"]:
            by_things.setdefault(s["things_id"], []).append(s)
    free = free_slots(slots, events, now)
    taken: set[str] = set()
    today = now.date().isoformat()
    busy = _busy(events)
    ev_by_uid = {event_uid(e): e for e in events}
    linked_uuids = {l["things_uuid"] for l in links if l["things_uuid"]}
    linked_events = {l["gcal_event_id"] for l in links if l["gcal_event_id"]}

    # 1) 장부에 있는 연결: 바뀐 쪽 찾기
    for l in links:
        try:
            key = l["things_uuid"] or l["gcal_event_id"]
            if l["blocked"]:
                acts.append(_act("blocked", key, l["fp_title"], approval=True,
                                 reason="10분 안에 여러 번 오가 차단됨. 사람이 확인할 때까지 건드리지 않는다"))
                continue
            t = things.get(l["things_uuid"]) if l["things_uuid"] else None
            cur = by_things.get(l["things_uuid"], []) if l["things_uuid"] else []
            now_fp = snapshot(t, cur)
            old_slots, new_slots = json.loads(l["fp_slots"] or "[]"), json.loads(now_fp["fp_slots"])

            if l["things_uuid"] and (t is None or t["gone"]):
                acts.append(_act("unlink", key, l["fp_title"], approval=False,
                                 reason="Things 에서 지워짐·취소됨. 칸 글은 두고 연결만 푼다", slots=new_slots))
                continue
            if l["things_uuid"] and not cur and old_slots:
                acts.append(_act("unlink", key, t["title"], approval=False,
                                 reason="6블록에서 칸을 비워 연결이 끊김. Things 는 그대로 둔다", slots=old_slots))
                continue

            # 제목: Things 쪽만 따른다(칸 글은 체크리스트 조각일 수 있어 거꾸로 보내지 않는다)
            if t and t["title"] != l["fp_title"]:
                acts.append(_act("slot_retitle", key, t["title"], approval=False,
                                 reason="Things 제목이 바뀜(제목은 Things 우선)", old=l["fp_title"], slots=new_slots))

            # 칸·날짜: 양쪽이 다 바뀌면 6블록이 이긴다
            things_moved = t and (t["date"] != l["fp_tdate"] or t["btag"] != l["fp_btag"])
            slot_moved = new_slots != old_slots
            if slot_moved:
                first = new_slots[0] if new_slots else None
                want_date, want_tag = (first.split("/")[0], first.split("/")[1]) if first else (None, None)
                if t and (t["date"] != want_date or (t["btag"] and t["btag"] != want_tag)):
                    why = "양쪽이 다 바뀜, 칸은 6블록 우선" if things_moved else "6블록에서 칸을 옮김"
                    if t["inbox"]:
                        # Inbox 할 일에 날짜를 넣으면 Todoist 데몬이 '범위 이탈'로 Todoist 에서 지운다 → B 태그만
                        want_date, why = None, why + "(Inbox 할 일이라 날짜는 두고 B 태그만)"
                    if want_date or (t["btag"] and t["btag"] != want_tag):
                        acts.append(_act("things_set_when", key, t["title"], approval=False, reason=why,
                                         date=want_date, btag=want_tag if t["btag"] and t["btag"] != want_tag else "",
                                         slots=new_slots,
                                         inbox=t["inbox"]))
                    else:   # Inbox 할 일이고 B 태그도 같음: Things 에 쓸 것이 없으니 장부만 새로
                        acts.append(_act("adopt", key, t["title"], approval=False,
                                         reason="Inbox 할 일이라 날짜는 두고, 장부 지문만 새로 적음", slots=new_slots))
                elif t:
                    # 양쪽이 이미 같은 모습(지난 회차에 쓰고 장부를 못 고쳤거나 사람이 양쪽을 다 옮김): 장부만 새로 적는다
                    acts.append(_act("adopt", key, t["title"], approval=False,
                                     reason="칸과 Things 가 이미 맞음. 장부 지문만 새로 적음", slots=new_slots))
            elif things_moved:
                moved = dict(t)
                first_day = max(t["date"] or today, today)
                plan = plan_placement(moved, free, first_day, taken)
                if plan:
                    taken.update(p["slot"] for p in plan)
                    acts.append(_act("slot_move", key, t["title"], approval=False,
                                     reason="Things 날짜·블록 태그가 바뀜", old=old_slots, new=plan))
                else:
                    acts.append(_act("unplaceable", key, t["title"], approval=True,
                                     reason="Things 날짜가 바뀌었지만 옮길 빈 허용 칸이 없음", date=t["date"]))

            # 약속과 겹침: 약속(캘린더)이 이기고, 칸은 다른 자리로 옮기자고 제안(이어진 일정 자신은 빼고 본다)
            own_busy = (_busy([e for e in events if event_uid(e) != l["gcal_event_id"]])
                        if l["gcal_event_id"] else busy)
            for k in new_slots:
                s = next(x for x in cur if slot_key(x) == k)
                a, b = _min(s["start"]), _min(s["end"])
                if any(a < be and bs < b for bs, be in own_busy.get(s["date"], [])):
                    acts.append(_act("cal_conflict", key, t["title"] if t else l["fp_title"], approval=True,
                                     reason="이 칸이 캘린더 시간 약속과 겹침(약속 우선) → 다른 칸으로 옮기자는 제안",
                                     slot=k))

            # 캘린더에서 온 연결: 일정 시각이 바뀌면 캘린더가 이긴다
            if l["gcal_event_id"]:
                e = ev_by_uid.get(l["gcal_event_id"])
                if e is None:
                    # 반복 일정의 한 회차를 다른 날로 옮기면 키(UID@날짜)가 바뀐다. 같은 UID·제목의
                    # 연결 안 된 회차가 있으면 '옮겨진 것'으로 본다
                    base = l["gcal_event_id"].rsplit("@", 1)[0]
                    e = next((x for u, x in ev_by_uid.items() if u not in linked_events and x.get("uid") == base
                              and (x.get("title") or "").strip() == (l.get("fp_evtitle") or (x.get("title") or "").strip())
                              and u.rsplit("@", 1)[-1] != l["gcal_event_id"].rsplit("@", 1)[-1]), None)
                    if e is not None:
                        linked_events.add(event_uid(e))
                if e is None:
                    acts.append(_act("unlink", key, l["fp_title"], approval=False, reason="캘린더 일정이 사라짐"))
                elif _evtime(e) != l["fp_evtime"]:
                    # 새 자리도 허용 칸·빈 칸 규칙을 그대로 지킨다. 자리가 없으면 사람에게 넘긴다
                    fake = {"title": l["fp_title"] or e["title"], "btag": "",
                            "slots_needed": max(1, len(json.loads(l["fp_slots"] or "[]")))}
                    plan = plan_placement(fake, free, max(e["date"], today), taken,
                                          near=_min(e["start"]) if e.get("start") else None)
                    if plan:
                        taken.update(p["slot"] for p in plan)
                        acts.append(_act("slot_move", key, e["title"], approval=False,
                                         reason="캘린더 일정 시각이 바뀜(약속 우선)", old=l["fp_evtime"],
                                         new=plan, evtime=_evtime(e), event=event_uid(e)))
                    else:
                        acts.append(_act("unplaceable", key, e["title"], approval=True,
                                         reason="캘린더 일정이 옮겨졌지만 새 날짜 근처에 빈 허용 칸이 없음",
                                         evtime=_evtime(e)))
        except Exception as ex:   # 장부 한 줄이 망가져도 다른 연결은 계속 본다
            acts.append(_act("error", l.get("things_uuid") or l.get("gcal_event_id"), l.get("fp_title"),
                             approval=True, reason=f"장부 비교 중 오류: {type(ex).__name__}: {ex}"))

    # 2) 6블록에 꽂혀 있지만 장부에 없는 연결: 장부에 처음 적기
    for uuid, cur in by_things.items():
        if uuid not in linked_uuids:
            t = things.get(uuid)
            acts.append(_act("adopt", uuid, t["title"] if t else cur[0]["text"], approval=False,
                             reason="이미 칸에 꽂힌 Things 할 일. 지금 모습을 장부의 기준으로 적는다",
                             slots=[slot_key(s) for s in cur]))

    # 3) 날짜가 정해졌지만 아직 칸이 없는 Things 할 일: 배치 제안(승인 필요)
    from app.integrations.check_only import is_check_only, library_ids
    lib = library_ids()
    for uuid, t in sorted(things.items(), key=lambda kv: (kv[1]["date"] or "", kv[1]["title"])):
        if uuid in linked_uuids or uuid in by_things or t["done"] or t["gone"] or not t["date"]:
            continue
        if is_check_only(t, lib):      # 반납일 알림·'확인용' 태그: 확인만 하는 일이라 칸에 놓지 않는다(2026-12-20)
            continue
        first_day = max(t["date"], today)
        plan = plan_placement(t, free, first_day, taken)
        if plan:
            taken.update(p["slot"] for p in plan)
            acts.append(_act("place_task", uuid, t["title"], approval=not t.get("confirmed"),
                             reason=f"{len(plan)}칸 필요(태그 {t['slots_needed'] or '없음→1칸'})"
                                    + (" · 상담 확정이라 바로 넣음" if t.get("confirmed") else ""),
                             date=t["date"], slots=plan))
        elif t["btag"] in _forbid:
            # 평일 금지 블록은 허용 칸에서 빠지므로, 찾는 기간 안 주말의 같은 블록에도 자리가 없으면 여기로 온다
            acts.append(_act("forbidden", uuid, t["title"], approval=True,
                             reason=f"{t['btag']} 태그: 평일은 배치 금지 블록이고 주말 {t['btag']}에도 빈 칸이 없음",
                             date=t["date"]))
        else:
            acts.append(_act("unplaceable", uuid, t["title"], approval=True,
                             reason=f"{first_day}부터 {SEARCH_DAYS}일 안에 빈 허용 칸이 모자람", date=t["date"]))

    # 4) 캘린더 '할:' 일정: Things 할 일 + 칸 제안(승인 필요)
    for e in events:
        uid = event_uid(e)
        title = (e.get("title") or "").strip()
        if not title.startswith(TODO_PREFIX) or uid in linked_events or e["date"] < today:
            continue
        name = title[len(TODO_PREFIX):].strip()
        fake = {"title": name, "slots_needed": 1, "btag": ""}
        if not e.get("all_day") and e.get("start"):
            fake["slots_needed"] = max(1, (_min(e["end"] or e["start"]) - _min(e["start"]) + 29) // 30)
        plan = plan_placement(fake, free, e["date"], taken, near=_min(e["start"]) if e.get("start") else None)
        if plan:
            taken.update(p["slot"] for p in plan)
        acts.append(_act("cal_todo", uid, name, approval=True,
                         reason="캘린더 '할:' 일정 → Things 할 일과 칸을 만들자는 제안",
                         date=e["date"], cal=e.get("cal"), evtime=_evtime(e), evtitle=title, slots=plan or []))
    return acts


# ---------------------------------------------------------------- 실행
LOG_MAX = 5 * 1024 * 1024     # 그림자 로그가 이보다 커지면 .1 로 돌린다(한 벌만 남김)


def collect(*, blocks_db, things_db, links, days=14, use_cal=True, now):
    """세 쪽을 읽어 diff 에 넣을 재료를 모은다(전부 읽기 전용)."""
    start = now.date()
    end = start + timedelta(days=days - 1)
    read_forbidden(blocks_db)
    things = read_things(things_db, start, end, [l["things_uuid"] for l in links])
    slots = read_slots(blocks_db, start, end + timedelta(days=SEARCH_DAYS))
    events = (read_events(start, end + timedelta(days=SEARCH_DAYS))
              + read_work_events(start, end + timedelta(days=SEARCH_DAYS))) if use_cal else []
    return things, slots, events


def _rotate(path: Path):
    try:
        if path.stat().st_size > LOG_MAX:
            os.replace(path, path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass


def actions_digest(acts) -> str:
    """행동 목록의 지문. 지난 회차와 같으면 로그에 다시 쓰지 않는다(5분마다 같은 제안이 쌓이지 않게)."""
    raw = json.dumps([(a["kind"], a["key"], a["detail"]) for a in acts], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()


def write_report(log_path, summary: dict, acts: list, mode: str, extra: dict | None = None) -> bool:
    """회차 결과를 로그(바뀐 때만, 5MB 회전)와 표시용 _latest.json(매번, 통째로 바꿈)에 남긴다. 로그를 썼으면 True."""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    latest = log_path.with_name(log_path.stem + "_latest.json")   # 표시용(gtd_daily·sixblock.py·/sync 가 읽음)
    digest = actions_digest(acts)
    prev = None
    try:
        prev = json.loads(latest.read_text(encoding="utf-8")).get("digest")
    except (OSError, ValueError):
        pass
    # 쓰기 모드는 실제로 한 일이 있으면 지문이 같아도 남긴다(무엇을 고쳤는지 추적용)
    changed = digest != prev or bool(extra and (extra.get("auto") or extra.get("approved") or extra.get("errors")))
    if changed:
        _rotate(log_path)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": summary["at"], "mode": mode, "summary": summary, **(extra or {})},
                               ensure_ascii=False) + "\n")
            for a in acts:
                f.write(json.dumps({"at": summary["at"], "mode": mode, **a}, ensure_ascii=False) + "\n")
    tmp = latest.with_suffix(f".{os.getpid()}.tmp")   # 회차마다 다른 임시 파일
    tmp.write_text(json.dumps({**summary, "mode": mode, "digest": digest, "actions": acts}, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, latest)   # 읽는 쪽이 반쯤 쓴 파일을 보지 않게 통째로 바꾼다
    return changed


def summarize(things, slots, events, acts, now) -> dict:
    counts: dict[str, int] = {}
    for a in acts:
        counts[a["kind"]] = counts.get(a["kind"], 0) + 1
    return {"at": now.isoformat(timespec="seconds"), "things": len(things), "slots": len(slots),
            "events": len(events), "free": len(free_slots(slots, events, now)), "actions": len(acts),
            "by_kind": counts, "approval": sum(a["needs_approval"] for a in acts), "forbid_weekday": sorted(_forbid)}


def run_shadow(*, blocks_db, things_db, sync_db, log_path, days=14, use_cal=True, now=None) -> dict:
    from app.common import KST
    now = now or datetime.now(KST)
    ledger = Ledger(sync_db, readonly=True)   # 그림자 모드는 장부도 고치지 않는다
    links = ledger.links()
    things, slots, events = collect(blocks_db=blocks_db, things_db=things_db, links=links, days=days,
                                    use_cal=use_cal, now=now)
    acts = diff(links, things, slots, events, now)
    summary = summarize(things, slots, events, acts, now)
    changed = write_report(log_path, summary, acts, "shadow")
    return {**summary, "logged": changed, "log": str(log_path), "sample": acts[:5]}


def _load_env(path: str):
    """운영 .env 의 값을 화면에 내지 않고 환경에만 얹는다(app.config 를 부르기 전에)."""
    from dotenv import dotenv_values
    for k, v in dotenv_values(path).items():
        if v is not None:
            os.environ.setdefault(k, v)


def main(argv=None):
    p = argparse.ArgumentParser(description="6블록 연동 엔진(1단계 그림자 모드)")
    p.add_argument("--shadow", action="store_true", help="쓰기 없이 '했을 행동'만 기록(1단계에서는 필수)")
    p.add_argument("--once", action="store_true", help="한 번만 돈다")
    p.add_argument("--blocks-db")
    p.add_argument("--things-db")
    p.add_argument("--sync-db", default=str(DEFAULT_SYNC_DB))
    p.add_argument("--log", default=str(DEFAULT_LOG))
    p.add_argument("--env", help="캘린더 iCal 주소를 읽을 .env 경로")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--no-cal", action="store_true")
    p.add_argument("--now", help="시험용 기준 시각(ISO, KST)")
    p.add_argument("--apply", action="store_true",
                   help=f"2단계 실제 쓰기(환경값 SIXBLOCK_SYNC_WRITE=1 도 있어야 함, 기본 꺼짐)")
    p.add_argument("--base-url", default="http://127.0.0.1:8000", help="--apply 때 6블록 서버 주소")
    p.add_argument("--fake-things", action="store_true", help="시험용: Things 쓰기를 가짜로")
    p.add_argument("--quiet", action="store_true", help="화면 출력 없이(launchd 용, out 로그가 쌓이지 않게)")
    a = p.parse_args(argv)
    if a.shadow == a.apply or not a.once:
        print("--shadow 또는 --apply 중 하나와 --once 로 돈다", file=sys.stderr)
        return 2
    if a.env:
        _load_env(os.path.expanduser(a.env))
    from app import config
    from app.common import KST
    now = datetime.fromisoformat(a.now).replace(tzinfo=KST) if a.now else None
    things_db = a.things_db or find_things_db()
    if not things_db:
        print("Things DB 를 찾지 못함", file=sys.stderr)
        return 1
    if a.apply:
        from app.integrations import sync_apply
        if not sync_apply.write_enabled():
            print(f"쓰기가 꺼져 있다({sync_apply.WRITE_ENV}=1 이 아님)", file=sys.stderr)
            return 3
        # 쓰기 회차는 한 번에 하나만(5분 작업과 손으로 돌린 회차가 겹쳐 같은 칸을 두 번 쓰지 않게)
        import fcntl
        lock = open(Path(a.sync_db).with_suffix(".lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("다른 쓰기 회차가 도는 중이라 이번 회차는 건너뜀", file=sys.stderr)
            return 0
        res = sync_apply.run_apply(blocks_db=a.blocks_db or config.DB_PATH, things_db=things_db,
                                   sync_db=a.sync_db, base_url=a.base_url, days=a.days, use_cal=not a.no_cal,
                                   now=now, things_writer=sync_apply.FakeThings() if a.fake_things else None,
                                   log_path=a.log)
    else:
        res = run_shadow(blocks_db=a.blocks_db or config.DB_PATH, things_db=things_db, sync_db=a.sync_db,
                         log_path=a.log, days=a.days, use_cal=not a.no_cal, now=now)
    if not a.quiet:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
