"""Readiness check, including the workspace lock and authenticated internal path."""

import os

import httpx

from . import policy
from .config import check_runtime, key, link, sign

check_runtime()
if os.environ.get("EXAM_ACCOUNT"):
    path = "/api/v1/health"
    row = policy.current()
    token = sign(
        key(link(policy.USER) / "service.key"),
        "workspace",
        10,
        sub=policy.USER,
        request="GET " + path + "?",
        policy=row,
    )
    headers = {"x-exam-cloud": token}
else:
    from .auth import db

    with db() as conn:
        conn.execute("SELECT 1 FROM accounts LIMIT 1")
    path = "/auth/health"
    headers = {"host": os.environ["EXAM_ORIGIN"].split("://")[1]}
r = httpx.get(
    "http://127.0.0.1:8000" + path, headers=headers, trust_env=False, timeout=4
)
if r.status_code != 200 or r.json().get("status") != "ready":
    raise SystemExit(1)
