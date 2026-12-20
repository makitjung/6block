# 6블록 자동 규칙: 고정 모임, 구글캘린더 모임 반영, B1 고정 포모, 클로징 고정 할일, 일요일 점검, 코어 지정
"""앞으로 WINDOW 일 동안의 블록에 규칙을 맞춘다. 10분마다(그리고 수동 실행 때) 돈다.

넣어 둔 값은 auto_applied 표에 적어 두었다가, 규칙이 빠지면(캘린더에서 약속을 지우는 등)
사람이 그 사이 손대지 않은 것만 되돌린다. 칸(30분 할 일)은 건드리지 않는다.
"""
from datetime import date, datetime, timedelta

from app.common import KST, ensure_day_skeleton
from app.db import get_conn
from app.integrations import gcal

WINDOW = 60
MEET_CAL = "모임/여행"
MEET_CAT = "모임"
# 요일(월=0) → [(블록, 이름)]. 목요일에 다른 약속이 있으면 지영 약속은 그 주 토요일로 간다.
FIXED = {6: [("B6", "주식모임")]}
JIYOUNG = [("B5", "지영"), ("B6", "지영")]
WORK_LABELS = {"B2", "B3", "B4"}   # 평일 회사 업무 블록은 코어 자동 지정에서 뺀다
B1_POMOS = ["글쓰기", "이미지", "주식", "주식"]   # B1 포모별 고정 할일(2026-12-06)
# 블록 마지막 칸(클로징) 고정 할일(2026-12-06). 빈 칸에만 넣고, 모임 블록과 일요일 B2(점검)는 뺀다
NIGHT = "클로징: 머릿속 비우기 → 내일 Today 3개 꽂기 → 하루평가"
CLOSE_WEEKDAY = {"B2": "클로징: 산책 생각거리 고르기 → 정리 → 잡일",
                 "B3": "클로징: 정리 → 잡일",
                 "B4": "클로징: Inbox 정리 → 일정 점검 → 잡일",
                 "B5": "클로징: 결과 한 줄 → 정리", "B6": NIGHT}
CLOSE_WEEKEND = {"B2": "클로징: 결과 한 줄 → 정리 → 잡일", "B3": "클로징: 결과 한 줄 → 정리 → 잡일",
                 "B4": "클로징: 결과 한 줄 → 정리 → 잡일", "B5": "클로징: 결과 한 줄 → 정리", "B6": NIGHT}
OLD_NIGHT = {"하루 점검·내일 계획·하루평가"}   # 예전에 손으로 넣은 B6 마지막 칸 문구는 새 문구로 바꾼다
# 일요일 B2: 앞 2포모는 주간 점검. 시험(EXAM_END)까지 뒤 2포모는 전기기사, 그 뒤로는 독서
SUN_REVIEW = "주간 점검"
SUN_READ = "독서"
EXAM_END = "2027-05-26"   # 2027 전기기사 필기 2회 기준(임시, 4/12~15 접수 때 실제 응시일로 고친다). 되돌림: 2027-02-28

def sun_b2_plan(day):
    """일요일 B2에 넣을 줄: 앞 2포모 주간 점검, 시험일(EXAM_END) 다음 날부터 뒤 2포모 독서."""
    return [SUN_REVIEW, SUN_REVIEW] + ([] if day <= EXAM_END else [SUN_READ, SUN_READ])


_DDL = """
CREATE TABLE IF NOT EXISTS auto_applied (
    block_id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    block_label TEXT NOT NULL,
    name TEXT,            -- 넣어 둔 블록 이름
    plan_line TEXT,       -- 계획 맨 위에 넣어 둔 한 줄(없으면 NULL)
    prev_name TEXT,
    prev_cat INTEGER,
    updated_at TEXT NOT NULL
)
"""


