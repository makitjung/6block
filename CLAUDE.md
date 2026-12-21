# 6block — 하루를 6개 코어 블록·30분 슬롯으로 계획·실행·복기하는 개인 시간관리 웹앱 (FastAPI)

## 정체
- 매킷 1인용 Plan-Do-See 대시보드. 화면: /today 오늘, /week 주간, /plan 장기(계획 막대), /reflect 고결감, /analytics, /data, /settings.
- /gtd GTD 검토(2026-12-20): Things 후보 카드 → 할 일별 Claude 상담(claude -p, 구독 한도, 모델은 설정 gtd_model) → 단추 처리(things.py)·오늘 것 되돌리기, 주별 처리 그래프·내역. 표 gtd_action·gtd_chat·gtd_logbook·gtd_inbox_snap. 격리 서버에서 실제 Things 로 보려면 serve_isolated.py --real-gtd.
- /gtd '제안' 묶음(2026-12-20): 옛 /suggest 탭을 합침(/suggest 는 /gtd?g=suggest 로 이동). suggest.db 의 new 제안을 카드로, 넣기(accept)·안 함(reject)은 gtd_action 에 things_id='sg<번호>' 로 적는다. 상담을 거친 처리는 요약을 기록과 Things 메모 끝 '[날짜 처리] …' 한 줄로 남긴다. 폰 폭(640px 이하)은 목록·상담만.
- /gtd 묶음(2026-12-20 개편): 회차(Things Today 만, 확인용 제외: app/integrations/check_only.py — 책 반납일정·Things 태그 '확인용')·제안·Inbox·프로젝트(📆 Project 영역, 남은 할 일을 target 으로 처리)·수시(Things '🔁 수시' 프로젝트, 보기·추가·고치기·삭제만 /gtd/api/recurring). 메뉴 GTD 배지 = 회차 남은 수(메모리 값, 5분마다 뒤에서 갱신). 후보는 마지막 자료(메모리+~/6block-data/gtd_candidates.json)를 바로 주고, 화면이 10분 지난 것만 뒤에서 force 로 새로 읽는다. 제안 엔진은 설정 suggest_model(기본 gemini-3.8-flash, AIHub 키), 실패 시 claude -p. 제안은 check 확실/애매(suggestion.check_only yes/maybe: 확실이면 넣을 때 '확인용' 태그, 애매는 카드 예/아니요 칩). 제안 묶음 아래 'Inbox에서 오늘의 2건'(표 gtd_inbox_pick, 하루 고정·7일 안 재선정 안 함·확인용 제외).
- /gtd 상담창 '6블록 칸'(2026-12-20): app/integrations/gtd_place.py 가 연동 엔진(se.free_slots·plan_placement·allowed, sa._place, sync._decide, sync.lock)을 그대로 불러 승인 대기 배치안 승인·안 함, '칸에 넣기…' 후보 3개(?opts=1 일 때만 계산)→고르면 서버 API 로 칸에 씀. gtd_action 'place'(undo slots)로 남고 되돌리면 이 할 일로 꽂힌 칸만 비움. 칸 배치는 목록·배지에서 처리로 치지 않음. 승인함은 GTD 오른쪽 위 '칸 승인함' 링크.
- /gtd 상담창은 말로도 처리한다(2026-12-21): routes/gtd.py _by_rule(승인어·확인 질문의 네/아니요, Claude 호출 없음) → 아니면 상담 답 JSON 의 execute 를 _chat_exec 가 단추와 같은 _act_sync·_act_suggest·_place_sync 로 실행, source=chat-tab. 휴지통·프로젝트 완료는 한 번 더 묻는다(gtd_chat.recs 의 confirm). '처리했습니다'는 실행이 성공했을 때 서버만 쓰고(recs.done=처리 id), 실행하지 않은 답은 _honest 가 '이렇게 처리할까요?'로 끝낸다.
- /gtd 회차의 넘긴 건(2026-12-22): Things 태그가 '→'로 시작하면(AIHub aihub passed 장부와 같은 판정) 카드에 '→일상 진행 중 · N일째'(넘긴 날=메모 마지막 '[날짜 처리' 줄, 없으면 만든 날), 3일 이상은 끌어 정한 순서보다 맨 위, 7일 이상은 상담창이 계속(넘김)·미루기(날짜)·접기(휴지통, 한 번 더 확인)를 묻는다. 회차 맨 위 한 줄 '넘겨 둔 건 N건, 가장 오래된 것 N일째'는 Today 밖까지 열린 →태그 전부(날짜를 미룬 것은 그날까지 뺌). 배지 셈은 그대로.
- /gtd 묶음 안 순서는 끌어서 바꾼다(마우스 6px·터치 0.35초 길게, Pointer 이벤트). Things 는 순서를 스크립트로 못 정해 표 gtd_order(grp,item_id,pos)에만 두고, 순서 없는 새 항목은 맨 아래, 목록에서 사라진 id 는 후보를 읽을 때 지운다.
- 오늘 처리한 것은 gtd_action.grp(처리한 묶음, 프로젝트 안 할 일은 projects/<id>)로 묶음 맨 아래에 흐리게 보인다. 대화용 CLI scripts/gtd_cli.py(list·show·act·undo·today·summary)는 같은 API 를 불러 source=chat 으로 남는다(gtd-consult 스킬이 씀).
- 구글 캘린더(iCal 읽기·블록 내보내기 쓰기), Things3(AppleScript, Today 목록·완료 양방향), AI 연동이 있다.
- 맥미니에서 상시 구동, 휴대폰은 Tailscale serve(HTTPS) → 127.0.0.1:8000 으로 PWA 접속. 인증이 없으므로 이 구성을 풀지 않는다.
- 자세한 기능·주의사항은 README.md 가 원본이다. 모든 시각은 KST 고정.

