# GTD 상담창에서 말로 처리하는 시험: 승인어 규칙, execute 실행, 확인 질문, 하지 않은 일을 했다고 쓰지 않기(Things·Claude 는 모두 가짜)
import json
from datetime import timedelta

import pytest
from test_gtd import PID, TID, fake  # noqa: F401  (Things 를 메모리 가짜로 바꾸는 준비물)
from test_gtd_place import TID as PLACE_TID
from test_gtd_place import _sat, _slot, world  # noqa: F401

import app.integrations.gtd as gtd
from app.routes import gtd as R


def _day(n):
    return (gtd.now_kst().date() + timedelta(days=n)).isoformat()


def _reply(body="", recs=(), summary="", execute=None):
    d = {"recs": list(recs), "summary": summary, **({"execute": execute} if execute else {})}
    return f"{body}\n```json\n{json.dumps(d, ensure_ascii=False)}\n```"


@pytest.fixture
def talk(fake, monkeypatch):  # noqa: F811
    """say(말, Claude 답) → 응답. Claude 를 불렀는지는 asked 로 센다."""
    box = {"reply": "", "asked": 0, "prompt": ""}

    def claude(p, m, system=""):
        box["asked"] += 1
        box["prompt"] = p
        return box["reply"]
    monkeypatch.setattr(gtd, "claude", claude)

    def say(text, reply=None, tid=TID, **kw):
        box["reply"] = reply or _reply("음.")
        return fake["client"].post("/gtd/api/chat", json={"id": tid, "text": text, "rule": "inbox", "grp": "inbox", **kw}).json()
    return {**fake, "say": say, "box": box}


REC = {"action": "set_when", "label": "내일로", "date": _day(1)}


@pytest.mark.parametrize("t", ["ㅇㅋ", "오케이", "오케이!", "네 제안대로", "제안대로 해줘", "그렇게 해줘", "추천대로 처리해줘요.", "OK", "그대로 진행해주세요"])
def test_승인어로_읽는_말(t):
    assert R._OK_RE.fullmatch(R._norm(t))


@pytest.mark.parametrize("t", ["오케이?", "그렇게 하지 말고", "오케이 근데 내일로", "제안대로 하면 얼마나 걸려?", "제안 말고 내일로",
                               "네", "아니 그대로 둬", "제안대로 하지 마", "대신 모레로", "", "그대로", "그렇게", "제안", "그대로 둬"])
def test_승인어로_읽지_않는_말(t):
    assert not R._OK_RE.fullmatch(R._norm(t))


def test_승인어는_Claude_없이_첫_추천을_실행하고_되돌린다(talk):
    r = talk["say"]("", _reply("내일이 좋겠습니다.", [REC, {"action": "someday"}], "내일 하기로"))
    assert r["action"] is None and r["chat"][-1]["text"].endswith("이렇게 처리할까요?")
    assert talk["calls"] == []
    r = talk["say"]("네 제안대로")
    a = r["action"]
    assert talk["box"]["asked"] == 1                      # 승인은 규칙으로만
    assert a["action"] == "set_when" and a["source"] == "chat-tab" and a["grp"] == "inbox" and a["summary"] == "내일 하기로"
    assert ("set-when", TID, _day(1)) in talk["calls"] and "내일 하기로" in talk["st"][TID]["notes"]
    last = r["chat"][-1]
    assert last["text"].startswith("처리했습니다: 날짜 지정") and last["recs"]["done"] == a["id"]
    c = talk["client"]
    assert TID in {x["things_id"] for x in c.get("/gtd/api/candidates").json()["done_list"]}
    # 한 번 더 오케이라고 해도 다시 실행하지 않는다
    n = len(talk["calls"])
    assert talk["say"]("오케이")["action"] is None and len(talk["calls"]) == n
    u = c.post(f"/gtd/api/undo/{a['id']}").json()
    assert u["ok"] and "내일 하기로" not in talk["st"][TID]["notes"]


def test_고친_요약이_오면_승인할_때_그_요약을_남긴다(talk):
    talk["say"]("", _reply("좋습니다.", [REC], "원래 요약"))
    assert talk["say"]("ㅇㅋ", summary="고친 요약")["action"]["summary"] == "고친 요약"


def test_네_한마디는_서버가_물은_뒤에만_승인이다(talk):
    talk["say"]("", _reply("언제가 편하세요?", [REC]))
    assert talk["say"]("네")["action"] is None and talk["box"]["asked"] == 2
    talk["say"]("", _reply("내일이 좋겠습니다.", [REC]))
    assert talk["say"]("네")["action"]["action"] == "set_when"


