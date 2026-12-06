# 일요일 B2를 '주간 점검 2포모 + 전기 2포모'로 바꾸고 잘린 진도를 B5(12/20은 12/22 화 B5)로 옮기는 일회성 스크립트
import sqlite3, sys
from datetime import datetime
DB = sys.argv[1]
R, E = "주간 점검", None
now = datetime.now().isoformat(timespec="seconds")
plan = {}
for d, x in [("2026-12-13", "전기 회로 12~13장"), ("2026-12-27", "전기 기기 3~4장"),
             ("2027-01-03", "전기 전력 5~7장 → 전력 8~9장"), ("2027-01-10", "전기 제어 4~5장 → 제어 6~7장"),
             ("2027-01-17", "전기 기준 4장"), ("2027-02-14", "전기 기출2회독 24년")]:
    plan[(d, "B2")] = [R, R, x, x]
    plan[(d, "B5")] = [x + " (B2 이어서)"] * 2 + ["전기 보충·주간복습"] * 2
plan[("2026-12-20", "B2")] = [R, R, "전기 자기학 6~7장", "전기 자기학 6~7장"]
plan[("2026-12-22", "B5")] = ["전기 자기학 6~7장 (12/20 B2에서 이동)"] * 2 + [E, E]
for d, t in [("2027-01-24", "전기 기출 22-2회"), ("2027-01-31", "전기 기출 24-2회")]:
    plan[(d, "B2")] = [R, R, "전기 지난 오답·안키 복습", "전기 지난 오답·안키 복습"]
    plan[(d, "B5")] = [t + " (B2에서 이동)"] * 4
o = "전기 최근 3개년 오답 3회독 ②"
plan[("2027-02-21", "B2")] = [R, R, o, o]
plan[("2027-02-21", "B3")] = ["전기 실전 모의 2 (150분)"] * 4
plan[("2027-02-21", "B4")] = ["전기 실전 모의 2 (150분)", o, o, o]
plan[("2027-02-21", "B5")] = [o + " + 약한 과목 보강"] * 4
c = sqlite3.connect(DB)
n = 0
for (d, lab), texts in plan.items():
    bid = c.execute("SELECT id FROM blocks WHERE date=? AND block_label=?", (d, lab)).fetchone()[0]
    sids = [r[0] for r in c.execute("SELECT id FROM slots WHERE block_id=? ORDER BY slot_index", (bid,))]
    assert len(sids) == 4, (d, lab, len(sids))
    for sid, t in zip(sids, texts):
        if t is E:
            continue
        c.execute("UPDATE slots SET do_text=?, is_routine=?, updated_at=? WHERE id=?",
                  (t, 1 if t == R else 0, now, sid)); n += 1
    if lab in ("B2", "B5"):
        cid = c.execute("SELECT id FROM categories WHERE name='코어'").fetchone()[0]
        c.execute("UPDATE blocks SET category_id=COALESCE(category_id, ?), updated_at=? WHERE id=?", (cid, now, bid))
c.commit(); print("slots updated", n)
