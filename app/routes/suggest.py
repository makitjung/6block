# 제안함 탭: 엔진(scripts/suggest_engine.py)이 만든 할 일 제안을 보고 Things Inbox 로 수락하거나 거절한다
import threading

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app import config, suggest_store
from app.common import templates
from app.integrations import things

router = APIRouter()
# 서버는 프로세스 하나다. 수락·거절을 한 줄로 세워, 같은 제안을 두 번 눌러 Things 에 두 번 들어가거나
# 거절과 수락이 엇갈리는 일을 막는다(Codex 검토 1회차 지적).
_LOCK = threading.Lock()


def _conn():
    # 경로를 부를 때마다 계산한다(시험에서 config.DB_PATH 를 임시 폴더로 바꾸면 따라간다)
    return suggest_store.connect(config.DB_PATH.parent / "suggest.db")


@router.get("/suggest")
def suggest_view(request: Request, msg: str = ""):
    conn = _conn()
    try:
        new = [dict(r) for r in conn.execute(
            "SELECT * FROM suggestion WHERE status = 'new' ORDER BY made_date DESC, id")]
        done = [dict(r) for r in conn.execute(
            "SELECT * FROM suggestion WHERE status <> 'new' ORDER BY decided_at DESC LIMIT 20")]
    finally:
        conn.close()
    return templates.TemplateResponse(request, "suggest.html",
                                      {"new": new, "done": done, "msg": msg, "active": "suggest"})


@router.post("/suggest/{sid}/accept")
def suggest_accept(sid: int):
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT title FROM suggestion WHERE id = ? AND status = 'new'", (sid,)).fetchone()
            if not row:
                return RedirectResponse("/suggest?msg=이미 처리된 제안입니다", status_code=303)
            # Things 에 먼저 넣고, 성공했을 때만 수락으로 적는다(실패하면 제안이 그대로 남는다)
            if not things.add_todo(row["title"]):
                return RedirectResponse("/suggest?msg=Things 추가 실패, 다시 눌러 주세요", status_code=303)
            suggest_store.decide(conn, sid, "accepted")
        finally:
            conn.close()
    return RedirectResponse("/suggest?msg=Things Inbox 에 넣었습니다", status_code=303)


@router.post("/suggest/{sid}/reject")
def suggest_reject(sid: int):
    with _LOCK:
        conn = _conn()
        try:
            suggest_store.decide(conn, sid, "rejected")
        finally:
            conn.close()
    return RedirectResponse("/suggest", status_code=303)
