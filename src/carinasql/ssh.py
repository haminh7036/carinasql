# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""AsyncSSH-backed local TCP port forwarding tunnel."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from carinasql.config import ConnectionProfile

_DEFAULT_KNOWN_HOSTS = object()


class SshTunnel:
    """Manage an SSH local port-forwarding tunnel on a background asyncio loop."""

    def __init__(
        self,
        *,
        ssh_host: str,
        ssh_port: int,
        ssh_user: str = "",
        ssh_key_path: str = "",
        ssh_passphrase: str = "",
        remote_host: str = "127.0.0.1",
        remote_port: int,
        connect_timeout: float = 15.0,
        known_hosts: Any = _DEFAULT_KNOWN_HOSTS,
    ) -> None:
        self.ssh_host = ssh_host
        self.ssh_port = ssh_port
        self.ssh_user = ssh_user
        self.ssh_key_path = ssh_key_path
        self.ssh_passphrase = ssh_passphrase
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.connect_timeout = connect_timeout
        self.known_hosts = known_hosts

        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._conn: Any = None
        self._listener: Any = None
        self._local_host = "127.0.0.1"
        self._local_port = 0

    @property
    def local_host(self) -> str:
        return self._local_host

    @property
    def local_port(self) -> int:
        return self._local_port

    @property
    def local_address(self) -> tuple[str, int]:
        return (self._local_host, self._local_port)

    @property
    def is_running(self) -> bool:
        if self._listener is None or self._local_port <= 0:
            return False
        if self._thread is None or not self._thread.is_alive():
            return False
        is_closed = getattr(self._conn, "is_closed", None)
        if callable(is_closed) and bool(is_closed()):
            return False
        return True

    def start(self) -> tuple[str, int]:
        """Start the SSH tunnel and return the bound (local_host, local_port)."""
        from carinasql.db.base import DatabaseError

        with self._lock:
            if self.is_running:
                return self.local_address

            ready = threading.Event()
            loop_holder: list[asyncio.AbstractEventLoop] = []

            def _run_loop() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop_holder.append(loop)
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(
                            asyncio.gather(*pending, return_exceptions=True)
                        )
                    loop.close()

            thread = threading.Thread(target=_run_loop, name="carinasql-ssh", daemon=True)
            thread.start()
            ready.wait(timeout=5.0)
            if not loop_holder:
                raise DatabaseError("SSH tunnel failed: event loop did not start.")
            loop = loop_holder[0]
            self._loop = loop
            self._thread = thread

        async def _open() -> tuple[Any, Any, int]:
            import asyncssh  # type: ignore[import-not-found]

            kwargs: dict[str, Any] = {
                "host": self.ssh_host,
                "port": self.ssh_port,
                "username": self.ssh_user or None,
                "keepalive_interval": 30,
            }
            if self.ssh_key_path.strip():
                kwargs["client_keys"] = [str(Path(self.ssh_key_path.strip()).expanduser())]
            if self.ssh_passphrase:
                kwargs["passphrase"] = self.ssh_passphrase
            if self.known_hosts is not _DEFAULT_KNOWN_HOSTS:
                kwargs["known_hosts"] = self.known_hosts

            conn = await asyncio.wait_for(
                asyncssh.connect(**kwargs),
                timeout=self.connect_timeout,
            )
            try:
                listener = await asyncio.wait_for(
                    conn.forward_local_port(
                        "127.0.0.1",
                        0,
                        self.remote_host,
                        self.remote_port,
                    ),
                    timeout=self.connect_timeout,
                )
                bound_port = int(listener.get_port())
            except BaseException:
                conn.close()
                try:
                    await asyncio.wait_for(conn.wait_closed(), timeout=2.0)
                except Exception:
                    pass
                raise
            return conn, listener, bound_port

        future = asyncio.run_coroutine_threadsafe(_open(), loop)
        try:
            conn, listener, bound_port = future.result(timeout=self.connect_timeout + 5.0)
        except Exception as exc:
            future.cancel()
            self.close()
            raise DatabaseError(f"SSH tunnel failed: {exc}") from exc
        finally:
            self.ssh_passphrase = ""

        closed_concurrently = False
        with self._lock:
            if self._loop is not loop:
                closed_concurrently = True
            else:
                self._conn = conn
                self._listener = listener
                self._local_port = bound_port
        if closed_concurrently:
            async def _cleanup_late() -> None:
                listener.close()
                conn.close()
                try:
                    await asyncio.wait_for(conn.wait_closed(), timeout=2.0)
                except Exception:
                    pass

            if not loop.is_closed() and loop.is_running():
                try:
                    asyncio.run_coroutine_threadsafe(_cleanup_late(), loop).result(timeout=3.0)
                except Exception:
                    pass
            raise DatabaseError("SSH tunnel was closed while starting.")
        return self.local_address

    def close(self) -> None:
        """Close the port forwarder, SSH session, and background event loop."""
        with self._lock:
            loop = self._loop
            thread = self._thread
            conn = self._conn
            listener = self._listener
            self._loop = None
            self._thread = None
            self._conn = None
            self._listener = None
            self._local_port = 0

        if loop is not None and not loop.is_closed():
            if loop.is_running() and (listener is not None or conn is not None):
                async def _shutdown() -> None:
                    if listener is not None:
                        listener.close()
                    if conn is not None:
                        conn.close()
                        try:
                            await asyncio.wait_for(conn.wait_closed(), timeout=2.0)
                        except Exception:
                            pass

                try:
                    asyncio.run_coroutine_threadsafe(_shutdown(), loop).result(timeout=3.0)
                except Exception:
                    pass
            if loop.is_running():
                loop.call_soon_threadsafe(loop.stop)

        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)


def create_ssh_tunnel(
    profile: ConnectionProfile,
    *,
    default_remote_port: int,
) -> SshTunnel:
    """Build an SshTunnel from a ConnectionProfile."""
    return SshTunnel(
        ssh_host=profile.ssh_host.strip(),
        ssh_port=profile.ssh_port or 22,
        ssh_user=profile.ssh_user.strip(),
        ssh_key_path=profile.ssh_key_path.strip(),
        ssh_passphrase=profile.ssh_passphrase,
        remote_host=profile.host or "127.0.0.1",
        remote_port=profile.port or default_remote_port,
    )
