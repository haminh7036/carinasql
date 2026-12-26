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

    def fetchmany(self, size: int | None = None) -> list[tuple[Any, ...]]:
        if size is None:
            return list(self._rows)
        return list(self._rows[:size])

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
        rows=[
            (
                "orders",
                "customer_id",
                "crm",
                "customers",
                "id",
                "CASCADE",
                "RESTRICT",
                "fk_orders_customer",
            )
        ]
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
    assert pg_fks[0].constraint_name == "fk_orders_customer"

    my_cur = _FakeCursor(
        rows=[
            (
                "orders",
                "customer_id",
                "shop_crm",
                "customers",
                "id",
                "CASCADE",
                "RESTRICT",
                "fk_orders_customer_my",
            )
        ]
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
    assert my_fks[0].constraint_name == "fk_orders_customer_my"

    # Bulk list_all_foreign_keys issues a single query per schema on PG and MySQL
    pg_bulk_cur = _FakeCursor(
        rows=[
            (
                "orders",
                "customer_id",
                "crm",
                "customers",
                "id",
                "CASCADE",
                "RESTRICT",
                "fk_orders_customer",
            ),
            (
                "order_items",
                "order_id",
                "public",
                "orders",
                "id",
                "CASCADE",
                "CASCADE",
                "fk_items_order",
            ),
        ]
    )
    fake_psycopg.connect = lambda **_: _FakeConn(pg_bulk_cur)  # type: ignore[attr-defined]
    pg_bulk_drv = PostgresDriver(
        ConnectionProfile(name="pgb", dialect="postgresql", database="app", username="minh")
    )
    pg_bulk_drv.connect()
    pg_all_fks = pg_bulk_drv.list_all_foreign_keys("public")
    assert len(pg_bulk_cur.executed) == 1
    assert list(pg_all_fks.keys()) == ["orders", "order_items"]
    assert pg_all_fks["orders"][0].ref_schema == "crm"
    assert pg_all_fks["orders"][0].constraint_name == "fk_orders_customer"

    my_bulk_cur = _FakeCursor(
        rows=[
            (
                "orders",
                "customer_id",
                "shop_crm",
                "customers",
                "id",
                "CASCADE",
                "RESTRICT",
                "fk_orders_customer",
            ),
            (
                "order_items",
                "order_id",
                "shop",
                "orders",
                "id",
                "CASCADE",
                "CASCADE",
                "fk_items_order",
            ),
        ]
    )
    fake_pymysql.connect = lambda **_: _FakeConn(my_bulk_cur)  # type: ignore[attr-defined]
    my_bulk_drv = MySQLDriver(
        ConnectionProfile(name="myb", dialect="mysql", database="shop", username="root")
    )
    my_bulk_drv.connect()
    my_all_fks = my_bulk_drv.list_all_foreign_keys("shop")
    assert len(my_bulk_cur.executed) == 1
    assert list(my_all_fks.keys()) == ["orders", "order_items"]
    assert my_all_fks["order_items"][0].ref_table == "orders"
    assert my_all_fks["order_items"][0].constraint_name == "fk_items_order"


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


def test_postgres_cancel_safe_fallback_and_nextset(monkeypatch: Any) -> None:
    from carinasql.db.base import QueryCancelledError

    class QueryCanceled(Exception):
        pass

    class _CancelSafeConn(_FakeConn):
        def __init__(self, cursor: _FakeCursor) -> None:
            super().__init__(cursor)
            self.cancel_safe_calls: list[float] = []

        def cancel_safe(self, *, timeout: float = 30.0) -> None:
            self.cancel_safe_calls.append(timeout)

    class _LegacyCancelConn(_FakeConn):
        def __init__(self, cursor: _FakeCursor) -> None:
            super().__init__(cursor)
            self.cancel_calls = 0

        def cancel(self) -> None:
            self.cancel_calls += 1

    class _MultiSetCursor(_FakeCursor):
        def __init__(self, sets: list[tuple[Any, list[tuple[Any, ...]]]]) -> None:
            super().__init__()
            self._sets = sets
            self._idx = 0
            self.description, self._rows = sets[0]

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            self._idx = 0
            self.description, self._rows = self._sets[0]

        def nextset(self) -> bool | None:
            if self._idx + 1 < len(self._sets):
                self._idx += 1
                self.description, self._rows = self._sets[self._idx]
                return True
            return None

    # cancel_safe preferred when available + multi-result sets via nextset()
    ms_cur = _MultiSetCursor(
        [
            ([types.SimpleNamespace(name="a")], [(1,), (2,)]),
            ([types.SimpleNamespace(name="b"), types.SimpleNamespace(name="c")], [(3, 4)]),
        ]
    )
    pg_conn = _CancelSafeConn(ms_cur)
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda **_: pg_conn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    drv = PostgresDriver(
        ConnectionProfile(name="pg", dialect="postgresql", database="app", username="minh")
    )
    drv.connect()
    assert drv.cancel_query() is True
    assert pg_conn.cancel_safe_calls == [5.0]

    res = drv.execute_query("SELECT 1")
    assert len(res.result_sets) == 2
    assert res.result_sets[0].columns == ["a"]
    assert res.result_sets[1].columns == ["b", "c"]
    assert res.message == "2 result sets in " + res.message.split(" in ", 1)[1]

    # Fallback to cancel() when cancel_safe is absent and rollback on QueryCanceled
    class _RaisingCursor(_FakeCursor):
        def execute(self, sql: str, params: Any = None) -> None:
            raise QueryCanceled("canceling statement due to user request")

    legacy_conn = _LegacyCancelConn(_RaisingCursor())
    fake_psycopg.connect = lambda **_: legacy_conn  # type: ignore[attr-defined]
    drv2 = PostgresDriver(
        ConnectionProfile(name="pg2", dialect="postgresql", database="app", username="minh")
    )
    drv2.connect()
    assert drv2.cancel_query() is True
    assert legacy_conn.cancel_calls == 1
    try:
        drv2.execute_query("SELECT pg_sleep(10)")
        raise AssertionError("Expected QueryCancelledError")
    except QueryCancelledError:
        pass
    assert legacy_conn.rollbacks == 1


def test_mysql_cancel_query_uses_aux_connection_and_handles_1317(monkeypatch: Any) -> None:
    from carinasql.db.base import QueryCancelledError

    connect_calls: list[dict[str, Any]] = []
    aux_cur = _FakeCursor()
    aux_conn = _FakeConn(aux_cur)

    class _MainMySQLConn(_FakeConn):
        def thread_id(self) -> int:
            return 777

    main_cur = _FakeCursor()
    main_conn = _MainMySQLConn(main_cur)

    def _connect(**kwargs: Any) -> _FakeConn:
        connect_calls.append(kwargs)
        return main_conn if len(connect_calls) == 1 else aux_conn

    fake_pymysql = types.ModuleType("pymysql")
    fake_pymysql.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    drv = MySQLDriver(
        ConnectionProfile(name="my", dialect="mysql", database="shop", username="root")
    )
    drv.connect()
    assert drv.cancel_query() is True
    assert len(connect_calls) == 2
    assert connect_calls[1]["database"] is None
    assert connect_calls[1]["autocommit"] is True
    assert connect_calls[1]["connect_timeout"] == 5
    assert aux_cur.executed == [("KILL QUERY 777", None)]
    assert aux_conn.closed is True

    # Error 1317 maps to QueryCancelledError with rollback
    class _CancelMySQLCursor(_FakeCursor):
        def execute(self, sql: str, params: Any = None) -> None:
            raise RuntimeError(1317, "Query execution was interrupted")

    main_conn._cursor = _CancelMySQLCursor()
    try:
        drv.execute_query("SELECT SLEEP(10)")
        raise AssertionError("Expected QueryCancelledError")
    except QueryCancelledError:
        pass
    assert main_conn.rollbacks == 1

    # Error 1094 on KILL QUERY is ignored cleanly
    class _GoneThreadCursor(_FakeCursor):
        def execute(self, sql: str, params: Any = None) -> None:
            raise RuntimeError(1094, "Unknown thread id: 777")

    aux_conn2 = _FakeConn(_GoneThreadCursor())
    connect_calls.clear()
    fake_pymysql.connect = lambda **_: aux_conn2  # type: ignore[attr-defined]
    assert drv.cancel_query() is True
    assert aux_conn2.closed is True

    drv.close()
    assert drv.cancel_query() is False


def test_postgres_and_mysql_ssh_tunnel_sharing_adopt_and_error_cleanup(monkeypatch: Any) -> None:
    from carinasql.db.base import DatabaseError

    created_tunnels: list[Any] = []

    class _FakeTunnel:
        def __init__(self, port: int) -> None:
            self.port = port
            self.started = 0
            self.closed = 0
            self.is_running = False

        @property
        def local_address(self) -> tuple[str, int]:
            return ("127.0.0.1", self.port)

        def start(self) -> tuple[str, int]:
            self.started += 1
            self.is_running = True
            return self.local_address

        def close(self) -> None:
            self.closed += 1
            self.is_running = False

    def _fake_create_tunnel(profile: ConnectionProfile, *, default_remote_port: int) -> _FakeTunnel:
        t = _FakeTunnel(41000 + len(created_tunnels))
        created_tunnels.append(t)
        return t

    monkeypatch.setattr("carinasql.ssh.create_ssh_tunnel", _fake_create_tunnel)

    # PostgreSQL: sibling open_database reuses tunnel; adopt_tunnel keeps it open
    pg_calls: list[dict[str, Any]] = []
    fake_psycopg = types.ModuleType("psycopg")

    def _pg_connect(**kwargs: Any) -> _FakeConn:
        pg_calls.append(kwargs)
        if kwargs.get("password") == "bad":
            raise RuntimeError("auth failed")
        return _FakeConn(_FakeCursor())

    fake_psycopg.connect = _pg_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    pg_profile = ConnectionProfile(
        name="pg-ssh",
        dialect="postgresql",
        host="db.internal",
        port=5432,
        database="postgres",
        username="app",
        password="ok",
        ssh_enabled=True,
        ssh_host="bastion.example.com",
    )
    pg_drv = PostgresDriver(pg_profile)
    pg_drv.connect()
    assert len(created_tunnels) == 1
    assert pg_calls[-1]["host"] == "127.0.0.1"
    assert pg_calls[-1]["port"] == 41000

    sibling = pg_drv.open_database("analytics")
    assert len(created_tunnels) == 1
    assert pg_calls[-1]["port"] == 41000
    assert created_tunnels[0].closed == 0

    sibling.adopt_tunnel(pg_drv)
    pg_drv.close()
    assert created_tunnels[0].closed == 0
    sibling.close()
    assert created_tunnels[0].closed == 1

    # DB connect failure closes owned tunnel immediately
    bad_pg = PostgresDriver(
        ConnectionProfile(
            name="pg-bad",
            dialect="postgresql",
            host="db.internal",
            username="app",
            password="bad",
            ssh_enabled=True,
            ssh_host="bastion.example.com",
        )
    )
    try:
        bad_pg.connect()
        raise AssertionError("Expected DatabaseError")
    except DatabaseError:
        pass
    assert created_tunnels[-1].closed == 1

    # MySQL: KILL QUERY aux connection routes through tunnel local port
    my_calls: list[dict[str, Any]] = []
    fake_pymysql = types.ModuleType("pymysql")

    class _MyConn(_FakeConn):
        def thread_id(self) -> int:
            return 321

    def _my_connect(**kwargs: Any) -> _FakeConn:
        my_calls.append(kwargs)
        return _MyConn(_FakeCursor())

    fake_pymysql.connect = _my_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    my_drv = MySQLDriver(
        ConnectionProfile(
            name="my-ssh",
            dialect="mysql",
            host="mysql.internal",
            port=3306,
            database="shop",
            username="root",
            password="ok",
            ssh_enabled=True,
            ssh_host="bastion.example.com",
        )
    )
    my_drv.connect()
    my_tunnel = created_tunnels[-1]
    assert my_calls[0]["host"] == "127.0.0.1"
    assert my_calls[0]["port"] == my_tunnel.port
    assert my_drv.cancel_query() is True
    assert my_calls[1]["host"] == "127.0.0.1"
    assert my_calls[1]["port"] == my_tunnel.port
    my_drv.close()
    assert my_tunnel.closed == 1


def test_postgres_and_mysql_read_only_session_setup_and_guards(monkeypatch: Any) -> None:
    from carinasql.db.base import DatabaseError

    # PostgreSQL: connect() and sibling open_database() both set read-only session
    pg_cursors: list[_FakeCursor] = []
    pg_conns: list[_FakeConn] = []

    def _pg_connect(**kwargs: Any) -> _FakeConn:
        cur = _FakeCursor()
        conn = _FakeConn(cur)
        pg_cursors.append(cur)
        pg_conns.append(conn)
        return conn

    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = _pg_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    pg_drv = PostgresDriver(
        ConnectionProfile(
            name="pg-ro",
            dialect="postgresql",
            database="main_db",
            username="reader",
            read_only=True,
            environment="production",
        )
    )
    pg_drv.connect()
    assert pg_cursors[0].executed == [
        ("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY", None)
    ]
    assert pg_conns[0].commits == 1

    sibling = pg_drv.open_database("analytics")
    assert sibling.profile.read_only is True
    assert pg_cursors[1].executed == [
        ("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY", None)
    ]
    assert pg_conns[1].commits == 1

    for d in (pg_drv, sibling):
        try:
            d.execute_ddl("CREATE TABLE x (id INT)")
            raise AssertionError("Expected read-only DatabaseError")
        except DatabaseError as exc:
            assert "read-only" in str(exc)

    # PostgreSQL read-only failure closes connection
    class _FailROCursor(_FakeCursor):
        def execute(self, sql: str, params: Any = None) -> None:
            raise RuntimeError("boom")

    fail_conn = _FakeConn(_FailROCursor())
    fake_psycopg.connect = lambda **_: fail_conn  # type: ignore[attr-defined]
    pg_fail = PostgresDriver(
        ConnectionProfile(name="pg-fail", dialect="postgresql", database="x", read_only=True)
    )
    try:
        pg_fail.connect()
        raise AssertionError("Expected DatabaseError")
    except DatabaseError:
        pass
    assert fail_conn.closed is True
    assert pg_fail.is_connected() is False

    # MySQL: connect() sets read-only session and closes on failure
    my_cur = _FakeCursor()
    my_conn = _FakeConn(my_cur)
    fake_pymysql = types.ModuleType("pymysql")
    fake_pymysql.connect = lambda **_: my_conn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    my_drv = MySQLDriver(
        ConnectionProfile(
            name="my-ro",
            dialect="mysql",
            database="shop",
            username="reader",
            read_only=True,
        )
    )
    my_drv.connect()
    assert my_cur.executed == [("SET SESSION TRANSACTION READ ONLY", None)]
    assert my_conn.commits == 1
    try:
        my_drv.insert_row("shop", "orders", {"id": 1})
        raise AssertionError("Expected read-only DatabaseError")
    except DatabaseError as exc:
        assert "read-only" in str(exc)

    my_fail_conn = _FakeConn(_FailROCursor())
    fake_pymysql.connect = lambda **_: my_fail_conn  # type: ignore[attr-defined]
    my_fail = MySQLDriver(
        ConnectionProfile(name="my-fail", dialect="mysql", database="shop", read_only=True)
    )
    try:
        my_fail.connect()
        raise AssertionError("Expected DatabaseError")
    except DatabaseError:
        pass
    assert my_fail_conn.closed is True
    assert my_fail.is_connected() is False


def test_postgres_and_mysql_manual_transaction_state_and_clone_session(monkeypatch: Any) -> None:
    from carinasql.db.base import DatabaseError

    # PostgreSQL: IDLE(0), ACTIVE(1), INTRANS(2), INERROR(3)
    class _PgInfo:
        def __init__(self, status: int) -> None:
            self.transaction_status = status

    class _PgTxnConn(_FakeConn):
        def __init__(self, cursor: _FakeCursor) -> None:
            super().__init__(cursor)
            self.info = _PgInfo(0)

        def commit(self) -> None:
            super().commit()
            self.info.transaction_status = 0

        def rollback(self) -> None:
            super().rollback()
            self.info.transaction_status = 0

    class _PgTxnCursor(_FakeCursor):
        def __init__(self, conn: _PgTxnConn) -> None:
            super().__init__()
            self._conn = conn

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            if "BAD_SQL" in sql:
                self._conn.info.transaction_status = 3
                raise RuntimeError("division by zero")
            if sql.strip().upper().startswith("UPDATE"):
                self._conn.info.transaction_status = 2

    pg_conns: list[_PgTxnConn] = []

    def _pg_connect(**kwargs: Any) -> _PgTxnConn:
        conn = _PgTxnConn(_FakeCursor())
        conn._cursor = _PgTxnCursor(conn)
        pg_conns.append(conn)
        return conn

    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = _pg_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    class _Tunnel:
        is_running = True
        local_address = ("127.0.0.1", 49123)

        def close(self) -> None:
            pass

    tunnel = _Tunnel()
    pg_drv = PostgresDriver(
        ConnectionProfile(
            name="pg",
            dialect="postgresql",
            host="db.internal",
            database="app",
            username="u",
            read_only=True,
            ssl_mode="require",
        ),
        tunnel=tunnel,
    )
    pg_drv._owns_tunnel = True
    pg_drv.connect()
    pg_session = pg_drv.clone_session()
    assert pg_session is not pg_drv
    assert pg_session._tunnel is tunnel
    assert pg_session._owns_tunnel is False
    assert pg_session.profile.read_only is True
    assert pg_session.transaction_state() == "idle"

    sess_conn = pg_conns[1]
    commits_before = sess_conn.commits
    res = pg_session.execute_query("UPDATE items SET x = 1", autocommit=False)
    assert res.transaction_state == "active"
    assert pg_session.transaction_state() == "active"
    assert sess_conn.commits == commits_before

    try:
        pg_session.execute_query("SELECT BAD_SQL", autocommit=False)
        raise AssertionError("Expected DatabaseError")
    except DatabaseError as exc:
        assert "aborted" in str(exc).lower()
        assert "ROLLBACK" in str(exc)
    assert sess_conn.rollbacks == 0
    assert pg_session.transaction_state() == "aborted"

    try:
        pg_session.commit_transaction()
        raise AssertionError("Expected commit rejection while aborted")
    except DatabaseError as exc:
        assert "aborted" in str(exc).lower()

    pg_session.rollback_transaction()
    assert pg_session.transaction_state() == "idle"
    assert sess_conn.rollbacks == 1

    # MySQL: server_status & 1 tracks active transaction and clone_session shares tunnel
    class _MyTxnConn(_FakeConn):
        def __init__(self, cursor: _FakeCursor) -> None:
            super().__init__(cursor)
            self.server_status = 0

        def commit(self) -> None:
            super().commit()
            self.server_status = 0

        def rollback(self) -> None:
            super().rollback()
            self.server_status = 0

    class _MyTxnCursor(_FakeCursor):
        def __init__(self, conn: _MyTxnConn) -> None:
            super().__init__()
            self._conn = conn

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            if sql.strip().upper().startswith("UPDATE"):
                self._conn.server_status = 1

    my_conns: list[_MyTxnConn] = []

    def _my_connect(**kwargs: Any) -> _MyTxnConn:
        conn = _MyTxnConn(_FakeCursor())
        conn._cursor = _MyTxnCursor(conn)
        my_conns.append(conn)
        return conn

    fake_pymysql = types.ModuleType("pymysql")
    fake_pymysql.connect = _my_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    my_drv = MySQLDriver(
        ConnectionProfile(
            name="my",
            dialect="mysql",
            host="mysql.internal",
            database="shop",
            username="root",
        ),
        tunnel=tunnel,
    )
    my_drv._owns_tunnel = True
    my_drv.connect()
    my_session = my_drv.clone_session()
    assert my_session is not my_drv
    assert my_session._tunnel is tunnel
    assert my_session._owns_tunnel is False
    assert my_session.transaction_state() == "idle"

    res_my = my_session.execute_query("UPDATE orders SET total = 10", autocommit=False)
    assert res_my.transaction_state == "active"
    assert my_session.transaction_state() == "active"
    assert my_conns[1].commits == 0
    my_session.commit_transaction()
    assert my_session.transaction_state() == "idle"
    assert my_conns[1].commits == 1


def test_postgres_extended_objects_ddl_and_sessions(monkeypatch: Any) -> None:
    from carinasql.db import DatabaseError, SchemaObject

    class _PgExtCursor(_FakeCursor):
        def __init__(self) -> None:
            super().__init__()
            self._next_rows: list[tuple[Any, ...]] = []

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            if "FROM pg_matviews" in sql and "definition" not in sql:
                self._next_rows = [("mv_sales",)]
            elif "FROM pg_proc" in sql and "pg_get_function_identity_arguments" in sql:
                self._next_rows = [
                    ("101", "calc", "f", "integer"),
                    ("102", "calc", "f", "text"),
                    ("103", "rebuild", "p", ""),
                ]
            elif "FROM pg_trigger" in sql:
                self._next_rows = [("201", "trg_audit", "orders")]
            elif "FROM pg_sequences" in sql and "data_type" not in sql:
                self._next_rows = [("orders_id_seq",)]
            elif "SELECT definition FROM pg_matviews" in sql:
                self._next_rows = [("SELECT id FROM orders",)]
            elif "pg_get_functiondef" in sql:
                if params == ("999",):
                    raise RuntimeError('"c_fn" is not a SQL function')
                self._next_rows = [("CREATE FUNCTION public.calc(a integer) RETURNS integer AS $$ SELECT a $$ LANGUAGE sql",)]
            elif "JOIN pg_language" in sql:
                self._next_rows = [("c_fn", "f", "c", "x integer", "integer")]
            elif "pg_get_triggerdef" in sql:
                self._next_rows = [("CREATE TRIGGER trg_audit AFTER INSERT ON public.orders FOR EACH ROW EXECUTE FUNCTION audit()",)]
            elif "SELECT data_type, start_value" in sql:
                self._next_rows = [("bigint", 1, 1, 999999, 1, False, 1, 42)]
            elif "FROM pg_stat_activity" in sql:
                self._next_rows = [
                    (50, "app", "shop", "active", "00:00:05", "SELECT pg_sleep(30)", "10.0.0.5", False),
                    (51, "app", "shop", "active", "00:00:00", "SELECT * FROM pg_stat_activity", "10.0.0.6", True),
                ]
            elif "pg_cancel_backend" in sql:
                self._next_rows = [(True,)]
            elif "pg_terminate_backend" in sql:
                self._next_rows = [(False,)]
            else:
                self._next_rows = []

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self._next_rows)

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._next_rows[0] if self._next_rows else None

    cur = _PgExtCursor()
    conn = _FakeConn(cur)
    drv = PostgresDriver(ConnectionProfile(name="pg", dialect="postgresql", database="shop"))
    drv._conn = conn

    objs = drv.list_extended_objects("public")
    assert [(o.object_type, o.name, o.signature, o.table_name) for o in objs] == [
        ("materialized_view", "mv_sales", "", ""),
        ("function", "calc", "integer", ""),
        ("function", "calc", "text", ""),
        ("procedure", "rebuild", "", ""),
        ("trigger", "trg_audit", "", "orders"),
        ("sequence", "orders_id_seq", "", ""),
    ]

    assert "CREATE MATERIALIZED VIEW \"public\".\"mv_sales\" AS\nSELECT id FROM orders;" in drv.get_object_ddl(
        SchemaObject(schema="public", name="mv_sales", object_type="materialized_view")
    )
    fn_ddl = drv.get_object_ddl(
        SchemaObject(schema="public", name="calc", object_type="function", specific_name="101")
    )
    assert "CREATE FUNCTION public.calc" in fn_ddl and fn_ddl.endswith(";")

    c_fallback = drv.get_object_ddl(
        SchemaObject(schema="public", name="c_fn", object_type="function", specific_name="999")
    )
    assert "-- FUNCTION" in c_fallback and "[language: c]" in c_fallback

    trg_ddl = drv.get_object_ddl(
        SchemaObject(schema="public", name="trg_audit", object_type="trigger", specific_name="201")
    )
    assert "CREATE TRIGGER trg_audit" in trg_ddl and trg_ddl.endswith(";")

    seq_ddl = drv.get_object_ddl(
        SchemaObject(schema="public", name="orders_id_seq", object_type="sequence")
    )
    assert "CREATE SEQUENCE \"public\".\"orders_id_seq\"" in seq_ddl
    assert "-- last_value: 42" in seq_ddl

    assert drv.supports_sessions is True
    sessions = drv.list_sessions()
    assert len(sessions) == 2
    assert sessions[0].pid == 50 and sessions[0].is_current is False
    assert sessions[1].pid == 51 and sessions[1].is_current is True

    assert "Cancelled query on session 50." == drv.cancel_session(50)
    assert "could not be terminated" in drv.cancel_session(50, terminate=True)

    ro_drv = PostgresDriver(
        ConnectionProfile(name="pg-ro", dialect="postgresql", database="shop", read_only=True)
    )
    ro_drv._conn = conn
    assert len(ro_drv.list_sessions()) == 2
    try:
        ro_drv.cancel_session(50)
        raise AssertionError("Expected read-only DatabaseError")
    except DatabaseError as exc:
        assert "read-only" in str(exc).lower()


