# 6블록 장기표(lt_item·weekly_lt_goal)를 읽기 전용으로 요약한다: 오늘 진행 중, 이번 주 목표, 곧 시작·마감, 마무리 확인
import json
import sqlite3
import sys
import time
from datetime import date, timedelta
from pathlib import Path

DB = Path.home() / "6block-data" / "blocks.db"


def load(day: date, db: Path = DB, tries: int = 3) -> dict:
    # 서버가 WAL 파일을 막 다시 만드는 순간에는 읽기 전용 열기가 실패할 수 있어 잠깐 쉬고 다시 연다
    for n in range(tries):
        try:
            return _load(day, db)
        except sqlite3.OperationalError:
            if n == tries - 1:
                raise
            time.sleep(1)


def _load(day: date, db: Path) -> dict:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    items = [dict(r) for r in conn.execute(
        "SELECT i.id, i.parent_id, i.title, i.start_date, i.end_date, i.progress, a.name AS area "
        "FROM lt_item i JOIN lt_area a ON a.id = i.area_id "
        "WHERE a.is_active = 1 AND i.hidden = 0 AND i.masked = 0")]
    monday = day - timedelta(days=day.weekday())
    goals = {r["item_id"]: r["goal_text"] for r in conn.execute(
        "SELECT item_id, goal_text FROM weekly_lt_goal WHERE week_start = ? "
        "AND TRIM(COALESCE(goal_text, '')) <> ''", (monday.isoformat(),))}
    conn.close()

    d, soon = day.isoformat(), (day + timedelta(days=14)).isoformat()
    titles = {i["id"]: i["title"] for i in items}
    parents = {i["parent_id"] for i in items if i["parent_id"]}
    for i in items:
        i["leaf"] = i["id"] not in parents
        i["week_goal"] = goals.get(i["id"])
    leaves = [i for i in items if i["leaf"]]
    active = [i for i in leaves if i["start_date"] <= d <= i["end_date"]]
    return {
        "date": d,
        "week_start": monday.isoformat(),
        # 오늘 걸쳐 있는 가장 아래 항목(실제로 손대는 단위)
        "active": sorted(active, key=lambda i: i["end_date"]),
        # 숨김·가림·꺼진 영역 항목의 목표는 빼고 보인다(titles 에 있는 것만)
        "week_goals": [{"id": k, "title": titles[k], "goal": v} for k, v in goals.items() if k in titles],
        # 진행 중인데 이번 주 목표 칸이 빈 항목
        "no_goal": [i for i in active if not i["week_goal"]],
        "starting": sorted([i for i in leaves if d < i["start_date"] <= soon], key=lambda i: i["start_date"]),
        # 아직 시작 전이어도 14일 안에 끝나는 것은 넣는다
        "ending": sorted([i for i in leaves if d <= i["end_date"] <= soon], key=lambda i: i["end_date"]),
        # 끝난 지 30일 안인데 진척률이 100이 아닌 것
        "check": [i for i in items if (day - timedelta(days=30)).isoformat() <= i["end_date"] < d
                  and i["progress"] < 100 and i["leaf"]],
    }


def brief(v: dict) -> str:
    # 아침 브리핑용 한 줄
    now = ", ".join(f"{i['title']}(~{i['end_date'][5:]})" for i in v["active"][:3]) or "없음"
    line = f"장기표: 진행 중 {now}"
    if v["starting"]:
        s = v["starting"][0]
        line += f" / 곧 시작 {s['title']}({s['start_date'][5:]})"
    if v["no_goal"]:
        line += f" / 이번 주 목표 빈 항목 {len(v['no_goal'])}개"
    return line


def report(v: dict) -> str:
    out = [f"장기표 요약 {v['date']} (주 시작 {v['week_start']})"]
    sec = [("오늘 진행 중", v["active"], lambda i: f"{i['area']} · {i['title']} {i['start_date']}~{i['end_date']}"),
           ("이번 주 목표", v["week_goals"], lambda g: f"{g['title']}: {g['goal']}"),
           ("이번 주 목표가 빈 진행 항목", v["no_goal"], lambda i: f"{i['title']} (~{i['end_date']})"),
           ("14일 안에 시작", v["starting"], lambda i: f"{i['start_date']} {i['title']}"),
           ("14일 안에 마감", v["ending"], lambda i: f"{i['end_date']} {i['title']}"),
           ("마무리 확인(끝났는데 진척률 100 아님)", v["check"], lambda i: f"{i['end_date']} {i['title']} {i['progress']}%")]
    for name, rows, fmt in sec:
        out.append(f"\n[{name}] {len(rows)}건")
        out += [f"{n}. {fmt(r)}" for n, r in enumerate(rows, 1)]
    return "\n".join(out)


def tree(db: Path = DB) -> str:
    # 장기표 전체(숨김 제외)를 영역·상하위 순서로 — 옵시디언 사본용
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    areas = conn.execute("SELECT id, name FROM lt_area WHERE is_active = 1 ORDER BY display_order").fetchall()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, area_id, parent_id, title, start_date, end_date, progress FROM lt_item "
        "WHERE hidden = 0 ORDER BY COALESCE(sort_order, 999999), start_date")]
    conn.close()
    kids = {}
    for r in rows:
        kids.setdefault((r["area_id"], r["parent_id"]), []).append(r)
    out = []

    def walk(area, parent, depth):
        for r in kids.get((area, parent), []):
            out.append(f"{'  ' * depth}- {r['title']} {r['start_date']}~{r['end_date']} {r['progress']}%")
            walk(area, r["id"], depth + 1)
    for a in areas:
        out.append(f"[{a['name']}]")
        walk(a["id"], None, 0)
    return "\n".join(out)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "report"
    if mode == "tree":
        print(tree())
        sys.exit()
    day = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date.today()
    v = load(day)
    if mode == "brief":
        print(brief(v))
    elif mode == "json":
        print(json.dumps(v, ensure_ascii=False, indent=1))
    else:
        print(report(v))
