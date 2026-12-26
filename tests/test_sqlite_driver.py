"""Integration tests for SQLiteDriver and demo database generation."""

from __future__ import annotations

from pathlib import Path

import pytest

from carinasql.config import ConnectionProfile
from carinasql.db import DatabaseError, create_driver
from carinasql.db.demo import ensure_demo_db


def test_sqlite_driver_full_lifecycle(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    driver = create_driver(profile)
    driver.connect()
    try:
        assert driver.is_connected()
        schemas = driver.list_schemas()
        assert "main" in schemas

        objs = driver.list_objects("main")
        names = {(o.name, o.object_type) for o in objs}
        assert ("customers", "table") in names
        assert ("orders", "table") in names
        assert ("v_order_summary", "view") in names

        cols = driver.get_columns("main", "orders")
        pk_cols = [c.name for c in cols if c.is_primary_key]
        assert pk_cols == ["id"]

        idxs = driver.get_indexes("main", "orders")
        assert any(ix.name == "idx_orders_customer_status" for ix in idxs)

        fks = driver.get_foreign_keys("main", "orders")
        assert any(
            fk.ref_schema == "main" and fk.ref_table == "customers" and fk.column == "customer_id"
            for fk in fks
        )
        all_fks = driver.list_all_foreign_keys("main")
        assert "orders" in all_fks
        assert "order_items" in all_fks
        assert "v_order_summary" not in all_fks
        assert any(fk.ref_table == "customers" and fk.ref_column == "id" for fk in all_fks["orders"])

        ddl = driver.get_ddl("main", "orders")
        assert "CREATE TABLE" in ddl
        assert ddl.endswith(";")

        page1 = driver.fetch_page("main", "orders", page=1, page_size=5, sort_col="total", sort_dir="DESC")
        assert page1.total_rows == 15
        assert len(page1.rows) == 5
        totals = [r[page1.columns.index("total")] for r in page1.rows]
        assert totals == sorted(totals, reverse=True)

        filtered = driver.fetch_page("main", "orders", where="status = 'paid'")
        assert filtered.total_rows > 0
        assert all(r[filtered.columns.index("status")] == "paid" for r in filtered.rows)

        # Update cell via staged transaction & verify
        updated = driver.apply_staged_changes(
            "main", "orders", [({"notes": "verified note"}, {"id": 1})], []
        )
        assert updated == 1
        check = driver.execute_query("SELECT notes FROM orders WHERE id = 1")
        assert check.is_tabular
        assert check.rows == [("verified note",)]

        # Delete child rows then order or insert/delete new row
        ins = driver.execute_query(
            "INSERT INTO customers (name, email, country, created_at) "
            "VALUES ('Temp User', 'temp@example.com', 'VN', '2026-06-01')"
        )
        assert not ins.is_tabular
        assert ins.row_count == 1
        temp_id = driver.execute_query(
            "SELECT id FROM customers WHERE email = 'temp@example.com'"
        ).rows[0][0]
        deleted = driver.apply_staged_changes("main", "customers", [], [{"id": temp_id}])
        assert deleted == 1

        # Comment-prefixed DML with RETURNING commits immediately
        commented = driver.execute_query(
            "/* verify commit */ UPDATE orders SET notes = 'ret-note' WHERE id = 2 RETURNING notes"
        )
        assert commented.is_tabular
        assert commented.rows == [("ret-note",)]
        driver.close()
        driver.connect()
        persisted = driver.execute_query("SELECT notes FROM orders WHERE id = 2")
        assert persisted.rows == [("ret-note",)]

        # Insert row helper
        assert (
            driver.insert_row(
                "main",
                "customers",
                {
                    "name": "Helper User",
                    "email": "helper@example.com",
                    "country": "VN",
                    "created_at": "2026-06-02",
                },
            )
            == 1
        )
        helper_id = driver.execute_query(
            "SELECT id FROM customers WHERE email = 'helper@example.com'"
        ).rows[0][0]
        assert driver.apply_staged_changes("main", "customers", [], [{"id": helper_id}]) == 1

        # Multi-statement script executes sequentially and returns final tabular result
        multi = driver.execute_query(
            "INSERT INTO customers (name, email, country, created_at) "
            "VALUES ('Multi User', 'multi@example.com', 'VN', '2026-06-03'); "
            "SELECT name FROM customers WHERE email = 'multi@example.com';"
        )
        assert multi.is_tabular
        assert multi.rows == [("Multi User",)]
        assert "2 statements" in multi.message

        # Mid-script failure rolls back earlier DML
        with pytest.raises(DatabaseError, match="Statement 2/2"):
            driver.execute_query(
                "UPDATE customers SET name = 'ShouldRollback' WHERE id = 1; "
                "SELECT * FROM nonexistent_table_xyz;"
            )
        assert (
            driver.execute_query("SELECT name FROM customers WHERE id = 1").rows[0][0]
            == "An Nguyen"
        )

        # apply_staged_changes commits multi-column UPDATE and DELETE atomically
        assert driver.apply_staged_changes("main", "customers", [], []) == 0
        driver.insert_row(
            "main",
            "customers",
            {
                "name": "Temp Stage",
                "email": "temp.stage@example.com",
                "country": "VN",
                "created_at": "2026-06-04",
            },
        )
        temp_stage_id = driver.execute_query(
            "SELECT id FROM customers WHERE email = 'temp.stage@example.com'"
        ).rows[0][0]
        affected = driver.apply_staged_changes(
            "main",
            "customers",
            [({"name": "An Staged", "country": "SG"}, {"id": 1})],
            [{"id": temp_stage_id}],
        )
        assert affected == 2
        assert driver.execute_query("SELECT name, country FROM customers WHERE id = 1").rows == [
            ("An Staged", "SG")
        ]
        assert (
            driver.execute_query(
                "SELECT id FROM customers WHERE email = 'temp.stage@example.com'"
            ).rows
            == []
        )

        # apply_staged_changes rolls back earlier UPDATE when a later statement fails
        with pytest.raises(DatabaseError, match="Statement 2/2"):
            driver.apply_staged_changes(
                "main",
                "customers",
                [
                    ({"name": "ShouldRollback"}, {"id": 1}),
                    ({"email": "an.nguyen@example.com"}, {"id": 2}),
                ],
                [],
            )
        assert (
            driver.execute_query("SELECT name FROM customers WHERE id = 1").rows[0][0]
            == "An Staged"
        )

        # Invalid SQL raises DatabaseError
        with pytest.raises(DatabaseError):
            driver.execute_query("SELECT * FROM nonexistent_table_xyz")

        # Invalid sort column rejected
        with pytest.raises(DatabaseError):
            driver.fetch_page("main", "orders", sort_col="id; DROP TABLE orders; --")

        # execute_ddl: rename, truncate via DELETE, drop view, drop table, and rollback on error
        driver.execute_ddl('CREATE TABLE "main"."scratch" (id INTEGER PRIMARY KEY, label TEXT)')
        driver.execute_ddl('INSERT INTO "main"."scratch" (label) VALUES (\'one\')')
        driver.execute_ddl('ALTER TABLE "main"."scratch" RENAME TO "scratch_renamed"')
        assert driver.execute_query("SELECT COUNT(*) FROM scratch_renamed").rows == [(1,)]

        driver.execute_ddl('DELETE FROM "main"."scratch_renamed"')
        assert driver.execute_query("SELECT COUNT(*) FROM scratch_renamed").rows == [(0,)]

        driver.execute_ddl('CREATE VIEW "main"."v_scratch" AS SELECT id FROM "main"."scratch_renamed"')
        with pytest.raises(DatabaseError):
            driver.execute_ddl('DROP TABLE "main"."missing_table_xyz"')
        # Connection remains usable after failed DDL rollback (10 seeded + Multi User)
        assert driver.execute_query("SELECT COUNT(*) FROM customers").rows == [(11,)]

        driver.execute_ddl('DROP VIEW "main"."v_scratch"')
        driver.execute_ddl('DROP TABLE "main"."scratch_renamed"')
        remaining_names = {o.name for o in driver.list_objects("main")}
        assert "scratch_renamed" not in remaining_names
        assert "v_scratch" not in remaining_names
    finally:
        driver.close()
        assert not driver.is_connected()


def test_sqlite_multi_result_sets_explain_export_and_cancel(tmp_path: Path) -> None:
    import threading
    import time

    from carinasql.db import QueryCancelledError
    from carinasql.sql_script import build_explain_statement

    db_path = ensure_demo_db(tmp_path / "demo_issue4.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    driver = create_driver(profile)
    driver.connect()
    try:
        # Multi-SELECT script preserves all tabular result sets in order
        multi = driver.execute_query(
            "SELECT id, name FROM customers ORDER BY id LIMIT 2; "
            "UPDATE customers SET country = 'VN' WHERE id = 1; "
            "SELECT id, status FROM orders ORDER BY id LIMIT 3;"
        )
        assert multi.is_tabular
        assert len(multi.result_sets) == 2
        assert multi.result_sets[0].columns == ["id", "name"]
        assert len(multi.result_sets[0].rows) == 2
        assert multi.result_sets[1].columns == ["id", "status"]
        assert len(multi.result_sets[1].rows) == 3
        assert multi.columns == ["id", "name"]
        assert multi.row_count == 2
        assert "3 stmts, 2 sets" in multi.message

        # EXPLAIN QUERY PLAN returns tabular plan rows
        explain_sql = build_explain_statement("SELECT * FROM orders WHERE customer_id = 1;", "sqlite")
        assert explain_sql == "EXPLAIN QUERY PLAN SELECT * FROM orders WHERE customer_id = 1"
        plan = driver.execute_query(explain_sql)
        assert plan.is_tabular
        assert len(plan.rows) >= 1

        # export_rows streams all matching rows beyond a small page size
        collected: list[tuple[object, ...]] = []
        captured_cols: list[str] = []

        def _writer(cols: list[str], row_iter: object) -> int:
            captured_cols.extend(cols)
            for row in row_iter:  # type: ignore[attr-defined]
                collected.append(row)
            return len(collected)

        count = driver.export_rows(
            "main",
            "orders",
            _writer,
            where="status = 'paid'",
            sort_col="total",
            sort_dir="DESC",
            batch_size=2,
        )
        expected_paid = driver.execute_query(
            "SELECT id FROM orders WHERE status = 'paid' ORDER BY total DESC"
        ).rows
        assert count == len(expected_paid)
        assert count > 2
        id_idx = captured_cols.index("id")
        assert [(r[id_idx],) for r in collected] == expected_paid

        # cancel_query interrupts a heavy recursive CTE and leaves connection usable
        heavy_sql = (
            "WITH RECURSIVE c(x) AS ("
            "SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 50000000"
            ") SELECT COUNT(*) FROM c"
        )
        errors: list[BaseException] = []

        def _run() -> None:
            try:
                driver.execute_query(heavy_sql)
            except BaseException as exc:  # pragma: no cover - captured for assertion
                errors.append(exc)

        worker = threading.Thread(target=_run)
        worker.start()
        time.sleep(0.05)
        assert driver.cancel_query() is True
        worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], QueryCancelledError)
        assert driver.execute_query("SELECT 42").rows == [(42,)]
    finally:
        driver.close()