def test_mysql_extended_objects_ddl_and_sessions() -> None:
    from carinasql.db import DatabaseError, SchemaObject

    class _MyExtCursor(_FakeCursor):
        def __init__(self) -> None:
            super().__init__()
            self._next_rows: list[tuple[Any, ...]] = []

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            if "information_schema.TRIGGERS" in sql:
                self._next_rows = [("trg_orders", "orders")]
            elif "information_schema.ROUTINES" in sql:
                self._next_rows = [("fn_tax", "FUNCTION"), ("sp_archive", "PROCEDURE")]
            elif sql.startswith("SHOW CREATE TRIGGER"):
                self._next_rows = [("trg_orders", "STRICT", "CREATE TRIGGER trg_orders BEFORE INSERT ON orders FOR EACH ROW SET NEW.x = 1")]
            elif sql.startswith("SHOW CREATE FUNCTION"):
                self._next_rows = [("fn_tax", "STRICT", None)]
            elif sql.startswith("SHOW FULL PROCESSLIST"):
                self._next_rows = [
                    (11, "root", "127.0.0.1:5000", "shop", "Sleep", 120, "", None),
                    (12, "app", "127.0.0.1:5001", "shop", "Query", 75, "User sleep", "SELECT SLEEP(30)"),
                    (10, "app", "127.0.0.1:5002", "shop", "Query", 0, "init", "SHOW FULL PROCESSLIST"),
                ]
            elif sql == "KILL QUERY 999":
                raise RuntimeError(1094, "Unknown thread id: 999")
            else:
                self._next_rows = []

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self._next_rows)

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._next_rows[0] if self._next_rows else None

    cur = _MyExtCursor()
    conn = _FakeConn(cur)
    drv = MySQLDriver(ConnectionProfile(name="my", dialect="mysql", database="shop"))
    drv._conn = conn
    drv._thread_id = 10

    objs = drv.list_extended_objects("shop")
    assert [(o.object_type, o.name, o.table_name) for o in objs] == [
        ("trigger", "trg_orders", "orders"),
        ("function", "fn_tax", ""),
        ("procedure", "sp_archive", ""),
    ]

    trg_ddl = drv.get_object_ddl(objs[0])
    assert trg_ddl.startswith("CREATE TRIGGER trg_orders") and trg_ddl.endswith(";")
    assert "not accessible" in drv.get_object_ddl(objs[1])

    assert drv.supports_sessions is True
    sessions = drv.list_sessions()
    assert [s.pid for s in sessions] == [12, 10, 11]
    assert sessions[0].duration == "00:01:15"
    assert sessions[1].is_current is True
    assert sessions[2].state == "Sleep" and sessions[2].duration == "00:02:00"

    assert drv.cancel_session(12) == "Cancelled query on session 12."
    assert drv.cancel_session(12, terminate=True) == "Terminated session 12."
    try:
        drv.cancel_session(999)
        raise AssertionError("Expected DatabaseError for unknown thread")
    except DatabaseError as exc:
        assert "no longer exists" in str(exc).lower()

    ro_drv = MySQLDriver(
        ConnectionProfile(name="my-ro", dialect="mysql", database="shop", read_only=True)
    )
    ro_drv._conn = conn
    ro_drv._thread_id = 10
    assert len(ro_drv.list_sessions()) == 3
    try:
        ro_drv.cancel_session(12)
        raise AssertionError("Expected read-only DatabaseError")
    except DatabaseError as exc:
        assert "read-only" in str(exc).lower()

    assert SchemaObject(schema="shop", name="mv_x", object_type="materialized_view").object_type == "materialized_view"


