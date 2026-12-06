# 2026-12-06 이전 보정: 주말 블록·칸을 새 주말 시간표로 옮긴다(칸 내용은 순서대로 유지)
import sys
from datetime import date, timedelta
sys.path.insert(0, "/Users/jinhyugjung/dev/6block")
from app.db import get_conn
from app.common import day_blocks_for
def m(t): return int(t[:2])*60+int(t[3:])
def hm(x): return f"{x//60:02d}:{x%60:02d}"
rep = []
with get_conn() as c:
    c.execute("BEGIN IMMEDIATE")
    d = date(2026, 12, 6)
    while d <= date(2027, 2, 28):
        if d.weekday() < 5:
            d += timedelta(days=1); continue
        ds = d.isoformat(); want = day_blocks_for(ds, c)
        rows = {r["block_label"]: r for r in c.execute("SELECT * FROM blocks WHERE date=?", (ds,))}
        c.execute("UPDATE slots SET slot_index = slot_index + 1000 WHERE date=?", (ds,))
        for label, core, s, e in want:
            b = rows[label]
            c.execute("UPDATE blocks SET start_time=?, end_time=? WHERE id=?", (s, e, b["id"]))
            sl = c.execute("SELECT * FROM slots WHERE block_id=? ORDER BY start_time", (b["id"],)).fetchall()
            times = [(hm(x), hm(x+30)) for x in range(m(s), m(e), 30)] if core else [(s, e)]
            if len(times) != len(sl):
                rep.append(f"{ds} {label} {len(sl)}→{len(times)}"); continue
            for r, (ts, te) in zip(sl, times):
                c.execute("UPDATE slots SET start_time=?, end_time=? WHERE id=?", (ts, te, r["id"]))
        for i, r in enumerate(c.execute("SELECT id FROM slots WHERE date=? ORDER BY start_time", (ds,)).fetchall()):
            c.execute("UPDATE slots SET slot_index=? WHERE id=?", (i, r["id"]))
        d += timedelta(days=1)
print("\n".join(rep) or "주말 이전 완료")