def test_sqlite_read_only_mode_and_query_row_limit_export(tmp_path: Path) -> None:
    db_path = tmp_path / "ro_limit.db"
    rw_driver = create_driver(ConnectionProfile(name="rw", dialect="sqlite", file_path=str(db_path)))
    rw_driver.connect()
    try:
        rw_driver.execute_ddl("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)")
        for idx in range(1, 26):
            rw_driver.insert_row("main", "items", {"id": idx, "label": f"item-{idx}"})
    finally:
        rw_driver.close()

    ro_driver = create_driver(
        ConnectionProfile(
            name="ro",
            dialect="sqlite",
            file_path=str(db_path),
            read_only=True,
            environment="production",
        )
    )
    ro_driver.connect()
    try:
        # Driver-level guard blocks mutating helpers
        with pytest.raises(DatabaseError, match="read-only"):
            ro_driver.insert_row("main", "items", {"id": 99, "label": "nope"})
        with pytest.raises(DatabaseError, match="read-only"):
            ro_driver.apply_staged_changes("main", "items", [({"label": "x"}, {"id": 1})], [])
        with pytest.raises(DatabaseError, match="read-only"):
            ro_driver.execute_ddl("DROP TABLE items")

        # SQLite PRAGMA query_only = ON blocks raw write SQL
        with pytest.raises(DatabaseError, match="readonly"):
            ro_driver.execute_query("INSERT INTO items (id, label) VALUES (100, 'nope')")
        with pytest.raises(DatabaseError, match="readonly"):
            ro_driver.execute_query("CREATE TABLE extra (id INTEGER)")

        # Truncation detection via fetchmany(limit + 1)
        limited = ro_driver.execute_query("SELECT id, label FROM items ORDER BY id", row_limit=5)
        assert limited.is_tabular
        assert limited.truncated is True
        assert limited.row_count == 5
        assert len(limited.rows) == 5
        assert "5+ rows (limit 5)" in limited.message
        assert limited.result_sets[0].truncated is True
        assert "SELECT id, label FROM items ORDER BY id" in limited.result_sets[0].statement_sql

        # Exact limit or larger limit is not truncated
        exact = ro_driver.execute_query("SELECT id FROM items ORDER BY id", row_limit=25)
        assert exact.truncated is False
        assert exact.row_count == 25

        # Unlimited mode (0 or None) returns every row
        all_rows = ro_driver.execute_query("SELECT id FROM items ORDER BY id", row_limit=0)
        assert all_rows.truncated is False
        assert all_rows.row_count == 25

        # export_query streams all 25 rows beyond row_limit
        streamed: list[tuple[object, ...]] = []

        def _writer(cols: list[str], row_iter: object) -> int:
            assert cols == ["id", "label"]
            for row in row_iter:  # type: ignore[attr-defined]
                streamed.append(row)
            return len(streamed)

        exported_count = ro_driver.export_query(
            limited.result_sets[0].statement_sql, _writer, batch_size=4
        )
        assert exported_count == 25
        assert streamed[0] == (1, "item-1")
        assert streamed[-1] == (25, "item-25")

        # Non-tabular statement passed to export_query raises DatabaseError
        with pytest.raises(DatabaseError, match="tabular"):
            ro_driver.export_query("PRAGMA foreign_keys = ON", _writer)
    finally:
        ro_driver.close()


