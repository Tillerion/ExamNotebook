"""Offline checks for an explicitly selected desktop workspace. Never initialize a store."""

import argparse
import base64
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from ..workspace.existing import instance_lock, validate_schema
from ..workspace.providers.crypto import decrypt_secret
from .config import PERSONAL, ROOT, check_runtime

DB = "workspace.sqlite3"
# The browser profile, historical subscription state and local model cache are not workspace data.
EXCLUDED_CONFIG = ("desktop", "phase0", "models")


def directories():
    config, data = [
        Path(os.environ[k])
        for k in ("EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR")
    ]
    for folder in (config, data):
        if (
            not folder.is_absolute()
            or str(folder).startswith("//")
            or folder.as_posix().startswith("//")
            or folder.resolve() != folder
            or not folder.is_dir()
            or folder == folder.parent
        ):
            raise ValueError("personal requires explicit existing local directories")
    if any(
        ROOT.resolve().is_relative_to(p) or p.is_relative_to(ROOT.resolve())
        for p in (config, data)
    ):
        raise ValueError("personal auth state must be separate from desktop data")
    if config.is_relative_to(data) or (
        data.is_relative_to(config) and data != config / "workspace"
    ):
        raise ValueError("invalid personal directories")
    if (config / "workspace-next.json").exists() or os.environ.get(
        "EXAMNOTEBOOK_SECRET_KEY"
    ):
        raise ValueError("finish pending switch and use the existing master.key")
    location = config / "workspace-location.json"
    if (
        location.exists()
        and Path(json.loads(location.read_bytes())["path"]).resolve() != data
    ):
        raise ValueError("desktop location differs from EXAMNOTEBOOK_DATA_DIR")
    return config, data


def check_pair(config, data):
    key = config / "master.key"
    db = data / DB
    if any(
        not p.is_file() or p.resolve() != p or p.stat().st_nlink != 1 for p in (key, db)
    ):
        raise ValueError("existing workspace.sqlite3 and master.key required")
    encoded = key.read_bytes().strip()
    raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
    if len(raw) != 32 or base64.urlsafe_b64encode(raw) != encoded:
        raise ValueError("invalid master.key")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        version = validate_schema(conn, allow_upgrade=True, full=True)
        if version >= 9:
            for (value,) in conn.execute(
                "SELECT value_json FROM workspace_settings WHERE key='parser_retrieval_v1'"
            ):
                decrypt_secret(
                    json.loads(value).get("mineru_api_token_encrypted", ""), key=raw
                )
            for (encrypted,) in conn.execute(
                "SELECT api_key_encrypted FROM provider_configs"
            ):
                decrypt_secret(encrypted, key=raw)
            for (config_json,) in conn.execute(
                "SELECT config_json FROM capability_slots WHERE slot='web_search'"
            ):
                decrypt_secret(json.loads(config_json).get("encrypted", ""), key=raw)
    return raw


def verify(folder):
    from .backup import checked, manifest, originals, source_digest

    if manifest(folder) != json.loads((folder / "manifest.json").read_bytes()):
        raise ValueError("personal backup manifest mismatch")
    data = folder / "workspace"
    check_pair(folder / "config", data)
    with checked(data / DB) as conn:
        for path, sha, note in originals(conn, folder):
            if source_digest(path, note) != sha:
                raise ValueError("original mismatch")


def copy_tree(src, dest, skip=()):
    dest.mkdir(mode=0o700)
    for entry in src.iterdir():
        if (
            entry in skip
            or entry.name.startswith(".examnotebook-")
            and entry.suffix == ".lock"
        ):
            continue
        if entry.is_symlink() or entry.resolve() != entry:
            raise ValueError("linked paths are unsupported")
        if entry.is_dir():
            copy_tree(entry, dest / entry.name)
        elif entry.is_file():
            shutil.copyfile(entry, dest / entry.name)
        else:
            raise ValueError("unsupported file")


def snapshot(folder):
    from .backup import copy_db, manifest

    config, data = directories()
    if any(
        folder.is_relative_to(p) or p.is_relative_to(folder)
        for p in (config, data, ROOT.resolve())
    ):
        raise ValueError("use a separate protected backup directory")
    with instance_lock(config), instance_lock(data):
        check_pair(config, data)
        folder.mkdir(mode=0o700)
        copy_tree(
            config,
            folder / "config",
            [data, *(config / name for name in EXCLUDED_CONFIG)],
        )
        copy_tree(
            data,
            folder / "workspace",
            [data / (DB + t) for t in ("", "-wal", "-shm", "-journal")],
        )
        copy_db(data / DB, folder / "workspace" / DB)
        (folder / "manifest.json").write_text(json.dumps(manifest(folder)), "utf8")
        verify(folder)


def main():
    check_runtime()
    if not PERSONAL:
        raise ValueError("personal only")
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["save", "verify", "restore"])
    parser.add_argument("backup", type=Path)
    parser.add_argument("--into", type=Path)
    args = parser.parse_args()
    folder = args.backup.resolve()
    if args.command == "save":
        snapshot(folder)
    else:
        verify(folder)
        if args.command == "restore":
            if not args.into or args.into.resolve().is_relative_to(folder):
                raise ValueError("restore to a separate new directory")
            target = args.into.resolve()
            # Allow recovery even if the original drive is gone, but never restore
            # into the configured live trees, including clients with redirected paths.
            protected = [ROOT.resolve()]
            for name in ("EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR"):
                if os.getenv(name):
                    protected.append(Path(os.environ[name]).resolve())
            if any(target.is_relative_to(p) for p in protected):
                raise ValueError(
                    "restore outside the active workspace, config and gateway"
                )
            copy_tree(folder, target)
            verify(target)
            location = target / "config/workspace-location.json"
            if location.exists():
                location.write_text(
                    json.dumps({"path": str(target / "workspace")}), "utf8"
                )
            check_pair(target / "config", target / "workspace")
    print("verified")


if __name__ == "__main__":
    main()
