# 연동 2단계를 끝에서 끝까지 시험한다: 운영 DB 사본 + 8001 격리 서버(가짜 Things) + 실행기 --apply(가짜 Things 쓰기)
"""운영 DB·운영 서버(8000)·진짜 Things·구글 캘린더에는 쓰지 않는다.

  .venv/bin/python tests/sync_e2e.py [작업 폴더]

1. 운영 blocks.db 와 Things DB 를 sqlite backup 으로 작업 폴더에 복사
2. tests/serve_isolated.py --fake-things 로 그 사본을 쓰는 서버를 8001 에 띄움
3. 실행기 1회 → 승인 대기열에 제안이 들어가는지
4. 승인함 API 로 하나 승인 → 실행기 1회 → 사본 DB 칸에 글·Things 연결이 들어갔는지
5. 한 번 더 → 아무 행동도 없는지(에코 없음)
6. 사람이 칸을 다른 날로 옮긴 것처럼 서버 API 로 바꿈 → 실행기 1회 → Things 날짜·태그 자동 전파(가짜)
"""
import glob
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv/bin/python")
PORT = 8001
BASE = f"http://127.0.0.1:{PORT}"


def copy_db(src, dst):
    a = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    b = sqlite3.connect(dst)
    a.backup(b)
    b.close()
    a.close()


def post(path, data):
    req = urllib.request.Request(BASE + path, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Origin": BASE})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def engine(work, *extra):
    env = {**os.environ, "SIXBLOCK_SYNC_WRITE": "1"}
    r = subprocess.run([PY, "-m", "app.integrations.sync_engine", "--apply", "--once", "--fake-things",
                        "--no-cal", "--blocks-db", str(work / "blocks.db"), "--things-db",
                        str(work / "things.sqlite"), "--sync-db", str(work / "sync.db"), "--base-url", BASE, *extra],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise SystemExit(f"실행기 실패: {r.stderr[-800:]}")
    return json.loads(r.stdout)


def main():
    work = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="6block-sync-e2e-"))
    work.mkdir(parents=True, exist_ok=True)
    copy_db(Path.home() / "6block-data/blocks.db", work / "blocks.db")
    things = glob.glob(os.path.expanduser("~/Library/Group Containers/JLMPQHK86H.com.culturedcode.ThingsMac/"
                                          "ThingsData-*/Things Database.thingsdatabase/main.sqlite"))[0]
    copy_db(things, work / "things.sqlite")
    srv = subprocess.Popen([PY, "tests/serve_isolated.py", "--fake-things"], cwd=ROOT,
                           env={**os.environ, "SIXBLOCK_TEST_DIR": str(work), "SIXBLOCK_TEST_PORT": str(PORT)},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = {"work": str(work)}
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(BASE + "/api/health", timeout=2)
                break
            except Exception:
                time.sleep(0.5)
        r1 = engine(work)
        out["1_대기열"] = r1["queued"]
        c = sqlite3.connect(work / "sync.db")
        pid, key, action = c.execute(
            "SELECT id, key, action FROM sync_pending WHERE kind = 'place_task' AND status = 'new' ORDER BY id").fetchone()
        plan = json.loads(action)["detail"]["slots"]
        code, _ = post(f"/sync/approve/{pid}", {})
        out["2_승인응답"] = code
        r2 = engine(work)
        out["3_승인반영"] = r2["approved"]
        out["3_오류"] = r2["errors"]
        b = sqlite3.connect(work / "blocks.db")
        rows = [b.execute("SELECT do_text, things_id FROM slots WHERE id = ?", (p["slot_id"],)).fetchone()
                for p in plan]
        out["3_칸"] = [{"slot": p["slot"], "글": r[0], "Things연결": r[1] == key} for p, r in zip(plan, rows)]
        out["3_대기열상태"] = c.execute("SELECT status FROM sync_pending WHERE id = ?", (pid,)).fetchone()[0]
        r3 = engine(work)
        out["4_다음회차_자동행동"] = r3["auto"]
        out["4_다음회차_새제안"] = r3["queued"]
        # 사람이 칸을 다른 날 B6 빈 칸으로 옮김(서버 API 로, 화면과 같은 길)
        first = plan[0]
        old = b.execute("SELECT id, date, start_time, end_time, do_text FROM slots WHERE id = ?",
                        (first["slot_id"],)).fetchone()
        tgt = b.execute(
            "SELECT s.id, s.date, s.start_time, s.end_time FROM slots s JOIN blocks bl ON bl.id = s.block_id "
            "WHERE bl.block_label = 'B6' AND s.date > ? AND COALESCE(s.do_text, '') = '' AND s.things_id IS NULL "
            "ORDER BY s.date, s.slot_index LIMIT 1", (old[1],)).fetchone()
        for p in plan:
            row = b.execute("SELECT id, date, start_time, end_time, do_text FROM slots WHERE id = ?",
                            (p["slot_id"],)).fetchone()
            post("/save/field", {"entity": "slot", "id": row[0], "field": "do_text", "value": "",
                                 "expected_value": row[4], "date": row[1], "start_time": row[2], "end_time": row[3]})
        post("/save/field", {"entity": "slot", "id": tgt[0], "field": "do_text", "value": old[4],
                             "expected_value": "", "date": tgt[1], "start_time": tgt[2], "end_time": tgt[3]})
        post(f"/slot/things/{tgt[0]}", {"things_id": key, "title": old[4], "date": tgt[1],
                                        "start_time": tgt[2], "end_time": tgt[3]})
        r4 = engine(work)
        out["5_칸이동_자동전파"] = r4["auto"]
        out["5_오류"] = r4["errors"]
        out["5_옮긴날"] = tgt[1]
        r5 = engine(work)
        out["6_그다음_자동행동"] = r5["auto"]
    finally:
        srv.send_signal(signal.SIGTERM)
        srv.wait(timeout=10)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
