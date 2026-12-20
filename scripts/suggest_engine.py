# 매일 새벽 캘린더·Things·6블록 장기표·Record·카톡 분석을 모아 Gemini(실패 시 Claude)에게 오늘·내일 할 일 제안 최대 3건을 받아 제안함(suggest.db)에 넣는다
import json
import re
import sqlite3
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

HOME = Path.home()
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "app"))
import lt_view  # noqa: E402
import suggest_store  # noqa: E402

B = HOME / "Library/Mobile Documents/com~apple~CloudDocs/(CWK)일상/bin"
REC_PY = str(HOME / "dev/Record/.venv/bin/python")
CLAUDE = str(HOME / ".local/bin/claude")
AIHUB = str(HOME / "dev/AIHub/aihub")      # Gemini API 호출(키·한도표는 AIHub 가 맡는다, 키는 stock_expert/.env)
BLOCKS_DB = HOME / "6block-data/blocks.db"
DEFAULT_MODEL = "gemini-3.8-flash"
DIGEST = HOME / "dev/kakao-digest/last_digest.md"
DB = HOME / "6block-data/suggest.db"

# Record 에서 최근 3일 상담 제목·요약과 '다시 볼 날'이 온 항목을 뽑는 짧은 코드(Record venv 로 실행)
REC_SNIPPET = """
import sys, json; sys.path.insert(0, '%s')
from datetime import date, timedelta
from app import store, review
since = (date.today() - timedelta(days=3)).isoformat()
out = ['[최근 3일 상담]']
for r in store.list_entries(limit=40, since=since):
    f = r.get('fields') or {}
    if (f.get('title') or '').startswith('코딩 알아둘 점'):
        continue  # 코딩 학습 기록은 할 일 재료가 아니다
    out.append('- ' + (f.get('title') or '')[:80] + ' :: ' + (f.get('summary') or '')[:200].replace('\\n', ' '))
out.append('[다시 볼 날이 온 것]')
for it in [i for i in review.agenda()['items'] if i.get('due') and not i.get('done')][:10]:
    out.append('- ' + (it.get('title') or '')[:80])
print('\\n'.join(out))
""" % (HOME / "dev/Record")


def sh(cmd, timeout=90, **kw) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-200:])
    return r.stdout.strip()


def no_work(text: str) -> str:
    # 업무 캘린더 줄은 재료에서 뺀다(업무 자료는 제안 대상이 아니다)
    return "\n".join(l for l in text.splitlines() if "(업무)" not in l)


def materials(day: date) -> dict:
    m = {}
    jobs = {
        "오늘 브리핑(캘린더·6블록·Things 오늘)": lambda: no_work(sh([REC_PY, str(B / "daylink.py"), "brief", day.isoformat()])),
        "다음 주 일정": lambda: no_work("\n".join(json.loads(sh([REC_PY, str(B / "daylink.py"), "week", day.isoformat()]))["다음주일정"])),
        "Things Inbox(묵은 일수·제목)": lambda: "\n".join(sh(["/usr/bin/python3", str(B / "things_ctx.py"), "inbox"]).splitlines()[:40]),
        "6블록 장기표": lambda: lt_view.report(lt_view.load(day)),
        "Record": lambda: sh([REC_PY, "-c", REC_SNIPPET]),
        "카톡 저녁 분석(최근)": lambda: (DIGEST.read_text()[:4000]
                                  if DIGEST.exists() and (datetime.now().timestamp() - DIGEST.stat().st_mtime) < 2 * 86400 else ""),
    }
    for name, fn in jobs.items():
        try:
            m[name] = fn()
        except Exception as e:
            m[name] = f"(읽기 실패: {type(e).__name__} {str(e)[:80]})"
    return m


PROMPT = """너는 매킷의 일정 비서다. 아래 기록들을 보고 오늘·내일 할 '할 일'을 최대 3건만 고른다(2026-12-18 매킷: 많이 내지 말고 지금 할 것만).
칸·시각은 정하지 않는다(칸 배치는 6블록 승인함이 맡는다).
규칙
1. 이미 Things 나 6블록·캘린더에 잡혀 있는 일과 같은 것은 내지 않는다. '이미 제안한 것' 목록과 같거나 비슷한 것도 내지 않는다(거절한 것은 특히).
2. 우선: 장기표에서 이번 주 진척이 없는 항목의 다음 한 걸음, 다가오는 약속·일정의 준비 거리, Record 상담에서 결정했지만 손대지 않은 일, 카톡에서 내가 하기로 한 일, Inbox 에서 오래 묵었는데 지금 할 만한 것.
3. 할 일은 동사로 끝나는 한 줄(40자 안), 30분~2시간 안에 끝낼 크기로. 근로감독 업무·사건 관련 일은 내지 않는다.
4. check 는 이 일이 '확인만 하면 되는 일'(날짜·마감 확인, 알림 성격, 예: 책 반납일 확인)인지다. 실제로 몸을 움직여 해야 하는 일이면 "아님", 확인만 하면 되는 게 분명하면 "확실", 어느 쪽인지 헷갈리면 "애매".
5. 출력은 JSON 배열만. 설명 문장 없이. 형식: [{"title": "...", "reason": "근거 한두 문장(어느 기록의 무슨 내용인지)", "source": "장기표|캘린더|Things|Record|카톡", "when": "YYYY-MM-DD 또는 빈 문자열", "check": "아님|확실|애매"}]
"""


