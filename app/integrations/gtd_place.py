# GTD 상담창의 6블록 칸 배치: 연동 엔진의 허용 칸·빈 칸 규칙(sync_engine)·칸 쓰기(sync_apply)·승인함 표를 그대로 불러 쓰는 얇은 연결
"""새 규칙은 두지 않는다. 후보는 se.free_slots + se.plan_placement(상담 확정 배치 sync_consult.propose 와 같은 계산),
쓰기는 sa._place(서버 API /save/field·/slot/things, expected 검사), 잠금은 연동 5분 회차·상담 확정과 같은 sync.lock.
"""
from __future__ import annotations

import fcntl
import json
import time
from datetime import date, datetime, timedelta

from app import config
from app.common import KST
from app.integrations import sync_apply as sa
from app.integrations import sync_engine as se

OPTIONS = 3            # 고를 칸 후보 수
LOCK_WAIT = 20         # 초: 연동 회차가 도는 중이면 이만큼 기다린다


def _blocks_db():
    return config.DB_PATH


def _sync_db():
    return config.DB_PATH.parent / "sync.db"


def need_of(tags) -> tuple[int, str]:
    """Things 태그 → (30분 칸 수, B 태그). 30m·1h·2h 가 없으면 1칸(연동 엔진과 같은 규칙)."""
    tg = [t.strip() for t in (tags.split(",") if isinstance(tags, str) else (tags or []))]
    return next((se.DUR_TAGS[t] for t in tg if t in se.DUR_TAGS), 1), next((t for t in tg if t in se.CORE), "")


def read_world(first: date, now: datetime, use_cal: bool = True):
    end = first + timedelta(days=se.SEARCH_DAYS)
    se.read_forbidden(_blocks_db())
    slots = se.read_slots(_blocks_db(), now.date(), end)
    events = (se.read_events(now.date(), end) + se.read_work_events(now.date(), end)) if use_cal else []
    return slots, events


def options(title: str, tags, day: str = "", now: datetime | None = None, use_cal: bool = True,
            block: str = "") -> dict:
    """그 날(없으면 오늘)부터 허용 빈 칸 후보를 최대 3개. 후보마다 첫 칸이 다르다. block 을 주면 B 태그 대신 그 블록만."""
    now = now or datetime.now(KST)
    first = max(date.fromisoformat(day), now.date()) if day else now.date()
    slots, events = read_world(first, now, use_cal)
    free = se.free_slots(slots, events, now)
    n, btag = need_of(tags)
    btag = block or btag
    task = {"title": title, "slots_needed": n, "btag": btag}
    out, taken = [], set()
    for _ in range(OPTIONS):
        plan = se.plan_placement(task, free, first.isoformat(), taken)
        if not plan:
            break
        out.append(plan)
        taken.add(plan[0]["slot"])      # 다음 후보는 첫 칸을 다른 자리로
    return {"options": out, "need": n, "btag": btag, "from": first.isoformat(),
            "work_cal": bool(se._work_ok) or not use_cal}


def pending(tid: str) -> list[dict]:
    """이 할 일에 걸린 승인 대기 배치안(연동 승인함 표)."""
    p = _sync_db()
    if not p.exists():
        return []
    conn = sa.pending_conn(p)
    try:
        rows = conn.execute("SELECT id, kind, title, reason, action FROM sync_pending "
                            "WHERE status = 'new' AND key = ? ORDER BY id", (tid,)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        det = json.loads(r["action"]).get("detail", {})
        out.append({"pid": r["id"], "kind": r["kind"], "reason": r["reason"] or "",
                    "slots": det.get("slots") or [], "date": det.get("date") or ""})
    return out


def pending_count() -> int:
    p = _sync_db()
    if not p.exists():
        return 0
    conn = sa.pending_conn(p)
    try:
        return conn.execute("SELECT COUNT(*) FROM sync_pending WHERE status = 'new'").fetchone()[0]
    finally:
        conn.close()


class _Lock:
    """연동 5분 회차·상담 확정(sync_consult --commit)과 같은 잠금 파일. 오래 기다리지 않는다."""

    def __enter__(self):
        self.f = open(_sync_db().with_suffix(".lock"), "w")
        end = time.time() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() > end:
                    self.f.close()
                    raise sa.WriteError("연동 5분 회차가 도는 중입니다. 잠시 뒤 다시 눌러 주세요.") from None
                time.sleep(0.5)

    def __exit__(self, *a):
        self.f.close()


def place(tid: str, title: str, tags, keys: list[str], writer, ensure_day=None) -> list[dict]:
    """고른 칸(slot_key 목록)에 할 일을 넣는다. 칸 글은 연동 엔진과 같은 조각 글(제목 (i/n)).
    쓰기 직전에 다시 읽어 허용 칸·빈 칸인지 보고, 하나라도 아니면 아무것도 쓰지 않는다."""
    n, _ = need_of(tags)
    if not keys or len(keys) != n or len(set(keys)) != n:
        raise sa.WriteError(f"이 할 일은 {n}칸이 필요합니다.")
    days = sorted({k.split("/")[0] for k in keys})
    with _Lock():
        if ensure_day:
            for d in days:
                ensure_day(d)       # 그 날 칸이 아직 없으면 6블록이 만든다(그 날 화면을 연 것과 같음)
        se.read_forbidden(_blocks_db())
        slots = se.read_slots(_blocks_db(), date.fromisoformat(days[0]), date.fromisoformat(days[-1]))
        by_key = {se.slot_key(s): s for s in slots}
        for k in keys:
            s = by_key.get(k)
            if not s or not se.allowed(s):
                raise sa.WriteError(f"{k} 은 넣을 수 있는 칸이 아닙니다.")
        texts = se.pieces_of({"title": title, "slots_needed": n})
        plan = [{"slot": k, "slot_id": by_key[k]["id"], "start": by_key[k]["start"], "end": by_key[k]["end"],
                 "text": t} for k, t in zip(sorted(keys), texts)]
        sa._place(writer, by_key, plan, tid)
    return plan


def unplace(tid: str, keys: list[str], writer) -> list[str]:
    """되돌리기: 그 칸이 아직 이 할 일로 꽂혀 있으면 비운다(그사이 다른 글로 바뀐 칸은 두고 알린다)."""
    days = sorted({k.split("/")[0] for k in keys})
    left = []
    with _Lock():
        slots = se.read_slots(_blocks_db(), date.fromisoformat(days[0]), date.fromisoformat(days[-1]))
        by_key = {se.slot_key(s): s for s in slots}
        for k in keys:
            s = by_key.get(k)
            if not s or s["things_id"] != tid:
                left.append(k)
                continue
            writer.put_text(s, "", s["text"])     # 글을 비우면 서버가 Things 연결도 끊는다
    return left


def label(plan: list[dict]) -> str:
    """'12/21(일) B3 13:30~14:00' 처럼 사람이 읽는 칸 이름(여러 칸이면 '외 n칸')."""
    p = plan[0]
    d, b = p["slot"].split("/")[:2]
    x = date.fromisoformat(d)
    s = f"{x.month}/{x.day}({'월화수목금토일'[x.weekday()]}) {b} {p['start']}~{p['end']}"
    return s + (f" 외 {len(plan) - 1}칸" if len(plan) > 1 else "")
