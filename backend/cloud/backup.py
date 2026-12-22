"""Online snapshots of cloud state. Restore offline into a fresh root only."""

import argparse
import base64
import hashlib
import json
import secrets
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from filelock import FileLock

from ..workspace.providers.crypto import decrypt_secret
from .auth import AUTH, COLUMNS, DB, db, manage, publish
from .config import ROOT, account, check_runtime, link

WORKSPACE = "workspace/workspace.sqlite3"
MASTER = "config/master.key"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def manifest(folder):
    result = {}
    for p in folder.rglob("*"):
        if p.is_symlink() or p.resolve() != p:
            raise ValueError("unsafe path")
        if p.is_file() and p != folder / "manifest.json":
            result[p.relative_to(folder).as_posix()] = digest(p)
    return result


def copy_db(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 180

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("backup busy")

    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader,
        closing(sqlite3.connect(dest)) as writer,
    ):
        reader.backup(writer, pages=256, progress=progress)
        writer.execute("PRAGMA journal_mode=DELETE")


def checked(path):
    conn = sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)
    if (
        conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
        or conn.execute("PRAGMA foreign_key_check").fetchone()
    ):
        conn.close()
        raise ValueError("invalid database")
    return closing(conn)


def source_digest(path, note_id):
    from ..workspace.sources import _note_source_hash

    raw = digest(path)
    return _note_source_hash(note_id, raw) if note_id else raw


def originals(conn, home):
    base = home / "workspace" / "originals"
    for name, h, note_id in conn.execute(
        "SELECT storage_key,sha256,note_id FROM sources"
    ):
        p = base / name
        if not p.resolve().is_relative_to(base) or p.resolve() != p:
            raise ValueError("unsafe original path")
        yield p, h, note_id


def users(folder):
    with checked(folder / "auth.sqlite3") as conn:
        return [
            account(row[0])
            for row in conn.execute("SELECT name FROM accounts WHERE retired=0")
        ]


def verify(folder):
    if manifest(folder) != json.loads((folder / "manifest.json").read_bytes()):
        raise ValueError("manifest mismatch")
    for user in users(folder):
        home = folder / "users" / user
        if (home / "account").read_text() != user:
            raise ValueError("wrong volume")
        master = base64.urlsafe_b64decode((home / MASTER).read_bytes())
        if len(master) != 32:
            raise ValueError("invalid key")
        with checked(home / WORKSPACE) as conn:
            for p, h, note_id in originals(conn, home):
                if source_digest(p, note_id) != h:
                    raise ValueError("original mismatch")
            for row in conn.execute("SELECT api_key_encrypted FROM provider_configs"):
                decrypt_secret(row[0], key=master)
            for row in conn.execute(
                "SELECT config_json FROM capability_slots WHERE slot='web_search'"
            ):
                decrypt_secret(json.loads(row[0]).get("encrypted", ""), key=master)


def save(folder):
    folder.mkdir(parents=True, exist_ok=False)
    # Snapshot readers must never block urgent account revocation.
    with FileLock(str(AUTH / "backup.lock"), timeout=5):
        copy_db(DB, folder / "auth.sqlite3")
        with closing(sqlite3.connect(folder / "auth.sqlite3")) as conn:
            conn.execute("DELETE FROM sessions")
            conn.commit()
        for user in users(folder):
            src = ROOT / "users" / user
            dst = folder / "users" / user
            copy_db(src / WORKSPACE, dst / WORKSPACE)
            (dst / "config").mkdir()
            for name in ("account", MASTER):
                shutil.copyfile(src / name, dst / name)
            # Copy only files referenced by this DB snapshot. Concurrent removal
            # makes this attempt fail; it can never publish a partial snapshot.
            with checked(dst / WORKSPACE) as conn:
                for path, h, note_id in originals(conn, src):
                    new = dst / path.relative_to(src)
                    new.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, new)
                    if source_digest(new, note_id) != h:
                        raise ValueError(
                            "source changed; repeat into a fresh destination"
                        )
        (folder / "manifest.json").write_text(json.dumps(manifest(folder)), "utf-8")
        verify(folder)


def restore(folder, only):
    verify(folder)
    if only:
        if only not in users(folder) or (ROOT / "users" / only).exists():
            raise ValueError("need matching snapshot and empty target path")
        with db() as conn:
            if not conn.execute(
                "SELECT 1 FROM accounts WHERE name=? AND enabled=0 AND retired=0",
                (only,),
            ).fetchone():
                raise ValueError("disable the destination account first")
        manage("revoke", only)
        shutil.copytree(folder / "users" / only, ROOT / "users" / only)
        return

    if ROOT.exists() and any(ROOT.iterdir()):
        raise ValueError("restore to a new empty root")
    AUTH.mkdir(parents=True)
    shutil.copyfile(folder / "auth.sqlite3", DB)
    (AUTH / "access.key").write_bytes(secrets.token_bytes(32))
    with db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("DELETE FROM sessions")
        for row in conn.execute(f"SELECT {COLUMNS} FROM accounts WHERE retired=0"):
            user = account(row["name"])
            shutil.copytree(folder / "users" / user, ROOT / "users" / user)
            link(user).mkdir(parents=True)
            (link(user) / "service.key").write_bytes(secrets.token_bytes(32))
            publish(row)


def main():
    from .config import PERSONAL
    check_runtime()
    if PERSONAL:
        raise ValueError("use backend.cloud.personal for personal snapshots")
    cli = argparse.ArgumentParser()
    cli.add_argument("command", choices=["save", "verify", "restore"])
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("--only", type=account)
    args = cli.parse_args()
    folder = args.snapshot.resolve()
    if folder.is_relative_to(ROOT.resolve()) or ROOT.resolve().is_relative_to(folder):
        raise ValueError("snapshots must be separate")
    if args.command == "restore":
        restore(folder, args.only)
    elif args.only:
        cli.error("--only applies to restore")
    elif args.command == "save":
        save(folder)
    else:
        verify(folder)
    print("OK")


if __name__ == "__main__":
    main()
