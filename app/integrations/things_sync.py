# 슬롯에 꽂아 둔 Things3 할 일과 슬롯의 완료 표시를 양쪽으로 맞추는 모듈
"""규칙 세 가지.

1. 6block → Things3 · 한 할 일을 꽂은 그날의 슬롯 중 '가장 늦은 칸'이 완료되면 Things3 에서도
   완료하고, 그 칸의 체크를 풀면 Things3 에서 다시 연다. 할 일 하나를 여러 칸에 걸쳐 하는
   경우 첫 칸만 체크했다고 끝난 일이 되면 안 되고, 앞 칸에서 못 하고 뒤 칸에서 끝낸 경우에는
   비어 있는 앞 칸이 완료를 막으면 안 되기 때문이다.
2. Things3 → 6block · Things3 에서 완료로 '바뀐 순간' 한 번만, 그 할 일을 꽂은 오늘 슬롯 중
   이미 시작한 칸을 완료로 체크한다. 아직 오지 않은 칸은 하지도 않은 시간이라 두고,
   상태가 그대로일 때는 손대지 않는다(사람이 푼 체크를 폴링이 되돌리지 않게).
3. 보내지 못한 것은 장부(things_link.want_done)에 남겨 두었다가 다음 폴링 때 다시 보낸다.
"""
import threading
import time
from datetime import datetime

from app.common import KST
from app.db import get_conn
from app.integrations import things

_RETRY_SECONDS = 120
_PULL_TTL = 20          # 초. 탭을 여러 개 열어 두어도 Things3 를 이보다 자주 부르지 않는다.
_flush_lock = threading.Lock()
_pull_lock = threading.Lock()
_last_pull = {"at": 0.0}


def _now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def all_done(conn, date_str: str, things_id: str) -> bool:
    """그날 이 할 일을 꽂은 슬롯 중 '가장 늦은 칸'이 완료인지.

    예전에는 꽂은 칸이 모두 완료여야 했는데, 13:00 에 하려다 못 하고 15:10 에 끝낸 날은
    13:00 칸이 빈 채로 남아 Things3 가 끝내 완료되지 않았다. 마지막 칸을 체크했다는 것은
    그 일을 마쳤다는 뜻이고, 여러 칸에 나눠 하는 일은 여전히 마지막 칸까지 가야 완료된다.
    """
    row = conn.execute(
        "SELECT done FROM slots WHERE date = ? AND things_id = ? "
        "ORDER BY start_time DESC, slot_index DESC LIMIT 1", (date_str, things_id),
    ).fetchone()
    return bool(row and row["done"])


def link(conn, things_id: str, seen_done: bool | None = None):
    """할 일을 장부에 올린다. 지금 Things3 쪽 상태(seen_done)를 알면 함께 적는다.

    보낼 것이 남아 있는 할 일은 상태를 덮어쓰지 않는다(보낸 뒤에 맞춰진다).
    """
    conn.execute(
        "INSERT INTO things_link (things_id, seen_done, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(things_id) DO NOTHING",
        (things_id, int(bool(seen_done)), _now()),
    )
    if seen_done is not None:
        conn.execute(
            "UPDATE things_link SET seen_done = ?, updated_at = ? "
            "WHERE things_id = ? AND want_done IS NULL",
            (int(seen_done), _now(), things_id),
        )


def slot_toggled(conn, date_str: str, things_id: str, was_all_done: bool) -> bool:
    """슬롯 체크를 바꾼 뒤에 부른다. '모두 완료' 여부가 뒤집혔으면 보낼 것으로 적는다."""
    now_all = all_done(conn, date_str, things_id)
    if now_all == was_all_done:
        return False
    link(conn, things_id)
    conn.execute(
        "UPDATE things_link SET want_done = ?, retry_at = 0, error = '', updated_at = ? "
        "WHERE things_id = ?",
        (int(now_all), _now(), things_id),
    )
    return True