def test_sqlite_manual_transaction_isolation_commit_rollback_and_export(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "manual_txn.db")
    primary = create_driver(ConnectionProfile(name="p", dialect="sqlite", file_path=str(db_path)))
    primary.connect()
    session = primary.clone_session()
    try:
        assert session is not primary
        assert session.transaction_state() == "idle"
        assert primary.transaction_state() == "idle"

        # UPDATE in manual mode is visible in session, invisible in primary, and reverted on rollback
        upd = session.execute_query(
            "UPDATE customers SET name = 'Temp Name' WHERE id = 1",
            autocommit=False,
        )
        assert upd.transaction_state == "active"
        assert session.transaction_state() == "active"
        assert session.execute_query(
            "SELECT name FROM customers WHERE id = 1", autocommit=False
        ).rows == [("Temp Name",)]
        assert primary.execute_query("SELECT name FROM customers WHERE id = 1").rows == [
            ("An Nguyen",)
        ]

        # export_query(..., autocommit=False) must NOT commit the pending transaction
        collected: list[tuple[object, ...]] = []

        def _collect(_cols: list[str], rows_iter: object) -> int:
            for r in rows_iter:  # type: ignore[attr-defined]
                collected.append(r)
            return len(collected)

        assert (
            session.export_query(
                "SELECT name FROM customers WHERE id = 1",
                _collect,
                autocommit=False,
            )
            == 1
        )
        assert collected == [("Temp Name",)]
        assert session.transaction_state() == "active"
        assert primary.execute_query("SELECT name FROM customers WHERE id = 1").rows == [
            ("An Nguyen",)
        ]

        session.rollback_transaction()
        assert session.transaction_state() == "idle"
        assert primary.execute_query("SELECT name FROM customers WHERE id = 1").rows == [
            ("An Nguyen",)
        ]

        # UPDATE followed by commit_transaction() persists to primary
        session.execute_query(
            "UPDATE customers SET name = 'Committed Name' WHERE id = 1",
            autocommit=False,
        )
        assert session.transaction_state() == "active"
        session.commit_transaction()
        assert session.transaction_state() == "idle"
        assert primary.execute_query("SELECT name FROM customers WHERE id = 1").rows == [
            ("Committed Name",)
        ]

        # :memory: SQLite reuses the active connection
        mem = create_driver(ConnectionProfile(name="mem", dialect="sqlite", file_path=":memory:"))
        mem.connect()
        try:
            assert mem.clone_session() is mem
        finally:
            mem.close()
    finally:
        session.close()
        primary.close()


