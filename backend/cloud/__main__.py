"""Private service entry points. Never trust forwarded headers from a peer."""

import argparse
import ipaddress
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from .config import PERSONAL, check_runtime


def listener(args, *, executable=None):
    if not PERSONAL:
        if args.tailscale_ip or args.cert or args.key:
            raise ValueError("TLS options are for personal mode")
        return ("0.0.0.0" if args.container else "127.0.0.1"), {}
    if args.container:
        raise ValueError("personal mode forbids wildcard binding")
    if not args.tailscale_ip:
        if (
            args.cert
            or args.key
            or (
                args.role == "gateway"
                and os.environ["EXAM_ORIGIN"] != f"http://127.0.0.1:{args.port}"
            )
        ):
            raise ValueError("expected exact loopback origin")
        return "127.0.0.1", {}
    if (
        args.role != "gateway"
        or args.port != 8443
        or not args.cert
        or not args.key
        or ipaddress.IPv4Address(args.tailscale_ip)
        not in ipaddress.IPv4Network("100.64.0.0/10")
    ):
        raise ValueError(
            "personal Tailscale requires local tailnet IPv4 and HTTPS 8443"
        )
    options = {}
    if executable:
        options.update(stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    state = json.loads(
        subprocess.check_output(
            [executable or "tailscale", "status", "--json"], timeout=8, **options
        )
    )
    node = state["Self"]
    name = node["DNSName"].rstrip(".")
    if (
        state["BackendState"] != "Running"
        or args.tailscale_ip not in node["TailscaleIPs"]
        or not name.endswith(".ts.net")
        or os.environ["EXAM_ORIGIN"] != f"https://{name}:8443"
    ):
        raise ValueError("not this node's Tailscale address or HTTPS name")
    return args.tailscale_ip, {"ssl_certfile": args.cert, "ssl_keyfile": args.key}


def prepare_stdio():
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        try:
            if stream is None or stream.closed or not stream.writable():
                raise OSError()
            stream.reconfigure(
                encoding="utf-8", errors="backslashreplace", line_buffering=True
            )
            stream.flush()
        except (AttributeError, OSError, ValueError, UnicodeError):
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115 - process stream


def lifecycle(role, state):
    destination = os.getenv("EXAM_CLOUD_LOG")
    if not destination:
        return
    path = Path(destination)
    if not path.is_absolute() or path.suffix.lower() != ".log" or path.is_symlink():
        raise ValueError("expected private absolute .log file")
    try:
        with path.open("a", encoding="utf-8") as output:
            print(datetime.now(UTC).isoformat(), role, state, file=output)
    except OSError:
        # A full or unwritable diagnostics directory must not stop the server.
        pass


def main():
    prepare_stdio()
    check_runtime()
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["gateway", "worker"])
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--container", action="store_true", help="Only on a private container network"
    )
    parser.add_argument("--tailscale-ip")
    parser.add_argument("--cert")
    parser.add_argument("--key")
    args = parser.parse_args()
    lifecycle(args.role, "starting")
    host, tls = listener(args)
    if args.role == "gateway":
        from .gateway import create_app

        app = create_app(verified_ip=args.tailscale_ip)
    else:
        from ..app import app
    uvicorn.run(
        app,
        host=host,
        **tls,
        port=args.port,
        workers=1,
        loop="backend.cloud.event_loop:safe_loop_factory",
        use_colors=False,
        proxy_headers=False,
        access_log=False,
        limit_concurrency=256,
        timeout_keep_alive=25 if args.role == "gateway" and tls else 5,
        timeout_graceful_shutdown=20,
    )
    lifecycle(args.role, "stopped")


if __name__ == "__main__":
    main()