def test_분명한_지시는_execute_로_실행한다(talk):
    r = talk["say"]("모레로 미뤄", _reply("", [], "", {"action": "set_when", "date": _day(2), "summary": "모레로 미룸"}))
    assert r["action"]["detail"] == f"{_day(2)} 에 할 일로" and r["action"]["summary"] == "모레로 미룸"
    assert "날짜표: " in talk["box"]["prompt"] and _day(14) in talk["box"]["prompt"]


@pytest.mark.parametrize("text,ex", [
    ("", {"action": "complete"}),                                 # 매킷이 말하지 않았다(추천 받기)
    ("이거 완료해도 될까?", {"action": "complete"}),                # 물음
    ("그날로", {"action": "set_when", "date": "2020-06-21"}),      # 지난 날짜
    ("그날로", {"action": "set_when", "date": "2026-99-99"}),
    ("해줘", {"action": "nope"}), ("해줘", ["complete"]), ("넣어", {"action": "accept", "to": "inbox"}),
])
def test_실행하면_안_되는_execute(talk, text, ex):
    r = talk["say"](text, _reply("", [REC], "", ex))
    assert r["ok"] and r["action"] is None and talk["calls"] == []
    assert r["chat"][-1]["text"] == "이렇게 처리할까요?"


@pytest.mark.parametrize("body", ["말씀하신 대로 21일로 정해 두겠습니다.", "내일로 옮겼습니다.", "완료 처리했습니다.", "휴지통에 버렸어요.", "그날로 잡아 둘게요."])
def test_실행하지_않았는데_한_것처럼_쓰면_아직_안_했다고_밝힌다(talk, body):
    t = talk["say"]("음 글쎄", _reply(body, [REC]))["chat"][-1]["text"]
    assert "아직 Things 에 처리하지는 않았습니다" in t and t.endswith("이렇게 처리할까요?") and body not in t
    t = talk["say"]("음 글쎄", _reply(body))["chat"][-1]["text"]
    assert t.endswith("어떻게 처리할지 말씀해 주세요.")


def test_실행이_실패하면_했다고_쓰지_않는다(talk):
    r = talk["say"]("옮겨", _reply("옮겨 두었습니다.", [], "", {"action": "move", "to": "project:없는곳"}))
    t = r["chat"][-1]["text"]
    assert r["action"] is None and t.startswith("처리하지 못했습니다.") and "두었습니다" not in t


def test_휴지통은_한_번_묻고_네_라고_해야_보낸다(talk):
    ex = {"action": "trash", "summary": "필요 없음"}
    r = talk["say"]("휴지통", _reply("", [], "", ex))
    assert r["action"] is None and "휴지통으로 보낼까요?" in r["chat"][-1]["text"] and talk["calls"] == []
    assert talk["say"]("아니요")["chat"][-1]["text"].startswith("그대로 두었습니다") and talk["calls"] == []
    assert talk["say"]("네")["action"] is None and talk["calls"] == []       # 거절한 질문은 되살아나지 않는다
    talk["say"]("휴지통", _reply("", [], "", ex))
    assert talk["say"]("네")["action"]["action"] == "trash" and ("trash", TID) in talk["calls"]


def test_확인_질문에_다른_말로_같은_지시를_하면_다시_묻지_않고_다른_지시면_그것을_한다(talk):
    ex = {"action": "trash"}
    talk["say"]("휴지통", _reply("", [], "", ex))
    # Claude 가 execute 를 붙여도, 분명한 승인이 아니면 실행하지 않고 다시 묻는다(Codex 검토)
    r = talk["say"]("아직 하지 말고 설명해 줘", _reply("", [], "", ex))
    assert r["action"] is None and "휴지통으로 보낼까요?" in r["chat"][-1]["text"] and talk["calls"] == []
    assert talk["say"]("완료해", _reply("그럴까요?"))["action"] is None        # 휴지통 질문에 완료는 승인이 아니다
    talk["say"]("휴지통", _reply("", [], "", ex))
    assert talk["say"]("응 버려줘")["action"]["action"] == "trash"
    talk["st"][TID]["list"] = "Inbox"
    talk["say"]("휴지통", _reply("", [], "", ex))
    r = talk["say"]("그냥 내일로", _reply("", [], "", {"action": "set_when", "date": _day(1)}))
    assert r["action"]["action"] == "set_when"


def test_추천이_휴지통이어도_승인_뒤_한_번_묻는다(talk):
    talk["say"]("", _reply("버려도 됩니다.", [{"action": "trash"}]))
    assert "휴지통으로 보낼까요?" in talk["say"]("오케이")["chat"][-1]["text"] and talk["calls"] == []


def test_프로젝트_완료는_남은_할_일_수를_알리고_묻는다(talk):
    talk["st"][PID]["open_todos"] = [{"id": TID, "name": "치과 예약"}]
    r = talk["say"]("완료해", _reply("", [], "", {"action": "complete"}), tid=PID, grp="projects")
    assert "남은 할 일 1건도 함께 완료됩니다" in r["chat"][-1]["text"] and talk["calls"] == []
    assert talk["say"]("네", tid=PID, grp="projects")["action"]["action"] == "complete"


