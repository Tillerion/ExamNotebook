"""Local administrator and gateway share this database. Workers never mount it."""

import argparse
import getpass
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import sys
import time
import warnings
from contextlib import closing, contextmanager

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from filelock import FileLock

from .config import PERSONAL, ROOT, account, check_runtime, key, link, sign, verify

AUTH = ROOT / "auth"
DB = AUTH / "auth.sqlite3"
HASH = PasswordHasher()
LIFETIME = 300
SESSION = (30 if PERSONAL else 7) * 86400
MIB = 1024**2
COLUMNS = "name,enabled,allow_web_search,file_bytes,total_bytes,retired"
ANDROID_BIND_TTL_MIN = 30
ANDROID_BIND_TTL_MAX = 60
ANDROID_BIND_TTL = 45
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
WORKSPACE_RE = re.compile(r"^[0-9a-f]{64}$")


def _ensure_android_bind_tables(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS account_generations(
            name TEXT PRIMARY KEY REFERENCES accounts(name),
            generation TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS android_bind_codes(
            code_digest BLOB PRIMARY KEY,
            sid TEXT NOT NULL REFERENCES sessions(sid) ON DELETE CASCADE,
            name TEXT NOT NULL REFERENCES accounts(name),
            account_generation TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            origin TEXT NOT NULL,
            challenge_digest BLOB NOT NULL,
            expires INTEGER NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS android_bind_by_sid ON android_bind_codes(sid)"
    )


def _rotate_generation(conn, user):
    gen = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO account_generations(name, generation) VALUES(?, ?) "
        "ON CONFLICT(name) DO UPDATE SET generation=excluded.generation",
        (user, gen),
    )
    return gen


def _get_generation(conn, user):
    row = conn.execute(
        "SELECT generation FROM account_generations WHERE name=?", (user,)
    ).fetchone()
    if row and row[0]:
        return row[0]
    return _rotate_generation(conn, user)


@contextmanager
def db(write=False):
    with closing(
        sqlite3.connect(
            DB.as_uri() + "?mode=rw", uri=True, timeout=3, isolation_level=None
        )
    ) as conn:
        bound = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='personal_profile'"
        ).fetchone()
        if bool(bound) != PERSONAL:
            raise RuntimeError("auth database profile mismatch")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if write:
            conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn


def init():
    check_runtime()
    AUTH.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        raise ValueError("database already exists")
    with (AUTH / "access.key").open("xb") as out:
        out.write(secrets.token_bytes(32))
    with closing(sqlite3.connect(DB)) as conn:
        conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE accounts(name TEXT PRIMARY KEY, password TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1, allow_web_search INTEGER NOT NULL DEFAULT 0,
            file_bytes INTEGER NOT NULL DEFAULT 33554432, total_bytes INTEGER NOT NULL DEFAULT 1073741824,
            retired INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE sessions(sid TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES accounts(name),
            digest BLOB NOT NULL UNIQUE, expires INTEGER NOT NULL);
        CREATE INDEX by_account ON sessions(name);
        CREATE TABLE account_generations(name TEXT PRIMARY KEY REFERENCES accounts(name),
            generation TEXT NOT NULL);
        CREATE TABLE android_bind_codes(code_digest BLOB PRIMARY KEY,
            sid TEXT NOT NULL REFERENCES sessions(sid) ON DELETE CASCADE,
            name TEXT NOT NULL REFERENCES accounts(name),
            account_generation TEXT NOT NULL, workspace_id TEXT NOT NULL,
            origin TEXT NOT NULL, challenge_digest BLOB NOT NULL,
            expires INTEGER NOT NULL);
        CREATE INDEX android_bind_by_sid ON android_bind_codes(sid);
        """)

        if PERSONAL:
            conn.executescript("""
                CREATE TABLE personal_profile(singleton INTEGER PRIMARY KEY);
                CREATE TRIGGER one_account BEFORE INSERT ON accounts
                WHEN EXISTS (SELECT 1 FROM accounts)
                BEGIN SELECT RAISE(ABORT,'personal profile already bound'); END;
            """)


def publish(row):
    # Read-only per-worker view for background jobs. Replace atomically.
    folder = link(row["name"])
    tmp = folder / "policy.tmp"
    data = dict(row)
    if PERSONAL:
        data["profile"] = "personal"
    tmp.write_text(json.dumps(data), "utf-8")
    # Windows readers can briefly hold the old file without FILE_SHARE_DELETE.
    # Keep the old policy intact until replacement succeeds, or abort the DB write.
    for attempt in range(7):
        try:
            tmp.replace(folder / "policy.json")
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 6:
                raise
            time.sleep(0.01)


def manage(
    action, user, password=None, *, search=None, file_bytes=None, total_bytes=None
):
    check_runtime()
    account(user)
    hashed = None
    if action in ("create", "password"):
        if not password or not password.isprintable() or not 15 <= len(password) <= 256:
            raise ValueError("password length must be 15–256")
        hashed = HASH.hash(password)
    with FileLock(str(AUTH / "admin.lock"), timeout=5), db(True) as conn:
        _ensure_android_bind_tables(conn)
        row = conn.execute(
            f"SELECT {COLUMNS} FROM accounts WHERE name=?", (user,)
        ).fetchone()
        if action == "create":
            if PERSONAL and conn.execute("SELECT 1 FROM accounts").fetchone():
                raise ValueError("personal profile already bound")
            if row:
                raise ValueError("name already used")
            link(user).mkdir(parents=True, exist_ok=True)
            with (link(user) / "service.key").open("xb") as out:
                out.write(secrets.token_bytes(32))
            conn.execute(
                "INSERT INTO accounts(name,password,allow_web_search) VALUES(?,?,?)",
                (user, hashed, PERSONAL if search is None else search),
            )
            _rotate_generation(conn, user)
        elif not row or row["retired"]:
            raise ValueError("unknown or retired account")
        elif action == "policy":
            f = row["file_bytes"] if file_bytes is None else file_bytes
            t = row["total_bytes"] if total_bytes is None else total_bytes
            if not (0 < f <= 128 * MIB and 0 < t < 2**60):
                raise ValueError("invalid quota")
            conn.execute(
                "UPDATE accounts SET file_bytes=?,total_bytes=?,allow_web_search=coalesce(?,allow_web_search) WHERE name=?",
                (f, t, search, user),
            )
        elif action == "password":
            conn.execute("UPDATE accounts SET password=? WHERE name=?", (hashed, user))
        elif action == "retire":
            conn.execute(
                "UPDATE accounts SET enabled=0,password='',retired=1 WHERE name=?",
                (user,),
            )
        elif action in ("enable", "disable"):
            conn.execute(
                "UPDATE accounts SET enabled=? WHERE name=?", (action == "enable", user)
            )
        elif action != "revoke":
            raise ValueError("invalid command")
        if action in ("password", "disable", "retire", "revoke"):
            _rotate_generation(conn, user)
            conn.execute("DELETE FROM sessions WHERE name=?", (user,))
        new = conn.execute(
            f"SELECT {COLUMNS} FROM accounts WHERE name=?", (user,)
        ).fetchone()
        # Fail closed across DB/file publication: gateway also checks exact equality.
        publish(new)
        return dict(new)


def digest(token):
    return hashlib.sha256(token.encode()).digest()


class Auth:
    def __init__(self):
        self.secret = key(AUTH / "access.key")
        self.dummy = HASH.hash(secrets.token_urlsafe(32))

    def login(self, user, password, *, browser=False, previous=None):
        with db() as conn:
            row = conn.execute(
                "SELECT password FROM accounts WHERE name=? AND enabled=1", (user,)
            ).fetchone()
        try:
            HASH.verify(row[0] if row else self.dummy, password)
        except VerificationError:
            return None
        if not row:
            return None
        with db(True) as conn:
            if conn.execute(
                "SELECT 1 FROM accounts WHERE name=? AND enabled=1 AND password=?",
                (user, row[0]),
            ).fetchone():
                if browser and previous:
                    conn.execute(
                        "DELETE FROM sessions WHERE digest=? AND sid LIKE 'web-%'",
                        (digest(previous),),
                    )
                return self.issue(
                    conn, user, int(time.time()) + SESSION, browser=browser
                )

    def change_password(self, token, old, new):
        if not 15 <= len(new) <= 256 or not new.isprintable() or new == old:
            return 400
        try:
            claim = verify(token, self.secret, "api")
        except jwt.InvalidTokenError:
            return 401
        with db() as conn:
            row = conn.execute(
                "SELECT password FROM accounts WHERE name=? AND enabled=1",
                (claim["sub"],),
            ).fetchone()
        if not row:
            return 401
        try:
            HASH.verify(row[0], old)
        except VerificationError:
            return 403
        hashed = HASH.hash(new)
        with db(True) as conn:
            _ensure_android_bind_tables(conn)
            if (
                conn.execute(
                    "UPDATE accounts SET password=? WHERE name=? AND enabled=1 AND password=? "
                    "AND EXISTS (SELECT 1 FROM sessions WHERE sid=? AND name=accounts.name AND expires>?)",
                    (hashed, claim["sub"], row[0], claim["sid"], int(time.time())),
                ).rowcount
                != 1
            ):
                return 401
            _rotate_generation(conn, claim["sub"])
            conn.execute("DELETE FROM sessions WHERE name=?", (claim["sub"],))
        return 204

    def issue(self, conn, user, expires, *, browser=False, existing=None):
        sid = existing or (("web-" if browser else "") + secrets.token_hex(24))
        refresh = secrets.token_urlsafe(48)
        conn.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
        conn.execute(
            "INSERT INTO sessions VALUES (?,?,?,?)",
            (sid, user, digest(refresh), expires),
        )
        return {
            "access_token": sign(self.secret, "api", LIFETIME, sub=user, sid=sid),
            "refresh_token": refresh,
            "expires_in": LIFETIME,
            "token_type": "Bearer",
            **({"cookie_expires": expires} if browser else {}),
        }

    def refresh(self, token, *, browser=False, expected=None):
        with db(True) as conn:
            row = conn.execute(
                "DELETE FROM sessions WHERE digest=? AND expires>? AND name IN (SELECT name FROM accounts WHERE enabled=1) "
                "AND (sid LIKE 'web-%')=? AND (? IS NULL OR name=?) RETURNING name,expires,sid",
                (digest(token), int(time.time()), browser, expected, expected),
            ).fetchone()
            if row:
                expires = int(time.time()) + SESSION if PERSONAL else row["expires"]
                # Cookie rotation keeps this device's short-lived access tokens
                # valid in other tabs. Non-browser rotation still replaces sid.
                return self.issue(
                    conn,
                    row["name"],
                    expires,
                    browser=browser,
                    existing=row["sid"] if browser else None,
                )

    def current(self, token, logout=False, *, all_devices=False, cookie=None):
        try:
            claims = verify(token, self.secret, "api")
        except jwt.InvalidTokenError:
            return None
        return self._session(claims, logout, all_devices, cookie)

    def admit_turn(self, token):
        """Only the gateway's POST turn route can retain this request-local check."""
        try:
            claims = verify(token, self.secret, "api")
            if not claims.get("sid") or key(AUTH / "access.key") != self.secret:
                return None, None
            row = self._session(claims)
        except jwt.InvalidTokenError:
            return None, None

        def still_active():
            # Both the strictly verified compact token and claims are immutable
            # inputs from admission. Recheck the JWS, never accept another JWT.
            current = key(AUTH / "access.key")
            if current != self.secret:
                return False
            jwt.api_jws.decode(token, current, algorithms=["HS256"])
            return self._session(claims) == row

        return row, still_active if row else None

    def _session(self, claims, logout=False, all_devices=False, cookie=None):
        with db(logout) as conn:
            row = conn.execute(
                f"SELECT {COLUMNS} FROM accounts WHERE enabled=1 AND name=? AND EXISTS (SELECT 1 FROM sessions s WHERE s.sid=? AND s.name=accounts.name AND expires>?)",
                (claims["sub"], claims["sid"], int(time.time())),
            ).fetchone()
            if row:
                if (
                    cookie is not None
                    and not conn.execute(
                        "SELECT 1 FROM sessions WHERE sid=? AND digest=?",
                        (claims["sid"], digest(cookie)),
                    ).fetchone()
                ):
                    return None
                if logout:
                    if all_devices:
                        conn.execute(
                            "DELETE FROM sessions WHERE name=?", (claims["sub"],)
                        )
                    else:
                        conn.execute(
                            "DELETE FROM sessions WHERE sid=?", (claims["sid"],)
                        )
                return dict(row)

    def account_generation(self, user):
        try:
            with db() as conn:
                row = conn.execute(
                    "SELECT generation FROM account_generations WHERE name=?", (user,)
                ).fetchone()
                if row and row[0]:
                    return row[0]
        except sqlite3.OperationalError:
            pass
        with db(True) as conn:
            _ensure_android_bind_tables(conn)
            return _get_generation(conn, user)

    def issue_android_bind(
        self,
        token,
        *,
        origin,
        workspace_id,
        challenge,
        cookie=None,
        ttl=ANDROID_BIND_TTL,
    ):
        if not PERSONAL:
            return None
        if (
            not isinstance(challenge, str)
            or not CHALLENGE_RE.fullmatch(challenge)
            or not isinstance(workspace_id, str)
            or not WORKSPACE_RE.fullmatch(workspace_id)
            or not origin
            or not ANDROID_BIND_TTL_MIN <= int(ttl) <= ANDROID_BIND_TTL_MAX
        ):
            raise ValueError("invalid bind request")
        try:
            claims = verify(token, self.secret, "api")
        except jwt.InvalidTokenError:
            return None
        now = int(time.time())
        with db(True) as conn:
            _ensure_android_bind_tables(conn)
            row = conn.execute(
                f"SELECT {COLUMNS} FROM accounts WHERE enabled=1 AND retired=0 AND name=? "
                "AND EXISTS (SELECT 1 FROM sessions s WHERE s.sid=? AND s.name=accounts.name AND expires>?)",
                (claims["sub"], claims["sid"], now),
            ).fetchone()
            if not row:
                return None
            if (
                cookie is not None
                and not conn.execute(
                    "SELECT 1 FROM sessions WHERE sid=? AND digest=?",
                    (claims["sid"], digest(cookie)),
                ).fetchone()
            ):
                return None
            gen = _get_generation(conn, claims["sub"])
            conn.execute("DELETE FROM android_bind_codes WHERE expires<=?", (now,))
            existing = conn.execute(
                "SELECT code_digest FROM android_bind_codes WHERE sid=? ORDER BY expires DESC",
                (claims["sid"],),
            ).fetchall()
            for stale in existing[3:]:
                conn.execute(
                    "DELETE FROM android_bind_codes WHERE code_digest=?",
                    (stale[0],),
                )
            code = secrets.token_urlsafe(32)
            expires = now + int(ttl)
            conn.execute(
                "INSERT INTO android_bind_codes "
                "(code_digest, sid, name, account_generation, workspace_id, origin, challenge_digest, expires) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    digest(code),
                    claims["sid"],
                    claims["sub"],
                    gen,
                    workspace_id,
                    origin,
                    digest(challenge),
                    expires,
                ),
            )
            return {"code": code, "expires_in": int(ttl)}

    def consume_android_bind(self, code, challenge, *, expected_origin):
        if not PERSONAL:
            return None
        if (
            not isinstance(code, str)
            or not CODE_RE.fullmatch(code)
            or not isinstance(challenge, str)
            or not CHALLENGE_RE.fullmatch(challenge)
            or not expected_origin
        ):
            return None
        now = int(time.time())
        with db(True) as conn:
            _ensure_android_bind_tables(conn)
            conn.execute("DELETE FROM android_bind_codes WHERE expires<=?", (now,))
            bind = conn.execute(
                "DELETE FROM android_bind_codes WHERE code_digest=? "
                "RETURNING sid, name, account_generation, workspace_id, origin, challenge_digest, expires",
                (digest(code),),
            ).fetchone()
            if not bind or bind["expires"] <= now:
                return None
            if not hmac.compare_digest(bytes(bind["challenge_digest"]), digest(challenge)):
                return None
            if bind["origin"] != expected_origin:
                return None
            row = conn.execute(
                f"SELECT {COLUMNS} FROM accounts WHERE enabled=1 AND retired=0 AND name=? "
                "AND EXISTS (SELECT 1 FROM sessions s WHERE s.sid=? AND s.name=accounts.name AND expires>?)",
                (bind["name"], bind["sid"], now),
            ).fetchone()
            if not row:
                return None
            gen_row = conn.execute(
                "SELECT generation FROM account_generations WHERE name=?",
                (bind["name"],),
            ).fetchone()
            if not gen_row or not hmac.compare_digest(gen_row[0], bind["account_generation"]):
                return None
            return dict(row), {
                "origin": bind["origin"],
                "account_id": bind["name"],
                "account_generation": bind["account_generation"],
                "workspace_id": bind["workspace_id"],
            }