def _alert(msg: str):
    # 새벽에 조용히 바뀌지 않게 운영봇으로 알린다(실패해도 제안 만들기는 계속)
    try:
        sys.path.insert(0, str(HOME / "dev/_ops/tg"))
        import tg
        tg.send("ops", msg[:400])
    except Exception as e:      # 알림이 안 가도 로그에는 남긴다(Codex 검토 1)
        print(datetime.now().strftime("%m-%d %H:%M"), f"운영봇 알림 실패: {type(e).__name__} {str(e)[:120]}", flush=True)


def model_setting() -> str:
    """6블록 설정 '할 일 제안 모델'(suggest_model). 읽기 전용으로 열고, 이상한 값이면 기본값."""
    try:
        conn = sqlite3.connect(f"file:{BLOCKS_DB}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT value FROM app_settings WHERE key = 'suggest_model'").fetchone()
        finally:
            conn.close()
        v = str(row[0] if row and row[0] is not None else "").strip()
    except sqlite3.Error:
        v = ""
    return v if re.fullmatch(r"gemini-[a-z0-9.\-]{1,40}|claude-sonnet", v) else DEFAULT_MODEL


def ask_claude(prompt: str) -> str:
    return sh([CLAUDE, "-p", "--model", "sonnet", "--tools", "", "--strict-mcp-config",
               "--no-session-persistence", "--output-format", "text"], timeout=600, input=prompt)


def ask_model(prompt: str, model: str, dry: bool = False) -> tuple[str, str]:
    """(답, 실제로 쓴 모델·경로). Gemini 가 실패하거나 JSON 을 못 주면 claude -p(구독)로 한 번 대신한다."""
    if model.startswith("gemini-"):
        try:
            out = sh([AIHUB, "ask", "gemini", "--stdin", "--model", model], timeout=300, input=prompt)
            parse_items(out)      # 형식이 맞는지 여기서 확인(틀리면 Claude 로)
            return out, model
        except Exception as e:
            note = f"Gemini({model}) 실패 → Claude 로 대신 시도(그것도 실패하면 실패 알림이 따로 갑니다): {str(e)[:160]}"
            print(datetime.now().strftime("%m-%d %H:%M"), note, flush=True)
            if not dry:
                _alert(f"[6블록 할 일 제안] {note}")
            return ask_claude(prompt), "claude-sonnet(대신)"
    return ask_claude(prompt), "claude-sonnet"


def parse_items(out: str) -> list[dict]:
    # 설명 문장에 [ ] 가 섞여도 되도록, '[' 자리마다 JSON 배열로 읽어 보고 처음 성공한 것을 쓴다
    dec = json.JSONDecoder()
    for pos in [p for p, ch in enumerate(out) if ch == "["]:
        try:
            val, _ = dec.raw_decode(out[pos:])
        except ValueError:
            continue
        if isinstance(val, list) and val and all(isinstance(i, dict) for i in val):   # 설명 속 빈 [] 는 건너뜀
            return [i for i in val if isinstance(i.get("title"), str) and i["title"].strip()][:3]
    raise ValueError("제안 JSON 을 찾지 못함: " + out[:200])


def run(day: date, dry: bool = False, model: str = "") -> str:
    m = materials(day)
    hist = []
    if DB.exists():   # 이력만 읽으므로 읽기 전용으로 연다(--dry 는 DB 를 만들지도 고치지도 않는다)
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        hist = suggest_store.history(conn)
        conn.close()
    body = "\n\n".join(f"### {k}\n{v}" for k, v in m.items() if v)
    body += "\n\n### 이미 제안한 것(상태)\n" + "\n".join(f"- {h['title']} ({h['status']})" for h in hist)
    prompt = f"오늘: {day.isoformat()}({'월화수목금토일'[day.weekday()]})\n{PROMPT}\n{body}"
    out, used = ask_model(prompt, model or model_setting(), dry)
    items = parse_items(out)
    if dry:
        return json.dumps(items, ensure_ascii=False, indent=1) + f"\n(재료 {len(body)}자, 모델 {used}, 넣지 않음)"
    conn = suggest_store.connect(DB)
    n = suggest_store.add(conn, day.isoformat(), items)
    conn.close()
    return f"제안 {len(items)}건 중 새로 넣음 {n}건 · 모델 {used}"


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    day = date.fromisoformat(a[0]) if a else date.today()
    if "--materials" in sys.argv:
        for k, v in materials(day).items():
            print(f"### {k}\n{v}\n")
    else:
        try:
            mo = next((x.split("=", 1)[1] for x in sys.argv if x.startswith("--model=")), "")
            print(datetime.now().strftime("%m-%d %H:%M"), run(day, dry="--dry" in sys.argv, model=mo), flush=True)
        except Exception as e:   # 새벽에 조용히 실패하지 않게 운영봇으로 알린다(kakao-digest 와 같은 방식)
            print(datetime.now().strftime("%m-%d %H:%M"), "실패:", e, flush=True)
            if "--dry" not in sys.argv:
                _alert(f"[6블록 할 일 제안] 실패\n{str(e)[:300]}\n로그: ~/6block-data/suggest.log")
            sys.exit(1)