## 실행·재시작
- 서버: launchd `com.makit.6block.uvicorn` (KeepAlive, --reload 없음), 127.0.0.1:8000
- 백업: launchd `com.makit.6block.backup` 매일 23:00 (`scripts/backup.py`)
- plist 원본은 `launchd/`, 설치는 `./install_launchd.sh` (__PROJECT_DIR__/__HOME__ 치환)
- 재시작: `launchctl kickstart -k gui/$(id -u)/com.makit.6block.uvicorn`
- 파이썬 코드(app/*.py) 변경은 재시작해야 반영된다. app/static·app/templates 는 새로고침으로 반영.
- 상태 확인: `curl -s 127.0.0.1:8000/api/health`, 로그 `~/6block-data/uvicorn.err.log`
- 개발 실행: `.venv/bin/uvicorn app.main:app --reload --port 8000` (운영 서버와 포트가 겹치니 시험용은 다른 포트)

## 데이터 위치
- DB: `~/6block-data/blocks.db` (SQLite, WAL)
- 백업: `~/6block-data/backups/blocks-YYYYMMDD.sql` + OneDrive `0.개발&전산/AI_data/6block/backups/`
- 설정 비밀값: `.env` (GCAL_ICAL_URL 등), `secrets/` — 읽거나 출력하지 않는다.
- 다른 앱이 이 DB를 직접 연다: ~/dev/pickle-bridge 의 sixblock_snapshot.py(10분마다 읽기), drive_export.py(Todoist 데몬이 불러 피클의 6block_import.json 을 blocks.db 에 씀). 스키마를 바꾸면 그쪽도 확인한다.

## 주요 코드 위치
- `app/main.py` 앱 조립(라우터·CSRF/캐시 미들웨어·PWA·헬스체크)
- `app/config.py` 블록·슬롯·카테고리·환경값, `app/db.py` 연결·스키마·자동 마이그레이션, `app/schema.sql`
- `app/routes/` day·week·plan·settings·analytics·reflect
- `app/integrations/` gcal·gcal_write·block_export·things·things_sync·ai·reflection_sync
- `app/static/`, `app/templates/` 바닐라 JS·Jinja2 (빌드 단계 없음)
- `scripts/` backup.py, 일회성 fix_/migrate_ 스크립트(이미 실행된 것, 다시 돌리지 않는다)

## 시험 방법
- 전체: `.venv/bin/python -m pytest tests/ -q` (약 6초, conftest 가 임시 DB로 격리하고 실데이터 접속을 막는다)
- 스모크(진짜 서버를 8011 포트에 띄움): `.venv/bin/python tests/run_smoke.py`
- 눈으로 확인(임시 DB, 8024 포트): `.venv/bin/python tests/serve_isolated.py`
- 시험 구성 설명은 tests/README.md

## 금지사항
- `~/6block-data/blocks.db` 와 백업 파일을 직접 지우거나 고치지 않는다. 데이터 수정이 필요하면 먼저 백업하고 사용자 확인을 받는다.
- `.env`, `secrets/`, `*.crt`, `*.key` 의 내용을 읽거나 출력하지 않는다.
- 127.0.0.1 바인딩·Tailscale serve 구성·CSRF 검사를 풀지 않는다.
- 주의: `~/dev/_ops/auto_push.sh` 가 30분마다 ~/dev 의 모든 저장소를 자동 커밋(`auto: … 자동 백업`)하고 origin 으로 푸시한다. 작업 중인 미완성 변경도 그대로 올라가므로 깨진 상태로 오래 두지 않는다.

## 사용자 규칙 요약
- 요청한 것만 바꾼다. 관련 없는 리팩터링·정리는 하지 않는다.
- 기존 코드 스타일(한글 주석, 바닐라 JS, 표준 sqlite3)을 유지한다.
- 코드 변경 후에는 시험을 돌리고, 필요하면 서버를 재시작해 실제 화면·/api/health 로 확인한다.
- 끝나면 매킷이 알아두면 좋을 점 3~5개(무엇을 왜 바꿨는지, 배울 점)를 보고한다.
- 메일 발송·결제·데이터 삭제 같은 큰 결정은 매킷의 명시적 승인 없이 하지 않는다.
