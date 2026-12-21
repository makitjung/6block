# GTD 검토 탭: Things 후보와 6블록 제안을 카드로 보고, 한 건씩 Claude 와 상담해 단추로 처리하고, 처리 내역·주별 통계를 본다
import json
import os
import random
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import config, suggest_store
from app.common import templates
from app.db import get_conn, get_settings
from app.integrations import gtd, gtd_place
from app.integrations.gtd import GtdError

router = APIRouter()

# Things 쓰기는 한 줄로 세운다. 같은 단추를 두 번 눌러 두 번 옮기거나, 처리와 되돌리기가 엇갈리지 않게.
_WRITE_LOCK = threading.RLock()     # 대화 처리는 '그 사이 처리됐나' 확인과 실행을 한 잠금으로 묶는다(재진입)
# 상담은 할 일마다 하나씩만(같은 할 일에 답이 오기 전에 또 보내면 거절).
_CHAT_BUSY: set[str] = set()
_CHAT_LOCK = threading.Lock()

KIND_LABEL = {"complete": "완료", "next_action": "다음 행동", "add_next": "다음 행동 추가",
              "set_when": "날짜 지정", "someday": "Someday", "move": "이동", "trash": "삭제",
              "skip": "넘김", "accept": "제안 → Things", "reject": "제안 안 함", "suggest": "제안 처리",
              "place": "칸 배치"}
RULE_LABEL = {"inbox": "Inbox", "stalled": "다음 행동 없는 프로젝트", "stale": "오래 묵음", "suggest": "6블록 제안",
              "today": "Today", "project": "프로젝트", "recurring": "수시"}
# 회차에서 뺄 확인용 할 일(도서 반납 알림·'확인용' 태그): 판별은 연동 엔진과 같은 공용 함수
from app.integrations.check_only import is_check_only as _is_library, library_ids as _library_ids  # noqa: E402


def _err(msg: str, code: int = 400):
    return JSONResponse({"ok": False, "error": msg}, status_code=code)


async def _body(request: Request) -> dict:
    """JSON 본문. 비었거나 깨졌거나 객체가 아니면 빈 dict(잘못된 요청은 아래 검사에서 400 이 된다)."""
    try:
        d = await request.json()
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def _today() -> str:
    return gtd.now_kst().date().isoformat()


def _sconn():
    # 경로를 부를 때마다 계산한다(시험에서 config.DB_PATH 를 임시 폴더로 바꾸면 따라간다)
    return suggest_store.connect(config.DB_PATH.parent / "suggest.db")


def _sug_row(sid: int, conn=None):
    c = conn or _sconn()
    try:
        r = c.execute("SELECT * FROM suggestion WHERE id = ?", (sid,)).fetchone()
        return dict(r) if r else None
    finally:
        if conn is None:
            c.close()


def _sug_snap(r: dict) -> dict:
    """제안 한 건을 상세 칸이 쓰는 모양으로(kind=suggest)."""
    return {"kind": "suggest", "id": f"sg{r['id']}", "name": r["title"], "notes": r.get("reason") or "",
            "source": r.get("source") or "", "made_date": r["made_date"], "when_hint": r.get("when_hint") or "",
            "status": r["status"], "list": "", "project": "", "area": "", "tags": "",
            "check_only": r.get("check_only") or ""}


def _sug_cards() -> list[dict]:
    try:
        conn = _sconn()
    except Exception:
        return []
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM suggestion WHERE status = 'new' ORDER BY made_date DESC, id")]
    finally:
        conn.close()
    today = gtd.now_kst().date()
    out = []
    for r in rows:
        try:
            age = max(0, (today - date.fromisoformat(r["made_date"])).days)
        except ValueError:
            age = 0
        out.append({"id": f"sg{r['id']}", "title": r["title"], "where": r.get("source") or "제안",
                    "rule": "suggest", "rule_label": RULE_LABEL["suggest"], "age": age,
                    "notes": (r.get("reason") or "")[:80], "when_hint": r.get("when_hint") or "",
                    "check_only": r.get("check_only") or ""})
    return out


def _model() -> str:
    m = get_settings().get("gtd_model") or "sonnet"
    return m if m in gtd.MODELS else "sonnet"


