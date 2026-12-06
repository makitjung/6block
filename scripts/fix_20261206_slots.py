# 2026-12-06 이전 보정: 블록 시간과 칸 수가 맞지 않는 코어 블록의 칸을 다시 만든다(내용 있으면 보고만)
import sys
from datetime import datetime, timezone, timedelta
sys.path.insert(0, "/Users/jinhyugjung/dev/6block")
from app.db import get_conn
def m(t): return int(t[:2])*60+int(t[3:])
def hm(x): return f"{x//60:02d}:{x%60:02d}"
now = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")
fixed, kept = 0, []
with get_conn() as c:
    c.execute("BEGIN IMMEDIATE")
    days = set()
    for b in c.execute("SELECT * FROM blocks WHERE date >= '2026-12-06' AND is_core = 1").fetchall():
        sl = c.execute("SELECT * FROM slots WHERE block_id=? ORDER BY start_time", (b["id"],)).fetchall()
        times = [(hm(x), hm(x+30)) for x in range(m(b["start_time"]), m(b["end_time"]), 30)]
        if [(s["start_time"], s["end_time"]) for s in sl] == times:
            continue
        busy = [s for s in sl if (s["do_text"] or "").strip() or (s["did_text"] or "").strip()
                or s["done"] or s["things_id"] or (s["wk_todo"] or "").strip() or s["category_id"]]
        if busy:
            kept.append(f"{b['date']} {b['block_label']}: " + ", ".join(f"{s['start_time']} {s['do_text']}" for s in busy))
            continue
        c.execute("DELETE FROM slots WHERE block_id=?", (b["id"],))
        for ts, te in times:
            c.execute("INSERT INTO slots (date, block_id, slot_index, start_time, end_time, updated_at) "
                      "VALUES (?, ?, ?, ?, ?, ?)", (b["date"], b["id"], 5000 + m(ts), ts, te, now))
        days.add(b["date"]); fixed += 1
    for ds in days:
        c.execute("UPDATE slots SET slot_index = slot_index + 10000 WHERE date=?", (ds,))
        for i, r in enumerate(c.execute("SELECT id FROM slots WHERE date=? ORDER BY start_time", (ds,)).fetchall()):
            c.execute("UPDATE slots SET slot_index=? WHERE id=?", (i, r["id"]))
print("다시 만든 블록", fixed); print("\n".join(kept) or "내용 있어 남긴 블록 없음")
