# 하루 8블록(코어 6 + 버퍼 2)과 30분 슬롯, 카테고리, 외부 연동 환경값을 정의하는 설정 파일
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# 프로젝트 루트의 .env에서 시크릿(구글 캘린더 비공개 주소 등)을 읽는다. 없으면 무시.
load_dotenv(PROJECT_ROOT / ".env")

DB_PATH = Path.home() / "6block-data" / "blocks.db"
BACKUP_DIR = Path.home() / "6block-data" / "backups"


def _detect_cloud_dir() -> Path:
    """OneDrive 오프사이트 백업 루트. SIXBLOCK_CLOUD_DIR 로 지정, 없으면 OneDrive 자동 탐지(맥 교체 대비)."""
    env = os.environ.get("SIXBLOCK_CLOUD_DIR", "").strip()
    if env:
        return Path(env)
    base = Path.home() / "Library" / "CloudStorage"
    sub = Path("0.개발&전산") / "AI_data" / "6block"
    for name in ("OneDrive-개인", "OneDrive-Personal"):
        if (base / name).exists():
            return base / name / sub
    matches = sorted(base.glob("OneDrive-*"))
    if matches:
        return matches[0] / sub
    return Path.home() / "AI_data" / "6block"


CLOUD_DIR = _detect_cloud_dir()
CLOUD_BACKUP_DIR = CLOUD_DIR / "backups"

# 구글 캘린더 iCal 주소. 계획=GCAL_ICAL_URL(노랑), 모임/여행=GCAL_ICAL_URL_2(빨강).
GCAL_ICAL_URL = os.getenv("GCAL_ICAL_URL", "").strip()
GCAL_ICAL_URL_2 = os.getenv("GCAL_ICAL_URL_2", "").strip()

# 고민/감상을 쓰는 구글 캘린더('고민/결심'). 서비스계정 키로 이벤트를 생성한다.
# GCAL_WRITE_CALENDAR_ID = 그 캘린더 ID(...@group.calendar.google.com),
# GCAL_SA_KEYFILE = 서비스계정 JSON 키 경로. 둘 다 비우면 캘린더 쓰기만 비활성.
GCAL_WRITE_CALENDAR_ID = os.getenv("GCAL_WRITE_CALENDAR_ID", "").strip()
GCAL_SA_KEYFILE = os.getenv("GCAL_SA_KEYFILE", "").strip()

# 오늘 탭에서 만든 '일정'을 쓰는 구글 캘린더(보통 계획 캘린더). 같은 서비스계정으로 쓰며,
# 그 캘린더를 서비스계정 이메일에 '변경 권한'으로 공유해야 동작한다. 비우면 일정 쓰기만 비활성.
GCAL_WRITE_EVENTS_CALENDAR_ID = os.getenv("GCAL_WRITE_EVENTS_CALENDAR_ID", "").strip()

# 오늘 '달성'을 종일 이벤트로 쓰는 '성과' 캘린더. 같은 서비스계정으로 쓰며,
# 그 캘린더를 서비스계정 이메일에 '변경 권한'으로 공유해야 동작한다. 비우면 성과 쓰기만 비활성.
GCAL_WRITE_ACHIEVE_CALENDAR_ID = os.getenv("GCAL_WRITE_ACHIEVE_CALENDAR_ID", "").strip()

# 코어 블록(B1~B6)의 이름·계획·30분 칸 할 일을 시간 이벤트로 내보내는 '블록' 캘린더.
# 같은 서비스계정으로 쓰며, 전용 캘린더를 만들어 '변경 권한'으로 공유해야 한다. 비우면 내보내기 꺼짐.
GCAL_WRITE_BLOCKS_CALENDAR_ID = os.getenv("GCAL_WRITE_BLOCKS_CALENDAR_ID", "").strip()

# 캘린더별 이름·색. url이 빈 것은 제외한다. color는 style.css의 --cal-* 토큰과 일치.
GCAL_CALENDARS = [
    c
    for c in (
        {"name": "계획", "color": "yellow", "url": GCAL_ICAL_URL},
        {"name": "모임/여행", "color": "red", "url": GCAL_ICAL_URL_2},
    )
    if c["url"]
]