def test_postgres_and_mysql_import_rows_and_execute_script() -> None:
    from carinasql.db import DatabaseError

    class _BatchCursor(_FakeCursor):
        def __init__(self, *, fail_on: str | None = None) -> None:
            super().__init__()
            self.many_calls: list[tuple[str, list[tuple[Any, ...]]]] = []
            self.fail_on = fail_on
            self._drain_batches: list[list[tuple[Any, ...]]] = []

        def executemany(self, sql: str, params: list[tuple[Any, ...]]) -> None:
            if self.fail_on and self.fail_on in sql:
                raise RuntimeError("constraint violation")
            self.many_calls.append((sql, list(params)))

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            if self.fail_on and self.fail_on in sql:
                raise RuntimeError("bad statement")
            if sql.upper().startswith("SELECT"):
                self.description = [("v",)]
                self._drain_batches = [[(1,), (2,)], [(3,)]]
                self.rowcount = -1
            else:
                self.description = None
                self._drain_batches = []
                self.rowcount = 1

        def fetchmany(self, size: int | None = None) -> list[tuple[Any, ...]]:
            if not self._drain_batches:
                return []
            return self._drain_batches.pop(0)

    pg_cur = _BatchCursor()
    pg_conn = _FakeConn(pg_cur)
    pg_drv = PostgresDriver(ConnectionProfile(name="pg", dialect="postgresql", database="shop"))
    pg_drv._conn = pg_conn

    imp = pg_drv.import_rows("public", "items", ["id", "name"], [(1, (1, "a")), (2, (2, "b"))], batch_size=10)
    assert imp.rows_inserted == 2 and imp.batches_executed == 1
    assert pg_cur.many_calls[0][0] == 'INSERT INTO "public"."items" ("id", "name") VALUES (%s, %s)'
    assert pg_conn.commits == 1

    scr = pg_drv.execute_script(["SELECT 1", "INSERT INTO items VALUES (3, 'c')"])
    assert scr.statements_executed == 2 and scr.rows_affected == 1
    assert pg_conn.commits == 2

    my_cur = _BatchCursor(fail_on="FAIL")
    my_conn = _FakeConn(my_cur)
    my_drv = MySQLDriver(ConnectionProfile(name="my", dialect="mysql", database="shop"))
    my_drv._conn = my_conn

    my_imp = my_drv.import_rows("shop", "items", ["id", "name"], [(1, (1, "x"))], batch_size=10)
    assert my_imp.rows_inserted == 1
    assert my_cur.many_calls[0][0] == "INSERT INTO `shop`.`items` (`id`, `name`) VALUES (%s, %s)"
    assert my_conn.commits == 1

    try:
        my_drv.execute_script(["INSERT INTO items VALUES (2, 'y')", "FAIL"])
        raise AssertionError("Expected DatabaseError")
    except DatabaseError as exc:
        assert "Statement #2" in str(exc)
    assert my_conn.rollbacks == 1

    ro_pg = PostgresDriver(
        ConnectionProfile(name="pg-ro", dialect="postgresql", database="shop", read_only=True)
    )
    ro_pg._conn = pg_conn
    for fn in (
        lambda: ro_pg.import_rows("public", "items", ["id"], [(1, (1,))]),
        lambda: ro_pg.execute_script(["INSERT INTO items VALUES (1)"]),
    ):
        try:
            fn()
            raise AssertionError("Expected read-only DatabaseError")
        except DatabaseError as exc:
            assert "read-only" in str(exc).lower()


