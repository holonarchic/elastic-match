"""The control room's web server: localhost only.

    python -m elastic_match.ui [--profile P] [--port 8765] [--db PATH] [--no-open]

It can submit applications, so it binds to 127.0.0.1, answers only to its own host name (no DNS
rebinding) and needs the per-run token that only its own page carries (no cross-site requests).
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import yaml

from elastic_match import answers, apply, autoapply, codes, db, rank, status
from elastic_match.ui import pilot as pilot_mod
from elastic_match.ui import flow, runner, steps

PAGE = Path(__file__).with_name("page.html")
MAX_BODY = 200_000
FILES = {f"/{name}": (Path(__file__).with_name("static") / name, kind) for name, kind in (
    ("room.css", "text/css"), ("room.js", "text/javascript"),
    *((f"source-sans-3-{w}.woff2", "font/woff2") for w in (400, 600, 700)))}       # nothing private: no token needed


def measure(job: dict, step: dict, valves: dict) -> None:
    """How far a step is, by the jobs that have left its bucket, when its own commands don't say."""
    if job["step"] in ("score", "check", "write", "send") and job["waiting"]:
        job["total"] = min(job["waiting"], valves["score_limit"]) if job["step"] == "score" else job["waiting"]
        job["done"] = max(0, min(job["total"], job["waiting"] - step["pending"]))
    elif job["total"] <= 1:
        job["total"] = 0            # no telling: the page shows it working, without a length


def snapshot(app) -> dict:
    conn = db.connect(app.db_path)
    try:
        ctx = app.pilot.context(conn)
        cards = []
        for s in steps.STEPS:
            agent = runner.title(s.id) if s.prompt else ""
            cards.append({"id": s.id, "title": s.title, "help": s.help.format(agent=agent), "valve": s.valve,
                          "open": s.valve is None or bool(ctx.valves[s.valve]), "pending": s.pending(ctx),
                          "ai": s.prompt is not None, "parts": steps.parts(s, ctx)})
        state = app.pilot.state()
        if job := state["job"]:
            measure(job, next(c for c in cards if c["id"] == job["step"]), ctx.valves)
        funnel = status.funnel(conn, app.pilot.profile)
        return {"profile": app.pilot.profile, "valves": ctx.valves, "steps": cards, "pilot": state,
                "flow": flow.buckets(conn), "totals": funnel["overall"], "brand": rank.brand_version() is not None}
    finally:
        conn.close()


def questions(app) -> dict:
    """The questions holding applications up, for the page's form."""
    conn = db.connect(app.db_path)
    try:
        if not conn.execute("SELECT 1 FROM applications WHERE status = 'parked' AND parked_reason = 'missing_answer'").fetchone():
            return {"status": "ok", "questions": []}
        answers.owner_answers(conn)
    finally:
        conn.close()
    items = answers._owner_items(answers.OWNER_FILE)
    return {"status": "ok", "questions": [{"key": q["key"], "question": q["question"], "options": q.get("options"),
                                           "help": q.get("help") or q.get("asks")} for q in items]}


