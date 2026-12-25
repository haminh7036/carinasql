"""Connection profiles, persistence, and DSN/path parsing."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, unquote, urlparse

from platformdirs import user_config_dir

Dialect = Literal["sqlite", "postgresql", "mysql"]

DEFAULT_PORTS: dict[str, int] = {
    "postgresql": 5432,
    "mysql": 3306,
}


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
    password: str = ""
    file_path: str = ""
    ssl_mode: str = ""

    def __post_init__(self) -> None:
        if not self.port and self.dialect in DEFAULT_PORTS:
            self.port = DEFAULT_PORTS[self.dialect]

    def summary(self) -> str:
        """Short display string describing target endpoint without password."""
        if self.dialect == "sqlite":
            return self.file_path or ":memory:"
        user_part = f"{self.username}@" if self.username else ""
        db_part = f"/{self.database}" if self.database else ""
        return f"{user_part}{self.host}:{self.port}{db_part}"

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ConnectionProfile:
        dialect = str(data.get("dialect", "sqlite")).lower()
        if dialect == "postgres":
            dialect = "postgresql"
        if dialect not in ("sqlite", "postgresql", "mysql"):
            raise ValueError(f"Unsupported dialect: {dialect!r}")
        raw_port = data.get("port", 0)
        port = int(raw_port) if raw_port else 0
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            name=str(data.get("name") or "Connection"),
            dialect=dialect,  # type: ignore[arg-type]
            host=str(data.get("host") or "127.0.0.1"),
            port=port,
            database=str(data.get("database") or ""),
            username=str(data.get("username") or ""),
            password=str(data.get("password") or ""),
            file_path=str(data.get("file_path") or ""),
            ssl_mode=str(data.get("ssl_mode") or ""),
        )


def default_config_path() -> Path:
    return Path(user_config_dir("carinasql")) / "connections.json"


class ConnectionStore:
    """JSON-backed connection profile store with restrictive file permissions."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_config_path()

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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([p.to_dict() for p in profiles], indent=2) + "\n"
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, self.path)
        os.chmod(self.path, 0o600)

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
            if parsed.netloc in ("", None) and parsed.path == "/:memory:":
                file_path = ":memory:"
            elif parsed.netloc and parsed.path:
                # e.g. sqlite://relative/path.db
                file_path = f"{parsed.netloc}{parsed.path}"
            else:
                raw_path = unquote(parsed.path)
                # sqlite:///abs/path.db -> /abs/path.db
                file_path = raw_path if raw_path else ":memory:"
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