def main():
    check_runtime()
    cli = argparse.ArgumentParser()
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("init")
    sub.add_parser("list")
    for action in (
        "create",
        "disable",
        "enable",
        "password",
        "revoke",
        "retire",
        "policy",
    ):
        cmd = sub.add_parser(action)
        cmd.add_argument("name", type=account)
        if action in ("policy", "create"):
            cmd.add_argument("--search", choices=["on", "off"])
        if action == "policy":
            cmd.add_argument("--file-bytes", type=int)
            cmd.add_argument("--total-bytes", type=int)
    args = cli.parse_args()
    if args.action == "init":
        return init()
    if args.action == "list":
        with db() as conn:
            for row in conn.execute(f"SELECT {COLUMNS} FROM accounts"):
                print(json.dumps(dict(row)))
        return
    password = None
    if args.action in ("create", "password"):
        if not sys.stdin.isatty():
            raise SystemExit("Interactive terminal required")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass()
            if password != getpass.getpass("Confirm: "):
                raise SystemExit("Passwords differ")
    if (
        args.action == "retire"
        and input("Irreversible. Repeat account name: ") != args.name
    ):
        raise SystemExit("Cancelled")
    options = {}
    if args.action == "create" and args.search is not None:
        options["search"] = args.search == "on"
    if args.action == "policy":
        options = {
            "file_bytes": args.file_bytes,
            "total_bytes": args.total_bytes,
            "search": None if args.search is None else args.search == "on",
        }
    print(manage(args.action, args.name, password, **options))


if __name__ == "__main__":
    main()
