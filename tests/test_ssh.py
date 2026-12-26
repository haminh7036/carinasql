"""Integration tests for SshTunnel using an in-process AsyncSSH server."""

from __future__ import annotations

import asyncio
import socket
import threading
from pathlib import Path
from typing import Any

import asyncssh
import pytest

from carinasql.db.base import DatabaseError
from carinasql.ssh import SshTunnel


class _LocalSshFixture:
    """In-process TCP echo server fronted by an AsyncSSH bastion with encrypted client key."""

    def __init__(self, tmp_path: Path, passphrase: str = "ssh-pass-123") -> None:
        self.tmp_path = tmp_path
        self.passphrase = passphrase
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.client_key = asyncssh.generate_private_key("ssh-ed25519")
        self.client_key_path = tmp_path / "id_ed25519"
        self.client_key_path.write_bytes(
            self.client_key.export_private_key(
                format_name="openssh",
                passphrase=passphrase,
            )
        )
        self.client_key_path.chmod(0o600)
        self.known_hosts_path = tmp_path / "known_hosts"
        pub_line = self.host_key.export_public_key("openssh").decode("ascii").strip()
        self.known_hosts_path.write_text(f"127.0.0.1 {pub_line}\n", encoding="utf-8")

        self.wrong_known_hosts = tmp_path / "wrong_known_hosts"
        other_host_key = asyncssh.generate_private_key("ssh-ed25519")
        other_pub = other_host_key.export_public_key("openssh").decode("ascii").strip()
        self.wrong_known_hosts.write_text(f"127.0.0.1 {other_pub}\n", encoding="utf-8")

        self.ssh_port = 0
        self.echo_port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ssh_server: Any = None
        self._echo_server: Any = None

    def __enter__(self) -> _LocalSshFixture:
        ready = threading.Event()
        err: list[BaseException] = []

        class _TestSshServer(asyncssh.SSHServer):
            def __init__(self, authorized: Any) -> None:
                self._authorized = authorized

            def begin_auth(self, username: str) -> bool:
                return True

            def public_key_auth_supported(self) -> bool:
                return True

            def validate_public_key(self, username: str, key: Any) -> bool:
                return username == "tester" and key.export_public_key() == self._authorized

            def connection_requested(
                self, dest_host: str, dest_port: int, orig_host: str, orig_port: int
            ) -> bool:
                return True

        authorized_pub = self.client_key.export_public_key()

        async def _echo_handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                data = await reader.read(1024)
                writer.write(b"ECHO:" + data)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async def _start() -> None:
            self._echo_server = await asyncio.start_server(_echo_handler, "127.0.0.1", 0)
            self.echo_port = int(self._echo_server.sockets[0].getsockname()[1])
            self._ssh_server = await asyncssh.create_server(
                lambda: _TestSshServer(authorized_pub),
                "127.0.0.1",
                0,
                server_host_keys=[self.host_key],
            )
            self.ssh_port = int(self._ssh_server.sockets[0].getsockname()[1])

        def _run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                loop.run_until_complete(_start())
            except BaseException as exc:
                err.append(exc)
                ready.set()
                loop.close()
                return
            ready.set()
            try:
                loop.run_forever()
            finally:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()
        ready.wait(timeout=5.0)
        if err:
            raise err[0]
        return self

    def __exit__(self, *_: object) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed() and loop.is_running():
            async def _stop() -> None:
                if self._ssh_server is not None:
                    self._ssh_server.close()
                    await self._ssh_server.wait_closed()
                if self._echo_server is not None:
                    self._echo_server.close()
                    await self._echo_server.wait_closed()

            asyncio.run_coroutine_threadsafe(_stop(), loop).result(timeout=3.0)
            loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def test_ssh_tunnel_forwards_data_validates_keys_and_tears_down(tmp_path: Path) -> None:
    with _LocalSshFixture(tmp_path) as fx:
        # Wrong passphrase raises DatabaseError and releases resources
        bad_pw = SshTunnel(
            ssh_host="127.0.0.1",
            ssh_port=fx.ssh_port,
            ssh_user="tester",
            ssh_key_path=str(fx.client_key_path),
            ssh_passphrase="wrong",
            remote_host="127.0.0.1",
            remote_port=fx.echo_port,
            known_hosts=str(fx.known_hosts_path),
        )
        with pytest.raises(DatabaseError, match="SSH tunnel failed"):
            bad_pw.start()
        assert not bad_pw.is_running

        # Host-key mismatch raises DatabaseError
        bad_host = SshTunnel(
            ssh_host="127.0.0.1",
            ssh_port=fx.ssh_port,
            ssh_user="tester",
            ssh_key_path=str(fx.client_key_path),
            ssh_passphrase=fx.passphrase,
            remote_host="127.0.0.1",
            remote_port=fx.echo_port,
            known_hosts=str(fx.wrong_known_hosts),
        )
        with pytest.raises(DatabaseError, match="SSH tunnel failed"):
            bad_host.start()
        assert not bad_host.is_running

        # Valid bcrypt-encrypted key + known_hosts forwards TCP traffic end-to-end
        tunnel = SshTunnel(
            ssh_host="127.0.0.1",
            ssh_port=fx.ssh_port,
            ssh_user="tester",
            ssh_key_path=str(fx.client_key_path),
            ssh_passphrase=fx.passphrase,
            remote_host="127.0.0.1",
            remote_port=fx.echo_port,
            known_hosts=str(fx.known_hosts_path),
        )
        local_host, local_port = tunnel.start()
        assert tunnel.is_running
        try:
            with socket.create_connection((local_host, local_port), timeout=5.0) as sock:
                sock.sendall(b"ping")
                assert sock.recv(1024) == b"ECHO:ping"
        finally:
            tunnel.close()
        assert not tunnel.is_running

        # After close, the local forwarded port is no longer accepting connections
        with pytest.raises(OSError):
            with socket.create_connection((local_host, local_port), timeout=1.0):
                pass


