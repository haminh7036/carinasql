"""Mocked unit tests for PostgresDriver and MySQLDriver SSL, commits, and bulk metadata."""

from __future__ import annotations

import ssl
import sys
import types
from typing import Any

from carinasql.config import ConnectionProfile
from carinasql.db.mysql import MySQLDriver
from carinasql.db.postgres import PostgresDriver


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, description: Any = None) -> None:
        self._rows = rows or []
        self.description = description
        self.rowcount = len(self._rows)
        self.executed: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def close(self) -> None:
        pass

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class _FakeConn:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor
        self.open = True
        self.closed = False
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> _FakeCursor:
        return self._cursor

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.open = False
        self.closed = True


def test_mysql_ssl_modes_and_read_commits(monkeypatch: Any) -> None:
    captured: list[dict[str, Any]] = []
    cur = _FakeCursor(rows=[("orders", "id"), ("orders", "total")])
    fake_conn = _FakeConn(cur)

    fake_pymysql = types.ModuleType("pymysql")

    def _connect(**kwargs: Any) -> _FakeConn:
        captured.append(kwargs)
        return fake_conn

    fake_pymysql.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    for mode in ("disable", "require", "verify-ca", "verify-full"):
        drv = MySQLDriver(
            ConnectionProfile(
                name="my",
                dialect="mysql",
                host="127.0.0.1",
                database="app",
                username="root",
                ssl_mode=mode,
            )
        )
        drv.connect()

    assert "ssl" not in captured[0]

    req_ctx = captured[1]["ssl"]
    assert isinstance(req_ctx, ssl.SSLContext)
    assert req_ctx.verify_mode == ssl.CERT_NONE
    assert req_ctx.check_hostname is False

    ca_ctx = captured[2]["ssl"]
    assert isinstance(ca_ctx, ssl.SSLContext)
    assert ca_ctx.verify_mode == ssl.CERT_REQUIRED
    assert ca_ctx.check_hostname is False

    full_ctx = captured[3]["ssl"]
    assert isinstance(full_ctx, ssl.SSLContext)
    assert full_ctx.verify_mode == ssl.CERT_REQUIRED
    assert full_ctx.check_hostname is True

    drv = MySQLDriver(
        ConnectionProfile(name="my", dialect="mysql", database="app", username="root")
    )
    drv.connect()
    cols = drv.list_all_columns("app")
    assert cols == {"orders": ["id", "total"]}
    assert fake_conn.commits == 1

    # cached_total skips SELECT COUNT(*)
    cur.executed.clear()
    cur.description = [("id",), ("total",)]
    page = drv.fetch_page("app", "orders", page=2, page_size=50, cached_total=123)
    assert page.total_rows == 123
    assert all("COUNT(*)" not in sql for sql, _ in cur.executed)
    assert fake_conn.commits == 2


def test_postgres_sslmode_read_commits_and_bulk_columns(monkeypatch: Any) -> None:
    captured: list[dict[str, Any]] = []
    cur = _FakeCursor(rows=[("customers", "id"), ("customers", "name")])
    fake_conn = _FakeConn(cur)

    fake_psycopg = types.ModuleType("psycopg")

    def _connect(**kwargs: Any) -> _FakeConn:
        captured.append(kwargs)
        return fake_conn

    fake_psycopg.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    drv = PostgresDriver(
        ConnectionProfile(
            name="pg",
            dialect="postgresql",
            host="db.local",
            database="app",
            username="alice",
            ssl_mode="verify-full",
        )
    )
    drv.connect()
    assert captured[0]["sslmode"] == "verify-full"

    cols = drv.list_all_columns("public")
    assert cols == {"customers": ["id", "name"]}
    assert fake_conn.commits == 1

    drv.list_schemas()
    assert fake_conn.commits == 2


