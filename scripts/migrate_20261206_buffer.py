# 2026-12-06 일회성 이전: 주말 시간표·버퍼 블록 한 칸화·약속→모임·지영/주식모임 데이터 정리
import json, sys
from datetime import date, timedelta
sys.path.insert(0, "/Users/jinhyugjung/dev/6block")
from app.db import get_conn
from app.common import day_blocks_for

START, END = date(2026, 12, 6), date(2027, 2, 28)
WEEKEND = [("07:30","09:30"),("09:40","11:40"),("11:40","12:30"),("12:30","14:30"),
           ("14:40","16:40"),("16:40","18:50"),("18:50","20:50"),("21:00","23:00")]
REST = "16:40 생각 산책(25분) → 휴식 → 어머니와 저녁 식사"

def m(t): return int(t[:2])*60+int(t[3:])
def hm(x): return f"{x//60:02d}:{x%60:02d}"

with get_conn() as c:
    c.execute("BEGIN IMMEDIATE")
    c.execute("UPDATE app_settings SET value=? WHERE key='day_blocks_times'",
              (json.dumps([{"start": s, "end": e} for s, e in WEEKEND]),))
    c.execute("UPDATE categories SET name='모임' WHERE name='약속'")
    c.execute("UPDATE routine_rule SET start_time='21:00' WHERE do_text='주식모임'")
    report = []
    d = START
    while d <= END:
        ds = d.isoformat()
        want = day_blocks_for(ds, c)
        rows = {r["block_label"]: r for r in c.execute("SELECT * FROM blocks WHERE date=?", (ds,))}
        if not rows:
            d += timedelta(days=1); continue
        c.execute("UPDATE slots SET slot_index = slot_index + 1000 WHERE date=?", (ds,))
        for label, core, s, e in want:
            b = rows[label]
            c.execute("UPDATE blocks SET start_time=?, end_time=? WHERE id=?", (s, e, b["id"]))
            sl = c.execute("SELECT * FROM slots WHERE block_id=? ORDER BY slot_index", (b["id"],)).fetchall()
            if core:
                times = [(hm(x), hm(x+30)) for x in range(m(s), m(e), 30)]
                if len(times) != len(sl):
                    report.append(f"{ds} {label} 칸 수 다름 {len(sl)}→{len(times)}"); continue
                for r, (ts, te) in zip(sl, times):
                    c.execute("UPDATE slots SET start_time=?, end_time=? WHERE id=?", (ts, te, r["id"]))
            else:
                first = sl[0]
                join = lambda k: " / ".join(x[k].strip() for x in sl if (x[k] or "").strip())
                c.execute("UPDATE slots SET start_time=?, end_time=?, do_text=?, did_text=?, done=?, "
                          "category_id=COALESCE(category_id, ?) WHERE id=?",
                          (s, e, join("do_text"), join("did_text") or None, max(x["done"] for x in sl),
                           next((x["category_id"] for x in sl if x["category_id"]), None), first["id"]))
                for x in sl[1:]:
                    c.execute("DELETE FROM slots WHERE id=?", (x["id"],))
        for i, r in enumerate(c.execute("SELECT id FROM slots WHERE date=? ORDER BY start_time", (ds,)).fetchall()):
            c.execute("UPDATE slots SET slot_index=? WHERE id=?", (i, r["id"]))
        # 주말 저녁(휴식) 블록: 산책·휴식·어머니와 식사
        if d.weekday() >= 5 and d >= date(2026, 12, 12):
            lunch, ev = rows["점심"], rows["저녁"]
            topics = (lunch["plan_text"] or "").strip()
            plan = REST + ("\n" + topics if topics else "")
            c.execute("UPDATE blocks SET plan_text=?, category_id=(SELECT id FROM categories WHERE name='휴식') WHERE id=?",
                      (plan, ev["id"]))
            if topics:
                c.execute("UPDATE blocks SET plan_text='' WHERE id=?", (lunch["id"],))
        d += timedelta(days=1)
    # 12/10(목, 지영) B5·B6 칸 → 12/15(화) 예비 칸으로
    src = c.execute("SELECT s.id, b.block_label, s.do_text FROM slots s JOIN blocks b ON b.id=s.block_id "
                    "WHERE s.date='2026-12-10' AND b.block_label IN ('B5','B6') ORDER BY s.slot_index").fetchall()
    dst = c.execute("SELECT s.id, s.do_text FROM slots s JOIN blocks b ON b.id=s.block_id "
                    "WHERE s.date='2026-12-15' AND b.block_label IN ('B5','B6') ORDER BY s.slot_index").fetchall()
    assert len(src) == len(dst) == 8 and not any((x["do_text"] or "").strip() for x in dst)
    for a, b in zip(src, dst):
        c.execute("UPDATE slots SET do_text=? WHERE id=?", (a["do_text"], b["id"]))
        c.execute("UPDATE slots SET do_text='', is_routine=0 WHERE id=?", (a["id"],))
    print("\n".join(report) or "칸 수 불일치 없음")
