# 브라우저로 눈으로 확인할 때 쓰는 격리 서버. 임시 DB·임시 .env·외부연동 끔으로 띄운다.
# 운영 DB(~/6block-data)와 8000 포트는 절대 건드리지 않는다.
# 실행 · .venv/bin/python tests/serve_isolated.py   (포트는 SIXBLOCK_TEST_PORT, 기본 8024)
# --fake-things 를 붙이면 메모리 안의 가짜 Things3 를 켠다(할 일 꽂기·완료 맞추기를 눈으로 볼 때).
# --real-gtd 를 붙이면 GTD 탭만 진짜 Things·claude 를 쓴다(읽기는 바로, Things 쓰기는 단추를 누를 때만).
# 붙이지 않으면 GTD 탭은 Things·Claude 를 부르지 않는다.
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_DIR = pathlib.Path(
    os.environ.get("SIXBLOCK_TEST_DIR") or tempfile.mkdtemp(prefix="6block-preview-")
)
TEST_DIR.mkdir(parents=True, exist_ok=True)
os.environ["SIXBLOCK_TEST_DIR"] = str(TEST_DIR)
# 칸 배치는 이 포트의 서버 API 로 쓴다. 비워 두면 운영 서버(8000)로 가므로 늘 정해 둔다(2026-12-21)
os.environ.setdefault("SIXBLOCK_TEST_PORT", "8024")

# 외부 연동 환경값을 비운 뒤에 config 를 읽게 한다(load_dotenv 는 기존 환경값을 덮지 않는다).
for _key in ("GCAL_ICAL_URL", "GCAL_ICAL_URL_2", "GCAL_WRITE_CALENDAR_ID",
             "GCAL_WRITE_EVENTS_CALENDAR_ID", "GCAL_WRITE_ACHIEVE_CALENDAR_ID",
             "GCAL_WRITE_BLOCKS_CALENDAR_ID",
             "GCAL_SA_KEYFILE", "AI_API_KEY", "AI_BASE_URL", "AI_MODEL"):
    os.environ[_key] = ""
os.environ["SIXBLOCK_CLOUD_DIR"] = str(TEST_DIR / "cloud")

import app.config as cfg  # noqa: E402

cfg.DB_PATH = TEST_DIR / "blocks.db"
cfg.BACKUP_DIR = TEST_DIR / "backups"
cfg.CLOUD_BACKUP_DIR = TEST_DIR / "cloud" / "backups"
cfg.GCAL_CALENDARS = []

import app.db as db  # noqa: E402

db.DB_PATH = cfg.DB_PATH

import app.integrations.ai as ai  # noqa: E402
import app.integrations.gcal_write as gcal_write  # noqa: E402
import app.integrations.gtd as gtd  # noqa: E402
import app.integrations.things as things  # noqa: E402
import app.routes.settings as settings_routes  # noqa: E402
from app.main import app  # noqa: E402

settings_routes.BACKUP_DIR = cfg.BACKUP_DIR
settings_routes.CLOUD_BACKUP_DIR = cfg.CLOUD_BACKUP_DIR

TEST_ENV = TEST_DIR / ".env"
if not TEST_ENV.exists():
    TEST_ENV.write_text("# 미리보기용\nAI_API_KEY=sk-preview-secret\n", encoding="utf-8")
settings_routes._env_file_path = lambda: TEST_ENV

things.enabled = lambda: False
things.today_tasks = lambda *a, **k: []
things.statuses = lambda ids: None
things.set_completed = lambda *a, **k: None

if "--real-gtd" not in sys.argv:
    def _gtd_off(*a, **k):
        raise gtd.GtdError("격리 서버에서는 Things·Claude 를 부르지 않습니다(--real-gtd 로 켭니다)")

    gtd.candidates = lambda force=False: {"groups": {"inbox": [], "stalled": [], "stale": []},
                                           "source": "test", "at": "00:00"}
    gtd.snapshot = lambda tid: None
    gtd.things_cmd = _gtd_off
    gtd.reopen = _gtd_off
    gtd.logbook = lambda: ([], "test")
    gtd.projects_and_areas = lambda: {"projects": [], "areas": []}
    gtd.claude = _gtd_off

if "--fake-things" in sys.argv:
    # 진짜 Things3 대신 쓰는 가짜. 할 일 세 개와 그 상태를 메모리에만 둔다.
    # 'Things3 에서 완료했다'는 상황은 POST /_fake_things/<id>/completed 로 만든다.
    _FAKE = {
        "FAKE-1": {"title": "보고서 초안 쓰기", "tags": [], "status": "open"},
        "FAKE-2": {"title": "논문 읽기", "tags": ["B2", "학습"], "status": "open"},
        "FAKE-3": {"title": "장보기", "tags": [], "status": "open"},
    }

    def _fake_set(things_id, done):
        if things_id not in _FAKE:
            return "missing"
        _FAKE[things_id]["status"] = "completed" if done else "open"
        return "ok"

    things.enabled = lambda: True
    things.today_tasks = lambda *a, **k: [
        {"title": t["title"], "time": None, "time_min": None, "deadline": None,
         "overdue": False, "tags": t["tags"], "id": tid}
        for tid, t in _FAKE.items()
    ]
    things.statuses = lambda ids: {i: _FAKE.get(i, {}).get("status", "missing") for i in ids}
    things.set_completed = _fake_set
    things.add_todo = lambda title: True

    @app.post("/_fake_things/{things_id}/{status}")
    def _fake_things_set(things_id: str, status: str):
        _FAKE[things_id]["status"] = status
        return {things_id: _FAKE[things_id]["status"]}

    @app.get("/_fake_things")
    def _fake_things_all():
        return {tid: t["status"] for tid, t in _FAKE.items()}
gcal_write.enabled = lambda: False
gcal_write.write_enabled = lambda which: False
gcal_write.service_account_email = lambda: ""
ai.enabled = lambda: False
ai.complete = lambda *a, **k: None

if __name__ == "__main__":
    import uvicorn

    print(f"격리 서버 데이터 폴더: {TEST_DIR}")
    uvicorn.run(app, host="127.0.0.1",
                port=int(os.environ.get("SIXBLOCK_TEST_PORT", "8024")),
                log_level="info")
