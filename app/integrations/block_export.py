# 코어 블록(B1~B6)의 이름·계획·30분 칸 할 일을 구글 '블록' 캘린더에 시간 이벤트로 내보내는 모듈
"""한쪽 방향(6block → 구글)만 맞춘다. 캘린더에서 이벤트를 고쳐도 6block 으로 돌아오지 않고,
다음 내보내기 때 6block 내용으로 다시 덮인다.

- 내보내는 범위는 오늘부터 13일 뒤까지 두 주다. 지난 날은 마지막으로 보낸 모습 그대로 둔다.
- 이름·계획·칸 할 일 중 하나라도 있는 코어 블록만 이벤트가 된다. 다 비우면 이벤트를 지운다.
- 이벤트 id 는 (캘린더, 날짜, 블록)에서 정해지는 값이라, 같은 블록을 두 번 만들 일이 없다.
- 내용의 지문(hash)이 마지막으로 보낸 것과 같으면 구글을 부르지 않는다.
"""
import hashlib
import json
import threading
import time
from datetime import date, datetime, timedelta

from app.common import KST, week_start
from app.db import get_conn
from app.integrations import gcal_write

WINDOW_DAYS = 14        # 오늘 포함 두 주
_DEBOUNCE = 3.0         # 초. 자동저장이 잇달아 와도 한 번에 모아 보낸다.
_WINDOW_TTL = 300       # 초. 두 주 전체를 훑는 것은 5분에 한 번이면 충분하다.
_MARKER = "(6block 블록)"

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
        "SELECT block_id, start_time, do_text, done FROM slots WHERE date = ? ORDER BY slot_index",
        (date_str,),
    ):
        slots.setdefault(s["block_id"], []).append(s)
    out = {}
    for b in blocks:
        label = b["block_label"]
        name = (b["name"] or "").strip() or themes.get(label, "")
        plan = (b["plan_text"] or "").strip()
        lines = [
            f"{'✓' if s['done'] else '·'} {s['start_time']} {' '.join(s['do_text'].split())}"
            for s in slots.get(b["id"], []) if (s["do_text"] or "").strip()
        ]
        if not (name or plan or lines):
            continue
        # 제목은 블록 이름 → 계획 첫 줄 → 첫 칸 할 일 순으로 고른다(앞의 '✓ 07:30 ' 8글자는 뗀다).
        title = name or (plan.splitlines()[0] if plan else lines[0][8:])
        parts = []
        if plan:
            parts.append("계획\n" + plan)
        if lines:
            parts.append("30분 칸\n" + "\n".join(lines))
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
                "SELECT * FROM block_export WHERE date = ?", (date_str,)
            )
        }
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
