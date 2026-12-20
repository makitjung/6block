# 할 일 제안 엔진의 모델 고르기 시험: 설정값 검사, Gemini 실패·형식 오류 때 Claude 로 대신하기(실제 호출 없음)
import importlib.util
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _engine():
    spec = importlib.util.spec_from_file_location("suggest_engine_t", ROOT / "scripts/suggest_engine.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


GOOD = '[{"title": "회로 7장 예제 풀기", "reason": "r", "source": "장기표", "when": ""}]'


def test_model_setting_reads_and_validates(tmp_path):
    e = _engine()
    db = tmp_path / "b.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)")
    c.execute("INSERT INTO app_settings VALUES ('suggest_model', 'gemini-3.5-flash')")
    c.commit()
    e.BLOCKS_DB = db
    assert e.model_setting() == "gemini-3.5-flash"
    c.execute("UPDATE app_settings SET value = 'rm -rf /' WHERE key = 'suggest_model'")
    c.commit()
    assert e.model_setting() == e.DEFAULT_MODEL
    e.BLOCKS_DB = tmp_path / "없음.db"
    assert e.model_setting() == e.DEFAULT_MODEL


def test_gemini_used_then_falls_back_to_claude(monkeypatch):
    e = _engine()
    calls, alerts = [], []
    monkeypatch.setattr(e, "_alert", alerts.append)
    monkeypatch.setattr(e, "DRY", False)

    def sh(cmd, timeout=90, **kw):
        calls.append(cmd[0])
        return GOOD
    monkeypatch.setattr(e, "sh", sh)
    out, used = e.ask_model("p", "gemini-3.8-flash")
    assert used == "gemini-3.8-flash" and calls == [e.AIHUB]

    def sh_bad(cmd, timeout=90, **kw):
        calls.append(cmd[0])
        if cmd[0] == e.AIHUB:
            return "죄송합니다 JSON 없음"
        return GOOD
    calls.clear()
    monkeypatch.setattr(e, "sh", sh_bad)
    out, used = e.ask_model("p", "gemini-3.8-flash")
    assert used == "claude-sonnet(대신)" and calls == [e.AIHUB, e.CLAUDE] and alerts
    assert e.parse_items(out)[0]["title"] == "회로 7장 예제 풀기"