def test_postgres_list_databases_open_database_and_summary(monkeypatch: Any) -> None:
    from carinasql.db.base import DatabaseError

    cur = _FakeCursor(rows=[("comic_dev",), ("postgres",)])
    calls: list[dict[str, Any]] = []

    fake_psycopg = types.ModuleType("psycopg")

    def _connect(**kwargs: Any) -> _FakeConn:
        calls.append(kwargs)
        if kwargs.get("dbname") == "missing_db":
            raise RuntimeError("database does not exist")
        return _FakeConn(cur)

    fake_psycopg.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    assert PostgresDriver.supports_multi_database is True
    assert MySQLDriver.supports_multi_database is False

    drv = PostgresDriver(
        ConnectionProfile(
            name="pg",
            dialect="postgresql",
            host="db.local",
            port=5433,
            username="minh",
            password="secret",
            ssl_mode="require",
        )
    )
    drv.connect()
    assert drv.current_database() == "postgres"
    assert drv.list_databases() == ["comic_dev", "postgres"]

    # open_database returns an independent sibling driver without mutating primary
    child = drv.open_database("comic_dev")
    assert isinstance(child, PostgresDriver)
    assert child is not drv
    assert child.current_database() == "comic_dev"
    assert child.profile.database == "comic_dev"
    assert child.profile.host == "db.local"
    assert child.profile.port == 5433
    assert child.profile.username == "minh"
    assert child.profile.password == "secret"
    assert child.profile.ssl_mode == "require"
    assert drv.current_database() == "postgres"
    assert drv.profile.database == ""
    assert calls[-1]["dbname"] == "comic_dev"

    # Failed open_database raises DatabaseError and leaves primary open
    try:
        drv.open_database("missing_db")
        raise AssertionError("Expected DatabaseError for missing_db")
    except DatabaseError as exc:
        assert "missing_db" in str(exc) or "does not exist" in str(exc)
    assert drv.is_connected() is True
    assert drv.current_database() == "postgres"

    # connection_summary formats user, db, and count
    cur._rows = [("minh", "postgres")]
    summary = drv.connection_summary()
    assert "postgres" in summary
    assert "minh" in summary


def test_postgres_and_mysql_get_foreign_keys_ref_schema(monkeypatch: Any) -> None:
    pg_cur = _FakeCursor(
        rows=[("customer_id", "crm", "customers", "id", "CASCADE", "RESTRICT")]
    )
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda **_: _FakeConn(pg_cur)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    pg_drv = PostgresDriver(
        ConnectionProfile(name="pg", dialect="postgresql", database="app", username="minh")
    )
    pg_drv.connect()
    pg_fks = pg_drv.get_foreign_keys("public", "orders")
    assert len(pg_fks) == 1
    assert pg_fks[0].ref_schema == "crm"
    assert pg_fks[0].ref_table == "customers"
    assert pg_fks[0].ref_column == "id"

    my_cur = _FakeCursor(
        rows=[("customer_id", "shop_crm", "customers", "id", "CASCADE", "RESTRICT")]
    )
    fake_pymysql = types.ModuleType("pymysql")
    fake_pymysql.connect = lambda **_: _FakeConn(my_cur)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    my_drv = MySQLDriver(
        ConnectionProfile(name="my", dialect="mysql", database="shop", username="root")
    )
    my_drv.connect()
    my_fks = my_drv.get_foreign_keys("shop", "orders")
    assert len(my_fks) == 1
    assert my_fks[0].ref_schema == "shop_crm"
    assert my_fks[0].ref_table == "customers"
    assert my_fks[0].ref_column == "id"