def _age(x: dict) -> int:
    ts = x.get("cts") if x.get("rule") == "inbox" else x.get("mts")
    return max(0, int((time.time() - ts) // 86400)) if ts else 0


def _card(x: dict, **extra) -> dict:
    return {"id": x["id"], "title": x.get("title", ""), "where": x.get("where", ""),
            "rule": x.get("rule", ""), "rule_label": RULE_LABEL.get(x.get("rule"), ""),
            "age": _age(x), "notes": (x.get("notes") or "")[:80], "tags": x.get("tags") or "", **extra}


HAND_UP, HAND_ASK = 3, 7      # 넘긴 지 3일이면 회차 맨 위로, 7일이면 계속·미루기·접기를 묻는다(AIHub 넘어온 할 일 환기와 같음)


def _hand_age(since: str, ts: float = 0) -> int | None:
    """넘긴 날부터 오늘까지 날 수. 넘긴 날을 모르면 만든 시각(ts)으로, 그것도 없으면 None."""
    try:
        d = date.fromisoformat(since) if since else (
            datetime.fromtimestamp(ts, gtd.KST).date() if ts else None)
    except ValueError:
        d = None
    return max(0, (date.fromisoformat(_today()) - d).days) if d else None


def _handoff(x: dict) -> dict | None:
    """회차 카드의 '→일상 진행 중 · N일째' 자료. →태그가 없으면 None."""
    tg = gtd.handoff_tags(x.get("tags"))
    if not tg:
        return None
    age = _hand_age(x.get("since") or "", x.get("cts") or 0)
    return {"to": [t[1:] for t in tg], "age": age, "up": (age or 0) >= HAND_UP, "ask": (age or 0) >= HAND_ASK}


def _hand_summary(groups: dict) -> dict | None:
    """회차 맨 위 한 줄: 넘겨 둔 열린 할 일 전체(날짜를 미룬 것은 그날까지 빼는 장부 규칙과 같게). 못 읽었으면 None."""
    if "handoff" not in groups:
        return None
    today = _today()
    ages = [_hand_age(x.get("since") or "") for x in groups["handoff"] if not x.get("when") or x["when"] <= today]
    known = [a for a in ages if a is not None]
    return {"n": len(ages), "oldest": max(known) if known else None}


# 메뉴 배지: 오늘 '회차' 묶음 가운데 아직 처리 안 한 수. Things 는 느리므로(3~5초) 마지막으로 읽은 후보를 쓰고,
# 5분이 지났으면 뒤에서 새로 읽게만 한다(화면을 붙잡지 않는다). 처리 기록은 DB 라 바로 줄어든다.
# 화면마다 불리므로 여기서는 DB·Things 를 열지 않고 메모리 값만 센다. 값은 후보를 읽을 때(이 탭 또는 5분마다 뒤에서)
# 채우고, 처리·되돌리기 때 바로 고친다.
_badge = {"base": set(), "done": set(), "day": "", "at": 0.0, "busy": False}
_badge_lock = threading.Lock()
BADGE_TTL = 300


def _done_today(today: str) -> dict:
    with get_conn() as conn:
        return {r["things_id"]: r["action"] for r in conn.execute(
            "SELECT things_id, action FROM gtd_action WHERE day = ? AND undone_at IS NULL "
            "AND action <> 'place'", (today,))}


def _set_badge(groups: dict, done: dict, today: str):
    base = {x["id"] for x in _daily_cards(groups, {}, today) if x["state"] == "open"}
    with _badge_lock:
        _badge.update(base=base, done=set(done), day=today, at=time.time())


def _refresh_badge():
    try:
        today = _today()
        _set_badge(gtd.candidates()["groups"], _done_today(today), today)
    except Exception:
        _badge["at"] = time.time() - BADGE_TTL + 60     # 실패하면 1분 뒤에 다시(Codex 검토 4)
    finally:
        _badge["busy"] = False


def _badge_mark(tid: str, done: bool):
    with _badge_lock:
        (_badge["done"].add if done else _badge["done"].discard)(tid)


def _daily_cards(groups: dict, done: dict, today: str) -> list[dict]:
    """회차 = Things 오늘(Today) 목록. 도서 반납 할 일은 뺀다(2026-12-20 매킷: 정기 회차 뽑기 항목은 넣지 않음).
    오늘 처리한 것은 여기서 빼고, 화면이 done_list 로 맨 아래에 흐리게 다시 보인다."""
    lib = _library_ids()
    out, seen = [], set()
    for x in groups.get("today", []):
        if x["id"] in seen or x["id"] in done or _is_library(x, lib):
            continue
        seen.add(x["id"])
        out.append(_card(x, state="open", handoff=_handoff(x)))
    return out


def gtd_today_count() -> int:
    with _badge_lock:
        # 시험 중에는 뒤에서 Things 를 읽지 않는다(시험이 고른 가짜·진짜 연동과 엇갈리지 않게)
        if time.time() - _badge["at"] > BADGE_TTL and not _badge["busy"] and "PYTEST_CURRENT_TEST" not in os.environ:
            _badge["busy"] = True
            threading.Thread(target=_refresh_badge, daemon=True).start()
        if _badge["day"] != _today():
            return 0
        return len(_badge["base"] - _badge["done"])


templates.env.globals["gtd_today_count"] = gtd_today_count


@router.get("/gtd")
def gtd_view(request: Request):
    return templates.TemplateResponse(request, "gtd.html", {
        "active": "gtd", "model": _model(), "models": gtd.MODELS})


@router.get("/gtd/api/summary")
def gtd_summary():
    """알림용 가벼운 숫자: 오늘 회차 남은 수(메모리 값)와 새 제안 수. Things 를 읽지 않는다."""
    return {"ok": True, "today": gtd_today_count(), "suggest": len(_sug_cards())}


@router.post("/gtd/api/recurring")
async def gtd_recurring(request: Request):
    """'🔁 수시' 목록 편집: add(제목·메모) · edit(id·제목·메모) · trash(id). Things 에 쓰고 그 묶음만 바로 고친다."""
    body = await _body(request)
    op = body.get("op")
    title = " ".join(str(body.get("title") or "").split())[:200]
    notes = str(body.get("notes") or "").strip()[:2000]
    tid = str(body.get("id") or "")
    chk = body.get("check_only") is True
    if op not in ("add", "edit", "trash"):
        return _err("op 는 add·edit·trash 가운데 하나입니다.")
    if op in ("add", "edit") and (not title or title.startswith("-")):
        return _err("제목을 적어 주세요('-' 로 시작할 수 없습니다).")
    if op != "add" and not gtd.valid_id(tid):
        return _err("잘못된 할 일 id")
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_recurring_sync, op, tid, title, notes, chk)


def _recurring_sync(op: str, tid: str, title: str, notes: str, chk: bool = False):
    short = re.sub(r"\s+", " ", notes)[:80]
    with _WRITE_LOCK:
        try:
            if op == "add":
                args = (["add", title, "--to", gtd.RECURRING_PROJECT] + (["--notes", notes] if notes else [])
                        + (["--tags", gtd.CHECK_TAG] if chk else []))
                new = gtd.things_cmd(*args)
                now = int(time.time())
                item = {"rule": "recurring", "id": new.get("id", ""), "title": title, "where": gtd.RECURRING_PROJECT,
                        "notes": short, "cts": now, "mts": now}
                gtd.patch_recurring(lambda L: L.append(item))
                return {"ok": True, "item": _card(item)}
            snap = gtd.snapshot(tid)
            if not snap or snap.get("project") != gtd.RECURRING_PROJECT or snap.get("list") == "Trash":
                return _err(f"'{gtd.RECURRING_PROJECT}' 의 할 일이 아닙니다(이미 지웠을 수 있습니다).", 409)
            if op == "trash":
                gtd.things_cmd("trash", tid)
                gtd.patch_recurring(lambda L: L.__setitem__(slice(None), [x for x in L if x["id"] != tid]))
                return {"ok": True}
            if title != snap["name"]:
                gtd.things_cmd("rename", tid, title)
            if notes != (snap.get("notes") or "").strip():
                gtd.things_cmd("set-notes", tid, notes)

            def upd(L):
                for x in L:
                    if x["id"] == tid:
                        x.update(title=title, notes=short)
            gtd.patch_recurring(upd)
            return {"ok": True, "item": _card({"rule": "recurring", "id": tid, "title": title,
                                                "where": gtd.RECURRING_PROJECT, "notes": short})}
        except GtdError as ex:
            return _err(str(ex), 502)


@router.get("/gtd/api/candidates")
def gtd_candidates(force: int = 0):
    try:
        data = gtd.candidates(force=bool(force))
    except GtdError as ex:
        return _err(str(ex), 503)
    today = _today()
    groups = data["groups"]
    with get_conn() as conn:
        done = {r["things_id"]: r["action"] for r in conn.execute(
            "SELECT things_id, action FROM gtd_action WHERE day = ? AND undone_at IS NULL "
            "AND action <> 'place'", (today,))}
        conn.execute(
            "INSERT INTO gtd_inbox_snap (day, inbox, stalled, stale) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(day) DO UPDATE SET inbox = excluded.inbox, stalled = excluded.stalled, "
            "stale = excluded.stale",
            (today, len(groups["inbox"]), len(groups["stalled"]), len(groups["stale"])))
    _set_badge(groups, done, today)     # 메뉴 배지도 방금 읽은 것으로
    daily = _daily_cards(groups, done, today)
    pick = lambda g: [_card(x) for x in groups.get(g, []) if x["id"] not in done]
    projects = [_card(x, open_n=x.get("open_n", 0), open_todos=x.get("open_todos", []))
                for x in groups.get("projects", [])]
    recurring = [_card(x) for x in groups.get("recurring", [])]     # Things 순서 그대로
    picks = _inbox_picks(groups.get("inbox", []), today)
    inbox = [dict(c, pick=True) if c["id"] in picks else c for c in pick("inbox")]
    sug = _sug_cards() + [c for c in inbox if c.get("pick")]
    counts = {"inbox": len(groups.get("inbox", [])), "projects": len(projects),
              "recurring": len(recurring), "suggest": len(sug)}
    with get_conn() as conn:
        done_list = [_action_row(r) for r in conn.execute(
            "SELECT * FROM gtd_action WHERE day = ? AND undone_at IS NULL ORDER BY id", (today,))]
    lists = _apply_order({"daily": daily, "suggest": sug, "inbox": inbox, "projects": projects,
                          "recurring": recurring})
    # 넘긴 지 3일 지난 것은 끌어 정한 순서보다 앞에, 오래된 것부터(묵은 넘긴 일이 아래에 묻히지 않게)
    up = sorted([x for x in lists["daily"] if (x.get("handoff") or {}).get("up")], key=lambda x: -(x["handoff"]["age"] or 0))
    lists["daily"] = up + [x for x in lists["daily"] if x not in up]
    return {"ok": True, "source": data["source"], "at": data["at"], "age": data.get("age", 0),
            **lists, "done_list": done_list, "counts": counts, "done_today": len(done),
            "handoff": _hand_summary(groups)}


ORDER_GROUPS = ("daily", "suggest", "inbox", "projects", "recurring")


def _apply_order(lists: dict) -> dict:
    """끌어서 정한 순서(gtd_order)대로. 순서가 없는 새 항목은 원래 순서 그대로 맨 아래.
    지금 목록에 없는 id 는 순서에서 지운다(사라진 할 일 정리). 처리한 항목도 목록에서 빠지므로 함께 지워진다."""
    with get_conn() as conn:
        rows = conn.execute("SELECT grp, item_id, pos FROM gtd_order").fetchall()
        pos: dict = {}
        for r in rows:
            pos.setdefault(r["grp"], {})[r["item_id"]] = r["pos"]
        gone = [(g, i) for g, m in pos.items() if g in lists
                for i in m if i not in {x["id"] for x in lists[g]}]
        if gone:
            conn.executemany("DELETE FROM gtd_order WHERE grp = ? AND item_id = ?", gone)
    out = {}
    for g, items in lists.items():
        m = pos.get(g) or {}
        big = 1 << 30          # 순서 없는 새 항목은 저장된 것 모두의 뒤(지운 자리로 pos 에 빈틈이 있어도, Codex 검토 1)
        out[g] = [x for _, x in sorted(enumerate(items), key=lambda t: (m.get(t[1]["id"], big), t[0]))]
    return out


@router.post("/gtd/api/order")
async def gtd_order(request: Request):
    """한 묶음의 순서를 통째로 바꾼다(화면에서 끌어 놓은 뒤 그 묶음의 남은 항목 id 를 차례대로)."""
    body = await _body(request)
    grp, ids = body.get("grp"), body.get("ids")
    if grp not in ORDER_GROUPS or not isinstance(ids, list) or len(ids) > 600 \
            or not all(isinstance(i, str) and (gtd.valid_id(i) or gtd.sug_id(i) is not None) for i in ids):
        return _err("순서 자료가 올바르지 않습니다.")
    ids = list(dict.fromkeys(ids))
    with get_conn() as conn:
        conn.execute("DELETE FROM gtd_order WHERE grp = ?", (grp,))
        conn.executemany("INSERT INTO gtd_order (grp, item_id, pos) VALUES (?, ?, ?)",
                         [(grp, i, n) for n, i in enumerate(ids)])
    return {"ok": True, "n": len(ids)}


PICK_N, PICK_GAP_DAYS = 2, 7


def _inbox_picks(inbox: list[dict], today: str) -> set:
    """제안 묶음의 'Inbox에서 오늘의 2건'. 그날 처음 볼 때 Inbox(확인용 제외, 최근 7일 안에 뽑힌 것 제외)에서
    무작위로 뽑아 저장하고, 그날은 같은 것을 준다(2026-12-20 매킷)."""
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")    # 동시에 두 요청이 와도 한쪽만 뽑게(읽기·넣기를 한 쓰기 잠금 안에서, Codex 검토 1)
        got = {r[0] for r in conn.execute("SELECT things_id FROM gtd_inbox_pick WHERE day = ?", (today,))}
        if got:
            return got
        since = (date.fromisoformat(today) - timedelta(days=PICK_GAP_DAYS)).isoformat()
        recent = {r[0] for r in conn.execute(
            "SELECT things_id FROM gtd_inbox_pick WHERE day >= ? AND day < ?", (since, today))}
        lib = _library_ids()
        pool = [x["id"] for x in inbox if x["id"] not in recent and not _is_library(x, lib)]
        chosen = random.sample(pool, min(PICK_N, len(pool)))
        conn.executemany("INSERT OR IGNORE INTO gtd_inbox_pick (day, things_id) VALUES (?, ?)",
                         [(today, t) for t in chosen])
    return set(chosen)


def _chat_rows(conn, tid: str) -> list[dict]:
    rows = []
    for r in conn.execute("SELECT ts, role, text, recs FROM gtd_chat WHERE things_id = ? ORDER BY id",
                          (tid,)):
        rows.append({"ts": r["ts"], "role": r["role"], "text": r["text"],
                     "recs": json.loads(r["recs"]) if r["recs"] else []})
    return rows


GRP_RE = re.compile(r"^((daily|suggest|inbox|projects|recurring)|projects/[A-Za-z0-9]{10,40})$")
_RULE_GRP = {"suggest": "suggest", "recurring": "recurring", "project": "projects", "today": "daily",
             "inbox": "inbox", "stalled": "projects", "stale": "inbox"}


def _grp_of(r) -> str:
    """처리한 묶음. 예전 기록(grp 없음)은 규칙으로 짐작한다."""
    g = r["grp"] if "grp" in r.keys() else None
    return g or _RULE_GRP.get(r["rule"] or "", "inbox")


def _action_row(r) -> dict:
    return {"id": r["id"], "ts": r["ts"], "day": r["day"], "things_id": r["things_id"],
            "title": r["title"], "action": r["action"], "kind": KIND_LABEL.get(r["action"], r["action"]),
            "detail": r["detail"] or "", "summary": r["summary"] or "", "undone": bool(r["undone_at"]),
            "source": r["source"] if "source" in r.keys() else "tab", "grp": _grp_of(r),
            "undoable": not r["undone_at"] and r["day"] == _today(),
            # 제안을 넣어 새로 생긴 할 일 id(넣은 직후 '칸에 넣기'로 바로 칸 지정)
            "new_id": (json.loads(r["undo_json"] or "{}").get("new_id") or "") if r["action"] == "accept" else ""}


@router.get("/gtd/api/item/{tid}")
def gtd_item(tid: str):
    sid = gtd.sug_id(tid)
    if sid is None and not gtd.valid_id(tid):
        return _err("잘못된 할 일 id")
    if sid is not None:
        r = _sug_row(sid)
        if not r:
            return _err("제안을 찾지 못했습니다.", 404)
        snap = _sug_snap(r)
    else:
        try:
            snap = gtd.snapshot(tid)
        except GtdError as ex:
            return _err(str(ex), 503)
    with get_conn() as conn:
        chat = _chat_rows(conn, tid)
        acts = [_action_row(r) for r in conn.execute(
            "SELECT * FROM gtd_action WHERE things_id = ? ORDER BY id DESC LIMIT 10", (tid,))]
    return {"ok": True, "item": snap, "chat": chat, "actions": acts, "places": gtd.projects_and_areas()}


def _today_slots(conn) -> str:
    """상담 맥락용 오늘 6블록 요약(블록 이름·계획과 30분 칸 할 일). 읽기만 한다."""
    today = _today()
    lines = []
    for b in conn.execute("SELECT id, block_label, name, start_time, end_time, plan_text FROM blocks "
                          "WHERE date = ? AND is_core = 1 ORDER BY block_order", (today,)):
        slots = [f"{s['start_time']} {s['do_text']}{' (끝)' if s['done'] else ''}"
                 for s in conn.execute("SELECT start_time, do_text, done FROM slots WHERE block_id = ? "
                                       "AND COALESCE(do_text, '') <> '' ORDER BY slot_index", (b["id"],))]
        head = f"{b['block_label']} {b['start_time']}-{b['end_time']} {b['name'] or ''} {b['plan_text'] or ''}".strip()
        lines.append(head + (" / " + ", ".join(slots) if slots else " / 빈 칸"))
    return "\n".join(lines) or "(오늘 6블록 기록 없음)"


def _prompt(snap: dict, rule: str, age: int, history: list[dict], conn) -> str:
    pa = gtd.projects_and_areas()
    now = gtd.now_kst()
    if snap.get("kind") == "suggest":
        item = {"title": snap["name"], "reason": snap["notes"][:1200], "source": snap["source"],
                "made_date": snap["made_date"], "when_hint": snap["when_hint"]}
        head = ["제안(JSON 자료): " + json.dumps(item, ensure_ascii=False)]
    else:
        item = {k: snap.get(k) for k in ("kind", "name", "project", "area", "list", "tags", "activation", "due")}
        item["notes"] = (snap.get("notes") or "")[:1200]
        if snap.get("open_todos") is not None:
            item["open_todos"] = snap["open_todos"]
        hand = gtd.handoff_tags(snap.get("tags"))
        if hand:
            item["넘긴_곳"] = [t[1:] for t in hand]     # 다른 프로젝트가 맡아 진행 중: 계속·미루기·접기 중에서 권한다
        head = [f"후보 규칙: {RULE_LABEL.get(rule, rule or '직접 고름')} · {age}일째",
                "할 일(JSON 자료): " + json.dumps(item, ensure_ascii=False)]
    parts = [
        f"지금: {now.strftime('%Y-%m-%d %H:%M')} ({'월화수목금토일'[now.weekday()]}요일)",
        *head,
        "옮길 수 있는 프로젝트: " + ", ".join(pa.get("projects", [])[:80]),
        "영역: " + ", ".join(pa.get("areas", [])),
        "날짜표: " + ", ".join(f"{d.isoformat()}({'월화수목금토일'[d.weekday()]})" for d in
                              (now.date() + timedelta(days=i) for i in range(15))),
        "오늘 6블록:\n" + _today_slots(conn),
    ]
    acts = [f"{r['ts'][:16]} {KIND_LABEL.get(r['action'], r['action'])} · {r['detail'] or ''}"
            + (" (되돌림)" if r["undone_at"] else "") for r in conn.execute(
                "SELECT * FROM gtd_action WHERE things_id = ? OR grp = ? ORDER BY id DESC LIMIT 5",
                (snap.get("id") or "", f"projects/{snap.get('id')}"))]
    if acts:
        parts.append("실제로 처리한 기록(최근부터): " + " / ".join(acts))
    if history:
        parts.append("지금까지 대화:\n" + "\n".join(
            f"{'매킷' if h['role'] == 'user' else '너'}: {h['text']}" for h in history[-12:]))
        last = next((h["recs"] for h in reversed(history) if h["role"] == "assistant"), None)
        if isinstance(last, dict) and (last.get("recs") or last.get("confirm")):
            parts.append("직전 추천(JSON 자료): " + json.dumps(last.get("recs") or [last["confirm"]], ensure_ascii=False))
    else:
        parts.append("처음 상담이다. " + ("이 제안을 Things 에 넣을지, 넣는다면 어디에 넣을지 추천해 달라."
                                          if snap.get("kind") == "suggest" else "이 할 일을 어떻게 처리할지 추천해 달라."))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# 대화만으로 처리(2026-12-21): 짧은 승인어는 서버 규칙으로, 나머지 지시는 상담 답의 execute 로 읽어 단추와 같은 함수로 실행한다.
# 실제로 했는지는 서버만 안다. '처리했습니다'는 실행이 성공했을 때 서버가 붙이고, 아니면 '이렇게 처리할까요?'로 끝낸다.
# ---------------------------------------------------------------------------
ASK = "이렇게 처리할까요?"
_YES_RE = re.compile(r"(네+|넵|넹|예|응+|ㅇㅇ|그래요?|좋아요?|맞아요?)+")
_NO_RE = re.compile(r"(아니요?|아뇨|아니야|ㄴㄴ|노|취소(해줘|할게요?)?|그만|됐어요?|하지마(세요)?|안할래요?|안해요?)+")
_DO = r"(해|해줘요?|해주세요|하자|하죠|할게요?|진행해|진행해줘요?|진행해주세요|처리해|처리해줘요?|처리해주세요|부탁해요?)"
# '그대로'만으로는 '그냥 두라'는 뜻일 수 있어 '해줘' 같은 말이 붙어야 승인이다
_OK_RE = re.compile(r"(네|넵|예|응|그래|좋아요?)?(ㅇㅋ|오케이|오키|오케|ok|okay|(그렇게|그대로|이대로)" + _DO +
                    r"|(네|니|너의|클로드)?(제안|추천)(한|해준)?(대로|으로)" + _DO + r"?)+")
# 확인 질문에는 '네' 말고 같은 처리를 다시 시키는 말도 승인이다. 그 밖의 말은 Claude 판단으로도 실행하지 않고 다시 묻는다
_AGAIN_RE = {"trash": re.compile(r"(네|넵|예|응|어)?(휴지통(으로)?)?(보내|버려|지워|삭제해)(줘요?|주세요)?"),
             "complete": re.compile(r"(네|넵|예|응|어)?(완료|완료해|완료처리해|끝내)(줘요?|주세요)?")}
_CLAIM_RE = re.compile(r"(했|됐|었|았|겼|꿨|뤘|웠|렸|냈|혔|뒀|놨|렀|뺐)(습니다|어요|네요|고요)|(두|놓|하|처리하|옮기|넣|미루|바꾸|보내|버리|정하|잡)겠습니다"
                       r"|둘게요|놓을게요|드리겠습니다|드릴게요|드렸습니다|할게요|미룰게요|옮길게요|넣을게요|보낼게요")
_RETRY_SEC = 600        # 답을 못 받은 말을 빈칸 보내기로 다시 물을 때, 이 시간 안의 말만 지시로 본다


def _norm(text: str) -> str:
    return re.sub(r"[\s.!~,^]+", "", text).lower()


def _honest(body: str, recs: list) -> str:
    """실행하지 않은 답의 끝을 맞춘다. 한 것처럼 쓴 문장은 빼고 아직 안 했다고 밝힌다."""
    if not body:
        return ASK if recs else "어떻게 처리할지 조금 더 말씀해 주세요."
    if _CLAIM_RE.search(body):
        kept = " ".join(x for x in re.split(r"(?<=[.!?])\s+", body) if not _CLAIM_RE.search(x)).strip()
        return (kept + "\n\n" if kept else "") + "아직 Things 에 처리하지는 않았습니다. " + (
            ASK if recs else "어떻게 처리할지 말씀해 주세요.")
    return body + "\n\n" + ASK if recs and not body.rstrip().endswith("?") else body


def _last_action_id(conn, tid: str, since: str = "") -> int:
    """이 할 일(프로젝트면 그 안의 할 일까지)의 마지막 처리 id. since 를 주면 그 시각부터 되돌리지 않은 것만."""
    r = conn.execute("SELECT MAX(id) FROM gtd_action WHERE (things_id = ? OR grp = ?)" +
                     (" AND undone_at IS NULL AND ts >= ?" if since else ""),
                     (tid, f"projects/{tid}", *([since] if since else []))).fetchone()
    return r[0] or 0


def _needs_confirm(rec: dict, snap: dict) -> str:
    """대화 승인이어도 한 번 더 물을 처리면 그 문구(휴지통, 프로젝트 완료)."""
    if rec["action"] not in ("trash", "complete"):
        return ""
    project = snap.get("kind") == "project"
    name = snap["name"]
    if rec.get("target"):
        project = False
        name = next((t.get("name") for t in snap.get("open_todos") or [] if t.get("id") == rec["target"]), "남은 할 일")
    n = len(snap.get("open_todos") or []) if project else 0
    if rec["action"] == "trash":
        return f"'{name}' " + (f"프로젝트를 남은 할 일 {n}건과 함께 " if n else "") + "휴지통으로 보낼까요?"
    if project:
        return f"'{name}' 프로젝트를 완료할까요?" + (f" 남은 할 일 {n}건도 함께 완료됩니다." if n else "")
    return ""


def _chat_place(tid: str, rec: dict, grp: str, summary: str):
    """말로 시킨 칸 배치. 첫 후보에 넣되, 말한 날에 자리가 없으면 넣지 않고 다른 날을 물어본다."""
    keys = rec.get("slots")
    if not keys:
        info = _place_info(tid)
        if not info:
            return _err("칸에 넣을 수 있는 할 일이 아닙니다(프로젝트·삭제된 할 일).", 409)
        if _is_library({"id": tid, "title": info[0], "tags": info[1]}, _library_ids()):
            return _err("확인용 할 일은 칸에 넣지 않습니다.", 409)
        opts = gtd_place.options(*info, rec.get("date") or "", block=rec.get("block") or "")["options"]
        if not opts:
            return _err("7일 안에 넣을 수 있는 빈 칸이 없습니다.", 409)
        keys = [p["slot"] for p in opts[0]]
        if rec.get("date") and not keys[0].startswith(rec["date"]):
            return {"ask": f"{rec['date']} 에는 넣을 빈 칸이 없습니다. {gtd_place.label(opts[0])} 에 넣을까요?",
                    "rec": {**rec, "slots": keys}}
    return _place_sync(tid, keys, "chat-tab", grp, summary)


def _chat_exec(*args) -> dict:
    with _WRITE_LOCK:
        return _chat_exec_locked(*args)


def _chat_exec_locked(tid: str, rec: dict, rule: str, grp: str, summary: str, seen: int) -> dict:
    """대화로 시킨 처리를 단추와 같은 함수로 실행한다. {"action", "warn"} · {"ask", "rec"} · {"error"}"""
    rec = {k: v for k, v in rec.items() if k != "summary"}
    if (rec.get("date") or "9") < _today():
        return {"error": f"추천한 날짜({rec['date']})가 이미 지났습니다. 새 날짜를 말씀해 주세요."}
    with get_conn() as conn:
        if _last_action_id(conn, tid) != seen:
            return {"error": "답을 기다리는 사이 다른 곳에서 이 할 일을 처리했습니다."}
    try:
        sid = gtd.sug_id(tid)
        if sid is not None:
            d = _act_suggest(sid, rec, summary, "chat-tab")
        elif rec["action"] == "place":
            d = _chat_place(tid, rec, grp, summary)
        else:
            parent, one = "", tid
            if rec.get("target"):
                parent, one = tid, rec.pop("target")
            if parent or (rec["action"] == "add_next" and grp == "projects"):
                grp = f"projects/{tid}"
            d = _act_sync(one, rec, rule, summary, parent, "chat-tab", grp)
    except Exception as ex:
        return {"error": str(ex) if isinstance(ex, GtdError) else f"처리 중 오류({type(ex).__name__})"}
    if isinstance(d, JSONResponse):
        return {"error": json.loads(d.body)["error"]}
    return d


def _by_rule(said: str, prev: dict | None, summary: str, conn, tid: str) -> dict | None:
    """Claude 를 부르지 않고 정해지는 말: 확인 질문의 네·아니요, 직전 추천에 대한 짧은 승인어."""
    if not said or not prev or not isinstance(prev["recs"], dict):
        return None
    t, meta = _norm(said), prev["recs"]
    if _last_action_id(conn, tid, prev["ts"]):
        return None     # 그 뒤로 이미 처리했으면 옛 추천·질문을 짧은 말로 다시 실행하지 않는다
    yes = bool(_YES_RE.fullmatch(t) or _OK_RE.fullmatch(t))
    if meta.get("confirm"):
        again = _AGAIN_RE.get(meta["confirm"]["action"])
        if yes or (again and again.fullmatch(t)):
            return {"rec": meta["confirm"], "summary": summary or meta.get("summary") or "", "confirmed": True}
        return {"no": True} if _NO_RE.fullmatch(t) else None
    # '네' 한마디는 서버가 붙인 '이렇게 처리할까요?' 뒤에서만 승인이다(다른 질문의 답일 수 있다)
    if meta.get("recs") and (_OK_RE.fullmatch(t) or (yes and prev["text"].endswith(ASK))):
        return {"rec": meta["recs"][0], "summary": summary or meta.get("summary") or ""}
    return None


@router.post("/gtd/api/chat")
async def gtd_chat(request: Request):
    body = await _body(request)
    tid = str(body.get("id") or "")
    text = str(body.get("text") or "").strip()[:2000]
    if gtd.sug_id(tid) is None and not gtd.valid_id(tid):
        return _err("잘못된 할 일 id")
    from starlette.concurrency import run_in_threadpool
    try:
        age = max(0, min(int(body.get("age") or 0), 100000))
    except (TypeError, ValueError):
        age = 0
    grp = str(body.get("grp") or "")
    return await run_in_threadpool(_chat_sync, tid, text, str(body.get("rule") or "")[:20], age,
                                   grp if GRP_RE.match(grp) else "", " ".join(str(body.get("summary") or "").split())[:300])


def _chat_sync(tid: str, text: str, rule: str, age: int, grp: str = "", summary: str = ""):
    with _CHAT_LOCK:
        if tid in _CHAT_BUSY:
            return _err("이 할 일은 아직 답을 기다리는 중입니다.", 409)
        _CHAT_BUSY.add(tid)
    try:
        sid = gtd.sug_id(tid)
        if sid is not None:
            r = _sug_row(sid)
            if not r:
                return _err("제안을 찾지 못했습니다.", 404)
            snap = _sug_snap(r)
        else:
            try:
                snap = gtd.snapshot(tid)
            except GtdError as ex:
                return _err(str(ex), 503)
        if not snap:
            return _err("Things 에서 이 할 일을 찾지 못했습니다(이미 처리했을 수 있습니다).", 404)
        ts = gtd.now_kst().isoformat(timespec="seconds")
        with get_conn() as conn:
            if text:
                conn.execute("INSERT INTO gtd_chat (things_id, ts, role, text) VALUES (?, ?, 'user', ?)",
                             (tid, ts, text))
            history = _chat_rows(conn, tid)
            said = history[-1]["text"] if history and history[-1]["role"] == "user" and (
                gtd.now_kst() - datetime.fromisoformat(history[-1]["ts"])).total_seconds() < _RETRY_SEC else ""
            prev = history[-2] if said and len(history) > 1 and history[-2]["role"] == "assistant" else None
            seen = _last_action_id(conn, tid)
            todo = _by_rule(said, prev, summary, conn, tid)
            prompt = "" if todo else _prompt(snap, rule, age, history, conn)
        reply, recs, summ = "", [], ""
        if not todo:
            try:
                raw = (gtd.claude(prompt, _model(), system=gtd.SYSTEM_SUGGEST) if sid is not None
                       else gtd.claude(prompt, _model()))
            except GtdError as ex:
                return _err(str(ex), 502)
            reply, recs, summ = gtd.split_reply(raw, sug=sid is not None)
            ex = gtd.split_execute(raw, sug=sid is not None) if said and "?" not in said else None
            if ex:
                todo = {"rec": ex, "summary": ex["summary"]}
        meta, out = {"recs": recs, "summary": summ}, {}
        if not todo:
            reply = _honest(reply, recs)
        elif todo.get("no"):
            reply = "그대로 두었습니다. 다르게 처리하려면 말씀해 주세요."
        else:
            q = "" if todo.get("confirmed") else _needs_confirm(todo["rec"], snap)
            out = ({"ask": q, "rec": todo["rec"]} if q
                   else _chat_exec(tid, todo["rec"], rule, grp, todo["summary"], seen))
            # 처리한 것처럼 쓴 본문은 버린다. 결과는 아래에서 서버가 실제 실행 결과로만 적는다
            keep = reply + "\n\n" if reply and not _CLAIM_RE.search(reply) and not reply.rstrip().endswith(ASK) else ""
            if out.get("ask"):
                reply = keep + out["ask"]
                meta = {"recs": [], "summary": todo["summary"], "confirm": out["rec"]}
            elif out.get("error"):
                reply = keep + f"처리하지 못했습니다. {out['error']}"
            else:
                a = out["action"]
                reply = keep + f"처리했습니다: {a['kind']} · {a['detail']}" + (f"\n{out['warn']}" if out.get("warn") else "")
                meta = {"recs": [], "summary": "", "done": a["id"]}
        ts2 = gtd.now_kst().isoformat(timespec="seconds")
        with get_conn() as conn:
            conn.execute("INSERT INTO gtd_chat (things_id, ts, role, text, recs) VALUES (?, ?, 'assistant', ?, ?)",
                         (tid, ts2, reply, json.dumps(meta, ensure_ascii=False)))
            chat = _chat_rows(conn, tid)
        return {"ok": True, "chat": chat, "model": _model(), "action": out.get("action")}
    finally:
        with _CHAT_LOCK:
            _CHAT_BUSY.discard(tid)


def _old_when(snap: dict) -> str:
    """처리 전 '언제 할지' 날짜(KST YYYY-MM-DD). 오늘 이후로 잡혀 있던 것만(지난 날짜는 위치로 복원된다)."""
    a = snap.get("activation")
    if not a:
        return ""
    try:
        d = datetime.fromisoformat(a.replace("Z", "+00:00")).astimezone(gtd.KST).date()
    except ValueError:
        return ""
    return d.isoformat() if d > gtd.now_kst().date() else ""


def _check_place(to: str):
    """같은 이름의 프로젝트·영역이 둘 이상이면 이름만으로는 어디로 갈지 몰라 멈춘다(Codex 검토 6)."""
    kind, _, name = (to or "").partition(":")
    if kind not in ("project", "area"):
        return
    pa = gtd.projects_and_areas()
    names = pa.get("projects" if kind == "project" else "areas", [])
    if names.count(name) > 1:
        raise GtdError(f"'{name}' 이름이 Things 에 둘 이상 있어 옮기지 않았습니다. 이름을 하나로 바꿔 주세요.")


def _apply(rec: dict, tid: str, snap: dict) -> tuple[str, dict]:
    """처리 하나를 Things 에 반영하고 (사람이 읽는 내용, 되돌리기 정보) 를 준다.

    되돌리기 정보에는 처리 전 제목·위치·날짜와, 처리 뒤 있어야 할 제목(new_title)을 남긴다.
    """
    a = rec["action"]
    undo = {"old_title": snap["name"], "old_loc": gtd.location_of(snap), "old_when": _old_when(snap),
            "new_title": snap["name"]}
    if a in ("next_action", "move"):
        _check_place(rec.get("to", ""))
    if a == "complete":
        if snap.get("kind") == "project":
            # Things 는 프로젝트를 완료하면 남은 할 일도 함께 완료한다. 되돌릴 때 같이 다시 열려고 적어 둔다
            undo["reopen_ids"] = [t["id"] for t in snap.get("open_todos") or [] if gtd.valid_id(t.get("id", ""))]
        gtd.things_cmd("complete", tid)
        n = len(undo.get("reopen_ids", []))
        return ("완료 처리" + (f"(남은 할 일 {n}건도 완료)" if n else "")), undo
    if a == "next_action":
        gtd.things_cmd("rename", tid, rec["title"])
        try:
            if rec.get("to"):
                gtd.things_cmd("move", tid, rec["to"])
        except GtdError as ex:
            try:
                gtd.things_cmd("rename", tid, snap["name"])   # 옮기기에 실패하면 제목도 원래대로
            except GtdError:
                raise GtdError(f"{ex} 제목은 '{rec['title']}' 로 바뀐 채 남았습니다. Things 에서 확인해 주세요.") from None
            raise
        undo["new_title"] = rec["title"]
        undo["new_loc"] = rec.get("to") or undo["old_loc"]
        return f"→ '{rec['title']}' · {rec.get('to', '')}", undo
    if a == "add_next":
        if snap.get("kind") != "project":
            raise GtdError("다음 행동 추가는 프로젝트에만 할 수 있습니다.")
        d = gtd.things_cmd("add", rec["title"], "--to", snap["name"],
                           *(["--when", rec["date"]] if rec.get("date") else []),
                           *(["--tags", gtd.CHECK_TAG] if rec.get("check_only") else []))
        undo["new_id"] = d.get("id") or ""
        undo["add_title"] = rec["title"]
        return f"프로젝트에 '{rec['title']}' 추가" + (f" · {rec['date']}" if rec.get("date") else ""), undo
    if a == "set_when":
        gtd.things_cmd("set-when", tid, rec["date"])
        return f"{rec['date']} 에 할 일로", undo
    if a == "someday":
        gtd.things_cmd("move", tid, "list:Someday")
        undo["new_loc"] = "list:Someday"
        return "Someday 로", undo
    if a == "move":
        gtd.things_cmd("move", tid, rec["to"])
        undo["new_loc"] = rec["to"]
        return f"{rec['to']} 로 옮김", undo
    if a == "trash":
        gtd.things_cmd("trash", tid)
        return "Things 휴지통으로", undo
    return "이번엔 넘어감", undo     # skip: Things 는 그대로(정기 회차면 오후로 이월된다)


def _note_line(summary: str) -> str:
    return f"[{_today()} 처리] {summary}"


def _add_note(tid: str, snap: dict, summary: str, undo: dict) -> str:
    """상담 요약을 Things 메모 끝에 한 줄 덧붙인다(기존 메모 보존). 실패해도 처리는 그대로 두고 알림 글만 준다."""
    old = snap.get("notes") or ""
    new = old + ("" if not old or old.endswith("\n") else "\n") + _note_line(summary)
    try:
        gtd.things_cmd("set-notes", tid, new)
    except GtdError as ex:
        return f"처리는 했지만 Things 메모에 요약을 남기지 못했습니다: {ex}"
    undo["old_notes"], undo["new_notes"] = old, new
    return ""


def _restore_note(tid: str, undo: dict) -> str:
    """덧붙인 요약 줄을 걷어 낸다. 처리 뒤 메모를 손댔으면 덮어쓰지 않고 그 사실을 글로 준다."""
    if "old_notes" not in undo:
        return ""
    cur = gtd.snapshot(tid)
    # Things 가 메모 끝 공백을 다듬을 수 있어 끝 공백만 무시하고 비교한다
    if cur and (cur.get("notes") or "").rstrip() == undo["new_notes"].rstrip():
        gtd.things_cmd("set-notes", tid, undo["old_notes"])
        return ""
    return "처리 뒤 메모가 바뀌어 요약 줄은 그대로 두었습니다."


def _revert(a: str, tid: str, undo: dict) -> str:
    """처리를 되돌린다. 위치를 먼저 돌리고 날짜·제목·메모를 맞춘다. 중간에 실패하면 한 일을 밝혀 알린다."""
    _revert_main(a, tid, undo)
    try:
        return _restore_note(tid, undo)
    except GtdError as ex:
        raise GtdError(f"처리는 되돌렸지만 메모의 요약 줄은 남았습니다: {ex}") from None


def _revert_main(a: str, tid: str, undo: dict):
    done = []
    try:
        if a == "complete":
            gtd.reopen(tid, undo.get("reopen_ids") or [])
            return
        if a == "add_next":
            if not undo.get("new_id"):
                raise GtdError("새로 만든 할 일의 id 를 몰라 지우지 못했습니다. Things 에서 직접 지워 주세요.")
            cur = gtd.snapshot(undo["new_id"])
            if cur and cur.get("list") != "Trash" and (cur.get("status") != "open" or
                                                       (undo.get("add_title") and cur.get("name") != undo["add_title"])):
                raise GtdError("새로 만든 할 일을 그 뒤 Things 에서 손대 지우지 않았습니다.")
            gtd.things_cmd("trash", undo["new_id"])
            return
        if a == "skip":
            return
        gtd.things_cmd("move", tid, undo["old_loc"])
        done.append("위치")
        if undo.get("old_when"):
            gtd.things_cmd("set-when", tid, undo["old_when"])
            done.append("날짜")
        if a == "next_action":
            gtd.things_cmd("rename", tid, undo["old_title"])
    except GtdError as ex:
        raise GtdError(f"{ex}" + (f" ({'·'.join(done)}은 되돌렸습니다)" if done else "")) from None


def _record(conn, tid, snap, rec, detail, summary, rule, undo, source="tab", grp=""):
    now = gtd.now_kst()
    cur = conn.execute(
        "INSERT INTO gtd_action (ts, day, things_id, title, action, detail, summary, rule, undo_json, source, grp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (now.isoformat(timespec="seconds"), now.date().isoformat(), tid, snap["name"],
         rec["action"], detail, summary, rule, json.dumps(undo, ensure_ascii=False), source, grp or None))
    return conn.execute("SELECT * FROM gtd_action WHERE id = ?", (cur.lastrowid,)).fetchone()


