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

        # Update cell & verify
        updated = driver.update_cell("main", "orders", "notes", "verified note", {"id": 1})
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
        deleted = driver.delete_row("main", "customers", {"id": temp_id})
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
        assert driver.delete_row("main", "customers", {"id": helper_id}) == 1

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