def test_postgres_pg_constraint_fk_ref_schema_ddl_and_stream_cursor() -> None:
    created_names: list[str | None] = []

    class _PgCursor(_FakeCursor):
        def __init__(self) -> None:
            super().__init__()
            self._rows_out: list[tuple[Any, ...]] = []

        def execute(self, sql: str, params: Any = None) -> None:
            super().execute(sql, params)
            if "FROM pg_catalog.pg_constraint" in sql:
                self._rows_out = [
                    ("orders", "tenant_id", "core", "tenants", "id", "NO ACTION", "RESTRICT", "fk_orders_tenant"),
                    ("orders", "org_id", "core", "tenants", "org_id", "NO ACTION", "RESTRICT", "fk_orders_tenant"),
                ]
            elif "information_schema.columns" in sql:
                self._rows_out = [("tenant_id", "integer", "NO", None)]
            else:
                self._rows_out = []

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self._rows_out)

    class _NamedConn(_FakeConn):
        def cursor(self, *args: Any, **kwargs: Any) -> _PgCursor:
            created_names.append(kwargs.get("name"))
            return self._cursor  # type: ignore[return-value]

    cur = _PgCursor()
    conn = _NamedConn(cur)
    drv = PostgresDriver(ConnectionProfile(name="pg", dialect="postgresql", database="shop"))
    drv._conn = conn

    fks = drv.get_foreign_keys("public", "orders")
    assert len(fks) == 2
    assert fks[0].ref_schema == "core"
    assert fks[1].column == "org_id"
    assert any("pg_catalog.pg_constraint" in sql for sql, _ in cur.executed)

    ddl = drv.get_ddl("public", "orders")
    assert '"core"."tenants"' in ddl

    with drv._stream_cursor(conn, sql="/* note */ SELECT 1") as _:
        pass
    assert any(name is not None and name.startswith("carina_") for name in created_names)


