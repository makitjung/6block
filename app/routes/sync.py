# 연동 승인함 탭(/sync): 연동 엔진이 대기열에 넣은 새 배치·쪼개기 제안을 승인하거나 거절한다(반영은 실행기가 다음 회차에)
import json

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app import config
from app.common import templates
from app.integrations import sync_apply

router = APIRouter()


def _conn():
    # 부를 때마다 경로를 계산한다(시험에서 config.DB_PATH 를 임시 폴더로 바꾸면 따라간다)
    return sync_apply.pending_conn(config.DB_PATH.parent / "sync.db")


def _write_live() -> bool:
    """서버에는 쓰기 환경값이 없으므로, 5분 작업이 최근 쓰기 모드로 돌았는지로 판단한다."""
    return sync_apply.live_mode(config.DB_PATH.parent / "sync_shadow_latest.json") == "apply"


@router.get("/sync")
def sync_view(request: Request, msg: str = ""):
    conn = _conn()
    try:
        new = [dict(r) for r in conn.execute(
            "SELECT * FROM sync_pending WHERE status = 'new' ORDER BY id")]
        for r in new:
            r["slots"] = json.loads(r["action"]).get("detail", {}).get("slots") or []
        recent = [dict(r) for r in conn.execute(
            "SELECT * FROM sync_pending WHERE status NOT IN ('new', 'stale') ORDER BY decided_at DESC LIMIT 20")]
    finally:
        conn.close()
    return templates.TemplateResponse(request, "sync_pending.html", {
        "new": new, "recent": recent, "msg": msg,
        "write_on": _write_live(), "exec_kinds": sync_apply.APPROVAL_KINDS_EXEC})


def _decide(pid: int, status: str) -> bool:
    conn = _conn()
    try:
        # 'new' 인 것만 바꾼다. 두 번 눌러도, 그 사이 낡은 제안(stale)이 되었어도 한 번만 처리된다
        cur = conn.execute("UPDATE sync_pending SET status = ?, decided_at = datetime('now', 'localtime') "
                           "WHERE id = ? AND status = 'new'", (status, pid))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


@router.post("/sync/approve/{pid}")
def sync_approve(pid: int):
    ok = _decide(pid, "approved")
    msg = ("승인했습니다. 5분 안에 반영됩니다" if _write_live() else
           "승인했습니다. 연동 쓰기가 아직 꺼져 있어, 켠 뒤 반영됩니다") if ok else "이미 처리된 제안입니다"
    return RedirectResponse(f"/sync?msg={msg}", status_code=303)


@router.post("/sync/reject/{pid}")
def sync_reject(pid: int):
    ok = _decide(pid, "rejected")
    return RedirectResponse(f"/sync?msg={'안 하기로 했습니다' if ok else '이미 처리된 제안입니다'}", status_code=303)
