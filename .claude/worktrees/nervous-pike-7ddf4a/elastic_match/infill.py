"""Content infills through DeepSeek (decision 28; the owner's exception to decision 11).

The owner's prompt and the task context go to DeepSeek's chat completions API. Every call is
recorded in the `infills` table; prompt, context and result are written to data/infill/ (never
committed). The API key is read from DEEPSEEK_API_KEY, or from the repo's local `.env`.

    python -m elastic_match.infill --prompt "..." [--context-file ctx.md]
    python -m elastic_match.infill --prompt-file p.md --context-file ctx.md [--model deepseek-chat]

Prints one JSON line (id, status, out_path, token counts); the text itself stays in the file.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
import uuid
from pathlib import Path

import requests

from elastic_match import db

INFILL_DIR = db.DATA / "infill"
BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
TIMEOUT = 300


def api_key(env_file: Path | None = None) -> str:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if key:
        return key
    env_file = env_file or db.ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name.strip().removeprefix("export ").strip() == "DEEPSEEK_API_KEY":
                return value.strip().strip('"').strip("'")
    raise RuntimeError("DEEPSEEK_API_KEY is not set (environment or .env)")


def messages(prompt: str, context: str | None) -> list[dict]:
    """The owner's prompt is passed as written; context goes ahead of it as its own message."""
    out = []
    if context:
        out.append({"role": "user", "content": f"Context for the task below:\n\n{context}"})
    out.append({"role": "user", "content": prompt})
    return out


def call(prompt: str, context: str | None = None, *, model: str | None = None, key: str | None = None,
         base_url: str | None = None, session=requests) -> dict:
    """One chat completion. Returns {"text", "model", "tokens_in", "tokens_out"}."""
    model = model or os.environ.get("DEEPSEEK_MODEL") or DEFAULT_MODEL
    url = (base_url or os.environ.get("DEEPSEEK_BASE_URL") or BASE_URL).rstrip("/") + "/chat/completions"
    r = session.post(url, timeout=TIMEOUT,
                     headers={"Authorization": f"Bearer {key or api_key()}", "Content-Type": "application/json"},
                     json={"model": model, "messages": messages(prompt, context), "stream": False})
    if r.status_code != 200:
        raise RuntimeError(f"DeepSeek HTTP {r.status_code}: {r.text[:300]}")
    body = r.json()
    usage = body.get("usage") or {}
    return {"text": body["choices"][0]["message"]["content"], "model": body.get("model", model),
            "tokens_in": usage.get("prompt_tokens"), "tokens_out": usage.get("completion_tokens")}


def _rel(path: Path) -> str:
    try:
        return path.relative_to(db.ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def run(prompt: str, context: str | None = None, *, model: str | None = None, conn=None, out_dir: Path | None = None,
        **kw) -> dict:
    """Call DeepSeek, save prompt, context and result to files, log the call. Returns the summary line."""
    iid = uuid.uuid4().hex[:12]
    out_dir = out_dir or INFILL_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = out_dir / f"{iid}.prompt.md"
    prompt_path.write_text(prompt, encoding="utf-8")
    context_path = None
    if context:
        context_path = out_dir / f"{iid}.context.md"
        context_path.write_text(context, encoding="utf-8")
    row = {"id": iid, "at": db.now(), "model": model, "status": "ok", "prompt_path": _rel(prompt_path),
           "context_path": _rel(context_path) if context_path else None, "out_path": None,
           "prompt_chars": len(prompt), "context_chars": len(context or ""), "out_chars": None,
           "tokens_in": None, "tokens_out": None, "error": None}
    try:
        res = call(prompt, context, model=model, **kw)
        out_path = out_dir / f"{iid}.out.md"
        out_path.write_text(res["text"], encoding="utf-8")
        row.update(model=res["model"], out_path=_rel(out_path), out_chars=len(res["text"]),
                   tokens_in=res["tokens_in"], tokens_out=res["tokens_out"])
    except Exception as e:
        row.update(status="error", error=f"{type(e).__name__}: {e}"[:300])
        row["log"] = db.write_log(iid, "infill", traceback.format_exc())
    own = conn is None
    conn = conn or db.connect()
    try:
        cols = [c for c in row if c != "log"]
        conn.execute(f"INSERT INTO infills ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                     [row[c] for c in cols])
        conn.commit()
    finally:
        if own:
            conn.close()
    keep = ("id", "status", "model", "out_path", "tokens_in", "tokens_out", "error", "log")
    return {k: row[k] for k in keep if row.get(k) is not None}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m elastic_match.infill", description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt", help="the owner's prompt, as written")
    src.add_argument("--prompt-file", type=Path, help="file holding the owner's prompt ('-' for stdin)")
    ap.add_argument("--context-file", type=Path, help="task context to send with the prompt")
    ap.add_argument("--model", help=f"DeepSeek model (default $DEEPSEEK_MODEL or {DEFAULT_MODEL})")
    a = ap.parse_args(argv)
    if a.prompt is not None:
        prompt = a.prompt
    elif str(a.prompt_file) == "-":
        prompt = sys.stdin.read()
    else:
        prompt = a.prompt_file.read_text(encoding="utf-8")
    context = a.context_file.read_text(encoding="utf-8") if a.context_file else None
    out = run(prompt, context, model=a.model)
    print(json.dumps(out))
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