def test_mysql_expression_index_and_ssh_cancel_snapshot(monkeypatch: Any) -> None:
    class _MyIdxCursor(_FakeCursor):
        def fetchall(self) -> list[tuple[Any, ...]]:
            # SHOW INDEX tuple with NULL column_name (index 4) and expression at index 13
            return [
                ("orders", 1, "idx_lower_email", 1, None, "A", 0, None, None, "YES", "BTREE", "", "", "lower(`email`)", "YES"),
            ]

    drv = MySQLDriver(ConnectionProfile(name="my", dialect="mysql", database="shop"))
    drv._conn = _FakeConn(_MyIdxCursor())
    idxs = drv.get_indexes("shop", "orders")
    assert len(idxs) == 1
    assert idxs[0].name == "idx_lower_email"
    assert idxs[0].columns == ["lower(`email`)"]

    # cancel_query returns False when SSH profile has no active forwarded port
    ssh_drv = MySQLDriver(
        ConnectionProfile(
            name="my-ssh",
            dialect="mysql",
            host="db.internal",
            database="shop",
            ssh_enabled=True,
            ssh_host="bastion.local",
        )
    )
    ssh_conn = _FakeConn(_FakeCursor())
    ssh_conn.open = True  # type: ignore[attr-defined]
    ssh_drv._conn = ssh_conn
    ssh_drv._thread_id = 42
    ssh_drv._effective_port = 0
    assert ssh_drv.cancel_query() is False