@router.post("/gtd/api/act")
async def gtd_act(request: Request):
    body = await _body(request)
    tid = str(body.get("id") or "")
    sid = gtd.sug_id(tid)
    if sid is None and not gtd.valid_id(tid):
        return _err("잘못된 할 일 id")
    rec = gtd.clean_rec(body, sug=sid is not None)
    if not rec:
        return _err("처리 내용이 올바르지 않습니다(제목·날짜·옮길 곳을 확인해 주세요).")
    if rec["action"] == "place":
        return _err("칸 배치는 /gtd/api/place 로 합니다(상담창의 '6블록 칸').")
    from starlette.concurrency import run_in_threadpool
    summary = " ".join(str(body.get("summary") or "").split())[:300]
    source = "chat" if body.get("source") == "chat" else "tab"   # 대화의 GTD CLI 는 chat
    grp = str(body.get("grp") or "")
    if not GRP_RE.match(grp):
        grp = ""
    if sid is not None:
        return await run_in_threadpool(_act_suggest, sid, rec, summary, source)
    parent = ""
    if rec.get("target"):
        # 프로젝트 상담에서 고른 남은 할 일 하나에 한다. 소속 확인은 쓰기 잠금 안에서(Codex 검토 2)
        parent, tid = tid, rec.pop("target")
        grp = f"projects/{parent}"
    return await run_in_threadpool(_act_sync, tid, rec, str(body.get("rule") or "")[:20], summary, parent,
                                   source, grp)


