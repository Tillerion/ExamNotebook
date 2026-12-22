"""Process configuration. No client-controlled tenant, hostname or filesystem paths."""

import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

import jwt

ROOT = Path(os.environ.get("EXAM_CLOUD_ROOT", "/state"))
PROFILE = os.environ.get("EXAM_CLOUD_PROFILE", "strict")
PERSONAL = PROFILE == "personal"
CAPABILITIES = (
    ["desktop_preferences", "welcome", "skills", "forge", "learning", "models"]
    if PERSONAL
    else []
)

# A personal request routed to an ordinary desktop server must fail its Host check.
INTERNAL_HOST = "personal.internal.invalid" if PERSONAL else "127.0.0.1"
NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def check_runtime():
    if PROFILE not in ("strict", "personal"):
        raise RuntimeError("unknown EXAM_CLOUD_PROFILE")
    # Require the upstream fix, even when a distribution claims a backport.
    if sqlite3.sqlite_version_info < (3, 51, 3):
        raise RuntimeError("SQLite >= 3.51.3 required for cloud WAL")
    if os.environ.get("EXAMNOTEBOOK_CLOUD") != "1" or not ROOT.is_absolute():
        raise RuntimeError("Set EXAMNOTEBOOK_CLOUD=1 and an absolute EXAM_CLOUD_ROOT")
    os.umask(0o077)


def account(value):
    if (
        not isinstance(value, str)
        or not NAME.fullmatch(value)
        or Path(value).is_reserved()
    ):
        raise ValueError("invalid account")
    return value


def link(user):
    return ROOT / "links" / account(user)


def key(path):
    secret = path.read_bytes()
    if len(secret) != 32:
        raise RuntimeError("invalid key")
    return secret


def sign(secret, audience, ttl, **claims):
    now = int(time.time())
    return jwt.encode(
        dict(
            iss="exam",
            aud=audience,
            iat=now,
            exp=now + ttl,
            jti=secrets.token_hex(16),
            **claims,
        ),
        secret,
        algorithm="HS256",
    )


def verify(token, secret, audience):
    return jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        audience=audience,
        issuer="exam",
        options={"require": ["sub", "exp", "iat", "jti", "aud", "iss"]},
    )


def target(scope):
    return (
        scope["method"]
        + " "
        + scope["raw_path"].decode("ascii")
        + "?"
        + scope["query_string"].decode("ascii")
    )
