"""Windows-safe asyncio event loop factory for uvicorn services."""

from __future__ import annotations

import asyncio
import logging
import socket
import sys
import time
from collections import deque

logger = logging.getLogger(__name__)

_REBUILD_WINDOW_SECONDS = 10.0
_MAX_REBUILDS_PER_WINDOW = 5


if sys.platform == "win32":

    class SafeProactorEventLoop(asyncio.ProactorEventLoop):
        """Guard against CPython ProactorEventLoop self-pipe EOF 100% CPU spin.

        On Windows, CPython's ``BaseProactorEventLoop._loop_self_reading`` never
        checks whether ``f.result()`` is ``b""`` (EOF). If the loopback self-pipe
        socketpair receives a clean EOF (for example after Windows sleep/wake or
        VPN/TUN loopback reset), ``WSARecv`` completes immediately with 0 bytes
        in an unbounded tight loop (~150k-174k 0-byte OtherOps/s, 100% single
        core CPU). Rebuilding the socketpair recovers ``call_soon_threadsafe``
        immediately while keeping idle CPU at 0%.
        """

        def __init__(self, proactor=None):
            self._self_pipe_rebuilds: deque[float] = deque()
            super().__init__(proactor)

        def _rebuild_self_pipe(self) -> bool:
            now = time.monotonic()
            while (
                self._self_pipe_rebuilds
                and now - self._self_pipe_rebuilds[0] > _REBUILD_WINDOW_SECONDS
            ):
                self._self_pipe_rebuilds.popleft()
            if len(self._self_pipe_rebuilds) >= _MAX_REBUILDS_PER_WINDOW:
                logger.warning(
                    "Proactor self-pipe rebuild rate limit reached; stopping self-pipe reader to avoid CPU spin."
                )
                self._self_reading_future = None
                return False
            self._self_pipe_rebuilds.append(now)

            old_ssock = self._ssock
            old_csock = self._csock
            new_ssock, new_csock = socket.socketpair()
            new_ssock.setblocking(False)
            new_csock.setblocking(False)
            self._ssock = new_ssock
            self._csock = new_csock
            self._self_reading_future = None
            for sock in (old_ssock, old_csock):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            return True

        def _loop_self_reading(self, f=None):
            try:
                if f is not None:
                    data = f.result()  # may raise
                    if not data:
                        if self._self_reading_future is not f or self.is_closed():
                            return
                        if not self._rebuild_self_pipe():
                            return
                        f = None
                if self._self_reading_future is not f:
                    return
                if self.is_closed() or self._ssock is None:
                    return
                f = self._proactor.recv(self._ssock, 4096)
            except asyncio.CancelledError:
                return
            except (SystemExit, KeyboardInterrupt):
                raise
            except OSError as exc:
                if self._self_reading_future is not f or self.is_closed():
                    return
                if self._rebuild_self_pipe():
                    try:
                        f = self._proactor.recv(self._ssock, 4096)
                    except OSError:
                        self.call_exception_handler(
                            {
                                "message": "Error on reading from the event loop self pipe",
                                "exception": exc,
                                "loop": self,
                            }
                        )
                        return
                    self._self_reading_future = f
                    f.add_done_callback(self._loop_self_reading)
                    return
                self.call_exception_handler(
                    {
                        "message": "Error on reading from the event loop self pipe",
                        "exception": exc,
                        "loop": self,
                    }
                )
            except BaseException as exc:
                self.call_exception_handler(
                    {
                        "message": "Error on reading from the event loop self pipe",
                        "exception": exc,
                        "loop": self,
                    }
                )
            else:
                self._self_reading_future = f
                f.add_done_callback(self._loop_self_reading)


def safe_loop_factory() -> asyncio.AbstractEventLoop:
    """Return a spin-guarded ProactorEventLoop on Windows and SelectorEventLoop elsewhere."""
    if sys.platform == "win32":
        return SafeProactorEventLoop()
    return asyncio.SelectorEventLoop()