def _act_sync(tid: str, rec: dict, rule: str, summary: str, parent: str = "", source: str = "tab", grp: str = ""):
    with _WRITE_LOCK:
        if parent:
            try:
                p = gtd.snapshot(parent)
            except GtdError as ex:
                return _err(str(ex), 503)
            if not p or p.get("kind") != "project" or tid not in {t.get("id") for t in p.get("open_todos") or []}:
                return _err("그 프로젝트의 남은 할 일이 아닙니다(이미 처리했을 수 있습니다).", 409)
        try:
            snap = gtd.snapshot(tid)
            if not snap:
                return _err("Things 에서 이 할 일을 찾지 못했습니다(이미 처리했을 수 있습니다).", 404)
            if snap.get("list") == "Trash":
                return _err("이미 삭제된(Things 휴지통) 할 일입니다.", 409)
            # 완료·취소된 것은 어떤 처리도 하지 않는다(휴지통으로 보내면 완료 상태를 되돌릴 길이 없다)
            if snap.get("status") != "open":
                return _err("이미 완료·취소된 할 일입니다.", 409)
            detail, undo = _apply(rec, tid, snap)
        except GtdError as ex:
            return _err(str(ex), 502)
        # 상담을 거친 처리만 요약이 온다. 휴지통·넘김은 Things 메모를 건드리지 않는다
        note_err = (_add_note(tid, snap, summary, undo)
                    if summary and rec["action"] not in ("trash", "skip") else "")
        try:
            with get_conn() as conn:
                row = _record(conn, tid, snap, rec, detail, summary, rule, undo, source, grp)
        except Exception as ex:
            # 기록을 못 남기면 되돌릴 길도 없으니, Things 쪽을 곧바로 원래대로 돌린다(Codex 검토 3)
            try:
                warn = _revert(rec["action"], tid, undo)
                note = "Things 처리는 원래대로 돌렸습니다." + (f" 다만 {warn}" if warn else "")
            except GtdError as ex2:
                note = f"Things 를 원래대로 돌리지도 못했습니다: {ex2}"
            return _err(f"처리 기록을 저장하지 못했습니다({type(ex).__name__}). {note}", 500)
        _badge_mark(tid, True)
        return {"ok": True, "action": _action_row(row), "warn": note_err}


