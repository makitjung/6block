# 계획 날짜가 6블록 칸·장기표·주간목표·Things·'계획' 캘린더 내보내기 장부 사이에서 어긋났는지 읽기 전용으로 점검하는 도구(불일치가 있을 때만 알림)
"""사용: plan_audit.py [--start 2027-01-04] [--keyword 전기] [--db 경로] [--no-things] [--notify]

읽기만 한다(DB는 mode=ro). 어긋난 곳만 표로 보이고, --notify 일 때 불일치가 있으면 기존 창구(tg.py ops)로 한 줄을 보낸다.
구글 캘린더 '전기기사'는 이 도구가 읽을 수 없으므로 매번 '미확인'으로 적는다.
종료 코드 0=불일치 없음, 1=불일치 있음.
"""
import argparse
import re
import datetime as dt
import sqlite3
import subprocess
import sys

DB = "/Users/jinhyugjung/6block-data/blocks.db"
KST = dt.timezone(dt.timedelta(hours=9))
LT_ROOT = (10,)            # 전기기사필기 상위 항목
LT_CHILD_PARENTS = (10, 39)  # 하위 구간·과목 막대의 상위(구간 39~41 → 과목 42~48)


def check_db(db, start, keyword, today):
    out = []
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    like = keyword + "%"
    # 1. 시작일 이전 날짜에 남은 앞으로의 칸(오늘 이후, 체크 안 됨)
    for d, n in c.execute(
        "SELECT date, count(*) FROM slots WHERE do_text LIKE ? AND date>=? AND date<? AND done=0 GROUP BY date",
        (like, today, start),
    ):
        out.append(("6블록 칸", f"{d} '{keyword}' 칸 {n}개가 시작일({start}) 이전에 남아 있음"))
    # 2. 장기표 막대의 시작일
    for i, title, s in c.execute(
        "SELECT id,title,start_date FROM lt_item WHERE (id IN (%s) OR parent_id IN (%s)) AND (end_date IS NULL OR end_date>=?)"
        % (",".join("?" * len(LT_ROOT)), ",".join("?" * len(LT_CHILD_PARENTS))),
        LT_ROOT + LT_CHILD_PARENTS + (today,),
    ):
        if s and s < start and i != 35:
            out.append(("장기표", f"lt_item {i} '{title}' 시작일 {s} < {start}"))
    # 3. 주간 목표에 시작일 이전 공부 문구가 남음(상위 항목의 '시작' 안내 문구는 제외)
    for w, i, g in c.execute(
        "SELECT week_start,item_id,goal_text FROM weekly_lt_goal WHERE date(week_start,'+6 days')>=? AND week_start<? "
        "AND item_id IN (SELECT id FROM lt_item WHERE id=10 OR parent_id IN (10,39)) AND goal_text!=''",
        (today, start),
    ):
        if not g.startswith(f"{int(start[5:7])}/{int(start[8:10])} 시작"):
            out.append(("주간 목표", f"{w} 주 item {i}: '{g[:30]}' (시작일 이전)"))
    # 4. '계획' 캘린더 내보내기 장부: 앱이 지금 내보낼 내용(지문)과 장부에 적힌 지문을 비교한다(14일 창, 주간 포함)
    out += check_ledger(db, today)
    return out


def check_ledger(db, today):
    sys.path.insert(0, "/Users/jinhyugjung/dev/6block")
    try:
        from app.integrations import block_export as be  # noqa: PLC0415
        from app.common import week_start  # noqa: PLC0415
    except Exception as e:  # noqa: BLE001
        return [("계획 캘린더", f"앱 모듈을 못 불러 비교 못 함(.venv 파이썬으로 실행): {str(e)[:60]}")]
    out = []
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    t0 = dt.date.fromisoformat(today)
    days = [(t0 + dt.timedelta(days=i)) for i in range(be.WINDOW_DAYS)]
    items = []
    for d in days:
        wanted = be.build_events(c, d.isoformat()) or {}
        items.append((d.isoformat(), wanted, False))
    for w in sorted({week_start(d).isoformat() for d in days}):
        body = be.build_week_event(c, w)
        items.append((w, {be.WEEK_LABEL: body} if body else {}, True))
    for ds, wanted, is_week in items:
        if is_week:
            have = {r["block_label"]: r["hash"] for r in c.execute(
                "SELECT block_label,hash FROM block_export WHERE date=? AND block_label=?", (ds, be.WEEK_LABEL))}
        else:
            have = {r["block_label"]: r["hash"] for r in c.execute(
                "SELECT block_label,hash FROM block_export WHERE date=? AND block_label!=?", (ds, be.WEEK_LABEL))}
        for label in sorted(set(wanted) | set(have)):
            body, h = wanted.get(label), have.get(label)
            if body is None and h is not None:
                out.append(("계획 캘린더", f"{ds} {label}: 칸에는 없는데 장부에는 남아 있음"))
            elif body is not None and h is None:
                out.append(("계획 캘린더", f"{ds} {label}: 칸에는 있는데 장부에 없음(안 올라감)"))
            elif body is not None and h != be._fingerprint(body):
                out.append(("계획 캘린더", f"{ds} {label}: 내용이 칸과 다름(다시 내보내야 함)"))
    return out


