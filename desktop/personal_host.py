"""Private pipe protocol for the Windows host. Never imported by HTTP handlers."""
import asyncio
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from argparse import Namespace

_STDOUT_LOCK = threading.Lock()


def _emit_pipe_line(line: str) -> None:
    with _STDOUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def cli():
    candidates = [Path(os.environ.get("EXAM_TAILSCALE_BIN", ""))]
    candidates.extend(Path(os.environ[key]) / "Tailscale/tailscale.exe"
                      for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.getenv(key))
    candidates.extend(Path(folder.strip('"')) / "tailscale.exe"
                      for folder in os.getenv("PATH", "").split(os.pathsep))
    cwd = Path.cwd().resolve()
    for path in candidates:
        if not path.is_absolute() or path.name.lower() != "tailscale.exe":
            continue
        try:
            target = path.resolve(strict=True)
            if target.parent != cwd and target.is_file() and target.name.lower() == "tailscale.exe":
                return str(target)
        except (OSError, RuntimeError):
            continue
    raise FileNotFoundError()


def reset_password():
    """Private desktop pipe only. Never initialise or repair a missing account."""
    from backend.cloud import auth
    try:
        if not auth.PERSONAL or not auth.DB.is_file() or auth.DB.resolve() != auth.DB:
            return 1
        with auth.db() as conn:
            owner, = conn.execute("SELECT name, enabled, retired FROM accounts")
            if tuple(owner) != ("owner", 1, 0):
                return 1
        password = json.loads(sys.stdin.buffer.readline(4096))
        if not isinstance(password, str):
            return 1
        auth.manage("password", "owner", password)
        return 0
    except Exception:
        return 1


def node(state):
    own = state["Self"]
    name = own["DNSName"].removesuffix(".")
    ips = [str(ip) for value in own["TailscaleIPs"]
           if (ip := ipaddress.ip_address(value)) in ipaddress.ip_network("100.64.0.0/10")]
    if (state["BackendState"] != "Running" or len(ips) != 1 or len(name) > 253
            or not name.endswith(".ts.net") or len(name.split(".")) < 4
            or not all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in name.split("."))):
        raise ValueError()
    return ips[0], name


def verify(folder, name, days):
    from cryptography import x509
    cert, key = folder / "node.crt", folder / "node.key"
    for path in (cert, key):
        if path.resolve() != path or path.stat().st_nlink != 1:
            raise ValueError()
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key, password=b"")
    leaf = x509.load_pem_x509_certificate(cert.read_bytes())
    now = dt.datetime.now(dt.UTC)
    try:
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound as error:
        raise ValueError() from error
    if (name not in san.get_values_for_type(x509.DNSName)
            or leaf.not_valid_before_utc > now
            or leaf.not_valid_after_utc <= now + dt.timedelta(days=days)):
        raise ValueError()


def certificate(folder, name):
    try:
        verify(folder, name, 14)
    except (OSError, ValueError, KeyError):
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            stage = Path(tmp)
            subprocess.run([cli(), "cert", "--cert-file", str(stage / "node.crt"),
                            "--key-file", str(stage / "node.key"), name],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=45,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            verify(stage, name, 0)
            for file in ("node.key", "node.crt"):
                (stage / file).replace(folder / file)


def account():
    from backend.cloud import auth
    if not auth.DB.exists():
        auth.init()
    with auth.db() as conn:
        rows = conn.execute(f"SELECT {auth.COLUMNS} FROM accounts").fetchall()
    if not rows:
        print("PASSWORD", flush=True)
        password = json.loads(sys.stdin.buffer.readline(4096))
        auth.manage("create", "owner", password, search=True)
        return account()
    row, = rows
    if row["name"] != "owner" or not row["enabled"] or row["retired"]:
        raise ValueError()
    auth.manage("policy", "owner", search=True, file_bytes=128 * auth.MIB,
                total_bytes=max(row["total_bytes"], 100 * 1024 * auth.MIB))


def ensure_first_key(config, data):
    # A fresh local workspace has never encrypted a provider secret. Do not
    # replace a missing key on a workspace that already has encrypted values.
    from contextlib import closing
    import sqlite3
    import base64
    import secrets

    key = config / "master.key"
    if key.exists():
        return
    db = data / "workspace.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        for sql, field in (
            ("SELECT api_key_encrypted FROM provider_configs", None),
            ("SELECT value_json FROM workspace_settings WHERE key='parser_retrieval_v1'",
             "mineru_api_token_encrypted"),
            ("SELECT config_json FROM capability_slots WHERE slot='web_search'", "encrypted"),
        ):
            for value, in conn.execute(sql):
                if (json.loads(value).get(field) if field else value):
                    raise ValueError("restore the original key")
    with tempfile.TemporaryDirectory(dir=config) as temp:
        candidate = Path(temp) / "master.key"
        candidate.write_bytes(base64.urlsafe_b64encode(secrets.token_bytes(32)))
        os.link(candidate, key)