def test_sqlite_extended_objects_trigger_ddl_and_sessions_unsupported(tmp_path: Path) -> None:
    from carinasql.db import SchemaObject

    db_path = tmp_path / "triggers.db"
    driver = create_driver(ConnectionProfile(name="t", dialect="sqlite", file_path=str(db_path)))
    driver.connect()
    try:
        driver.execute_ddl("CREATE TABLE items (id INTEGER PRIMARY KEY, updated_at TEXT)")
        driver.execute_ddl(
            "CREATE TRIGGER trg_items_touch AFTER INSERT ON items "
            "BEGIN UPDATE items SET updated_at = 'now' WHERE id = NEW.id; END"
        )
        objs = driver.list_extended_objects("main")
        assert len(objs) == 1
        trg = objs[0]
        assert trg.object_type == "trigger"
        assert trg.name == "trg_items_touch"
        assert trg.table_name == "items"

        ddl = driver.get_object_ddl(trg)
        assert "CREATE TRIGGER trg_items_touch" in ddl
        assert ddl.endswith(";")

        missing = driver.get_object_ddl(
            SchemaObject(schema="main", name="missing_trg", object_type="trigger")
        )
        assert "No DDL available" in missing

        seq_fallback = driver.get_object_ddl(
            SchemaObject(schema="main", name="seq_x", object_type="sequence")
        )
        assert "No DDL available" in seq_fallback

        assert driver.supports_sessions is False
        with pytest.raises(DatabaseError, match="not supported"):
            driver.list_sessions()
        with pytest.raises(DatabaseError, match="not supported"):
            driver.cancel_session(1)
    finally:
        driver.close()