def _min(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def _meet_events(start: date, end: date) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for d, evs in gcal.events_for_range(start, end).items():
        timed = [e for e in evs if e.get("cal") == MEET_CAL and not e.get("all_day")]
        if timed:
            out[d] = timed
    return out


def _desired(conn, start: date, end: date) -> dict[tuple[str, str], dict]:
    """(날짜, 블록) → {name, plan_line}. 캘린더 약속이 고정 모임보다 이긴다."""
    want: dict[tuple[str, str], dict] = {}
    meets = _meet_events(start, end)
    d = start
    while d <= end:
        ds = d.isoformat()
        wd = d.weekday()
        for label, name in FIXED.get(wd, []):
            want[(ds, label)] = {"name": name, "plan_line": None}
        if wd == 3:   # 목요일: 다른 약속이 없으면 지영, 있으면 그 주 토요일로
            target = ds if not meets.get(ds) else (d + timedelta(days=2)).isoformat()
            if target <= end.isoformat() or target == ds:
                for label, name in JIYOUNG:
                    want[(target, label)] = {"name": name, "plan_line": None}
        d += timedelta(days=1)
    for ds, evs in meets.items():
        blocks = conn.execute(
            "SELECT block_label, start_time, end_time FROM blocks WHERE date = ? ORDER BY block_order",
            (ds,)).fetchall()
        for ev in evs:
            es = _min(ev["start"])
            ee = _min(ev["end"]) if ev["end"] and _min(ev["end"]) > es else es + 60
            line = f"[모임] {ev['start']}~{ev['end'] or ''} {ev['title']}".strip()
            hit = {b["block_label"] for b in blocks
                   if es < _min(b["end_time"]) and ee > _min(b["start_time"])}
            # 목요일 저녁 약속은 B5·B6 를 다 쓴다(2026-12-06 매킷 결정)
            if date.fromisoformat(ds).weekday() == 3 and hit & {"B5", "B6"}:
                hit |= {"B5", "B6"}
            for b in blocks:
                if b["block_label"] in hit:
                    cur = want.get((ds, b["block_label"]))
                    if cur and cur.get("plan_line"):   # 한 블록에 약속이 둘이면 줄을 잇는다
                        cur = {"name": cur["name"] + " · " + ev["title"],
                               "plan_line": cur["plan_line"] + " / " + line}
                    else:
                        cur = {"name": ev["title"], "plan_line": line}
                    want[(ds, b["block_label"])] = cur
    return want


def _strip_line(plan: str | None, line: str | None) -> str:
    rows = (plan or "").split("\n")
    if line and line in rows:
        rows.remove(line)
    return "\n".join(rows).strip("\n")


def _with_line(plan: str | None, line: str | None) -> str:
    plan = (plan or "").strip("\n")
    if not line:
        return plan
    return line + ("\n" + plan if plan else "")


def run(days: int = WINDOW) -> list[str]:
    """규칙을 맞추고 바뀐 날짜 목록을 돌려준다(캘린더 내보내기용)."""
    today = datetime.now(KST).date()
    end = today + timedelta(days=days)
    now = datetime.now(KST).isoformat(timespec="seconds")
    changed: set[str] = set()
    with get_conn() as conn:
        conn.execute(_DDL)
        for i in range(days + 1):
            ensure_day_skeleton(conn, (today + timedelta(days=i)).isoformat())
            if conn.in_transaction:
                conn.commit()
        cat = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories")}
        meet_id, core_id, etc_id = cat.get(MEET_CAT), cat.get("코어"), cat.get("기타")
        want = _desired(conn, today, end)
        blocks = {
            (r["date"], r["block_label"]): r
            for r in conn.execute(
                "SELECT * FROM blocks WHERE date >= ? AND date <= ?",
                (today.isoformat(), end.isoformat()))
        }
        applied = {
            r["block_id"]: r
            for r in conn.execute("SELECT * FROM auto_applied WHERE date >= ?", (today.isoformat(),))
        }
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        # 1) 빠진 규칙 되돌리기(사람이 손대지 않은 값만)
        live_ids = {blocks[k]["id"] for k in want if k in blocks}
        for bid, a in applied.items():
            if bid in live_ids:
                continue
            b = conn.execute("SELECT * FROM blocks WHERE id = ?", (bid,)).fetchone()
            if b is not None:
                name = a["prev_name"] if (b["name"] or "") == (a["name"] or "") else b["name"]
                catv = a["prev_cat"] if b["category_id"] == meet_id else b["category_id"]
                plan = _strip_line(b["plan_text"], a["plan_line"])
                conn.execute("UPDATE blocks SET name = ?, category_id = ?, plan_text = ?, updated_at = ? "
                             "WHERE id = ?", (name, catv, plan, now, bid))
                changed.add(b["date"])
            conn.execute("DELETE FROM auto_applied WHERE block_id = ?", (bid,))
        # 2) 새 규칙 넣기 / 바뀐 약속 고치기
        for key, w in want.items():
            b = blocks.get(key)
            if b is None:
                continue
            a = applied.get(b["id"])
            if a is None:
                conn.execute("UPDATE blocks SET name = ?, category_id = ?, plan_text = ?, updated_at = ? "
                             "WHERE id = ?",
                             (w["name"], meet_id, _with_line(b["plan_text"], w["plan_line"]), now, b["id"]))
                conn.execute("INSERT INTO auto_applied VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (b["id"], key[0], key[1], w["name"], w["plan_line"], b["name"],
                              b["category_id"], now))
                changed.add(key[0])
            elif (a["name"], a["plan_line"]) != (w["name"], w["plan_line"]):
                name = w["name"] if (b["name"] or "") == (a["name"] or "") else b["name"]
                plan = _with_line(_strip_line(b["plan_text"], a["plan_line"]), w["plan_line"])
                conn.execute("UPDATE blocks SET name = ?, plan_text = ?, updated_at = ? WHERE id = ?",
                             (name, plan, now, b["id"]))
                conn.execute("UPDATE auto_applied SET name = ?, plan_line = ?, updated_at = ? "
                             "WHERE block_id = ?", (w["name"], w["plan_line"], now, b["id"]))
                changed.add(key[0])
        # 3) B1 고정 포모: 글쓰기 → 이미지 → 주식 → 주식. 구분은 코어, 빈 칸에만 고정 할일로 넣는다
        if core_id:
            for b in conn.execute(
                "SELECT id, date, category_id FROM blocks WHERE block_label = 'B1' "
                "AND date >= ? AND date <= ?", (today.isoformat(), end.isoformat())).fetchall():
                if b["category_id"] in (None, etc_id):
                    conn.execute("UPDATE blocks SET category_id = ?, updated_at = ? WHERE id = ?",
                                 (core_id, now, b["id"]))
                    changed.add(b["date"])
                slots = conn.execute("SELECT id, do_text FROM slots WHERE block_id = ? "
                                     "ORDER BY slot_index", (b["id"],)).fetchall()
                for s_row, text in zip(slots, B1_POMOS):
                    if not (s_row["do_text"] or "").strip():
                        conn.execute("UPDATE slots SET do_text = ?, is_routine = 1, updated_at = ? "
                                     "WHERE id = ?", (text, now, s_row["id"]))
                        changed.add(b["date"])
        # 3-1) 일요일 B2 주간 점검 + 클로징 고정 할일(빈 칸에만)
        def _fill(slot_id, text):
            conn.execute("UPDATE slots SET do_text = ?, is_routine = 1, updated_at = ? WHERE id = ?",
                         (text, now, slot_id))
        for b in conn.execute(
            "SELECT id, date, block_label, category_id FROM blocks WHERE date >= ? AND date <= ? "
            "AND block_label IN ('B2','B3','B4','B5','B6')",
            (today.isoformat(), end.isoformat())).fetchall():
            if meet_id and b["category_id"] == meet_id:
                continue
            wd = date.fromisoformat(b["date"]).weekday()
            slots = conn.execute("SELECT id, do_text FROM slots WHERE block_id = ? ORDER BY slot_index",
                                 (b["id"],)).fetchall()
            if not slots:
                continue
            if wd == 6 and b["block_label"] == "B2":
                plan = sun_b2_plan(b["date"])
                for s_row, text in zip(slots, plan):
                    if not (s_row["do_text"] or "").strip():
                        _fill(s_row["id"], text); changed.add(b["date"])
                continue
            text = (CLOSE_WEEKDAY if wd < 5 else CLOSE_WEEKEND).get(b["block_label"])
            last = slots[-1]
            cur = (last["do_text"] or "").strip()
            if text and (not cur or cur in OLD_NIGHT and text == NIGHT):
                _fill(last["id"], text); changed.add(b["date"])
        # 4) 할 일이 정해진 블록은 구분을 코어로(구분이 비었거나 '기타'일 때만)
        if core_id:
            rows = conn.execute(
                "SELECT b.id, b.date, b.block_label FROM blocks b "
                "WHERE b.date >= ? AND b.date <= ? AND (b.category_id IS NULL OR b.category_id = ?) "
                "  AND b.block_label != '저녁' "
                "  AND (TRIM(COALESCE(b.plan_text,'')) != '' OR EXISTS (SELECT 1 FROM slots s "
                "       WHERE s.block_id = b.id AND s.is_routine = 0 AND TRIM(COALESCE(s.do_text,'')) != ''))",
                (today.isoformat(), end.isoformat(), etc_id or -1)).fetchall()
            for r in rows:
                wd = date.fromisoformat(r["date"]).weekday()
                if wd < 5 and r["block_label"] in WORK_LABELS:
                    continue
                conn.execute("UPDATE blocks SET category_id = ?, updated_at = ? WHERE id = ?",
                             (core_id, now, r["id"]))
                changed.add(r["date"])
    return sorted(changed)