# CSRF 방어에서 추가로 허용할 출처(호스트[:포트]). 평소엔 비워 둔다. 리버스 프록시나
# 다른 도메인으로 접속해 POST가 403이 되면 그 호스트를 쉼표로 구분해 넣는다.
# 예) SIXBLOCK_ALLOWED_ORIGINS=6block.example.com,100.64.0.5:8000
ALLOWED_ORIGINS = {
    h.strip().lower()
    for h in os.getenv("SIXBLOCK_ALLOWED_ORIGINS", "").split(",")
    if h.strip()
}

# 선택적 AI 연결(자동 세분화·개선점 문장 생성). OpenAI 호환 chat/completions 엔드포인트를 쓴다.
# 키는 보안상 .env(AI_API_KEY)에만 두고, 주소·모델은 설정 탭에서 덮어쓸 수 있다(app_settings).
# 셋 중 하나라도 비면 AI는 비활성이고 규칙기반으로만 동작한다.
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_BASE_URL = os.getenv("AI_BASE_URL", "").strip()   # 예: https://api.deepseek.com/v1
AI_MODEL = os.getenv("AI_MODEL", "").strip()          # 예: deepseek-chat

# (block_label, is_core, start, end)
DAY_BLOCKS = [
    ("B1",   True,  "07:30", "09:30"),
    ("B2",   True,  "09:30", "11:30"),
    ("점심", False, "11:30", "12:30"),
    ("B3",   True,  "12:30", "14:30"),
    ("B4",   True,  "14:30", "16:30"),
    ("저녁", False, "16:30", "19:00"),
    ("B5",   True,  "19:00", "21:00"),
    ("B6",   True,  "21:00", "23:00"),
]

# 기본 구분 이름(시드용). 색은 아래 CAT_TONE의 톤 키로만 정해지고 --tone-* 변수로 칠한다.
CATEGORIES = ["코어", "점검", "업무", "모임", "휴식", "기타"]

# 카테고리 이름 → 색 톤. 코어 파랑, 점검 녹색, 약속 빨강, 업무·휴식·기타 검정.
CAT_TONE = {
    "코어": "blue", "점검": "green",
    "모임": "red", "약속": "red",
    "업무": "black", "휴식": "black", "기타": "black",
}


def cat_tone(name: str) -> str:
    """카테고리 이름의 기본 색 톤을 돌려준다(신규 시드·폴백용). 모르면 black."""
    return CAT_TONE.get(name, "black")


# 구분 색 팔레트(키 → 한글 이름). 각 키는 style.css의 --tone-* 토큰과 1:1로 대응한다.
# 설정 탭에서 카테고리 색을 이 중 하나로 고른다.
TONES = [
    ("blue", "파랑"), ("green", "녹색"), ("red", "빨강"), ("black", "검정"),
    ("yellow", "노랑"), ("orange", "주황"), ("purple", "보라"), ("teal", "청록"),
]
TONE_KEYS = {k for k, _name in TONES}

# 장기플랜 영역 기본값(lt_area 시드용). 첨부 엑셀의 중장기계획 영역을 따른다.
LT_AREAS = ["프로젝트", "투자", "학습", "여가", "기타"]


# 장기 영역에 자동으로 배정할 색 순서. 막대에 칠했을 때 서로 잘 구분되는 색을 앞에 둔다
# (검정은 회색 막대가 돼 눈에 띄지 않으므로 맨 뒤로 미룬다). 설정에서 언제든 바꿀 수 있다.
AREA_TONE_ORDER = ["blue", "green", "orange", "purple", "teal", "red", "yellow", "black"]


def area_tone(order: int) -> str:
    """장기 영역의 기본 색 톤. 표시 순서대로 팔레트를 돌려 쓴다(색이 겹치지 않게)."""
    return AREA_TONE_ORDER[order % len(AREA_TONE_ORDER)]


# 코어블록 라벨(B1~B6). 장기 간트의 행이 되고, 항목의 block_label 로도 저장된다.
CORE_BLOCKS = [label for label, is_core, _s, _e in DAY_BLOCKS if is_core]

# 알람 음원 목록(키 → 화면 이름). 소리는 파일 없이 app.js의 SOUNDS가 만들며 키가 1:1로 맞다.
ALARM_SOUNDS = [
    ("chord", "화음"),
    ("bell", "종소리"),
    ("gong", "낮은 울림"),
    ("beep", "비프 반복"),
    ("rise", "올라가는 음"),
]
# 알람 길이 선택값(초). 문자열로 두어 설정값과 그대로 비교한다.
ALARM_SECS = ["1.0", "1.5", "2.0", "2.5", "3.0", "4.0", "5.0"]

