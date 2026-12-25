"""Unit tests for ConnectionProfile, ConnectionStore, and target parsing."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from carinasql.config import ConnectionProfile, ConnectionStore, profile_from_target


def test_store_roundtrip_and_permissions(tmp_path: Path) -> None:
    cfg = tmp_path / "connections.json"
    store = ConnectionStore(cfg)

    p1 = ConnectionProfile(name="local", dialect="sqlite", file_path="/tmp/a.db")
    p2 = ConnectionProfile(
        name="pg",
        dialect="postgresql",
        host="db.local",
        database="app",
        username="dev",
        password="secret",
    )
    store.upsert(p1)
    store.upsert(p2)

    mode = stat.S_IMODE(cfg.stat().st_mode)
    assert mode == 0o600

    loaded = store.load()
    assert [p.id for p in loaded] == [p1.id, p2.id]
    assert loaded[1].port == 5432
    assert loaded[1].password == "secret"

    p2_updated = ConnectionProfile(
        id=p2.id,
        name="pg-updated",
        dialect="postgresql",
        host="db.local",
        port=5433,
        database="app",
        username="dev",
        password="secret",
    )
    store.upsert(p2_updated)
    loaded2 = store.load()
    assert len(loaded2) == 2
    assert loaded2[1].name == "pg-updated"
    assert loaded2[1].port == 5433

    store.remove(p1.id)
    assert [p.id for p in store.load()] == [p2.id]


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
