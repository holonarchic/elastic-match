"""Greenhouse public board API (skill: source-ats-boards). Shared code: elastic_match/sources/_board_api.py."""
from __future__ import annotations

import requests

from elastic_match.sources import _board_api

SOURCE = "greenhouse"
ACCESS = "code"


def fetch(profile, since, *, conn, run_id, session_factory=requests.Session) -> dict:
    return _board_api.fetch_ats(SOURCE, profile, conn=conn, run_id=run_id, session_factory=session_factory)