def prepare(*, reconfigure=False):
    from backend.cloud.config import ROOT, check_runtime
    from backend.cloud.personal import directories
    stage = "CONFIG"
    try:
        check_runtime()
        config, data = directories()
        stage = "NETWORK"
        ip, name = node(json.loads(subprocess.check_output(
            [cli(), "status", "--json"], timeout=8, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)))
        print("ONLINE", flush=True)  # End the desktop discovery deadline before TLS/account work.
        # In-place option changes still own both listeners until handoff.
        probes = () if reconfigure else (("127.0.0.1", 18311), (ip, 8443))
        for address, port in probes:
            stage = str(port)
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((address, port))
        stage = "TLS"
        certificate(ROOT / "tls", name)
        stage = "CONFIG"
        ensure_first_key(config, data)
        stage = "AUTH"
        account()
        print("READY", ip, name, flush=True)
    except Exception:
        print(stage, flush=True)
        return 1
    return 0


def configure_subscription_reader(app):
    # Only the shell-owned worker can wait for its sibling. This never
    # authorizes a refresh and is not set by the standalone cloud entrypoint.
    from backend.cloud.policy import local_codex
    app.state.desktop_subscription_reader = local_codex()


class CatalogPipe:
    """One worker loop. Receipts and login keys never leave this process together."""

    def __init__(self):
        self.running = {}
        self.receipts = {}

    @staticmethod
    def identity():
        from backend import subscription
        from backend.cloud import policy
        if not policy.local_codex():
            return None
        policy.require_inference()
        return subscription.login_key(subscription.grant())

    async def refresh(self, owner):
        from backend import subscription
        from backend.workspace.forge.llm_bridge import _get_forge_codex_catalog
        if owner != self.identity():
            return False
        subscription.clear_model_catalog_cache()
        result, status, _ = await _get_forge_codex_catalog(force_refresh=True)
        return bool(status == "ready" and result and result.models and owner == self.identity())

    async def execute(self, action, ticket, owner):
        from backend import subscription

        if not owner or owner != self.identity():
            return False
        if action == "verify":
            return self.receipts.pop(ticket, None) == (owner, subscription.model_catalog_generation())
        if action != "catalog":
            return False
        task = self.running.get(owner)
        if not task:
            task = self.running[owner] = asyncio.create_task(self.refresh(owner))
            task.add_done_callback(lambda _: self.running.pop(owner, None))
        if not await asyncio.shield(task) or owner != self.identity():
            return False
        if len(self.receipts) >= 32:
            self.receipts.clear()
        self.receipts[ticket] = (owner, subscription.model_catalog_generation())
        return True

    def submit(self, loop, action, ticket):
        from backend import subscription

        def reply(future):
            try:
                ok = future.result()
            except Exception:
                ok = False
            _emit_pipe_line(f"DIRECTORY {ticket} {'ok' if ok else 'error'}")

        # Bind at pipe receipt, before scheduling. ContextVars propagate into
        # the worker loop, including its read-only desktop grant resolver.
        with subscription.bind_request_login(desktop_reader=True):
            owner = self.identity()
            pending = asyncio.run_coroutine_threadsafe(self.execute(action, ticket, owner), loop)
            pending.add_done_callback(reply)


