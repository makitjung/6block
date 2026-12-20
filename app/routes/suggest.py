# 옛 제안함 주소(/suggest): 제안은 GTD 탭의 '제안' 묶음에서 처리하므로 그쪽으로 보낸다
from fastapi import APIRouter
from fastapi.responses import RedirectResponse

router = APIRouter()


@router.get("/suggest")
def suggest_view():
    return RedirectResponse("/gtd?g=suggest", status_code=307)