def _sug_add(r: dict, rec: dict, summary: str = "") -> tuple[str, str]:
    """제안을 Things 에 새 할 일로 넣고 (새 id, 사람이 읽는 내용) 을 준다. 영역은 Inbox 에 넣은 뒤 옮긴다."""
    to = rec.get("to", "inbox")
    _check_place(to)
    title = rec.get("title") or r["title"]
    notes = "\n".join(x for x in (r.get("reason") or "",
                                   f"(6블록 제안 · {r.get('source') or '엔진'} · {r['made_date']})",
                                   _note_line(summary) if summary else "") if x)
    args = ["add", title, "--notes", notes]
    # 확인용 태그: 매킷이 고른 값이 먼저, 없으면 엔진이 '확실'하다고 본 것만(애매는 카드에서 고르게 둔다)
    if rec.get("check_only", r.get("check_only") == "yes"):
        args += ["--tags", gtd.CHECK_TAG]
    kind, _, name = to.partition(":")
    if kind == "project":
        args += ["--to", name]
    d = rec.get("date") or ""
    if d and d < _today():
        d = ""      # 지난 날짜로 잡으면 곧바로 밀린 일이 되므로 날짜 없이 넣는다
    if d:
        args += ["--when", d]
    new_id = gtd.things_cmd(*args).get("id") or ""
    where = "Inbox" if to == "inbox" else name
    if not new_id:
        # 할 일은 생겼을 수 있으니 제안은 수락으로 적어 두 번 넣지 않게 한다(되돌리기는 막힌다, Codex 검토 A1)
        return "", f"'{title}' → {where}(새 id 를 못 받아 되돌릴 수 없음, Things 확인)"
    if kind == "area":
        try:
            gtd.things_cmd("move", new_id, to)
        except GtdError as ex:
            try:
                gtd.things_cmd("trash", new_id)
            except GtdError:
                raise GtdError(f"{ex} 새 할 일을 지우지도 못해 Things Inbox 에 '{title}' 가 남았을 수 있습니다. "
                               "Things 에서 확인해 주세요.") from None
            raise
    return new_id, f"'{title}' → {where}" + (f" · {d}" if d else "")


