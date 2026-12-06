# 코어 블록(B1~B6)의 이름·계획·30분 칸 할 일을 구글 '블록' 캘린더에 시간 이벤트로 내보내는 모듈
"""한쪽 방향(6block → 구글)만 맞춘다. 캘린더에서 이벤트를 고쳐도 6block 으로 돌아오지 않고,
다음 내보내기 때 6block 내용으로 다시 덮인다.

- 내보내는 범위는 오늘부터 13일 뒤까지 두 주다. 지난 날은 마지막으로 보낸 모습 그대로 둔다.
- 이름·계획·칸 할 일 중 하나라도 있는 코어 블록만 이벤트가 된다. 다 비우면 이벤트를 지운다.
- 이벤트 id 는 (캘린더, 날짜, 블록)에서 정해지는 값이라, 같은 블록을 두 번 만들 일이 없다.
- 내용의 지문(hash)이 마지막으로 보낸 것과 같으면 구글을 부르지 않는다.
- 주간 탭에서 정한 것(그 주 목표·블록 이름·약속·다짐)은 월~일을 덮는 종일 이벤트 하나로
  올린다. 장부(block_export)에는 그 주 월요일 날짜와 '주간' 라벨로 적는다.
- 블록 캘린더를 따로 정하지 않으면 '일정' 캘린더에 함께 올린다(gcal_write._FALLBACK).
"""
import hashlib
import json
import threading
import time
from datetime import date, datetime, timedelta

from app.common import CORE_LABELS, KST, week_start
from app.db import get_conn
from app.integrations import gcal_write

WINDOW_DAYS = 14        # 오늘 포함 두 주
_DEBOUNCE = 3.0         # 초. 자동저장이 잇달아 와도 한 번에 모아 보낸다.
_WINDOW_TTL = 300       # 초. 두 주 전체를 훑는 것은 5분에 한 번이면 충분하다.
_MARKER = gcal_write.BLOCK_MARKER   # 읽는 쪽이 이 표시로 블록 이벤트를 걸러 낸다
WEEK_LABEL = "주간"                 # 장부에서 주간 이벤트를 적는 라벨(날짜 칸에는 그 주 월요일)

_sync_lock = threading.Lock()
_pending_lock = threading.Lock()
_pending: set[str] = set()
_timer: threading.Timer | None = None
_last_window = {"at": 0.0}


def enabled() -> bool:
    return gcal_write.write_enabled("blocks")


def _now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _today() -> date:
    return datetime.now(KST).date()


def in_window(date_str: str) -> bool:
    try:
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return False
    today = _today()
    return today <= d < today + timedelta(days=WINDOW_DAYS)


def _event_id(calendar: str, date_str: str, label: str) -> str:
    # 구글 이벤트 id 는 영문 소문자 a~v 와 숫자만 된다. sha1 의 16진수는 그 안에 든다.
    digest = hashlib.sha1(f"{calendar}|{date_str}|{label}".encode()).hexdigest()
    return "b6" + digest[:32]


def _slot_line(s) -> str:
    """칸 한 줄. ✓ 는 직접 체크한 칸만. 한 일이 계획과 다르면 '계획 → 한 일' 로 둘 다 남긴다."""
    do = " ".join((s["do_text"] or "").split())
    did = " ".join((s["did_text"] or "").split())
    text = do or "(계획 없음)"
    if did and did != do:
        text = f"{text} → 한 일: {did}"
    return f"{'✓' if s['done'] else '·'} {s['start_time']} {text}"


