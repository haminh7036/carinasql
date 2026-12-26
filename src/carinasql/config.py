# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Connection profiles, persistence, and DSN/path parsing."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, unquote, urlparse

import keyring
from keyring.errors import KeyringError, PasswordDeleteError
from platformdirs import user_config_dir

Dialect = Literal["sqlite", "postgresql", "mysql"]
Environment = Literal["", "development", "staging", "production"]
VALID_ENVIRONMENTS: tuple[str, ...] = ("", "development", "staging", "production")
KEYRING_SERVICE = "carinasql"

DEFAULT_PORTS: dict[str, int] = {
    "postgresql": 5432,
    "mysql": 3306,
}
DEFAULT_SSH_PORT = 22


def write_json_atomic(path: Path, data: object) -> None:
    """Write JSON atomically with mode 0o600 using a unique sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = json.dumps(data, indent=2) + "\n"
    fd, raw_tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(raw_tmp)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class SecretStore:
    """OS keyring wrapper for saved connection passwords."""

    def get_password(self, profile_id: str) -> str | None:
        try:
            return keyring.get_password(KEYRING_SERVICE, profile_id)
        except (KeyringError, RuntimeError, OSError):
            return None

    def set_password(self, profile_id: str, password: str) -> bool:
        try:
            keyring.set_password(KEYRING_SERVICE, profile_id, password)
            return True
        except (KeyringError, RuntimeError, OSError):
            return False

    def delete_password(self, profile_id: str) -> None:
        try:
            keyring.delete_password(KEYRING_SERVICE, profile_id)
        except (PasswordDeleteError, KeyringError, RuntimeError, OSError):
            pass


@dataclass(slots=True)
class ConnectionProfile:
    """Saved database connection definition."""

    name: str
    dialect: Dialect
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    host: str = "127.0.0.1"
    port: int = 0
    database: str = ""
    username: str = ""
    password: str = field(default="", repr=False)
    file_path: str = ""
    ssl_mode: str = ""
    save_password: bool = False
    ssh_enabled: bool = False
    ssh_host: str = ""
    ssh_port: int = DEFAULT_SSH_PORT
    ssh_user: str = ""
    ssh_key_path: str = ""
    ssh_passphrase: str = field(default="", repr=False)
    save_ssh_passphrase: bool = False
    read_only: bool = False
    environment: Environment = ""

    def __post_init__(self) -> None:
        if self.port <= 0 and self.dialect in DEFAULT_PORTS:
            self.port = DEFAULT_PORTS[self.dialect]
        if self.ssh_port <= 0:
            self.ssh_port = DEFAULT_SSH_PORT
        if self.environment not in VALID_ENVIRONMENTS:
            self.environment = ""

    @property
    def uses_ssh_tunnel(self) -> bool:
        return (
            self.dialect != "sqlite"
            and self.ssh_enabled
            and bool(self.ssh_host.strip())
        )

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data.pop("password", None)
        data.pop("ssh_passphrase", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ConnectionProfile:
        dialect = str(data.get("dialect", "sqlite")).lower()
        if dialect == "postgres":
            dialect = "postgresql"
        if dialect not in ("sqlite", "postgresql", "mysql"):
            raise ValueError(f"Unsupported dialect: {dialect!r}")
        raw_port = data.get("port", 0)
        try:
            port = int(raw_port) if raw_port else 0  # type: ignore[arg-type]
        except (TypeError, ValueError):
            port = 0
        raw_ssh_port = data.get("ssh_port", DEFAULT_SSH_PORT)
        try:
            ssh_port = int(raw_ssh_port) if raw_ssh_port else DEFAULT_SSH_PORT  # type: ignore[arg-type]
        except (TypeError, ValueError):
            ssh_port = DEFAULT_SSH_PORT
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            name=str(data.get("name") or "Connection"),
            dialect=dialect,  # type: ignore[arg-type]
            host=str(data.get("host") or "127.0.0.1"),
            port=port,
            database=str(data.get("database") or ""),
            username=str(data.get("username") or ""),
            password="",
            file_path=str(data.get("file_path") or ""),
            ssl_mode=str(data.get("ssl_mode") or ""),
            save_password=bool(data.get("save_password", False)),
            ssh_enabled=bool(data.get("ssh_enabled", False)),
            ssh_host=str(data.get("ssh_host") or ""),
            ssh_port=ssh_port,
            ssh_user=str(data.get("ssh_user") or ""),
            ssh_key_path=str(data.get("ssh_key_path") or ""),
            ssh_passphrase="",
            save_ssh_passphrase=bool(data.get("save_ssh_passphrase", False)),
            read_only=bool(data.get("read_only", False)),
            environment=str(data.get("environment") or "").lower()  # type: ignore[arg-type]
            if str(data.get("environment") or "").lower() in VALID_ENVIRONMENTS
            else "",
        )


def default_config_path() -> Path:
    return Path(user_config_dir("carinasql")) / "connections.json"


class ConnectionStore:
    """JSON-backed connection profile store paired with OS keyring secrets."""

    def __init__(self, path: Path | None = None, secrets: SecretStore | None = None) -> None:
        self.path = Path(path) if path is not None else default_config_path()
        self.secrets = secrets if secrets is not None else SecretStore()

    def load(self) -> list[ConnectionProfile]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        profiles: list[ConnectionProfile] = []
        for item in raw:
            if isinstance(item, dict):
                try:
                    profiles.append(ConnectionProfile.from_dict(item))
                except ValueError:
                    continue
        return profiles

    def save(self, profiles: list[ConnectionProfile]) -> None:
        write_json_atomic(self.path, [p.to_dict() for p in profiles])

    @staticmethod
    def _ssh_secret_key(profile_id: str) -> str:
        return f"{profile_id}:ssh"

    def load_password(self, profile: ConnectionProfile) -> str | None:
        if profile.dialect == "sqlite" or not profile.save_password:
            return None
        return self.secrets.get_password(profile.id)

    def load_ssh_passphrase(self, profile: ConnectionProfile) -> str | None:
        if not profile.uses_ssh_tunnel or not profile.save_ssh_passphrase:
            return None
        return self.secrets.get_password(self._ssh_secret_key(profile.id))

    def save_secret(self, profile: ConnectionProfile) -> bool:
        if profile.dialect == "sqlite":
            return True
        pw_ok = True
        if profile.save_password and profile.password:
            pw_ok = self.secrets.set_password(profile.id, profile.password)
        elif not profile.save_password:
            self.secrets.delete_password(profile.id)

        ssh_ok = True
        ssh_key = self._ssh_secret_key(profile.id)
        if profile.ssh_enabled and profile.save_ssh_passphrase and profile.ssh_passphrase:
            ssh_ok = self.secrets.set_password(ssh_key, profile.ssh_passphrase)
        elif not profile.ssh_enabled or not profile.save_ssh_passphrase:
            self.secrets.delete_password(ssh_key)
        return pw_ok and ssh_ok

    def upsert(self, profile: ConnectionProfile) -> list[ConnectionProfile]:
        profiles = self.load()
        for idx, existing in enumerate(profiles):
            if existing.id == profile.id:
                profiles[idx] = profile
                self.save(profiles)
                return profiles
        profiles.append(profile)
        self.save(profiles)
        return profiles

    def remove(self, profile_id: str) -> list[ConnectionProfile]:
        profiles = [p for p in self.load() if p.id != profile_id]
        self.save(profiles)
        self.secrets.delete_password(profile_id)
        self.secrets.delete_password(self._ssh_secret_key(profile_id))
        return profiles


def profile_from_target(target: str) -> ConnectionProfile:
    """Build a ConnectionProfile from a SQLite file path or database DSN."""
    cleaned = target.strip()
    if not cleaned:
        raise ValueError("Connection target cannot be empty.")

    if "://" in cleaned:
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        if "+" in scheme:
            scheme = scheme.split("+", 1)[0]

        if scheme == "sqlite":
            if parsed.netloc == ":memory:" or (
                parsed.netloc in ("", None) and parsed.path in ("", "/:memory:")
            ):
                file_path = ":memory:"
            elif parsed.netloc:
                # e.g. sqlite://demo.db or sqlite://relative/path.db
                file_path = unquote(f"{parsed.netloc}{parsed.path}")
            else:
                file_path = unquote(parsed.path) or ":memory:"
            name = ":memory:" if file_path == ":memory:" else Path(file_path).name or "sqlite"
            return ConnectionProfile(name=name, dialect="sqlite", file_path=file_path)

        if scheme in ("postgresql", "postgres"):
            dialect: Dialect = "postgresql"
        elif scheme in ("mysql", "mariadb"):
            dialect = "mysql"
        else:
            raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")

        database = unquote(parsed.path.lstrip("/"))
        query = parse_qs(parsed.query)
        ssl_mode = query.get("sslmode", [""])[0]
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or DEFAULT_PORTS[dialect]
        username = unquote(parsed.username) if parsed.username else ""
        password = unquote(parsed.password) if parsed.password else ""
        name = database or host
        return ConnectionProfile(
            name=name,
            dialect=dialect,
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
            ssl_mode=ssl_mode,
        )

    if cleaned == ":memory:":
        return ConnectionProfile(name=":memory:", dialect="sqlite", file_path=":memory:")

    expanded = str(Path(cleaned).expanduser())
    name = Path(expanded).name or "sqlite"
    return ConnectionProfile(name=name, dialect="sqlite", file_path=expanded)