def _act_suggest(sid: int, rec: dict, summary: str, source: str = "tab"):
    """제안 카드 처리: accept 는 Things 에 새 할 일을 넣고 제안을 수락으로, reject 는 거절로 적는다."""
    tid = f"sg{sid}"
    a = rec["action"]
    with _WRITE_LOCK:
        r = _sug_row(sid)
        if not r:
            return _err("제안을 찾지 못했습니다.", 404)
        if r["status"] != "new":
            return _err("이미 처리한 제안입니다.", 409)
        undo = {"sid": sid}
        if a == "accept":
            try:
                undo["new_id"], detail = _sug_add(r, rec, summary)
                undo["new_title"] = rec.get("title") or r["title"]
            except GtdError as ex:
                return _err(str(ex), 502)
        else:
            detail = "넣지 않음(다시 제안하지 않음)"

        def rollback(stage: str):
            note = []
            # Things 에 할 일이 남아 있으면(지우지 못했거나 id 를 모름) 제안을 되살리지 않는다.
            # 되살리면 다시 눌러 같은 할 일이 두 번 생긴다(Codex 검토 2회차 1·2)
            left = a == "accept" and not undo.get("new_id")
            if undo.get("new_id"):
                try:
                    gtd.things_cmd("trash", undo["new_id"])
                    note.append("Things 에 넣은 할 일은 휴지통으로 보냈습니다.")
                except GtdError as ex2:
                    left = True
                    note.append(f"Things 에 넣은 할 일을 지우지 못했습니다: {ex2}")
            if left:
                note.append("Things 에 넣은 할 일이 남아 있을 수 있어, 두 번 넣지 않도록 제안은 되살리지 않았습니다.")
            # 상태 저장이 실패했거나 기록이 실패했으면 제안을 새 것으로 되살린다(이미 new 면 아무 일도 없다)
            if stage in ("decide", "record") and not left:
                try:
                    c = _sconn()
                    try:
                        if suggest_store.restore(c, sid):
                            note.append("제안은 다시 새 제안으로 되살렸습니다.")
                    finally:
                        c.close()
                except Exception as ex3:
                    note.append(f"제안을 되살리지 못했습니다({type(ex3).__name__}). 화면을 새로 읽어 확인해 주세요.")
            return " ".join(note)

        try:
            c = _sconn()
            try:
                ok = suggest_store.decide(c, sid, "accepted" if a == "accept" else "rejected")
            finally:
                c.close()
        except Exception as ex:
            return _err(f"제안 상태를 적지 못했습니다({type(ex).__name__}). {rollback('decide')}", 500)
        if not ok:
            return _err(f"그 사이 다른 곳에서 처리된 제안입니다. {rollback('race')}", 409)
        snap = {"name": r["title"]}
        try:
            with get_conn() as conn:
                row = _record(conn, tid, snap, rec, detail, summary, "suggest", undo, source, "suggest")
        except Exception as ex:
            return _err(f"처리 기록을 저장하지 못했습니다({type(ex).__name__}). {rollback('record')}", 500)
        return {"ok": True, "action": _action_row(row)}