def check_things(keyword, today):
    if any(ch in keyword for ch in '"\\'):
        return [("Things", "키워드에 따옴표·역슬래시를 쓸 수 없음")], False
    """프로젝트(이름에 키워드) 안 열린 할 일의 마감이 지났거나 시작일이 마감보다 늦은 것을 찾는다(읽기)."""
    script = f'''
tell application "Things3"
set o to ""
repeat with p in projects
if name of p contains "{keyword}" then
repeat with x in to dos of p
if status of x is open then
set dd to "-"
try
set dd to (due date of x) as string
end try
set o to o & (name of x) & "|" & dd & linefeed
end if
end repeat
end if
end repeat
return o
end tell'''
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=30)
    except Exception as e:  # noqa: BLE001
        return [("Things", f"읽기 실패: {e}")], False
    if r.returncode != 0:
        return [("Things", f"읽기 실패: {r.stderr.strip()[:80]}")], False
    out = []
    odd = 0
    for line in r.stdout.splitlines():
        if "|" not in line:
            if line.strip():
                odd += 1
            continue
        name, due = line.rsplit("|", 1)
        if due == "-" or due.strip() == "missing value":
            out.append(("Things", f"'{name[:30]}' 마감(deadline)이 비어 있음"))
            continue
        m = re.search(r"(\d{4})년 (\d+)월 (\d+)일", due)
        if m and dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat() < today:
            out.append(("Things", f"'{name[:30]}' 마감 {m[1]}-{int(m[2]):02d}-{int(m[3]):02d} 이 지났는데 열려 있음"))
    if odd:
        out.append(("Things", f"해석하지 못한 출력 {odd}줄(점검 불완전)"))
    return out, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2027-01-04")
    ap.add_argument("--keyword", default="전기")
    ap.add_argument("--db", default=DB)
    ap.add_argument("--no-things", action="store_true")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--today", default=dt.datetime.now(KST).date().isoformat())
    a = ap.parse_args()
    rows = check_db(a.db, a.start, a.keyword, a.today)
    unchecked = ["구글 캘린더 '전기기사' 실제 일정(이 도구는 읽을 수 없음)", "'계획' 캘린더는 장부(지문) 기준이며 실제 캘린더는 읽지 않음"]
    if a.keyword != "전기":
        unchecked.append("장기표·주간 목표는 전기기사 항목(10·39~48)만 점검함")
    if a.no_things:
        unchecked.append("Things(--no-things)")
    else:
        tr, ok = check_things(a.keyword, a.today)
        rows += tr
        if not ok:
            unchecked.append("Things 읽기 실패")
    print(f"계획 점검 {a.today} · 키워드 '{a.keyword}' · 시작일 {a.start}")
    for kind, msg in rows:
        print(f"불일치 | {kind} | {msg}")
    for u in unchecked:
        print(f"미확인 | {u}")
    print(f"결과: 불일치 {len(rows)}건, 미확인 {len(unchecked)}건")
    if rows and a.notify:
        sys.path.insert(0, "/Users/jinhyugjung/dev/_ops/tg")
        import tg  # noqa: PLC0415
        tg.send("ops", f"계획 점검: 불일치 {len(rows)}건 — 첫째: {rows[0][0]} {rows[0][1][:60]} (자세히: scripts/plan_audit.py)")
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
