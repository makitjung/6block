# 전기기사 공부를 2027-01-04에 처음부터 다시 시작: 51세션 전체를 1/4부터 월·수·금 B5, 토 B2·B3에 순서대로 앉힌다 (2026-12-23 2차, 매킷 지시)
import sqlite3, datetime as dt, collections, sys, json
DB = '/Users/jinhyugjung/6block-data/blocks.db'
DRY = '--dry' in sys.argv
now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec='seconds')
def m(t): return int(t[:2]) * 60 + int(t[3:5])
if not DRY:
    s = sqlite3.connect(DB); d = sqlite3.connect(DB + '.bak-20261223-replan22'); s.backup(d); d.close(); s.close(); print('백업 완료')
c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row
c.execute('BEGIN IMMEDIATE')
EV0 = json.load(open('/Users/jinhyugjung/dev/6block/scripts/replan_20261216.json', encoding='utf-8'))
sess = collections.OrderedDict((('', i, '전기 ' + ev[3]), 1) for i, ev in enumerate(EV0))
S = list(sess)
tgt = []; d = dt.date(2027, 1, 4)
while len(tgt) < len(S):
    w = d.weekday()
    if w in (0, 2, 4): tgt.append((d.isoformat(), '18:50', '20:50'))
    if w == 5: tgt += [(d.isoformat(), '09:40', '11:40'), (d.isoformat(), '12:30', '14:30')]
    d += dt.timedelta(1)
tgt = tgt[:len(S)]
c.execute("UPDATE slots SET do_text=NULL, updated_at=? WHERE do_text LIKE '전기%' AND date>='2026-12-24' AND done=0", (now,))
filled, short = 0, []
EV = []
for (od, ok, txt), (nd, s, e) in zip(S, tgt):
    n = 0
    for r in c.execute('SELECT id,start_time,end_time,do_text,is_routine FROM slots WHERE date=?', (nd,)).fetchall():
        ov = min(m(e), m(r['end_time'])) - max(m(s), m(r['start_time']))
        if ov >= 15 and not r['is_routine'] and not (r['do_text'] or '').strip():
            c.execute('UPDATE slots SET do_text=?, updated_at=? WHERE id=?', (txt, now, r['id'])); n += 1
    filled += n
    EV.append((nd, s, e, txt[3:]))
    if n < 4: short.append((nd, s, txt, n))
# 선택 1칸(이번에는 넣지 않음)
SUBJ = {43: '회로', 47: '제어', 48: '기준', 46: '전력', 45: '기기', 44: '자기학'}
span = {}
for d, s, e, lab in EV:
    for i, key in SUBJ.items():
        if lab.startswith(key) or ('·' + key) in lab:
            a, b = span.get(i, (d, d)); span[i] = (min(a, d), max(b, d))
for i, (a, b) in span.items():
    c.execute('UPDATE lt_item SET start_date=?, end_date=?, updated_at=? WHERE id=?', (a, b, now, i))
c.execute("UPDATE lt_item SET title='1구간 1회독 기출 중심(주 10시간)' WHERE id=39")
m1 = next(d for d, s_, e_, lab in EV if lab.startswith('기출 모의 1')); last = EV[-1][0]
c.execute("UPDATE lt_item SET start_date='2027-01-04', end_date=?, updated_at=? WHERE id=39", ((dt.date.fromisoformat(m1) - dt.timedelta(1)).isoformat(), now))
c.execute("UPDATE lt_item SET title='2구간 기출 모의·약점 정리(1회 응시 안 함)', start_date=?, end_date=?, updated_at=? WHERE id=40", (m1, last, now))
c.execute("UPDATE lt_item SET title='3구간 2회 본시험(5/7~5/26) 대비', start_date=?, end_date='2027-05-26', updated_at=? WHERE id=41", ((dt.date.fromisoformat(last) + dt.timedelta(2)).isoformat(), now))
c.execute("DELETE FROM weekly_lt_goal WHERE week_start>='2026-12-28' AND week_start<='2027-04-30' AND item_id IN (39,40,41,42,43,44,45,46,47,48)")
WD = '월화수목금토일'; wk = collections.OrderedDict()
for d, s, e, lab in EV:
    dd = dt.date.fromisoformat(d); ws = (dd - dt.timedelta(days=dd.weekday())).isoformat()
    item = next((i for i, key in SUBJ.items() if lab.startswith(key)), 40)
    g = wk.setdefault((ws, item), {'parts': [], 'days': [], 'h': 0.0})
    if lab not in g['parts']: g['parts'].append(lab)
    if WD[dd.weekday()] not in g['days']: g['days'].append(WD[dd.weekday()])
    g['h'] += (m(e) - m(s)) / 60
for (ws, item), g in wk.items():
    c.execute('INSERT INTO weekly_lt_goal (week_start,item_id,goal_text,updated_at) VALUES (?,?,?,?)',
              (ws, item, f"{' → '.join(g['parts'])} ({''.join(g['days'])}, 약 {round(g['h'])}시간)", now))
print('세션', len(S), '채운 칸', filled, '4칸 미만 세션', short, '마지막', EV[-1])
if DRY: c.rollback(); print('DRY 되돌림')
else: c.commit(); print('반영')