def test_ssh_tunnel_clears_passphrase_and_handles_forward_timeout(tmp_path: Path, monkeypatch: Any) -> None:
    with _LocalSshFixture(tmp_path) as fx:
        # Successful start clears ssh_passphrase from memory
        tunnel = SshTunnel(
            ssh_host="127.0.0.1",
            ssh_port=fx.ssh_port,
            ssh_user="tester",
            ssh_key_path=str(fx.client_key_path),
            ssh_passphrase=fx.passphrase,
            remote_host="127.0.0.1",
            remote_port=fx.echo_port,
            known_hosts=str(fx.known_hosts_path),
        )
        tunnel.start()
        try:
            assert tunnel.ssh_passphrase == ""
            assert tunnel.is_running
        finally:
            tunnel.close()
        assert not tunnel.is_running

        # forward_local_port timeout cleans up connection and clears passphrase
        class _TimeoutConn:
            def __init__(self) -> None:
                self.closed = False

            async def forward_local_port(self, *args: Any, **kwargs: Any) -> Any:
                raise TimeoutError("forward timed out")

            def close(self) -> None:
                self.closed = True

            async def wait_closed(self) -> None:
                return None

            def is_closed(self) -> bool:
                return self.closed

        timeout_conn = _TimeoutConn()

        async def _timeout_connect(*args: Any, **kwargs: Any) -> _TimeoutConn:
            return timeout_conn

        monkeypatch.setattr(asyncssh, "connect", _timeout_connect)
        timeout_tunnel = SshTunnel(
            ssh_host="127.0.0.1",
            ssh_port=fx.ssh_port,
            ssh_user="tester",
            ssh_key_path=str(fx.client_key_path),
            ssh_passphrase=fx.passphrase,
            remote_host="127.0.0.1",
            remote_port=fx.echo_port,
            known_hosts=str(fx.known_hosts_path),
        )
        with pytest.raises(DatabaseError, match="SSH tunnel failed"):
            timeout_tunnel.start()
        assert timeout_conn.closed is True
        assert not timeout_tunnel.is_running
        assert timeout_tunnel.ssh_passphrase == ""

        # CancelledError during connect cleans up and clears passphrase
        async def _cancel_connect(*args: Any, **kwargs: Any) -> Any:
            raise asyncio.CancelledError()

        monkeypatch.setattr(asyncssh, "connect", _cancel_connect)
        cancelled_tunnel = SshTunnel(
            ssh_host="127.0.0.1",
            ssh_port=fx.ssh_port,
            ssh_user="tester",
            ssh_key_path=str(fx.client_key_path),
            ssh_passphrase=fx.passphrase,
            remote_host="127.0.0.1",
            remote_port=fx.echo_port,
            known_hosts=str(fx.known_hosts_path),
        )
        with pytest.raises(DatabaseError, match="SSH tunnel failed"):
            cancelled_tunnel.start()
        assert not cancelled_tunnel.is_running
        assert cancelled_tunnel.ssh_passphrase == ""