def save_answers(app, given: dict) -> dict:
    """Put the page's answers in the owner's answer file, then take them into the bank."""
    path = answers.OWNER_FILE
    if not path.exists():
        return {"status": "no_file"}
    items = answers._owner_items(path)
    for q in items:
        if given.get(q["key"]) not in (None, ""):
            q["answer"] = given[q["key"]]
    path.write_text(yaml.safe_dump({"questions": items}, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    conn = db.connect(app.db_path)
    try:
        return autoapply.retry(conn)
    finally:
        conn.close()


def item_action(app, body: dict) -> dict:
    """Something the person does to one job or application: the same calls the command line makes."""
    conn = db.connect(app.db_path)
    try:
        do, n = body.get("do"), body.get("app")
        if do == "queue":
            return apply.queue(conn, str(body.get("post")))
        n = int(n)
        if do == "withdraw":
            return apply.withdraw(conn, n, "withdrawn on the page")
        if do == "submitted":
            return apply.submitted(conn, n)
        if do == "not_sent":
            return apply.reopen(conn, n, note="reopened on the page: not sent")
        if do == "retry":
            return apply.unpark(conn, n)
        if do == "outcome":
            return apply.outcome(conn, n, str(body.get("stage")))
        if do == "code":
            return codes.give(conn, n, str(body.get("code", "")))
        return {"status": "not_found"}
    finally:
        conn.close()


def resume_pdf(app, app_id: int) -> bytes | None:
    conn = db.connect(app.db_path)
    try:
        r = conn.execute("SELECT v.pdf_path FROM applications a JOIN variants v ON v.id = a.resume_variant_id "
                         "WHERE a.id = ?", (app_id,)).fetchone()
    finally:
        conn.close()
    if not r or not r["pdf_path"]:
        return None
    path = (db.ROOT / r["pdf_path"]).resolve()
    return path.read_bytes() if path.suffix == ".pdf" and path.is_file() and path.is_relative_to(db.DATA) else None


def post(app, route: str, body: dict) -> dict:
    p = app.pilot
    if route == "/api/autopilot":
        return p.resume() if body.get("on") else p.pause("Paused by you.")
    if route == "/api/continue":
        return p.carry_on()
    if route == "/api/run":
        return p.start(str(body.get("step")), [int(i) for i in body.get("apps", [])])
    if route == "/api/stop":
        return p.stop_job()
    if route == "/api/valve":
        p.switch(str(body.get("name")), body.get("value"))
        return {"status": "ok"}
    if route == "/api/item":
        return item_action(app, body)
    if route == "/api/questions":
        return questions(app)
    if route == "/api/answers":
        return save_answers(app, dict(body.get("answers") or {}))
    return {"status": "not_found"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):     # requests would fill the terminal
        pass

    def send(self, code: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8" if kind.startswith(("text", "application/json")) else kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, data, code: int = 200) -> None:
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "thread"}
        self.send(code, json.dumps(data, ensure_ascii=False).encode())

    def ours(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def handle_request_safely(self, fn) -> None:
        try:
            fn()
        except ConnectionError:     # the page was closed or reloaded mid-reply
            self.close_connection = True
        except (ValueError, TypeError) as e:
            self.reply({"status": "bad_request", "notes": str(e)[:200]}, 400)
        except Exception as e:  # noqa: BLE001 - the traceback goes to the log (decision 19)
            db.write_log("ui", "server", repr(e))
            self.reply({"status": "error", "notes": type(e).__name__}, 500)

    def do_GET(self):
        self.handle_request_safely(self._get)

    def do_POST(self):
        self.handle_request_safely(self._post)

    def _get(self):
        app, url = self.server, urlsplit(self.path)
        query = parse_qs(url.query)
        if not self.ours():
            return self.reply({"status": "forbidden"}, 403)
        if url.path == "/":
            return self.send(200, PAGE.read_text(encoding="utf-8").replace("__TOKEN__", app.token).encode(), "text/html")
        if url.path in FILES:
            path, kind = FILES[url.path]
            return self.send(200, path.read_bytes(), kind)
        token = self.headers.get("X-Token") or query.get("t", [""])[0]
        if not secrets.compare_digest(token.encode(), app.token.encode()):
            return self.reply({"status": "forbidden"}, 403)
        if url.path == "/api/state":
            return self.reply(snapshot(app))
        if url.path == "/resume":
            pdf = resume_pdf(app, int(query.get("app", ["0"])[0]))
            return self.send(200, pdf, "application/pdf") if pdf else self.reply({"status": "not_found"}, 404)
        self.reply({"status": "not_found"}, 404)

    def _post(self):
        app = self.server
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= MAX_BODY:
            return self.reply({"status": "too_large"}, 413)
        raw = self.rfile.read(length)     # read even when refusing: closing on unread data aborts the connection
        if not self.ours() or not secrets.compare_digest(self.headers.get("X-Token", "").encode(), app.token.encode()):
            return self.reply({"status": "forbidden"}, 403)
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("expected an object")
        self.reply(post(app, self.path, body))


def make_server(db_path: str | None, profile: str | None, port: int, **pilot_args) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.db_path = db_path
    server.token = secrets.token_urlsafe(24)
    valves = steps.Valves((Path(db_path).parent if db_path else db.DATA) / "ui.json")
    server.pilot = pilot_mod.Pilot(db_path, valves, profile or db.settings()["default_profile"], **pilot_args)
    return server


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m elastic_match.ui")
    ap.add_argument("--profile")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--db")
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)
    server = make_server(a.db, a.profile, a.port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Elastic Match is at {url}  (Ctrl+C to close)", flush=True)
    if not a.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