def test_csv_helpers_inspection_mapping_and_coercion(tmp_path: Path) -> None:
    from decimal import Decimal

    from carinasql.csv_import import (
        auto_map_csv_columns,
        coerce_csv_value,
        inspect_csv_file,
        iter_csv_import_rows,
    )
    from carinasql.db import ColumnInfo

    csv_path = tmp_path / "items.csv"
    csv_path.write_text(
        "\ufeffID;NAME;EXTRA;PRICE;ACTIVE;DATA\n"
        "1;Alpha;ignored;12.50;true;0xdeadbeef\n"
        "2;Beta;ignored;;false;\n",
        encoding="utf-8",
    )

    insp = inspect_csv_file(csv_path, delimiter="auto", has_header=True)
    assert insp.delimiter == ";"
    assert insp.headers == ["ID", "NAME", "EXTRA", "PRICE", "ACTIVE", "DATA"]
    assert insp.estimated_rows == 2
    assert len(insp.preview_rows) == 2

    cols = [
        ColumnInfo("id", "INTEGER", False, None, True),
        ColumnInfo("name", "TEXT", False, None, False),
        ColumnInfo("price", "NUMERIC(10,2)", True, None, False),
        ColumnInfo("active", "BOOLEAN", False, None, False),
        ColumnInfo("data", "BLOB", True, None, False),
    ]
    mapped = auto_map_csv_columns(insp.headers, cols, has_header=True)
    assert mapped == ["id", "name", "", "price", "active", "data"]

    pos_mapped = auto_map_csv_columns(["c1", "c2"], cols, has_header=False)
    assert pos_mapped == ["id", "name"]

    assert coerce_csv_value("", cols[2], empty_as_null=True) is None
    assert coerce_csv_value("", cols[2], empty_as_null=False) == ""
    assert coerce_csv_value("42", cols[0]) == 42
    assert coerce_csv_value("12.50", cols[2], dialect="sqlite") == "12.50"
    assert coerce_csv_value("12.50", cols[2], dialect="postgresql") == Decimal("12.50")
    assert coerce_csv_value("yes", cols[3]) is True
    assert coerce_csv_value("no", cols[3]) is False
    assert coerce_csv_value("\\x0a0b", cols[4]) == b"\x0a\x0b"
    tiny = ColumnInfo("flag", "tinyint(1)", False, None, False)
    assert coerce_csv_value("true", tiny, dialect="mysql") == 1
    assert coerce_csv_value("false", tiny, dialect="mysql") == 0

    with pytest.raises(ValueError, match="Invalid integer"):
        coerce_csv_value("abc", cols[0])
    with pytest.raises(ValueError, match="Invalid decimal"):
        coerce_csv_value("xyz", cols[2])
    with pytest.raises(ValueError, match="Invalid boolean"):
        coerce_csv_value("maybe", cols[3])

    mapping = [(idx, next(c for c in cols if c.name == name)) for idx, name in enumerate(mapped) if name]
    streamed = list(
        iter_csv_import_rows(
            csv_path,
            delimiter=insp.delimiter,
            has_header=True,
            column_mapping=mapping,
            empty_as_null=True,
            dialect="sqlite",
        )
    )
    assert streamed == [
        (1, (1, "Alpha", "12.50", True, b"\xde\xad\xbe\xef")),
        (2, (2, "Beta", None, False, None)),
    ]