def _undo_suggest(r, undo: dict):
    """제안 처리 되돌리기: 넣은 할 일을 휴지통으로(아직 열린 채일 때만) 보내고 제안을 새 것으로 되살린다."""
    trashed = False
    if r["action"] == "accept":
        nid = undo.get("new_id") or ""
        if not nid:
            raise GtdError("넣은 할 일의 id 를 몰라 되돌리지 않았습니다. Things 에서 직접 지워 주세요.")
        cur = gtd.snapshot(nid)
        if cur and cur.get("list") != "Trash":
            if cur.get("status") != "open":
                raise GtdError("Things 에서 이미 완료한 할 일이라 되돌리지 않았습니다.")
            # 넣은 뒤 Things 에서 제목을 고쳤으면 쓰고 있는 할 일로 보고 지우지 않는다(Codex 검토 A3)
            if undo.get("new_title") and cur.get("name") != undo["new_title"]:
                raise GtdError("넣은 뒤 Things 에서 제목이 바뀌어 되돌리지 않았습니다.")
            gtd.things_cmd("trash", nid)
            trashed = True
    try:
        c = _sconn()
        try:
            suggest_store.restore(c, undo.get("sid") or gtd.sug_id(r["things_id"]))
        finally:
            c.close()
    except Exception as ex:
        raise GtdError(("넣은 할 일은 휴지통으로 보냈지만 " if trashed else "") +
                       f"제안을 되살리지 못했습니다({type(ex).__name__}).") from None


@router.post("/gtd/api/undo/{aid}")
def gtd_undo(aid: int):
    with _WRITE_LOCK:
        with get_conn() as conn:
            r = conn.execute("SELECT * FROM gtd_action WHERE id = ?", (aid,)).fetchone()
            later = r and conn.execute(
                "SELECT 1 FROM gtd_action WHERE things_id = ? AND id > ? AND undone_at IS NULL "
                "AND action NOT IN ('skip', 'place')", (r["things_id"], aid)).fetchone()
        if not r or r["undone_at"]:
            return _err("되돌릴 처리가 없습니다.", 404)
        if r["day"] != _today():
            return _err("오늘 처리한 것만 되돌릴 수 있습니다.", 409)
        if later and r["action"] != "place":     # 칸 배치는 할 일 처리와 따로 되돌린다
            return _err("이 할 일은 그 뒤에 또 처리했습니다. 최근 처리부터 되돌려 주세요.", 409)
        undo = json.loads(r["undo_json"] or "{}")
        tid, a = r["things_id"], r["action"]
        if a == "place":
            try:
                left = gtd_place.unplace(tid, undo.get("slots") or [], _place_writer())
            except Exception as ex:
                return _err(f"칸을 비우지 못했습니다. {ex}", 502)
            with get_conn() as conn:
                conn.execute("UPDATE gtd_action SET undone_at = ? WHERE id = ?",
                             (gtd.now_kst().isoformat(timespec="seconds"), aid))
                row = conn.execute("SELECT * FROM gtd_action WHERE id = ?", (aid,)).fetchone()
            return {"ok": True, "action": _action_row(row),
                    "warn": f"그사이 바뀐 칸은 두었습니다: {', '.join(left)}" if left else ""}
        if a in gtd.SUG_ACTIONS:
            try:
                _undo_suggest(r, undo)
            except GtdError as ex:
                return _err(f"되돌리지 못했습니다. {ex}", 502)
            except Exception as ex:
                return _err(f"되돌리지 못했습니다({type(ex).__name__}).", 500)
        # 처리 뒤 Things 에서 제목을 손댔으면 덮어쓰지 않는다(Codex 검토 5)
        if a not in ("complete", "add_next", "skip", "trash", *gtd.SUG_ACTIONS):
            try:
                cur = gtd.snapshot(tid)
            except GtdError as ex:
                return _err(str(ex), 503)
            if not cur:
                return _err("Things 에서 이 할 일을 찾지 못해 되돌리지 않았습니다.", 404)
            if "new_title" in undo and cur["name"] != undo["new_title"]:
                return _err("처리 뒤 Things 에서 제목이 바뀌어 되돌리지 않았습니다.", 409)
            # 처리 뒤 Things 에서 다른 곳으로 옮겼으면 그 변경을 덮어쓰지 않는다(Codex 검토 2회차 4)
            if undo.get("new_loc") and gtd.location_of(cur) != undo["new_loc"]:
                return _err("처리 뒤 Things 에서 위치가 바뀌어 되돌리지 않았습니다.", 409)
        warn = ""
        try:
            if a not in gtd.SUG_ACTIONS:
                warn = _revert(a, tid, undo)
        except GtdError as ex:
            return _err(f"되돌리지 못했습니다. {ex}", 502)
        try:
            with get_conn() as conn:
                conn.execute("UPDATE gtd_action SET undone_at = ? WHERE id = ?",
                             (gtd.now_kst().isoformat(timespec="seconds"), aid))
                row = conn.execute("SELECT * FROM gtd_action WHERE id = ?", (aid,)).fetchone()
        except Exception as ex:
            return _err(f"Things 는 되돌렸지만 기록을 고치지 못했습니다({type(ex).__name__}). "
                        "다시 누르지 말고 Things 에서 상태를 확인해 주세요.", 500)
    _badge_mark(row["things_id"], False)
    return {"ok": True, "action": _action_row(row), "warn": warn}


# ---------------------------------------------------------------------------
# 처리 내역·통계
# ---------------------------------------------------------------------------
_log_state = {"at": 0.0, "source": "", "error": "", "n": 0}
_log_lock = threading.Lock()
LOG_TTL = 600


def sync_logbook(force: bool = False) -> dict:
    """Things Logbook 을 gtd_logbook 에 덧붙인다(처음엔 전부). 10분에 한 번만 실제로 읽는다."""
    with _log_lock:
        if not force and time.time() - _log_state["at"] < LOG_TTL:
            return _log_state
        try:
            rows, src = gtd.logbook()
        except GtdError as ex:
            _log_state.update(at=time.time(), error=str(ex))
            return _log_state
        with get_conn() as conn:
            for tid, title, ep, st in rows:
                dt = datetime.fromtimestamp(ep, gtd.KST)
                conn.execute(
                    "INSERT INTO gtd_logbook (things_id, title, status, done_at, day) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(things_id) DO UPDATE SET title = excluded.title, status = excluded.status, "
                    "done_at = excluded.done_at, day = excluded.day",
                    (tid, title, st, dt.isoformat(timespec="seconds"), dt.date().isoformat()))
            # 완료를 되돌려 Logbook 에서 빠진 것은 사본에서도 뺀다(읽은 목록에 없는 최근 30일분만)
            have = {r[0] for r in rows}
            since = (gtd.now_kst().date() - timedelta(days=30)).isoformat()
            for (tid,) in conn.execute("SELECT things_id FROM gtd_logbook WHERE day >= ?", (since,)).fetchall():
                if tid not in have:
                    conn.execute("DELETE FROM gtd_logbook WHERE things_id = ?", (tid,))
        _log_state.update(at=time.time(), source=src, error="", n=len(rows))
        return _log_state


STAT_KINDS = ("complete", "next_action", "set_when", "someday", "move", "trash", "suggest")


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


@router.get("/gtd/api/stats")
def gtd_stats(weeks: int = 12, refresh: int = 0):
    weeks = max(4, min(weeks, 52))
    st = sync_logbook(force=bool(refresh))
    today = gtd.now_kst().date()
    first = _monday(today) - timedelta(weeks=weeks - 1)
    wk = {(first + timedelta(weeks=i)).isoformat(): {k: 0 for k in STAT_KINDS} for i in range(weeks)}
    by_wd = [0] * 7
    with get_conn() as conn:
        for r in conn.execute("SELECT day FROM gtd_logbook WHERE status = 'completed' AND day >= ?",
                              (first.isoformat(),)):
            d = date.fromisoformat(r["day"])
            wk[_monday(d).isoformat()]["complete"] += 1
            by_wd[d.weekday()] += 1
        for r in conn.execute("SELECT day, action FROM gtd_action WHERE undone_at IS NULL AND day >= ? "
                              "AND action NOT IN ('complete', 'skip', 'place')", (first.isoformat(),)):
            d = date.fromisoformat(r["day"])
            k = {"add_next": "next_action", "accept": "suggest", "reject": "suggest"}.get(r["action"], r["action"])
            wk[_monday(d).isoformat()][k] += 1
            by_wd[d.weekday()] += 1
        snaps = [dict(r) for r in conn.execute(
            "SELECT day, inbox, stalled, stale FROM gtd_inbox_snap WHERE day >= ? ORDER BY day",
            (first.isoformat(),))]
        consults = conn.execute("SELECT COUNT(DISTINCT things_id) FROM gtd_chat WHERE ts >= ?",
                                (_monday(today).isoformat(),)).fetchone()[0]
    series = [{"week": k, "label": f"{int(k[5:7])}/{int(k[8:10])}", **v, "total": sum(v.values())}
              for k, v in wk.items()]
    totals = [s["total"] for s in series]
    return {"ok": True, "weeks": series, "weekday": by_wd, "inbox": snaps,
            "kinds": {k: KIND_LABEL[k] for k in STAT_KINDS},
            "this_week": totals[-1], "last_week": totals[-2] if len(totals) > 1 else 0,
            "avg": round(sum(totals[:-1]) / max(1, len(totals) - 1), 1), "consults": consults,
            "log_source": st.get("source"), "log_error": st.get("error")}


