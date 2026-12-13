"""elastic_match.infill: DeepSeek calls are mocked; nothing leaves the machine."""
import json

import pytest

from elastic_match import db, infill


class Resp:
    def __init__(self, code, body):
        self.status_code, self._body = code, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class Session:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.resp


OK = {"model": "deepseek-chat", "choices": [{"message": {"content": "infill text"}}],
      "usage": {"prompt_tokens": 12, "completion_tokens": 3}}


def test_run_ok_logs_and_writes(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    s = Session(Resp(200, OK))
    out = infill.run("write it like this", "ctx", conn=conn, out_dir=tmp_path / "inf", key="k", session=s)
    assert out["status"] == "ok" and out["tokens_in"] == 12 and "text" not in out
    url, kw = s.calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert kw["headers"]["Authorization"] == "Bearer k"
    assert kw["json"]["messages"][-1] == {"role": "user", "content": "write it like this"}
    assert "ctx" in kw["json"]["messages"][0]["content"]
    assert (tmp_path / "inf" / f"{out['id']}.out.md").read_text() == "infill text"
    row = conn.execute("SELECT status, prompt_chars, out_chars FROM infills").fetchone()
    assert tuple(row) == ("ok", 18, 11)


def test_run_error_is_logged_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "LOGS", tmp_path / "logs")
    conn = db.connect(tmp_path / "t.db")
    out = infill.run("p", conn=conn, out_dir=tmp_path / "inf", key="k", session=Session(Resp(401, {"error": "bad"})))
    assert out["status"] == "error" and "401" in out["error"] and out["log"]
    assert conn.execute("SELECT status FROM infills").fetchone()[0] == "error"


def test_api_key_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    f = tmp_path / ".env"
    f.write_text('OTHER=1\nexport DEEPSEEK_API_KEY="sk-test"\n')
    assert infill.api_key(f) == "sk-test"
    with pytest.raises(RuntimeError):
        infill.api_key(tmp_path / "missing.env")
