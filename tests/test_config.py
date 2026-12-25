"""Unit tests for ConnectionProfile, ConnectionStore, SecretStore, and target parsing."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from carinasql.config import ConnectionProfile, ConnectionStore, SecretStore, profile_from_target


class FakeSecretStore(SecretStore):
    """In-memory keyring replacement for tests."""

    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.data: dict[str, str] = {}

    def get_password(self, profile_id: str) -> str | None:
        if not self.available:
            return None
        return self.data.get(profile_id)

    def set_password(self, profile_id: str, password: str) -> bool:
        if not self.available:
            return False
        self.data[profile_id] = password
        return True

    def delete_password(self, profile_id: str) -> None:
        self.data.pop(profile_id, None)


def test_store_roundtrip_permissions_and_no_plaintext_password(tmp_path: Path) -> None:
    cfg = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg, secrets=secrets)

    p1 = ConnectionProfile(name="local", dialect="sqlite", file_path="/tmp/a.db")
    p2 = ConnectionProfile(
        name="pg",
        dialect="postgresql",
        host="db.local",
        database="app",
        username="dev",
        password="secret",
        save_password=True,
    )
    store.upsert(p1)
    store.upsert(p2)
    assert store.save_secret(p2) is True

    mode = stat.S_IMODE(cfg.stat().st_mode)
    assert mode == 0o600

    raw_text = cfg.read_text(encoding="utf-8")
    assert "secret" not in raw_text
    assert '"password"' not in raw_text

    loaded = store.load()
    assert [p.id for p in loaded] == [p1.id, p2.id]
    assert loaded[1].port == 5432
    assert loaded[1].password == ""
    assert loaded[1].save_password is True
    assert store.load_password(loaded[1]) == "secret"

    p2_updated = ConnectionProfile(
        id=p2.id,
        name="pg-updated",
        dialect="postgresql",
        host="db.local",
        port=5433,
        database="app",
        username="dev",
        password="",
        save_password=True,
    )
    store.upsert(p2_updated)
    # Empty password with save_password=True keeps existing keyring entry
    assert store.save_secret(p2_updated) is True
    assert secrets.data[p2.id] == "secret"

    # Unchecking save_password removes the keyring entry
    p2_no_save = ConnectionProfile(
        id=p2.id,
        name="pg-updated",
        dialect="postgresql",
        host="db.local",
        port=5433,
        database="app",
        username="dev",
        password="temp",
        save_password=False,
    )
    assert store.save_secret(p2_no_save) is True
    assert p2.id not in secrets.data
    assert store.load_password(p2_no_save) is None

    # Re-save then delete profile clears keyring
    assert store.save_secret(p2) is True
    assert secrets.data[p2.id] == "secret"
    store.remove(p2.id)
    assert p2.id not in secrets.data
    assert [p.id for p in store.load()] == [p1.id]


def test_store_unavailable_keyring_and_legacy_plaintext_strip(tmp_path: Path) -> None:
    cfg = tmp_path / "connections.json"
    legacy = [
        {
            "id": "legacy1",
            "name": "old-pg",
            "dialect": "postgresql",
            "host": "127.0.0.1",
            "port": 5432,
            "database": "app",
            "username": "u",
            "password": "leaked-value",
        }
    ]
    cfg.write_text(json.dumps(legacy), encoding="utf-8")

    secrets = FakeSecretStore(available=False)
    store = ConnectionStore(cfg, secrets=secrets)
    loaded = store.load()
    assert len(loaded) == 1
    assert loaded[0].password == ""
    assert loaded[0].save_password is False

    loaded[0].password = "session-pw"
    loaded[0].save_password = True
    assert store.save_secret(loaded[0]) is False
    store.save(loaded)
    assert "leaked-value" not in cfg.read_text(encoding="utf-8")
    assert "session-pw" not in cfg.read_text(encoding="utf-8")


def test_profile_from_target_sqlite_and_dsns() -> None:
    mem = profile_from_target(":memory:")
    assert mem.dialect == "sqlite"
    assert mem.file_path == ":memory:"

    path_p = profile_from_target("/tmp/example.db")
    assert path_p.dialect == "sqlite"
    assert path_p.file_path == "/tmp/example.db"

    url_sqlite = profile_from_target("sqlite:///tmp/other.db")
    assert url_sqlite.dialect == "sqlite"
    assert url_sqlite.file_path == "/tmp/other.db"

    pg = profile_from_target("postgres://alice:p%40ss@localhost:5435/sales?sslmode=require")
    assert pg.dialect == "postgresql"
    assert pg.host == "localhost"
    assert pg.port == 5435
    assert pg.username == "alice"
    assert pg.password == "p@ss"
    assert pg.database == "sales"
    assert pg.ssl_mode == "require"

    my = profile_from_target("mysql://root:pw@127.0.0.1/shop")
    assert my.dialect == "mysql"
    assert my.port == 3306
    assert my.database == "shop"


def test_profile_from_target_rejects_unknown_scheme() -> None:
    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        profile_from_target("oracle://host/db")