def test_postgres_autocommit_ddl_and_view_ddl(monkeypatch: Any) -> None:
    from carinasql.db.base import DatabaseError

    class _AutocommitConn(_FakeConn):
        def __init__(self, cursor: _FakeCursor) -> None:
            super().__init__(cursor)
            self._autocommit = False
            self.autocommit_events: list[bool] = []
            self.exec_autocommit_states: list[bool] = []

        @property
        def autocommit(self) -> bool:
            return self._autocommit

        @autocommit.setter
        def autocommit(self, value: bool) -> None:
            self._autocommit = value
            self.autocommit_events.append(value)

    class _RecordingCursor(_FakeCursor):
        def __init__(self, conn: _AutocommitConn) -> None:
            super().__init__()
            self._owner = conn
            self.fail_sql = ""

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            self._owner.exec_autocommit_states.append(self._owner.autocommit)
            if self.fail_sql and self.fail_sql in sql:
                raise RuntimeError("boom")

    holder: dict[str, _AutocommitConn] = {}

    def _connect(**_: Any) -> _AutocommitConn:
        conn = _AutocommitConn(_FakeCursor())
        conn._cursor = _RecordingCursor(conn)
        holder["conn"] = conn
        return conn

    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    drv = PostgresDriver(
        ConnectionProfile(name="pg", dialect="postgresql", database="postgres", username="minh")
    )
    drv.connect()
    conn = holder["conn"]

    drv.execute_ddl('CREATE DATABASE "analytics"', autocommit=True)
    assert conn.rollbacks == 1
    assert conn.autocommit is False
    assert conn.autocommit_events == [True, False]
    assert conn.exec_autocommit_states == [True]

    conn._cursor.fail_sql = "DROP DATABASE"
    try:
        drv.execute_ddl('DROP DATABASE "analytics"', autocommit=True)
        raise AssertionError("Expected DatabaseError")
    except DatabaseError as exc:
        assert "boom" in str(exc)
    assert conn.autocommit is False
    assert conn.autocommit_events == [True, False, True, False]

    # get_ddl returns CREATE OR REPLACE VIEW when pg_views has a row
    view_cur = _FakeCursor(rows=[("SELECT id, name FROM public.customers;",)])
    conn._cursor = view_cur  # type: ignore[assignment]
    view_ddl = drv.get_ddl("public", "v_customers")
    assert view_ddl == (
        'CREATE OR REPLACE VIEW "public"."v_customers" AS\n'
        "SELECT id, name FROM public.customers;"
    )

    # Falls back to CREATE TABLE when pg_views has no row
    def _table_execute(self: _FakeCursor, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))
        if "pg_views" in sql:
            self._rows = []
        elif "pg_index" in sql:
            self._rows = [("id",)]
        elif "information_schema.columns" in sql:
            self._rows = [("id", "integer", "NO", None)]
        else:
            self._rows = []

    tbl_cur = _FakeCursor()
    tbl_cur.execute = types.MethodType(_table_execute, tbl_cur)  # type: ignore[method-assign]
    conn._cursor = tbl_cur  # type: ignore[assignment]
    tbl_ddl = drv.get_ddl("public", "customers")
    assert tbl_ddl.startswith('CREATE TABLE "public"."customers" (')


def test_mysql_list_schemas_filters_system_and_keeps_pinned(monkeypatch: Any) -> None:
    cur = _FakeCursor(
        rows=[
            ("information_schema",),
            ("shop",),
            ("mysql",),
            ("analytics",),
            ("performance_schema",),
            ("sys",),
        ]
    )
    fake_conn = _FakeConn(cur)
    fake_pymysql = types.ModuleType("pymysql")
    fake_pymysql.connect = lambda **_: fake_conn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    drv = MySQLDriver(
        ConnectionProfile(name="my", dialect="mysql", database="shop", username="root")
    )
    drv.connect()
    assert drv.list_schemas() == ["analytics", "shop"]
    assert any(sql == "SHOW DATABASES" for sql, _ in cur.executed)

    pinned_sys = MySQLDriver(
        ConnectionProfile(name="my2", dialect="mysql", database="mysql", username="root")
    )
    pinned_sys.connect()
    assert pinned_sys.list_schemas() == ["analytics", "mysql", "shop"]
