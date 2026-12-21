# GTD 회차의 '넘긴 건'(Things 태그 →…) 표시 시험: 표시 글·날 수, 3일 올림·7일 물음, 맨 위 한 줄, 배지, CLI JSON 의 tags (Things 는 가짜)
import json
import time
from datetime import timedelta

import pytest
from test_gtd import TID, fake  # noqa: F401  (Things 를 메모리 가짜로 바꾸는 준비물)

import app.integrations.gtd as gtd
from app.routes import gtd as R


def _ago(n):
    return (gtd.now_kst().date() - timedelta(days=n)).isoformat()


def _today_item(i, tags="", since="", title=None):
    now = time.time()
    return {"rule": "today", "id": f"HaNd{i:08d}", "title": title or f"할 일 {i}", "where": "Today", "notes": "",
            "cts": now - 200 * 86400, "mts": now, "tags": tags, "since": since}


@pytest.fixture
def hand(fake):  # noqa: F811
    g = fake["groups"]
    g["today"] = [_today_item(0), _today_item(1, "→일상", _ago(1)), _today_item(2, "30m, →시스템", _ago(4)),
                  _today_item(3, "→주식", _ago(9)), _today_item(4, "확인용, →일상", _ago(10)), _today_item(5, "화살표→아님", _ago(20))]
    g["handoff"] = [{"id": f"HaNd{i:08d}", "title": "", "tags": "", "since": s, "when": _ago(0)} for i, s in
                    ((1, _ago(1)), (2, _ago(4)), (3, _ago(9)), (4, _ago(10)))] + [
        {"id": "OuTside00001", "title": "Today 밖", "tags": "→커리어", "since": _ago(12), "when": ""},
        {"id": "LaTer0000001", "title": "날짜를 미룸", "tags": "→일상", "since": _ago(30), "when": "2099-01-01"}]
    return fake


@pytest.mark.parametrize("tags,want", [("→일상", ["→일상"]), ("30m, →시스템, B3", ["→시스템"]), ("→일상, →주식", ["→일상", "→주식"]),
                                       ("", []), ("화살표→아님", []), ("→", []), (None, []), (["→일정", "1h"], ["→일정"])])
def test_넘긴_태그_판정은_장부와_같게_머리가_화살표(tags, want):
    assert gtd.handoff_tags(tags) == want


def test_회차에서_빼지_않고_표시하고_3일_넘은_것은_오래된_순으로_맨_위(hand):
    d = hand["client"].get("/gtd/api/candidates").json()
    ids = [x["id"] for x in d["daily"]]
    # 9일째(3) → 4일째(2) 가 맨 위, 나머지는 원래 순서. 확인용(4)은 회차에서 빠지는 기존 규칙 그대로
    assert ids[:2] == ["HaNd00000003", "HaNd00000002"] and ids[2:] == ["HaNd00000000", "HaNd00000001", "HaNd00000005"]
    h = {x["id"]: x["handoff"] for x in d["daily"]}
    assert h["HaNd00000001"] == {"to": ["일상"], "age": 1, "up": False, "ask": False}
    assert h["HaNd00000002"] == {"to": ["시스템"], "age": 4, "up": True, "ask": False}
    assert h["HaNd00000003"]["ask"] and h["HaNd00000000"] is None and h["HaNd00000005"] is None
    # 맨 위 한 줄은 Today 밖의 넘긴 건까지(날짜를 미룬 것은 뺀다) — aihub passed 와 같은 셈
    assert d["handoff"] == {"n": 5, "oldest": 12}


def test_끌어_정한_순서보다_3일_넘은_넘긴_건이_앞선다(hand):
    c = hand["client"]
    c.post("/gtd/api/order", json={"grp": "daily", "ids": ["HaNd00000005", "HaNd00000000", "HaNd00000002", "HaNd00000003"]})
    ids = [x["id"] for x in c.get("/gtd/api/candidates").json()["daily"]]
    assert ids[:2] == ["HaNd00000003", "HaNd00000002"] and ids[2:4] == ["HaNd00000005", "HaNd00000000"]


def test_넘긴_날을_모르면_만든_날로_센다(hand):
    hand["groups"]["today"] = [_today_item(7, "→일상", "")]
    x = hand["client"].get("/gtd/api/candidates").json()["daily"][0]
    assert x["handoff"]["age"] == 200 and x["handoff"]["ask"]


def test_넘긴_건이_없으면_없음_못_읽었으면_줄을_내지_않는다(hand):
    c = hand["client"]
    hand["groups"]["handoff"] = []
    assert c.get("/gtd/api/candidates").json()["handoff"] == {"n": 0, "oldest": None}
    del hand["groups"]["handoff"]          # 예전 저장본(넘긴 건을 읽기 전)
    assert c.get("/gtd/api/candidates").json()["handoff"] is None


def test_배지는_넘긴_건도_센다(hand):
    c = hand["client"]
    c.get("/gtd/api/candidates")
    assert R.gtd_today_count() == 5          # 확인용 1건만 빠지고 넘긴 건은 그대로 센다


def test_CLI_회차_JSON_에_tags_와_넘긴_건(hand, monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("gtd_cli_hand", Path(__file__).resolve().parent.parent / "scripts" / "gtd_cli.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)       # 이 작업 폴더의 CLI 를 파일 경로로(다른 'scripts' 패키지와 섞이지 않게)
    c = hand["client"]
    monkeypatch.setattr(cli, "call", lambda m, p, b=None, timeout=150: c.request(m, p, json=b).json())
    out = cli.cmd_list(["회차"], {"json": True})
    assert {x["id"]: x["tags"] for x in out["daily"]}["HaNd00000002"] == "30m, →시스템"
    assert out["handoff"] == {"n": 5, "oldest": 12}
    assert all("tags" in x for x in cli.cmd_list(["inbox"], {"json": True})["inbox"])
    txt = cli.cmd_list(["회차"], {})
    assert "넘겨 둔 건 5건, 가장 오래된 것 12일째" in txt and "→주식 진행 중 · 9일째 · 계속/미루기/접기 물을 것" in txt


def test_상담_자료에_넘긴_곳이_실린다(hand, monkeypatch):
    hand["st"][TID]["tags"] = "→일상"
    hand["client"].post("/gtd/api/chat", json={"id": TID, "text": ""})
    p = hand["prompts"][-1][0]
    assert json.dumps(["일상"], ensure_ascii=False) in p and "넘긴_곳" in p
    assert "계속(이번엔 넘김 skip)" in gtd.SYSTEM
