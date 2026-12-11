# 전기기사 재편성(2026-12-13 시작)을 6블록 칸·장기 막대·주간 목표에 반영한다
import json, sqlite3, shutil, datetime as dt, collections, sys
DB = '/Users/jinhyugjung/6block-data/blocks.db'
EV = json.loads(open(sys.argv[1], encoding='utf-8').read())
now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec='seconds')
bak = DB + '.bak-20261211-replan'
src = sqlite3.connect(DB); dst = sqlite3.connect(bak); src.backup(dst); dst.close(); src.close()
def m(t): return int(t[:2]) * 60 + int(t[3:5])
c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row
c.execute('BEGIN IMMEDIATE')
kept = [r['date'] + ' ' + r['start_time'] for r in c.execute(
    "SELECT date,start_time FROM slots WHERE date BETWEEN '2026-12-05' AND '2027-02-14' AND do_text LIKE '전기%' AND done=1")]
cleared = c.execute("UPDATE slots SET do_text=NULL, updated_at=? WHERE date BETWEEN '2026-12-05' AND '2027-02-14' "
                    "AND do_text LIKE '전기%' AND done=0", (now,)).rowcount
filled = 0
def fill(d, s, e, text):
    global filled
    for r in c.execute('SELECT id,start_time,end_time,do_text,is_routine FROM slots WHERE date=?', (d,)).fetchall():
        ov = min(m(e), m(r['end_time'])) - max(m(s), m(r['start_time']))
        if ov >= 15 and not r['is_routine'] and not (r['do_text'] or '').strip():
            c.execute('UPDATE slots SET do_text=?, updated_at=? WHERE id=?', (text, now, r['id'])); filled += 1
for d, s, e, lab, k in EV:
    if k == 'B6': e = '22:00'
    fill(d, s, e, '전기 ' + lab + (' (이어서)' if k == 'B5U' else ''))
x = dt.date(2026, 12, 13)
while x <= dt.date(2027, 2, 14):
    if x.isoformat() != '2027-02-07': fill(x.isoformat(), '19:50', '20:50', '전기 보충·주간복습')
    x += dt.timedelta(days=7)
subj = {42: '수학', 43: '회로', 44: '자기학', 45: '기기', 46: '전력', 47: '제어', 48: '기준'}
span = {}
for d, s, e, lab, k in EV:
    for i, key in subj.items():
        if key in lab:
            a, b = span.get(i, (d, d)); span[i] = (min(a, d), max(b, d))
for i, (a, b) in span.items():
    c.execute('UPDATE lt_item SET start_date=?, end_date=?, updated_at=? WHERE id=?', (a, b, now, i))
c.execute("UPDATE lt_item SET start_date='2026-12-13', end_date='2027-01-24', updated_at=? WHERE id=39", (now,))
c.execute("UPDATE lt_item SET title='2구간 기출 22~25 1회독 + 21 첫풀이·2회독', start_date='2027-01-25', end_date='2027-02-14', updated_at=? WHERE id=40", (now,))
c.execute("DELETE FROM weekly_lt_goal WHERE week_start BETWEEN '2026-11-30' AND '2027-02-08' AND item_id IN (39,40,42,43,44,45,46,47,48)")
WD = '월화수목금토일'
wk = collections.OrderedDict()
for d, s, e, lab, k in EV:
    if k == 'REVIEW': continue
    dd = dt.date.fromisoformat(d); ws = (dd - dt.timedelta(days=dd.weekday())).isoformat()
    h = (m(e) - m(s)) / 60 if k != 'B6' else 1.0
    h = min(h, 3.0) if k == 'WK' else h
    ps = lab.replace(' / ', ' → ').split(' → ')
    for part in ps:
        item = 40 if part.startswith('기출') else next((i for i, key in subj.items() if key in part), None)
        if item is None: continue
        g = wk.setdefault((ws, item), {'parts': [], 'days': [], 'h': 0.0})
        if part not in g['parts']: g['parts'].append(part)
        if WD[dd.weekday()] not in g['days']: g['days'].append(WD[dd.weekday()])
        g['h'] += h / len(ps)
for (ws, item), g in wk.items():
    txt = f"{' → '.join(g['parts'])} ({''.join(g['days'])}, 약 {round(g['h'])}시간)"
    c.execute('INSERT INTO weekly_lt_goal (week_start,item_id,goal_text,updated_at) VALUES (?,?,?,?)', (ws, item, txt, now))
c.commit()
print('백업', bak); print('지운 칸', cleared, '채운 칸', filled, '체크된 칸 남김', kept)
for (ws, item), g in wk.items(): print(ws, item, ' → '.join(g['parts'])[:60], round(g['h']))