def serve(role, port, ip=None):
    import uvicorn
    from backend.cloud.__main__ import listener, lifecycle
    from backend.cloud.config import ROOT, check_runtime
    check_runtime()
    lifecycle(role, "starting")
    args = Namespace(role=role, port=int(port), container=False, tailscale_ip=ip,
                     cert=str(ROOT / "tls/node.crt") if ip else None,
                     key=str(ROOT / "tls/node.key") if ip else None)
    host, tls = listener(args, executable=cli() if ip else None)
    if role == "worker":
        from backend.app import app
        configure_subscription_reader(app)
    else:
        from backend.cloud.gateway import create_app
        app = create_app(verified_ip=ip)

    class OwnedServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                threading.Thread(target=watch, args=(asyncio.get_running_loop(),), daemon=True).start()
                print("BOUND", os.getpid(), self.config.port, flush=True)

    server = OwnedServer(uvicorn.Config(
        app, host=host, port=int(port), **tls, lifespan="on",
        loop="backend.cloud.event_loop:safe_loop_factory", proxy_headers=False,
        access_log=False, limit_concurrency=256, timeout_keep_alive=25 if role == "gateway" and tls else 5,
        timeout_graceful_shutdown=20))

    source_local_slots = threading.BoundedSemaphore(4)

    def handle_source_local(action, ticket, notebook_id, source_id):
        from backend.workspace.common import WorkspaceError
        from backend.workspace.office_preview import (
            open_source_local_internal,
            sync_source_local_internal,
        )

        if not source_local_slots.acquire(blocking=False):
            busy = {"ticket": ticket, "ok": False, "code": "busy"}
            _emit_pipe_line(f"SOURCE_LOCAL {ticket} {json.dumps(busy, ensure_ascii=False, separators=(',', ':'))}")
            return

        def _run():
            payload = {"ticket": ticket, "ok": False, "code": "local_bridge_error"}
            try:
                manager = getattr(app.state, "workspace_manager", None)
                if manager is None:
                    payload["code"] = "workspace_unavailable"
                else:
                    with manager.lease() as store:
                        if action == "openSourceLocal":
                            result = open_source_local_internal(store, notebook_id, source_id)
                            payload = {
                                "ticket": ticket,
                                "ok": True,
                                "opened": bool(result.get("opened", True)),
                                "filename": str(result.get("filename", "")),
                            }
                        else:
                            index_service = getattr(app.state, "index_service", None)
                            result = sync_source_local_internal(
                                store,
                                notebook_id,
                                source_id,
                                index_service=index_service,
                            )
                            payload = {
                                "ticket": ticket,
                                "ok": True,
                                "source_id": str(result["source_id"]),
                                "changed": bool(result["changed"]),
                                "version": int(result["version"]),
                                "size": int(result["size"]),
                                "sha256": str(result["sha256"]),
                            }
            except WorkspaceError as exc:
                payload = {"ticket": ticket, "ok": False, "code": str(exc.code)}
            except Exception:
                payload = {"ticket": ticket, "ok": False, "code": "local_bridge_error"}
            finally:
                source_local_slots.release()
            _emit_pipe_line(
                f"SOURCE_LOCAL {ticket} {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
            )

        threading.Thread(target=_run, daemon=True).start()

    def watch(loop):
        if role != "worker":
            try:
                # Gateway only waits for parent stdin EOF.
                sys.stdin.buffer.readline(96)
            except OSError:
                pass
            finally:
                server.should_exit = True
            return

        pipe = CatalogPipe() if app.state.desktop_subscription_reader else None
        source_local_re = re.compile(
            rb"(openSourceLocal|syncSourceLocal):([a-f0-9]{32}):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\r?\n"
        )
        try:
            while True:
                line = sys.stdin.buffer.readline(256)
                if not line:
                    break
                match = re.fullmatch(rb"(catalog|verify):([a-f0-9]{32})\r?\n", line)
                if match:
                    action, ticket = (part.decode("ascii") for part in match.groups())
                    if not pipe:
                        _emit_pipe_line(f"DIRECTORY {ticket} error")
                        continue
                    try:
                        pipe.submit(loop, action, ticket)
                    except Exception:
                        _emit_pipe_line(f"DIRECTORY {ticket} error")
                    continue
                local_match = source_local_re.fullmatch(line)
                if local_match:
                    action, ticket, nb_id, src_id = (part.decode("ascii") for part in local_match.groups())
                    handle_source_local(action, ticket, nb_id, src_id)
                    continue
                break
        except OSError:
            pass
        finally:
            server.should_exit = True

    server.run()
    lifecycle(role, "stopped")
    return 0 if server.started else 3