def test_sqlite_import_rows_batches_rollback_cancel_and_readonly(tmp_path: Path) -> None:
    from carinasql.db import QueryCancelledError

    db_path = tmp_path / "import.db"
    driver = create_driver(ConnectionProfile(name="imp", dialect="sqlite", file_path=str(db_path)))
    driver.connect()
    try:
        driver.execute_ddl(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, amount NUMERIC)"
        )
        progress: list[int] = []
        rows = [(i, (i, f"item-{i}", f"{i}.5")) for i in range(1, 6)]
        result = driver.import_rows("main", "items", ["id", "name", "amount"], rows, batch_size=2, on_progress=progress.append)
        assert result.rows_inserted == 5
        assert result.batches_executed == 3
        assert progress[0] == 2
        assert progress[-1] == 5

        # Duplicate UNIQUE constraint rolls back the entire import
        bad_rows = [(1, (10, "new-a", "1.0")), (2, (11, "item-1", "2.0"))]
        with pytest.raises(DatabaseError, match="Batch 1"):
            driver.import_rows("main", "items", ["id", "name", "amount"], bad_rows, batch_size=2)
        assert driver.fetch_page("main", "items").total_rows == 5

        # Coercion error during streaming rolls back prior committed batches
        def _failing_iter():
            yield (1, (20, "ok-20", "1.0"))
            yield (2, (21, "ok-21", "2.0"))
            raise ValueError("Row 3 (amount): Invalid decimal 'bad'")

        with pytest.raises(DatabaseError, match="Row 3"):
            driver.import_rows("main", "items", ["id", "name", "amount"], _failing_iter(), batch_size=2)
        assert driver.fetch_page("main", "items").total_rows == 5

        # Cancellation rolls back
        def _cancel_iter():
            yield (1, (30, "ok-30", "1.0"))
            driver.cancel_query()
            yield (2, (31, "ok-31", "2.0"))

        with pytest.raises(QueryCancelledError):
            driver.import_rows("main", "items", ["id", "name", "amount"], _cancel_iter(), batch_size=1)
        assert driver.fetch_page("main", "items").total_rows == 5
    finally:
        driver.close()

    ro = create_driver(
        ConnectionProfile(name="imp-ro", dialect="sqlite", file_path=str(db_path), read_only=True)
    )
    ro.connect()
    try:
        with pytest.raises(DatabaseError, match="read-only"):
            ro.import_rows("main", "items", ["id", "name", "amount"], [(1, (99, "x", "1.0"))])
    finally:
        ro.close()