def _datetime(date_str: str, hhmm: str) -> str:
    """'24:00' 처럼 자정을 넘긴 시각은 다음 날로 넘겨 적는다."""
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    d = datetime.strptime(date_str, "%Y-%m-%d").date() + timedelta(days=h // 24)
    return f"{d.isoformat()}T{h % 24:02d}:{m:02d}:00"


def build_events(conn, date_str: str) -> dict[str, dict] | None:
    """그날 내보낼 이벤트를 블록 라벨별로 만든다. 그날 골격이 아직 없으면 None.

    골격이 없을 때 None 을 돌려주는 까닭: 빈 dict 는 '내보낼 것 없음'이라 이미 보낸
    이벤트를 지우게 된다. 골격이 없는 것은 아직 화면을 안 열었을 뿐이지 비운 것이 아니다.
    """
    blocks = conn.execute(
        "SELECT * FROM blocks WHERE date = ? AND is_core = 1 ORDER BY block_order", (date_str,)
    ).fetchall()
    if not blocks:
        return None
    wk = week_start(datetime.strptime(date_str, "%Y-%m-%d").date()).isoformat()
    themes = {
        r["block_label"]: (r["theme_text"] or "").strip()
        for r in conn.execute(
            "SELECT block_label, theme_text FROM weekly_block_themes WHERE week_start = ?", (wk,)
        )
    }
    slots: dict[int, list] = {}
    for s in conn.execute(
        "SELECT block_id, start_time, do_text, did_text, done FROM slots WHERE date = ? ORDER BY slot_index",
        (date_str,),
    ):
        slots.setdefault(s["block_id"], []).append(s)
    out = {}
    # 구분이 '모임'인 블록(지영·주식모임·캘린더 약속)은 계획 캘린더에 올리지 않는다.
    # 약속은 '모임/여행' 캘린더가 원본이고, 고정 약속(지영)은 6블록에만 보인다(2026-12-06).
    meet = conn.execute("SELECT id FROM categories WHERE name = '모임'").fetchone()
    meet_id = meet["id"] if meet else None
    for b in blocks:
        if meet_id is not None and b["category_id"] == meet_id:
            continue
        label = b["block_label"]
        name = (b["name"] or "").strip() or themes.get(label, "")
        plan = (b["plan_text"] or "").strip()
        lines = [_slot_line(s) for s in slots.get(b["id"], [])
                 if (s["do_text"] or "").strip() or (s["did_text"] or "").strip()]
        # 클로징 고정 할일만 있는 블록(평일 업무 블록 등)은 올리지 않는다(2026-12-06)
        if not (name or plan or any("클로징:" not in ln for ln in lines)):
            continue
        # 제목은 블록 이름 → 계획 첫 줄 → 첫 칸 할 일 순으로 고른다(앞의 '✓ 07:30 ' 8글자는 뗀다).
        title = name or (plan.splitlines()[0] if plan else lines[0][8:])
        parts = []
        if plan:
            parts.append("계획\n" + plan)
        if lines:
            parts.append("칸\n" + "\n".join(lines))
        parts.append(_MARKER)
        out[label] = {
            "summary": f"{label} {title}"[:200],
            "description": "\n\n".join(parts),
            "start": {"dateTime": _datetime(date_str, b["start_time"]), "timeZone": "Asia/Seoul"},
            "end": {"dateTime": _datetime(date_str, b["end_time"]), "timeZone": "Asia/Seoul"},
            # 두 시간마다 알림이 울리지 않게 캘린더 기본 알림을 끄고, 남의 일정 조회에서
            # '바쁨'으로 잡히지 않게 투명으로 둔다(계획일 뿐 약속이 아니다).
            "reminders": {"useDefault": False, "overrides": []},
            "transparency": "transparent",
            "status": "confirmed",
            "extendedProperties": {"private": {"sixblock": "block", "label": label}},
        }
    return out


def build_week_event(conn, week_start_str: str) -> dict | None:
    """그 주 주간 탭 내용을 월~일 종일 이벤트 하나로 만든다. 적은 것이 없으면 None.

    가벼운 단상을 적는 '메모'는 남에게 보일 수 있는 캘린더에 올리지 않는다.
    """
    meta = conn.execute(
        "SELECT weekly_goal, appointments, vow FROM weekly_meta WHERE week_start = ?",
        (week_start_str,),
    ).fetchone()
    goals = [
        f"· {r['title'].strip()}: {' '.join(r['goal_text'].split())}"
        for r in conn.execute(
            "SELECT i.title, g.goal_text FROM weekly_lt_goal g JOIN lt_item i ON i.id = g.item_id "
            "WHERE g.week_start = ? AND i.masked = 0 AND TRIM(COALESCE(g.goal_text, '')) != '' "
            "ORDER BY i.start_date, i.id", (week_start_str,),
        )
    ]
    free = [g.strip() for g in ((meta["weekly_goal"] if meta else "") or "").split("\n") if g.strip()]
    goals += [f"· {g}" for g in free]
    themes = {
        r["block_label"]: " ".join((r["theme_text"] or "").split())
        for r in conn.execute(
            "SELECT block_label, theme_text FROM weekly_block_themes WHERE week_start = ?",
            (week_start_str,),
        )
    }
    names = [f"{lbl} {themes[lbl]}" for lbl in CORE_LABELS if themes.get(lbl)]
    appointments = ((meta["appointments"] if meta else "") or "").strip()
    vow = ((meta["vow"] if meta else "") or "").strip()
    if not (goals or names or appointments or vow):
        return None
    parts = []
    if goals:
        parts.append("이번 주 목표\n" + "\n".join(goals))
    if names:
        parts.append("블록 이름\n" + "\n".join(names))
    if appointments:
        parts.append("약속\n" + appointments)
    if vow:
        parts.append("다짐\n" + vow)
    parts.append(_MARKER)
    # 제목에는 이번 주 목표를 ' / ' 로 모두 이어 붙인다. 캘린더 주간 보기 맨 위 띠 하나에
    # 목표가 다 보이게 하려는 것이다(눌러 열지 않아도). 목표가 없으면 다짐 첫 줄,
    # 그것도 없으면 블록 이름을 쓴다. 다짐·약속·블록 이름은 설명에 그대로 남는다.
    head = (" / ".join(g[2:] for g in goals)
            or (vow.splitlines()[0] if vow else "")
            or " / ".join(names))
    monday = datetime.strptime(week_start_str, "%Y-%m-%d").date()
    return {
        "summary": f"주간 · {head}"[:200],
        "description": "\n\n".join(parts),
        # 종일 이벤트의 끝 날짜는 '그 날은 빼고'라서 다음 주 월요일을 적어야 일요일까지 덮는다.
        "start": {"date": monday.isoformat()},
        "end": {"date": (monday + timedelta(days=7)).isoformat()},
        "reminders": {"useDefault": False, "overrides": []},
        "transparency": "transparent",
        "status": "confirmed",
        "extendedProperties": {"private": {"sixblock": "week"}},
    }


def _fingerprint(body: dict) -> str:
    return hashlib.sha1(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _put(svc, calendar: str, event_id: str, body: dict):
    """있으면 통째로 바꾸고(지워 둔 이벤트도 되살아난다), 없으면 만든다."""
    try:
        svc.events().update(calendarId=calendar, eventId=event_id, body=body).execute()
    except Exception as exc:
        if gcal_write._http_status(exc) != 404:
            raise
        svc.events().insert(calendarId=calendar, body={**body, "id": event_id}).execute()


def _delete(svc, calendar: str, event_id: str):
    try:
        svc.events().delete(calendarId=calendar, eventId=event_id).execute()
    except Exception as exc:
        if gcal_write._http_status(exc) not in (404, 410):
            raise


def sync_date(date_str: str, *, force: bool = False) -> dict:
    """그날 코어 블록을 캘린더와 맞춘다. {'put': n, 'deleted': n, 'failed': n} 를 돌려준다."""
    result = {"put": 0, "deleted": 0, "failed": 0}
    calendar = gcal_write.calendar_id("blocks")
    svc = gcal_write._svc() if enabled() else None
    if svc is None or not calendar:
        return result
    with get_conn() as conn:
        wanted = build_events(conn, date_str)
        if wanted is None:
            return result
        have = {
            r["block_label"]: r for r in conn.execute(
                "SELECT * FROM block_export WHERE date = ? AND block_label != ?",
                (date_str, WEEK_LABEL),
            )
        }
    return _apply(svc, calendar, date_str, wanted, have, force, result)


def sync_week(week_start_str: str, *, force: bool = False) -> dict:
    """그 주 주간 이벤트를 캘린더와 맞춘다. 주간 탭을 다 비우면 이벤트를 지운다."""
    result = {"put": 0, "deleted": 0, "failed": 0}
    calendar = gcal_write.calendar_id("blocks")
    svc = gcal_write._svc() if enabled() else None
    if svc is None or not calendar:
        return result
    with get_conn() as conn:
        body = build_week_event(conn, week_start_str)
        have = {
            r["block_label"]: r for r in conn.execute(
                "SELECT * FROM block_export WHERE date = ? AND block_label = ?",
                (week_start_str, WEEK_LABEL),
            )
        }
    wanted = {WEEK_LABEL: body} if body else {}
    return _apply(svc, calendar, week_start_str, wanted, have, force, result)


def _apply(svc, calendar: str, date_str: str, wanted: dict, have: dict, force: bool,
           result: dict) -> dict:
    """원하는 이벤트(wanted)와 장부(have)를 비교해 만들고·고치고·지운다."""
    jobs = []      # (할 일, 라벨, 캘린더, 이벤트 id, 내용, 지문)
    for label in sorted(set(wanted) | set(have)):
        body, row = wanted.get(label), have.get(label)
        if row is not None and row["calendar_id"] != calendar:
            # 캘린더를 바꿨다. 옛 캘린더의 것은 지우고 새 캘린더에 새로 만든다.
            jobs.append(("delete", label, row["calendar_id"], row["event_id"], None, None))
            row = None
        if body is None:
            if row is not None:
                jobs.append(("delete", label, calendar, row["event_id"], None, None))
            continue
        fp = _fingerprint(body)
        if force or row is None or row["hash"] != fp:
            jobs.append(("put", label, calendar, _event_id(calendar, date_str, label), body, fp))
    broken: set[str] = set()
    for action, label, cal, event_id, body, fp in jobs:
        if label in broken:
            continue        # 앞 단계(옛 캘린더에서 지우기)가 실패했으면 새로 만들지 않는다
        try:
            if action == "put":
                _put(svc, cal, event_id, body)
            else:
                _delete(svc, cal, event_id)
            error = ""
        except Exception as exc:
            error = str(exc)[:200] or "캘린더 반영 실패"
        with get_conn() as conn:
            if error:
                result["failed"] += 1
                broken.add(label)
                # 지문은 바꾸지 않아(새 줄이면 빈 지문) 다음 차례에 다시 보낸다.
                conn.execute(
                    "INSERT INTO block_export (date, block_label, calendar_id, event_id, hash, "
                    "error, updated_at) VALUES (?, ?, ?, ?, '', ?, ?) "
                    "ON CONFLICT(date, block_label) DO UPDATE SET error = excluded.error, "
                    "updated_at = excluded.updated_at",
                    (date_str, label, cal, event_id, error, _now()),
                )
            elif action == "put":
                result["put"] += 1
                conn.execute(
                    "INSERT INTO block_export (date, block_label, calendar_id, event_id, hash, "
                    "error, updated_at) VALUES (?, ?, ?, ?, ?, '', ?) "
                    "ON CONFLICT(date, block_label) DO UPDATE SET calendar_id = excluded.calendar_id, "
                    "event_id = excluded.event_id, hash = excluded.hash, error = '', "
                    "updated_at = excluded.updated_at",
                    (date_str, label, cal, event_id, fp, _now()),
                )
            else:
                result["deleted"] += 1
                conn.execute(
                    "DELETE FROM block_export WHERE date = ? AND block_label = ? AND calendar_id = ?",
                    (date_str, label, cal),
                )
    return result


def sync_window(*, force: bool = False) -> dict:
    """오늘부터 두 주를 맞춘다. 수동 내보내기와 5분마다의 점검이 부른다."""
    total = {"put": 0, "deleted": 0, "failed": 0, "days": 0}
    if not enabled():
        return total
    with _sync_lock:
        _last_window["at"] = time.monotonic()
        today = _today()
        for i in range(WINDOW_DAYS):
            r = sync_date((today + timedelta(days=i)).isoformat(), force=force)
            for k in ("put", "deleted", "failed"):
                total[k] += r[k]
            total["days"] += 1
        # 두 주에 걸친 주(보통 셋)의 주간 이벤트도 함께 맞춘다.
        weeks = sorted({week_start(today + timedelta(days=i)).isoformat() for i in range(WINDOW_DAYS)})
        for wk in weeks:
            r = sync_week(wk, force=force)
            for k in ("put", "deleted", "failed"):
                total[k] += r[k]
    return total


def _drain():
    global _timer
    with _pending_lock:
        dates = sorted(_pending)
        _pending.clear()
        _timer = None
    with _sync_lock:
        for d in dates:
            try:
                sync_date(d)
            except Exception:
                pass        # 다음 점검(5분)이 다시 맞춘다


def sync_soon(date_str: str):
    """그날을 고친 직후에 부른다. 몇 초 모았다가 뒤에서 보낸다(저장 응답을 붙잡지 않는다)."""
    global _timer
    if not enabled() or not in_window(date_str):
        return
    with _pending_lock:
        _pending.add(date_str)
        if _timer is None:
            _timer = threading.Timer(_DEBOUNCE, _drain)
            _timer.daemon = True
            _timer.start()


def tick():
    """오늘 화면 폴링(60초)마다 부른다. 5분이 지났으면 두 주 전체를 뒤에서 맞춘다.

    주간 탭에서 블록 이름을 바꾸거나 템플릿을 거는 것처럼 여러 날을 한꺼번에 고치는
    길이 많아, 그 길마다 따로 알리지 않고 이 점검이 모두 거둔다.
    """
    if not enabled() or (time.monotonic() - _last_window["at"]) < _WINDOW_TTL:
        return
    _last_window["at"] = time.monotonic()

    def run():
        try:
            sync_window()
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


def reset_window_timer():
    """캘린더를 바꿨을 때처럼 다음 점검을 바로 돌게 한다."""
    _last_window["at"] = 0.0


def status() -> dict:
    """상태판용. 켜짐 여부와 최근 실패 건수."""
    with get_conn() as conn:
        failed = conn.execute(
            "SELECT COUNT(*) FROM block_export WHERE error != ''"
        ).fetchone()[0]
        sent = conn.execute("SELECT COUNT(*) FROM block_export").fetchone()[0]
    return {"enabled": enabled(), "calendar": gcal_write.calendar_id("blocks"),
            "events": sent, "failed": failed}