def test_프로젝트_안_할_일은_묻지_않고_완료하고_그_프로젝트_묶음에_남는다(talk):
    talk["st"][PID]["open_todos"] = [{"id": TID, "name": "치과 예약"}]
    a = talk["say"]("치과 끝냈어", _reply("", [], "", {"action": "complete", "target": TID}), tid=PID, grp="projects")["action"]
    assert a["things_id"] == TID and a["grp"] == f"projects/{PID}"
    a = talk["say"]("짐 싸기 넣어", _reply("", [], "", {"action": "add_next", "title": "짐 싸기"}), tid=PID, grp="projects")["action"]
    assert a["action"] == "add_next" and a["grp"] == f"projects/{PID}"


def test_추천_뒤_단추로_처리했으면_승인어가_옛_추천을_실행하지_않는다(talk):
    talk["say"]("", _reply("내일로.", [REC]))
    assert talk["client"].post("/gtd/api/act", json={"id": TID, "action": "someday"}).json()["ok"]
    n = len(talk["calls"])
    assert talk["say"]("오케이")["action"] is None and len(talk["calls"]) == n
    assert "실제로 처리한 기록" in talk["box"]["prompt"] and "Someday" in talk["box"]["prompt"]


def test_답을_기다리는_사이_다른_곳에서_처리했으면_실행하지_않는다(talk, monkeypatch):
    def slow(p, m, system=""):
        talk["client"].post("/gtd/api/act", json={"id": TID, "action": "someday"})
        return _reply("", [], "", {"action": "set_when", "date": _day(1)})
    monkeypatch.setattr(gtd, "claude", slow)
    r = talk["client"].post("/gtd/api/chat", json={"id": TID, "text": "내일로"}).json()
    assert r["action"] is None and "다른 곳에서" in r["chat"][-1]["text"]
    assert not any(c[0] == "set-when" for c in talk["calls"])


def test_날짜가_지난_추천은_승인해도_실행하지_않는다(talk, conn):
    talk["say"]("", _reply("내일로.", [REC]))
    conn.execute("UPDATE gtd_chat SET recs = replace(recs, ?, '2026-01-02')", (REC["date"],))
    conn.commit()
    r = talk["say"]("오케이")
    assert r["action"] is None and "이미 지났습니다" in r["chat"][-1]["text"] and talk["calls"] == []


def test_제안도_말로_넣고_안_한다(talk):
    from test_suggest import _db
    from app import suggest_store
    c = _db()
    suggest_store.add(c, _day(0), [{"title": "책 정리하기"}, {"title": "창고 비우기"}])
    ids = [r[0] for r in c.execute("SELECT id FROM suggestion ORDER BY id DESC LIMIT 2")]
    c.close()
    talk["say"]("", _reply("넣을 만합니다.", [{"action": "accept", "to": "inbox"}]), tid=f"sg{ids[0]}")
    a = talk["say"]("ㅇㅋ", tid=f"sg{ids[0]}")["action"]
    assert a["action"] == "accept" and a["source"] == "chat-tab"
    assert talk["say"]("안 할래", _reply("", [], "", {"action": "reject"}), tid=f"sg{ids[1]}")["action"]["action"] == "reject"


def test_말로_칸에_넣고_그날_자리가_없으면_다른_칸을_묻는다(world, monkeypatch):  # noqa: F811
    c, day = world["client"], _sat()
    ex = {"action": "place", "date": day, "block": "B3"}
    monkeypatch.setattr(gtd, "claude", lambda p, m, system="": _reply("", [], "", ex))
    say = lambda t: c.post("/gtd/api/chat", json={"id": PLACE_TID, "text": t, "grp": "inbox"}).json()  # noqa: E731
    r = say("토요일 B3 칸에 넣어")
    a = r["action"]
    assert a["action"] == "place" and " B3 " in a["detail"] and a["source"] == "chat-tab"
    assert _slot(c, f"{day}/B3/1")[1] == PLACE_TID
    assert c.post(f"/gtd/api/undo/{a['id']}").json()["ok"] and _slot(c, f"{day}/B3/1") == ("", "")
    # 그날 후보가 없고 다른 날만 있으면 묻는다
    real = R.gtd_place.options
    later = real("x", "1h", day, block="B3")
    monkeypatch.setattr(R.gtd_place, "options", lambda *x, **k: later)
    ex["date"] = _day(0) if _day(0) != day else _day(1)
    r = say("오늘 칸에 넣어")
    assert r["action"] is None and "넣을 빈 칸이 없습니다" in r["chat"][-1]["text"] and r["chat"][-1]["recs"]["confirm"]["slots"]
    assert say("네")["action"]["action"] == "place"
