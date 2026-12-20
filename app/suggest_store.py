# 할 일 제안함 저장소(~/6block-data/suggest.db): 엔진이 넣고 GTD 탭 제안 묶음이 수락·거절을 적는다. 표준 라이브러리만 쓴다
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
SCHEMA = """
CREATE TABLE IF NOT EXISTS suggestion (
    id INTEGER PRIMARY KEY,
    made_date TEXT NOT NULL,          -- 제안한 날 YYYY-MM-DD
    title TEXT NOT NULL,              -- 할 일 한 줄
    reason TEXT,                      -- 왜 지금인지(근거)
    source TEXT,                      -- 어느 기록에서(캘린더·Things·장기표·Record·카톡)
    when_hint TEXT,                   -- 언제 하면 좋을지(YYYY-MM-DD 또는 빈 값)
    status TEXT NOT NULL DEFAULT 'new',   -- new | accepted | rejected
    decided_at TEXT,
    key TEXT NOT NULL UNIQUE,         -- 중복·거절 기억용(제목을 다듬은 값)
    check_only TEXT NOT NULL DEFAULT ''   -- 확인만 하면 되는 일인가: yes(확실) | maybe(애매, 매킷이 고름) | ''(실제 할 일)
);
CREATE INDEX IF NOT EXISTS idx_suggestion_status ON suggestion(status, made_date);
"""


def norm_key(title: str) -> str:
    # 띄어쓰기·문장부호를 빼고 소문자로: '서류 준비하기' 와 '서류준비하기' 를 같은 제안으로 본다
    return re.sub(r"[\W_]+", "", (title or "").lower())


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if "check_only" not in {r[1] for r in conn.execute("PRAGMA table_info(suggestion)")}:
        conn.execute("ALTER TABLE suggestion ADD COLUMN check_only TEXT NOT NULL DEFAULT ''")   # 2026-12-20 전 DB
        conn.commit()
    return conn


CHECK_MAP = {"확실": "yes", "애매": "maybe"}   # 엔진 답의 check 값 → check_only


def add(conn, made_date: str, items: list[dict]) -> int:
    """새 제안을 넣는다. 예전에 같은 제목(거절 포함)이 있었으면 건너뛴다. 넣은 수 반환."""
    n = 0
    for it in items:
        title = (it.get("title") or "").strip()[:200]
        key = norm_key(title)
        if not key:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO suggestion (made_date, title, reason, source, when_hint, key, check_only) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (made_date, title, (it.get("reason") or "")[:500], (it.get("source") or "")[:60],
             (it.get("when") or "")[:10], key, CHECK_MAP.get(str(it.get("check") or "").strip(), "")))
        n += cur.rowcount
    conn.commit()
    return n


def decide(conn, sid: int, status: str) -> bool:
    if status not in ("accepted", "rejected"):
        return False
    cur = conn.execute(
        "UPDATE suggestion SET status = ?, decided_at = ? WHERE id = ? AND status = 'new'",
        (status, datetime.now(KST).isoformat(timespec="seconds"), sid))
    conn.commit()
    return cur.rowcount == 1


def history(conn, days: int = 60) -> list[dict]:
    # 엔진에게 '이미 제안했거나 거절한 것'을 알려 주는 용도
    since = (datetime.now(KST) - timedelta(days=days)).date().isoformat()
    return [dict(r) for r in conn.execute(
        "SELECT title, status FROM suggestion WHERE made_date >= ? ORDER BY id DESC LIMIT 80", (since,))]


def restore(conn, sid: int) -> bool:
    """수락·거절을 되돌려 다시 '새 제안'으로(GTD 탭의 되돌리기에서만 쓴다)."""
    cur = conn.execute(
        "UPDATE suggestion SET status = 'new', decided_at = NULL WHERE id = ? AND status <> 'new'", (sid,))
    conn.commit()
    return cur.rowcount == 1
