# 칸에 놓거나 GTD 회차에 올리지 않을 '확인만 하는 일'(도서 반납일 알림, Things 태그 '확인용')을 가리는 공용 판별(연동 엔진·GTD 탭이 함께 씀)
import json
from pathlib import Path

CHECK_TAG = "확인용"
# ~/dev/library-loans 가 Things Today 에 넣는 '책 반납일정'(제목 또는 그 앱이 기억한 id)
LIBRARY_TITLE = "책 반납일정"
LIBRARY_STATE = Path.home() / "dev/library-loans/state.json"


def library_ids() -> set:
    try:
        tid = json.loads(LIBRARY_STATE.read_text(encoding="utf-8")).get("task_id")
    except (OSError, ValueError, AttributeError):
        return set()
    return {tid} if tid else set()


def _tags(x: dict) -> list:
    t = x.get("tags") or []
    return [s.strip() for s in t.split(",")] if isinstance(t, str) else list(t)


def is_check_only(x: dict, ids: set) -> bool:
    """x 는 {'id' 또는 'uuid', 'title', 'tags'(목록이나 쉼표 글)}. ids 는 library_ids() 값."""
    return ((x.get("title") or "").strip() == LIBRARY_TITLE or (x.get("id") or x.get("uuid")) in ids
            or CHECK_TAG in _tags(x))