# 동작 설정 기본값(app_settings 시드·폴백용). 키 → 기본값(문자열).
DEFAULT_SETTINGS = {
    "start_view": "today",      # 시작 화면: today | week
    "default_theme": "light",   # 기본 테마: light | dark
    "pomo_auto": "0",           # 포모도로 자동 모드 기본값(0/1)
    "pomo_end_alarm": "1",      # 집중 25분 종료 알람(0/1)
    "pomo_start_sound": "chord",  # 집중 시작 음원: chord|bell|gong|beep|rise
    "pomo_start_sec": "2.5",      # 집중 시작 알람 길이(초)
    "pomo_end_sound": "bell",     # 집중 종료 음원
    "pomo_end_sec": "2.5",        # 집중 종료 알람 길이(초)
    "collapse_blocks": "1",     # 오늘 화면 '현재 블록만 보기' 기본값(0/1)
    "show_location": "1",       # 오늘 블록 장소 콤보박스 표시(0/1)
    "show_did": "1",            # 슬롯 '한'(실제로 한 일) 버튼 표시(0/1)
    "show_reflect": "0",        # 슬롯 '고민' 버튼 표시(0/1)
    "show_slot_play": "0",      # 슬롯 '▶'(포모도로 시작) 버튼 표시(0/1)
    "show_inbox": "0",          # 오늘 탭 빠른 수집함 표시(0/1). 주간 탭에는 수집함이 없다.
    "show_reflect_tab": "0",    # 메뉴에 고결감 탭 표시(0/1). 2026-12-20 안 써서 숨김. 끄면 메뉴에서만 빠지고 /reflect 주소는 그대로 열린다.
    "weekday_concepts": "",     # 요일별 컨셉 7칸(JSON 배열, 0=월 ~ 6=일)
    # 화면에 안 보이게 할 Things3 할일 제목(쉼표로 여러 개). 매일 뜨는 점검용 항목처럼
    # 목록에 늘 있지만 볼 필요가 없는 것을 걸러 낸다. 제목이 정확히 같은 것만 걸린다.
    "hide_task_titles": "체크/잡일(2분)",
    "ai_base_url": "",          # AI 연결 base URL(설정 탭에서 입력, .env AI_BASE_URL 대체 가능)
    "ai_model": "",             # AI 모델 이름(설정 탭에서 입력, .env AI_MODEL 대체 가능)
    "gtd_model": "sonnet",      # GTD 검토 상담에 쓰는 Claude 모델(구독 한도, claude -p): sonnet | opus | haiku
}


def hhmm_to_min(hhmm: str) -> int:
    """'HH:MM' 문자열을 자정 기준 분으로 변환."""
    return int(hhmm[:2]) * 60 + int(hhmm[3:5])


def slots_for_day(blocks=None):
    """하루 슬롯 리스트. (slot_index, block_label, start_time, end_time).

    코어 블록은 30분(포모도로) 단위로 나누고, 점심·저녁 같은 버퍼 블록은
    나누지 않고 한 칸으로 둔다(식사·휴식·운동은 포모도로로 쪼개지 않는다).
    blocks 를 주면(설정에서 시간 편집한 효과적 8블록) 그 시간대로 슬롯을 만든다.
    없으면 기본 DAY_BLOCKS 를 쓴다.
    """
    out = []
    idx = 0
    for label, core, start, end in (blocks if blocks is not None else DAY_BLOCKS):
        cur = hhmm_to_min(start)
        end_min = hhmm_to_min(end)
        while cur < end_min:
            nxt = cur + 30 if core else end_min
            out.append(
                (
                    idx,
                    label,
                    f"{cur//60:02d}:{cur%60:02d}",
                    f"{nxt//60:02d}:{nxt%60:02d}",
                )
            )
            idx += 1
            cur = nxt
    return out


# 주간 KPI 분모를 설정에서 파생한다(블록 구성을 바꾸면 통계가 자동으로 맞춰진다).
# 기록된 시간 분모는 요일마다 블록 시간이 다를 수 있어 main.py가 7일치를 직접 센다.
WEEK_CORE_BLOCKS = sum(1 for _l, is_core, _s, _e in DAY_BLOCKS if is_core) * 7
