# 대화(Claude)에서 GTD 탭과 똑같이 할 일 목록을 보고 처리·되돌리는 명령줄 도구(6블록 서버 API 를 그대로 부른다)
"""처리는 모두 6블록 서버(127.0.0.1:8000)의 GTD API 로 한다. 그래서 기록·배지·되돌리기·Things 메모 요약이
GTD 탭에서 한 것과 같고, 처리 내역에는 '대화'(source=chat)로 남는다. 표준 라이브러리만 쓴다.

  gtd_cli.py list [회차|제안|inbox|프로젝트|수시|all] [--json] [--force]   묶음별 후보(기본 회차)
  gtd_cli.py show <id> [--json]                                           한 건 자세히(메모·제안 근거·최근 처리)
  gtd_cli.py act <id> <처리> [--title T] [--date YYYY-MM-DD] [--to 곳] [--target 할일id] [--summary "요약"] [--group 묶음] [--check|--no-check] [--json]
  gtd_cli.py undo <처리번호> [--json]                                      오늘 처리한 것 되돌리기
  gtd_cli.py today [--json]                                               오늘 처리 내역(되돌리기 번호 포함)
  gtd_cli.py summary [--json]                                             오늘 회차 남은 수·새 제안 수(가벼움)

처리: complete(완료) next_action(다음행동, --title) add_next(추가, --title [--date]) set_when(날짜, --date)
     someday(언젠가) move(이동, --to list:|project:|area:) trash(삭제) skip(넘김)
     수시('🔁 수시')는 보기만 한다(편집은 GTD 탭 수시 묶음에서)
     제안(sg…)은 accept(수락, [--to inbox|project:|area:] [--title] [--date]) reject(거절)
프로젝트의 남은 할 일은 act <프로젝트id> <처리> --target <할일id>, 프로젝트에 새 할 일은 act <프로젝트id> add_next.
확인만 하면 되는 일(날짜 확인·알림 성격)을 새로 넣을 때는 --check(Things 태그 '확인용', 회차·칸 배치에서 빠짐). 제안이 '확인용'으로 본 것을 아니라고 하면 --no-check.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("GTD_URL", "http://127.0.0.1:8000").rstrip("/")
GROUPS = {"회차": "daily", "daily": "daily", "today": "daily",
          "제안": "suggest", "suggest": "suggest",
          "inbox": "inbox", "인박스": "inbox",
          "프로젝트": "projects", "projects": "projects", "project": "projects",
          "수시": "recurring", "recurring": "recurring", "all": "all"}
ORDER = ("daily", "suggest", "inbox", "projects", "recurring")
NAME = {"daily": "회차", "suggest": "제안", "inbox": "Inbox", "projects": "프로젝트", "recurring": "수시"}
ACTIONS = {"완료": "complete", "다음행동": "next_action", "추가": "add_next", "날짜": "set_when",
           "언젠가": "someday", "이동": "move", "삭제": "trash", "넘김": "skip",
           "수락": "accept", "거절": "reject"}
OPTS = ("--title", "--date", "--to", "--target", "--summary", "--rule", "--group")


class CliError(Exception):
    pass


def call(method, path, body=None, timeout=150):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
        try:
            out = json.loads(raw or "{}")
        except ValueError:
            raise CliError("서버 응답을 읽지 못했습니다(JSON 아님).") from None
        if not isinstance(out, dict):
            raise CliError("서버 응답 모양이 이상합니다.")
    except urllib.error.HTTPError as ex:
        try:
            out = json.loads(ex.read().decode() or "{}")
        except ValueError:
            out = {}
        err = out.get("error") if isinstance(out, dict) else ""
        raise CliError(err or f"HTTP {ex.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as ex:
        raise CliError(f"6블록 서버에 닿지 않습니다({BASE}): {getattr(ex, 'reason', ex)}") from None
    if not out.get("ok", True):
        raise CliError(out.get("error") or "실패")
    return out


def parse(argv):
    """위치 인자와 --옵션 값을 나눈다. 값이 필요한 옵션은 다음 칸을 값으로 먹는다."""
    pos, opt = [], {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in OPTS:
            if i + 1 >= len(argv) or argv[i + 1] in OPTS or argv[i + 1] == "--json":
                raise CliError(f"{a} 뒤에 값이 필요합니다.")
            opt[a[2:]] = argv[i + 1]
            i += 2
            continue
        if a.startswith("--"):
            opt[a[2:]] = True
        else:
            pos.append(a)
        i += 1
    return pos, opt


def candidates(force=False):
    """서버가 둔 마지막 자료를 받고, 10분이 넘었으면 Things 에서 새로 읽어 받는다(탭과 같은 기준)."""
    d = call("GET", "/gtd/api/candidates" + ("?force=1" if force else ""))
    if not force and d.get("age", 0) > 600:
        d = call("GET", "/gtd/api/candidates?force=1")
    return d


def _hand_line(h):
    """회차 맨 위 한 줄(탭과 같은 글)."""
    if not h["n"]:
        return "넘겨 둔 건 없음"
    return f"넘겨 둔 건 {h['n']}건" + (f", 가장 오래된 것 {h['oldest']}일째" if h.get("oldest") is not None else "")


def _line(c, g):
    bits = [c["id"], c["title"] or "(제목 없음)"]
    if g == "projects":
        n = c.get("open_n", 0)
        bits.append(f"남은 할 일 {n}" if n else "다음 행동 없음")
    elif g == "recurring":
        pass
    else:
        bits.append(c.get("where") or "")
        h = c.get("handoff")
        bits.append(f"→{'·'.join(h['to'])} 진행 중 · {h['age']}일째" + (" · 계속/미루기/접기 물을 것" if h.get("ask") else "")
                    if h and h.get("age") is not None else f"→{'·'.join(h['to'])} 진행 중" if h else f"{c.get('age', 0)}일째")
    if c.get("notes"):
        bits.append("메모: " + " ".join(c["notes"].split())[:80])
    return "\t".join(b for b in bits if b)


def cmd_list(pos, opt):
    want = GROUPS.get((pos[0] if pos else "회차").lower())
    if not want:
        raise CliError("묶음은 회차·제안·inbox·프로젝트·수시·all 가운데 하나입니다.")
    d = candidates(bool(opt.get("force")))
    groups = ORDER if want == "all" else (want,)
    if opt.get("json"):
        out = {g: d.get(g, []) for g in groups}
        out["counts"] = d.get("counts", {})
        if "daily" in groups:
            out["handoff"] = d.get("handoff")
        return out
    return render(d, groups)


def render(d, groups):
    """후보 응답 하나를 묶음별 사람이 읽는 줄로(한 번 읽은 것을 여러 묶음에 쓴다)."""
    lines = []
    dl = d.get("done_list") or []
    done = {r["things_id"] for r in dl if r["action"] != "add_next"}   # 오늘 처리한 것은 남은 목록에서 뺀다(탭과 같게)
    for g in groups:
        items = [c for c in d.get(g, []) if c["id"] not in done]
        n_done = sum(1 for r in dl if r.get("grp") == g)
        lines.append(f"[{NAME[g]}] 남은 {len(items)}건" + (f" · 오늘 처리 {n_done}건" if n_done else ""))
        if g == "daily" and d.get("handoff"):
            lines.append("  " + _hand_line(d["handoff"]))
        for c in items:
            lines.append(_line(c, g))
            if g == "projects":
                lines += [f"  └ {t['id']}\t{t['name']}" for t in c.get("open_todos", [])]
    return "\n".join(lines)


def cmd_show(pos, opt):
    if not pos:
        raise CliError("show <id>")
    d = call("GET", "/gtd/api/item/" + urllib.parse.quote(pos[0], safe=""))
    if opt.get("json"):
        return {k: d[k] for k in ("item", "actions", "chat") if k in d}
    it = d.get("item") or {}
    lines = [f"{it.get('name', '')}  ({it.get('kind', '')} · {it.get('list') or it.get('project') or it.get('area') or ''})"]
    if it.get("notes"):
        lines.append("메모/근거:\n" + it["notes"][:1500])
    for t in it.get("open_todos") or []:
        lines.append(f"  └ {t['id']}\t{t['name']}")
    for a in (d.get("actions") or [])[:5]:
        lines.append(f"처리 #{a['id']} {a['ts'][5:16]} {a['kind']} {a['detail']}" + (" (되돌림)" if a["undone"] else ""))
    return "\n".join(lines)


def _place_of(tid, group=""):
    """처리 기록의 (규칙, 묶음)을 후보에서 찾는다(회차 → 제안 → … 순, --group 을 주면 그 묶음 먼저). 못 찾으면 (chat, "")."""
    try:
        d = candidates()
    except CliError:
        return "chat", ""
    first = GROUPS.get(group.lower(), "") if group else ""
    for g in ([first] if first in ORDER else []) + list(ORDER):
        for c in d.get(g, []):
            if c["id"] == tid:
                return c.get("rule") or {"projects": "project", "recurring": "recurring"}.get(g, g), g
            if g == "projects" and any(t["id"] == tid for t in c.get("open_todos", [])):
                return "project", f"projects/{c['id']}"
    return "chat", ""


def cmd_act(pos, opt):
    if len(pos) < 2:
        raise CliError("act <id> <처리> [옵션]")
    tid, action = pos[0], ACTIONS.get(pos[1], pos[1])
    rule, grp = _place_of(tid, str(opt.get("group") or ""))
    if action == "add_next" and grp == "projects":
        grp = f"projects/{tid}"
    body = {"id": tid, "action": action, "source": "chat", "grp": grp,
            "summary": opt.get("summary") or "", "rule": opt.get("rule") or rule}
    for k in ("title", "date", "to", "target"):
        if k in opt:
            body[k] = opt[k]
    if opt.get("check") or opt.get("no-check"):     # 새로 넣는 할 일(add_next·accept)에 '확인용' 태그를 붙일지
        body["check_only"] = bool(opt.get("check"))
    d = call("POST", "/gtd/api/act", body)
    a = d["action"]
    if opt.get("json"):
        return d
    msg = f"성공 #{a['id']} {a['kind']} '{a['title']}'" + (f" → {a['detail']}" if a.get("detail") else "")
    if d.get("warn"):
        msg += f"\n주의: {d['warn']}"
    return msg + f"\n되돌리기: gtd_cli.py undo {a['id']}"


def cmd_undo(pos, opt):
    if not pos or not pos[0].isdigit():
        raise CliError("undo <처리번호(숫자)>")
    d = call("POST", f"/gtd/api/undo/{int(pos[0])}")
    if opt.get("json"):
        return d
    a = d["action"]
    return f"되돌림 #{a['id']} {a['kind']} '{a['title']}'" + (f"\n주의: {d['warn']}" if d.get("warn") else "")


def cmd_today(pos, opt):
    d = call("GET", "/gtd/api/history?limit=100")
    items = [x for x in d.get("items", []) if x.get("undoable")]
    if opt.get("json"):
        return items
    src = {"chat": "대화", "gtd": "GTD 탭"}
    return "\n".join([f"오늘 처리 {len(items)}건"] + [
        f"#{x['id']}\t{x['ts'][11:16]}\t{src.get(x['src'], x['src'])}\t{x['kind']}\t{x['title']}"
        + (f"\t{x['detail']}" if x["detail"] else "") for x in items])


def cmd_summary(pos, opt):
    d = call("GET", "/gtd/api/summary", timeout=10)
    return d if opt.get("json") else f"회차 남은 {d['today']}건 · 새 제안 {d['suggest']}건"


CMDS = {"list": cmd_list, "show": cmd_show, "act": cmd_act, "undo": cmd_undo,
        "today": cmd_today, "summary": cmd_summary}


def main(argv):
    if not argv or argv[0] not in CMDS:
        print(__doc__)
        return 1
    try:
        pos, opt = parse(argv[1:])
        out = CMDS[argv[0]](pos, opt)
    except CliError as ex:
        if "--json" in argv:
            print(json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False))
        else:
            print(f"실패 {ex}")
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1) if not isinstance(out, str) else out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
