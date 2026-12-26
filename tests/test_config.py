"""Unit tests for ConnectionProfile, ConnectionStore, SecretStore, and target parsing."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from tui_helpers import FakeSecretStore

from carinasql.config import ConnectionProfile, ConnectionStore, profile_from_target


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


def test_store_ssh_passphrase_keyring_and_no_json_leak(tmp_path: Path) -> None:
    cfg = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg, secrets=secrets)

    profile = ConnectionProfile(
        name="bastion-pg",
        dialect="postgresql",
        host="10.0.0.5",
        port=5432,
        database="prod",
        username="app",
        password="db-secret-value",
        save_password=True,
        ssh_enabled=True,
        ssh_host="bastion.example.com",
        ssh_port=2222,
        ssh_user="ubuntu",
        ssh_key_path="~/.ssh/id_ed25519",
        ssh_passphrase="ssh-secret-value",
        save_ssh_passphrase=True,
    )
    assert profile.uses_ssh_tunnel is True
    store.upsert(profile)
    assert store.save_secret(profile) is True

    raw = cfg.read_text(encoding="utf-8")
    assert "db-secret-value" not in raw
    assert "ssh-secret-value" not in raw
    assert '"password"' not in raw
    assert '"ssh_passphrase"' not in raw
    assert secrets.data[profile.id] == "db-secret-value"
    assert secrets.data[f"{profile.id}:ssh"] == "ssh-secret-value"

    loaded = store.load()[0]
    assert loaded.uses_ssh_tunnel is True
    assert loaded.ssh_host == "bastion.example.com"
    assert loaded.ssh_port == 2222
    assert loaded.ssh_passphrase == ""
    assert store.load_ssh_passphrase(loaded) == "ssh-secret-value"

    # Empty passphrase with save_ssh_passphrase=True keeps existing keyring entry
    assert store.save_secret(loaded) is True
    assert secrets.data[f"{profile.id}:ssh"] == "ssh-secret-value"

    # Legacy JSON containing ssh_passphrase strips it on load
    legacy_data = [
        {
            "id": "leg_ssh",
            "name": "legacy",
            "dialect": "mysql",
            "ssh_enabled": True,
            "ssh_host": "jump.local",
            "ssh_passphrase": "leaked-ssh-passphrase",
        }
    ]
    cfg.write_text(json.dumps(legacy_data), encoding="utf-8")
    legacy_loaded = store.load()[0]
    assert legacy_loaded.ssh_passphrase == ""

    # Removing profile deletes both DB password and SSH passphrase from keyring
    store.remove(profile.id)
    assert profile.id not in secrets.data
    assert f"{profile.id}:ssh" not in secrets.data


def test_store_read_only_and_environment_roundtrip_and_fallback(tmp_path: Path) -> None:
    cfg = tmp_path / "connections.json"
    store = ConnectionStore(cfg, secrets=FakeSecretStore())

    prod_ro = ConnectionProfile(
        name="prod-ro",
        dialect="postgresql",
        host="db.prod",
        database="app",
        read_only=True,
        environment="production",
    )
    bad_env = ConnectionProfile(
        name="bad-env",
        dialect="sqlite",
        file_path=":memory:",
        environment="invalid-env",  # type: ignore[arg-type]
    )
    assert bad_env.environment == ""
    store.upsert(prod_ro)
    store.upsert(bad_env)

    loaded = {p.name: p for p in store.load()}
    assert loaded["prod-ro"].read_only is True
    assert loaded["prod-ro"].environment == "production"
    assert loaded["bad-env"].read_only is False
    assert loaded["bad-env"].environment == ""

    # Legacy JSON without read_only/environment defaults cleanly; unknown env falls back to ""
    cfg.write_text(
        json.dumps(
            [
                {"id": "leg", "name": "legacy", "dialect": "sqlite", "file_path": ":memory:"},
                {
                    "id": "unk",
                    "name": "unknown",
                    "dialect": "mysql",
                    "environment": "qa",
                    "read_only": True,
                },
            ]
        ),
        encoding="utf-8",
    )
    by_id = {p.id: p for p in store.load()}
    assert by_id["leg"].read_only is False
    assert by_id["leg"].environment == ""
    assert by_id["unk"].read_only is True
    assert by_id["unk"].environment == ""


def test_security_profile_repr_port_sqlite_relative_url_and_atomic_write(tmp_path: Path) -> None:
    import os

    from carinasql.config import write_json_atomic

    prof = ConnectionProfile(
        name="secret-conn",
        dialect="postgresql",
        password="db-super-secret",
        ssh_passphrase="ssh-super-secret",
    )
    rendered = repr(prof)
    assert "db-super-secret" not in rendered
    assert "ssh-super-secret" not in rendered

    rel_sqlite = profile_from_target("sqlite://demo.db")
    assert rel_sqlite.dialect == "sqlite"
    assert rel_sqlite.file_path == "demo.db"

    spaced_sqlite = profile_from_target("sqlite:///tmp/my%20data.db")
    assert spaced_sqlite.file_path == "/tmp/my data.db"

    loaded_bad_port = ConnectionProfile.from_dict(
        {"name": "bad", "dialect": "postgresql", "port": "not-a-number"}
    )
    assert loaded_bad_port.port == 5432

    private_dir = tmp_path / "secure"
    target = private_dir / "data.json"
    write_json_atomic(target, {"ok": True})
    assert stat.S_IMODE(private_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    link_path = tmp_path / "link.json"
    victim = tmp_path / "victim.json"
    victim.write_text('{"keep": 1}', encoding="utf-8")
    os.symlink(victim, link_path)
    write_json_atomic(link_path, {"replaced": True})
    assert json.loads(victim.read_text(encoding="utf-8")) == {"keep": 1}
    assert not link_path.is_symlink()
