"""Offline checks for an explicitly selected desktop workspace. Never initialize a store."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path

from ..workspace.existing import instance_lock, validate_schema
from ..workspace.providers.crypto import decrypt_secret
from .config import PERSONAL, ROOT, check_runtime

DB = "workspace.sqlite3"
INACTIVE = Path("config/workspace")
LOCATION = Path("config/workspace-location.json")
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


def _check_originals(data, label):
    from ..workspace import WorkspaceStore
    from ..workspace.forge.audio_service import validate_audio_recordings
    from ..workspace.sources import source_path
    from .backup import source_digest

    # Historical config/workspace copies may include a live WAL. Never claim
    # consistency from just its main database file.
    for suffix in ("-wal", "-journal"):
        sidecar = data / (DB + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError(f"{label} has an unresolved SQLite sidecar")
    store = WorkspaceStore(data)
    if not store.db_path.is_file():
        raise ValueError(f"{label} database missing")
    with closing(sqlite3.connect(store.db_path.as_uri() + "?immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        version = validate_schema(conn, allow_upgrade=True, full=True)
        note = "note_id" if version >= 6 else "NULL"
        for key, size, sha, note_id in conn.execute(
            f"SELECT storage_key,size,sha256,{note} FROM sources"
        ):
            path = source_path(store, {"storage_key": key})
            if (
                not path.is_file()
                or path.stat().st_size != size
                or source_digest(path, note_id) != sha
            ):
                raise ValueError(f"{label} original mismatch")
        _, audio_issues = validate_audio_recordings(conn, store.root, version)
        if audio_issues:
            summary = "; ".join(
                f"{item['id']}({item['code']}): {item['detail']}" for item in audio_issues
            )
            raise ValueError(f"{label} audio recording mismatch: {summary}")


def _check_contents(folder, files, *, active_only=False):
    for name in files:
        if Path(name).name.casefold() == DB and Path(name) not in (
            Path("workspace") / DB, INACTIVE / DB
        ):
            raise ValueError("unexpected nested workspace.sqlite3")
    if (folder / "config/workspace-next.json").exists():
        raise ValueError("unexpected pending workspace switch")
    data = folder / "workspace"
    _check_originals(data, "active")
    check_pair(folder / "config", data)
    if (folder / INACTIVE).is_dir() and not active_only:
        _check_originals(folder / INACTIVE, "inactive")


def verify(folder, *, active_only=False):
    from .backup import manifest

    files = manifest(folder)
    if files != json.loads((folder / "manifest.json").read_bytes()):
        raise ValueError("personal backup manifest mismatch")
    _check_contents(folder, files, active_only=active_only)
    return files


def _finish_copy(folder, expected=None):
    from .backup import manifest

    files = manifest(folder)
    if expected is not None and files != expected:
        raise ValueError("restored files differ from personal backup")
    _check_contents(folder, files)
    # A failed copy or catalog check must not leave a complete manifest.
    with (folder / "manifest.json").open("x", encoding="utf8") as output:
        json.dump(files, output)
    if json.loads((folder / "manifest.json").read_bytes()) != files:
        raise ValueError("personal backup manifest mismatch")


def copy_tree(src, dest, skip=(), *, saving=False):
    if saving and (src / DB) not in skip and (src / DB).exists():
        raise ValueError("unexpected nested workspace.sqlite3; separate it before saving")
    dest.mkdir(mode=0o700)
    for entry in src.iterdir():
        if entry in skip:
            continue
        if entry.is_symlink() or entry.resolve() != entry:
            raise ValueError("linked paths are unsupported")
        if entry.is_dir():
            copy_tree(entry, dest / entry.name, skip, saving=saving)
        elif entry.is_file():
            if saving and re.fullmatch(r"\.examnotebook-[0-9a-f]{64}\.lock", entry.name):
                continue
            shutil.copyfile(entry, dest / entry.name)
        else:
            raise ValueError("unsupported file")


def _copy_workspace(data, dest):
    from ..workspace.forge.audio_service import find_unreferenced_audio_files
    from .backup import copy_db

    skip = [data / (DB + t) for t in ("", "-wal", "-shm", "-journal")]
    with closing(sqlite3.connect((data / DB).as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        orphans = find_unreferenced_audio_files(conn, data, version)
    if orphans:
        skip.extend(orphans)
        print(f"skipped {len(orphans)} unreferenced audio file(s) in forge_audio")
    copy_tree(data, dest, skip, saving=True)
    copy_db(data / DB, dest / DB)


def _scope(inactive, include):
    if include and not inactive.is_dir():
        raise ValueError("no inactive config/workspace to include")
    if inactive.is_dir() and not include:
        print("config/workspace excluded (inactive, not checked); use --include-inactive to include it")


def snapshot(folder, *, include_inactive=False):
    folder = folder.resolve()
    config, data = directories()
    if any(
        folder.is_relative_to(p) or p.is_relative_to(folder)
        for p in (config, data, ROOT.resolve())
    ):
        raise ValueError("use a separate protected backup directory")
    with instance_lock(config), instance_lock(data):
        if directories() != (config, data):
            raise ValueError("desktop location changed")
        check_pair(config, data)
        old = config / "workspace"
        if old == data:
            if include_inactive:
                raise ValueError("default workspace is already active")
        else:
            if old.is_symlink() or old.resolve() != old:
                raise ValueError("linked paths are unsupported")
            _scope(old, include_inactive)
        with instance_lock(old) if include_inactive else nullcontext():
            if include_inactive:
                check_pair(config, old)
            folder.mkdir(mode=0o700)
            skip = [config / name for name in EXCLUDED_CONFIG]
            if old.is_dir():
                skip.append(old)
            copy_tree(config, folder / "config", skip, saving=True)
            _copy_workspace(data, folder / "workspace")
            if include_inactive:
                _copy_workspace(old, folder / INACTIVE)
        _finish_copy(folder)


def restore(folder, target, *, include_inactive=False):
    folder = folder.resolve()
    if target.is_symlink():
        raise ValueError("restore to a separate new directory")
    target = target.resolve()
    # Recovery must work without the original drive. Never consult a location
    # from the archive to select a destination or copy that pointer even briefly.
    protected = [folder, ROOT.resolve()]
    for name in ("EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR"):
        if os.getenv(name):
            protected.append(Path(os.environ[name]).resolve())
    if any(target.is_relative_to(p) for p in protected) or any(
        (p / DB).exists() for p in target.parents
    ):
        raise ValueError("restore outside the backup, workspace, config and gateway")
    files = verify(folder, active_only=not include_inactive)
    _scope(folder / INACTIVE, include_inactive)
    skip = [folder / "manifest.json", folder / LOCATION]
    if (folder / INACTIVE).is_dir():
        skip.append(folder / INACTIVE)
    copy_tree(folder, target, skip)
    location = json.dumps({"path": str(target / "workspace")}).encode("utf8")
    with (target / LOCATION).open("xb") as output:
        output.write(location)
    # Even an interrupted restore must not let the desktop select the inactive
    # default workspace in the absence of an explicit location.
    if include_inactive:
        copy_tree(folder / INACTIVE, target / INACTIVE)
    # Keep original hashes for everything except the rewritten pointer.
    expected = {
        key: value for key, value in files.items()
        if Path(key) != LOCATION and (include_inactive or INACTIVE not in Path(key).parents)
    }
    expected[LOCATION.as_posix()] = hashlib.sha256(location).hexdigest()
    _finish_copy(target, expected)


def main():
    check_runtime()
    if not PERSONAL:
        raise ValueError("personal only")
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description="Save/restore the active workspace and configuration. "
        "Verify checks all workspaces by default.",
    )
    parser.add_argument("command", choices=["save", "verify", "restore"])
    parser.add_argument("backup", type=Path)
    parser.add_argument("--into", type=Path)
    parser.add_argument(
        "--include-inactive", action="store_true",
        help="save or restore the retained config/workspace separately",
    )
    parser.add_argument(
        "--active-only", action="store_true",
        help="verify the full archive but check registered originals only in the active workspace",
    )
    args = parser.parse_args()
    if (args.command == "restore") != (args.into is not None):
        parser.error("--into is required only for restore")
    if args.active_only and args.command != "verify":
        parser.error("--active-only is for verify")
    if args.include_inactive and args.command == "verify":
        parser.error("verify already checks both workspaces")
    folder = args.backup.resolve()
    if args.command == "save":
        snapshot(folder, include_inactive=args.include_inactive)
    elif args.command == "restore":
        restore(folder, args.into, include_inactive=args.include_inactive)
    else:
        verify(folder, active_only=args.active_only)
    inactive = "absent"
    if (folder / INACTIVE).is_dir():
        checked = not args.active_only if args.command == "verify" else args.include_inactive
        inactive = "verified" if checked else "not-checked"
    print(f"archive=verified active-originals=verified inactive-originals={inactive}")


if __name__ == "__main__":
    main()
