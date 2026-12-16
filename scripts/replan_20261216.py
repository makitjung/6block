# 전기기사 B안(1회 연습·2회 본시험, 주 10시간) 재편성을 6블록 칸·장기 막대·주간 목표에 반영한다 (2026-12-16)
import json, sqlite3, datetime as dt, collections, sys
DB = '/Users/jinhyugjung/6block-data/blocks.db'
EV = json.loads(open(sys.argv[1], encoding='utf-8').read())
DRY = '--dry' in sys.argv
now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec='seconds')
FROM, TO = '2026-12-16', '2027-05-31'
if not DRY:
    bak = DB + '.bak-20261216-replan'
    s = sqlite3.connect(DB); d = sqlite3.connect(bak); s.backup(d); d.close(); s.close(); print('백업', bak)
def m(t): return int(t[:2]) * 60 + int(t[3:5])
c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row
c.execute('BEGIN IMMEDIATE')
before = c.execute("SELECT count(*) FROM slots WHERE date BETWEEN ? AND ? AND do_text LIKE '전기%' AND done=0", (FROM, TO)).fetchone()[0]
kept = c.execute("SELECT count(*) FROM slots WHERE date BETWEEN ? AND ? AND do_text LIKE '전기%' AND done=1", (FROM, TO)).fetchone()[0]
c.execute("UPDATE slots SET do_text=NULL, updated_at=? WHERE date BETWEEN ? AND ? AND do_text LIKE '전기%' AND done=0", (now, FROM, TO))
filled, missing = 0, []
for d, s, e, lab, k in EV:
    n = 0
    for r in c.execute('SELECT id,start_time,end_time,do_text,is_routine FROM slots WHERE date=?', (d,)).fetchall():
        ov = min(m(e), m(r['end_time'])) - max(m(s), m(r['start_time']))
        if ov >= 15 and not r['is_routine'] and not (r['do_text'] or '').strip():
            c.execute('UPDATE slots SET do_text=?, updated_at=? WHERE id=?', ('전기 ' + lab, now, r['id'])); n += 1
    filled += n
    if n == 0: missing.append((d, s, lab))
SUBJ = {43: '회로', 47: '제어', 48: '기준', 46: '전력', 45: '기기', 44: '자기학'}
span = {}
for d, s, e, lab, k in EV:
    for i, key in SUBJ.items():
        if lab.startswith(key) or ('·' + key) in lab:
            a, b = span.get(i, (d, d)); span[i] = (min(a, d), max(b, d))
for i, (a, b) in span.items():
    c.execute('UPDATE lt_item SET start_date=?, end_date=?, updated_at=? WHERE id=?', (a, b, now, i))
c.execute("UPDATE lt_item SET title='1구간 1회독 기출 중심(주 10시간)', start_date='2026-12-16', end_date='2027-02-06', updated_at=? WHERE id=39", (now,))
c.execute("UPDATE lt_item SET title='2구간 기출 모의·약점 → 2/27 1회 연습 응시', start_date='2027-02-08', end_date='2027-02-27', updated_at=? WHERE id=40", (now,))
c.execute("UPDATE lt_item SET title='3구간 1회 결과(3/10) → 2회 본시험(5/7~5/26)', start_date='2027-03-01', end_date='2027-05-26', updated_at=? WHERE id=41", (now,))
c.execute("UPDATE lt_item SET end_date='2027-05-26', updated_at=? WHERE id=10", (now,))
c.execute("UPDATE lt_item SET start_date='2027-05-27', end_date='2027-07-28', updated_at=? WHERE id=35", (now,))
c.execute("DELETE FROM weekly_lt_goal WHERE week_start BETWEEN '2026-12-14' AND '2027-03-01' AND item_id IN (39,40,41,42,43,44,45,46,47,48)")
WD = '월화수목금토일'
wk = collections.OrderedDict()
for d, s, e, lab, k in EV:
    dd = dt.date.fromisoformat(d); ws = (dd - dt.timedelta(days=dd.weekday())).isoformat()
    item = next((i for i, key in SUBJ.items() if lab.startswith(key)), 40)
    g = wk.setdefault((ws, item), {'parts': [], 'days': [], 'h': 0.0})
    if lab not in g['parts']: g['parts'].append(lab)
    if WD[dd.weekday()] not in g['days']: g['days'].append(WD[dd.weekday()])
    g['h'] += (m(e) - m(s)) / 60
for (ws, item), g in wk.items():
    c.execute('INSERT INTO weekly_lt_goal (week_start,item_id,goal_text,updated_at) VALUES (?,?,?,?)',
              (ws, item, f"{' → '.join(g['parts'])} ({''.join(g['days'])}, 약 {round(g['h'])}시간)", now))
print('지운 칸', before, '체크돼 남긴 칸', kept, '채운 칸', filled, '못 채운 세션', missing)
for (ws, item), g in wk.items(): print(ws, item, ' → '.join(g['parts'])[:70], round(g['h'], 1))
if DRY: c.rollback(); print('DRY — 되돌림')
else: c.commit()