def test_sqlite_execute_script_file_modes_cancel_and_readonly(tmp_path: Path) -> None:
    from carinasql.db import QueryCancelledError

    db_path = tmp_path / "script.db"
    driver = create_driver(ConnectionProfile(name="scr", dialect="sqlite", file_path=str(db_path)))
    driver.connect()
    try:
        ok_script = tmp_path / "ok.sql"
        ok_script.write_text(
            "CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT);\n"
            "INSERT INTO widgets VALUES (1, 'a');\n"
            "INSERT INTO widgets VALUES (2, 'b');\n"
            "SELECT * FROM widgets;\n",
            encoding="utf-8",
        )
        progress: list[tuple[int, int, int, int]] = []
        res = driver.execute_script_file(ok_script, transactional=True, on_progress=lambda *a: progress.append(a))
        assert res.statements_executed == 4
        assert res.rows_affected == 2
        assert res.has_ddl is True
        assert progress
        assert driver.fetch_page("main", "widgets").total_rows == 2

        # Single-transaction mode rolls back all statements on error
        fail_script = tmp_path / "fail.sql"
        fail_script.write_text(
            "INSERT INTO widgets VALUES (3, 'c');\n"
            "INSERT INTO no_such_table VALUES (1);\n",
            encoding="utf-8",
        )
        with pytest.raises(DatabaseError, match=r"Statement #2"):
            driver.execute_script_file(fail_script, transactional=True)
        assert driver.fetch_page("main", "widgets").total_rows == 2

        # Per-statement mode commits earlier statements and stops on error
        with pytest.raises(DatabaseError, match=r"Statement #2"):
            driver.execute_script_file(fail_script, transactional=False)
        assert driver.fetch_page("main", "widgets").total_rows == 3

        # Cancellation rolls back in single-transaction mode
        def _cancel_stmts():
            yield "INSERT INTO widgets VALUES (4, 'd')"
            driver.cancel_query()
            yield "INSERT INTO widgets VALUES (5, 'e')"

        with pytest.raises(QueryCancelledError):
            driver.execute_script(_cancel_stmts(), transactional=True)
        assert driver.fetch_page("main", "widgets").total_rows == 3
    finally:
        driver.close()

    ro = create_driver(
        ConnectionProfile(name="scr-ro", dialect="sqlite", file_path=str(db_path), read_only=True)
    )
    ro.connect()
    try:
        with pytest.raises(DatabaseError, match="read-only"):
            ro.execute_script_file(ok_script)
    finally:
        ro.close()


def test_sqlite_hardening_script_ddl_rollback_ro_uri_generated_col_and_ddl_filter(
    tmp_path: Path,
) -> None:
    # Read-only mode on missing file must NOT create it
    missing = tmp_path / "does_not_exist.db"
    ro_missing = create_driver(
        ConnectionProfile(name="missing-ro", dialect="sqlite", file_path=str(missing), read_only=True)
    )
    with pytest.raises(DatabaseError):
        ro_missing.connect()
    assert not missing.exists()

    db_path = tmp_path / "hardened.db"
    drv = create_driver(ConnectionProfile(name="rw", dialect="sqlite", file_path=str(db_path)))
    drv.connect()
    try:
        # Transactional script rolls back leading CREATE TABLE when later statement fails
        with pytest.raises(DatabaseError, match="Statement #2"):
            drv.execute_script(
                ["CREATE TABLE tmp_rb (id INTEGER PRIMARY KEY)", "INSERT INTO missing_x VALUES (1)"],
                transactional=True,
            )
        assert all(o.name != "tmp_rb" for o in drv.list_objects("main"))

        # Generated column is sortable via PRAGMA table_xinfo
        drv.execute_ddl(
            "CREATE TABLE gen_t (id INTEGER PRIMARY KEY, price INTEGER, doubled INTEGER AS (price * 2) STORED)"
        )
        drv.execute_ddl("INSERT INTO gen_t (id, price) VALUES (1, 5), (2, 3)")
        page = drv.fetch_page("main", "gen_t", sort_col="doubled", sort_dir="ASC")
        assert page.rows == [(2, 3, 6), (1, 5, 10)]

        # get_ddl ignores a trigger sharing the same name as a table
        drv.execute_ddl("CREATE TABLE same_name (id INTEGER PRIMARY KEY)")
        drv.execute_ddl(
            "CREATE TRIGGER same_name AFTER INSERT ON gen_t BEGIN SELECT 1; END"
        )
        ddl = drv.get_ddl("main", "same_name")
        assert ddl.upper().startswith("CREATE TABLE")
        assert "TRIGGER" not in ddl.upper()
    finally:
        drv.close()

    # Read-only URI blocks bypassing via PRAGMA query_only = OFF
    ro = create_driver(
        ConnectionProfile(name="ro", dialect="sqlite", file_path=str(db_path), read_only=True)
    )
    ro.connect()
    try:
        with pytest.raises(DatabaseError):
            ro.execute_query("PRAGMA query_only = OFF; CREATE TABLE hack (id INT);")
    finally:
        ro.close()