def flush(*, force: bool = False) -> int:
    """보낼 것으로 적어 둔 완료 상태를 Things3 에 보낸다. 보낸 건수를 돌려준다."""
    if not things.enabled():
        return 0
    if not _flush_lock.acquire(blocking=False):
        return 0            # 다른 요청이 보내는 중이면 그쪽에 맡긴다
    sent = 0
    try:
        with get_conn() as conn:
            jobs = conn.execute(
                "SELECT things_id, want_done FROM things_link "
                "WHERE want_done IS NOT NULL AND (? OR retry_at <= ?) LIMIT 20",
                (force, int(time.time())),
            ).fetchall()
        for job in jobs:
            result = things.set_completed(job["things_id"], bool(job["want_done"]))
            with get_conn() as conn:
                # AppleScript 가 도는 동안 체크가 또 바뀌었으면(want_done 이 달라졌으면)
                # 그 새 값을 지우지 않고 남겨 다음 차례에 보낸다.
                guard = (job["things_id"], job["want_done"])
                if result == "ok":
                    conn.execute(
                        "UPDATE things_link SET seen_done = want_done, want_done = NULL, "
                        "error = '', retry_at = 0, updated_at = ? "
                        "WHERE things_id = ? AND want_done = ?", (_now(), *guard),
                    )
                    sent += 1
                elif result == "missing":
                    conn.execute(
                        "UPDATE things_link SET want_done = NULL, retry_at = 0, updated_at = ?, "
                        "error = 'Things3에서 찾을 수 없는 할 일' "
                        "WHERE things_id = ? AND want_done = ?", (_now(), *guard),
                    )
                else:
                    conn.execute(
                        "UPDATE things_link SET error = 'Things3 반영 실패', retry_at = ?, "
                        "updated_at = ? WHERE things_id = ? AND want_done = ?",
                        (int(time.time()) + _RETRY_SECONDS, _now(), *guard),
                    )
    finally:
        _flush_lock.release()
    return sent


def flush_later():
    """저장 응답을 붙잡지 않도록 뒤에서 보낸다(AppleScript 한 번이 0.5초쯤 걸린다)."""
    threading.Thread(target=flush, daemon=True).start()


def pull(date_str: str, *, force: bool = False) -> int:
    """Things3 에서 완료로 바뀐 할 일을 그날 슬롯에 반영한다. 체크한 슬롯 수를 돌려준다."""
    if not things.enabled():
        return 0
    if not _pull_lock.acquire(blocking=False):
        return 0
    try:
        if not force and (time.monotonic() - _last_pull["at"]) < _PULL_TTL:
            return 0
        with get_conn() as conn:
            ids = [
                r["things_id"] for r in conn.execute(
                    "SELECT DISTINCT s.things_id FROM slots s "
                    "LEFT JOIN things_link l ON l.things_id = s.things_id "
                    "WHERE s.date = ? AND s.things_id IS NOT NULL AND l.want_done IS NULL",
                    (date_str,),
                )
            ]
        if not ids:
            return 0
        found = things.statuses(ids)
        if found is None:
            return 0        # Things3 를 못 불렀다. 다음 폴링에서 다시 본다.
        _last_pull["at"] = time.monotonic()
        now_hhmm = datetime.now(KST).strftime("%H:%M")
        checked = 0
        with get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for things_id, stat in found.items():
                if stat == "missing":
                    continue
                link(conn, things_id)
                row = conn.execute(
                    "SELECT seen_done, want_done FROM things_link WHERE things_id = ?",
                    (things_id,),
                ).fetchone()
                if row["want_done"] is not None:
                    continue        # 상태를 읽는 사이에 6block 쪽에서 바꿨다. 그쪽이 먼저다.
                done = stat == "completed"
                if done == bool(row["seen_done"]):
                    continue
                if done:
                    checked += conn.execute(
                        "UPDATE slots SET done = 1, updated_at = ? "
                        "WHERE date = ? AND things_id = ? AND done = 0 AND start_time <= ?",
                        (_now(), date_str, things_id, now_hhmm),
                    ).rowcount
                conn.execute(
                    "UPDATE things_link SET seen_done = ?, updated_at = ? WHERE things_id = ?",
                    (int(done), _now(), things_id),
                )
        return checked
    finally:
        _pull_lock.release()


def sync_today(date_str: str):
    """오늘 화면 폴링 때 한 번 부른다. 밀린 것을 보내고, Things3 쪽 변화를 받아 온다."""
    try:
        flush()
        pull(date_str)
    except Exception:
        pass        # 맞추기가 실패해도 일정·할 일 목록은 그대로 보여 준다


def pending_count() -> int:
    """아직 Things3 에 못 보낸 건수(상태판용)."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM things_link WHERE want_done IS NOT NULL"
        ).fetchone()[0]
