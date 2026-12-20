# 6block — 개인 시간관리, FastAPI
운영 DB ~/6block-data/blocks.db, 127.0.0.1:8000 + Tailscale HTTPS 유지. DB·비밀값을 직접 수정/읽기·출력하지 않는다. 쓰기 승인, 임시 DB·별도 포트 시험, CSRF·바인딩 유지. 공유 원본 작업참조.md의 관련 절을 읽는다. GTD(/gtd, /suggest 리다이렉트)는 최신 12/20 흐름과 CLI 기준(정체 절), 오래된 GTD 회차 사용 금지.
시험: .venv/bin/python -m pytest tests/ -q; 스모크 tests/run_smoke.py, 격리 tests/serve_isolated.py. 실제 Things 격리는 --real-gtd(쓰기 승인). 파이썬 변경 후 검증된 경우 운영 재시작·/api/health 확인. 30분마다 auto_push이므로 깨진 상태 방치 금지.