HIST_KINDS = {"all": None, "complete": ("complete",), "next_action": ("next_action", "add_next"),
              "set_when": ("set_when",), "someday": ("someday",), "move": ("move",),
              "trash": ("trash",), "skip": ("skip",), "suggest": ("accept", "reject"), "place": ("place",)}


@router.get("/gtd/api/history")
def gtd_history(q: str = "", kind: str = "all", offset: int = 0, limit: int = 60):
    sync_logbook()
    kinds = HIST_KINDS.get(kind, None)
    limit = max(10, min(limit, 200))
    offset = max(0, offset)
    like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    # 이 탭의 처리(되돌린 것 제외) + Things 에서 바로 완료한 것(Logbook). 이 탭에서 완료한 건은 한 번만 센다.
    sql = ("SELECT CASE source WHEN 'chat' THEN 'chat' ELSE 'gtd' END AS src, id, ts, day, things_id, title, action, detail, summary, undone_at "
           "FROM gtd_action WHERE undone_at IS NULL AND (title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\')")
    args = [like, like]
    if kinds:
        sql += f" AND action IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    if kinds is None or "complete" in kinds:
        sql += (" UNION ALL SELECT 'things', NULL, done_at, day, things_id, title, 'complete', "
                "'', '', NULL FROM gtd_logbook l WHERE status = 'completed' "
                "AND title LIKE ? ESCAPE '\\' AND NOT EXISTS (SELECT 1 FROM gtd_action a WHERE "
                "a.things_id = l.things_id AND a.action = 'complete' AND a.undone_at IS NULL)")
        args.append(like)
    sql += " ORDER BY ts DESC LIMIT ? OFFSET ?"
    args += [limit + 1, offset]
    with get_conn() as conn:
        rows = conn.execute(sql, args).fetchall()
    items = [{"src": r["src"], "id": r["id"], "ts": r["ts"], "day": r["day"],
              "things_id": r["things_id"], "title": r["title"], "action": r["action"],
              "kind": KIND_LABEL.get(r["action"], r["action"]), "detail": r["detail"] or "",
              "summary": r["summary"] or "",
              "undoable": r["src"] != "things" and r["day"] == _today()} for r in rows[:limit]]
    return {"ok": True, "items": items, "more": len(rows) > limit}


# ---------------------------------------------------------------------------
# 상담창의 6블록 칸 배치(2026-12-20 매킷): 승인 대기 배치안 승인·안 함, 또는 날짜를 골라 빈 칸 후보 → 고르면 바로 넣기.
# 규칙·쓰기는 연동 엔진 것을 gtd_place 가 그대로 부른다. 처리 내역에 '칸 배치'로 남고 되돌리면 칸을 비운다.
# ---------------------------------------------------------------------------
def _place_writer():
    from app.integrations import sync_apply
    return sync_apply.SixblockWriter(f"http://127.0.0.1:{os.environ.get('SIXBLOCK_TEST_PORT') or 8000}")


def _ensure_day(d: str):
    from app.common import ensure_day_skeleton
    with get_conn() as conn:
        ensure_day_skeleton(conn, d)


def _place_info(tid: str) -> tuple[str, str] | None:
    """칸 글과 칸 수를 정할 (제목, 태그). Things 에서 읽는다."""
    snap = gtd.snapshot(tid)
    if not snap or snap.get("kind") == "project" or snap.get("list") == "Trash":
        return None
    return snap["name"], snap.get("tags") or ""


@router.get("/gtd/api/place/{tid}")
def gtd_place_get(tid: str, day: str = "", opts: int = 0):
    if not gtd.valid_id(tid):
        return _err("잘못된 할 일 id")
    if day and not gtd._valid_date(day):
        return _err("날짜는 YYYY-MM-DD")
    try:
        info = _place_info(tid)
    except GtdError as ex:
        return _err(str(ex), 503)
    if not info:
        return _err("칸에 넣을 수 있는 할 일이 아닙니다(프로젝트·삭제된 할 일).", 409)
    title, tags = info
    with get_conn() as conn:
        placed = [json.loads(r["undo_json"] or "{}").get("slots") or [] for r in conn.execute(
            "SELECT undo_json FROM gtd_action WHERE things_id = ? AND action = 'place' AND undone_at IS NULL "
            "AND day = ?", (tid, _today()))]
    out = {"ok": True, "pending": gtd_place.pending(tid), "placed": placed,
           "check_only": _is_library({"id": tid, "title": title, "tags": tags}, _library_ids())}
    if day or opts:      # 빈 칸 후보는 캘린더까지 읽어 느리므로 '칸에 넣기…'를 누를 때만
        try:
            out.update(gtd_place.options(title, tags, day))
        except Exception as ex:
            return _err(f"빈 칸을 찾지 못했습니다({type(ex).__name__}).", 500)
        out["labels"] = [gtd_place.label(p) for p in out["options"]]
    return out


@router.post("/gtd/api/place")
async def gtd_place_post(request: Request):
    body = await _body(request)
    tid = str(body.get("id") or "")
    keys = body.get("slots")
    if not gtd.valid_id(tid) or not isinstance(keys, list) or not keys or len(keys) > 8 \
            or not all(isinstance(k, str) and re.match(r"^\d{4}-\d{2}-\d{2}/B[1-6]/\d{1,2}$", k) for k in keys):
        return _err("칸 지정이 잘못됐습니다.")
    src = body.get("source") if body.get("source") in ("tab", "chat") else "tab"
    grp = str(body.get("grp") or "")
    grp = grp if GRP_RE.match(grp) else ""
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_place_sync, tid, keys, src, grp, str(body.get("summary") or "")[:300])


def _place_sync(tid, keys, src, grp, summary):
    with _WRITE_LOCK:
        try:
            info = _place_info(tid)
        except GtdError as ex:
            return _err(str(ex), 503)
        if not info:
            return _err("칸에 넣을 수 있는 할 일이 아닙니다(프로젝트·삭제된 할 일).", 409)
        title, tags = info
        if _is_library({"id": tid, "title": title, "tags": tags}, _library_ids()):
            return _err("확인용 할 일은 칸에 넣지 않습니다.", 409)
        try:
            plan = gtd_place.place(tid, title, tags, keys, _place_writer(), _ensure_day)
        except Exception as ex:
            return _err(f"칸에 넣지 못했습니다. {ex}", 409)
        detail = gtd_place.label(plan)
        keys_done = [p["slot"] for p in plan]
        try:
            with get_conn() as conn:
                row = _record(conn, tid, {"name": title}, {"action": "place"}, detail, summary, "",
                              {"slots": keys_done}, src, grp)
        except Exception as ex:
            # 기록이 없으면 되돌릴 길이 없으므로 방금 넣은 칸을 비운다(Codex 검토 1)
            try:
                left = gtd_place.unplace(tid, keys_done, _place_writer())
                note = "넣은 칸은 다시 비웠습니다." if not left else f"비우지 못한 칸: {', '.join(left)}"
            except Exception as ex2:
                note = f"넣은 칸을 비우지도 못했습니다({ex2}). 6블록에서 {detail} 를 확인해 주세요."
            return _err(f"처리 기록을 저장하지 못했습니다({type(ex).__name__}). {note}", 500)
        # 이 할 일에 걸린 승인 대기 배치안은 '다른 칸'을 고른 것이므로 안 하기로 적는다(같은 /sync 함수).
        # 실패해도 배치는 끝났고, 남은 대기안은 칸이 차 있어 실행기가 쓰지 않는다
        try:
            from app.routes import sync as sync_routes
            for pp in gtd_place.pending(tid):
                sync_routes._decide(pp["pid"], "rejected")
        except Exception:
            pass
    return {"ok": True, "action": _action_row(row), "plan": plan}


@router.post("/gtd/api/place/pending/{pid}")
async def gtd_place_pending(pid: int, request: Request):
    """승인함의 배치안을 상담창에서 승인·안 함. 반영은 연동 5분 회차 실행기가 한다(/sync 와 같은 함수)."""
    body = await _body(request)
    dec = body.get("decision")
    if dec not in ("approve", "reject"):
        return _err("decision 은 approve·reject")
    from app.routes import sync as sync_routes
    if not sync_routes._decide(pid, "approved" if dec == "approve" else "rejected"):
        return _err("이미 처리된 배치안입니다.", 409)
    live = sync_routes._write_live()
    return {"ok": True, "msg": ("승인했습니다. 5분 안에 칸에 들어갑니다." if live else
                                "승인했습니다. 연동 쓰기가 아직 꺼져 있어, 켠 뒤 들어갑니다.")
            if dec == "approve" else "이 배치안은 안 하기로 했습니다."}
