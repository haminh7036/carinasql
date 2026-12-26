"""Unit tests for SQL quoting, statement builders, DOM IDs, and formatting."""

from __future__ import annotations

import io
import re

import pytest

from carinasql.sql_ddl import (
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    _validate_column_expr,
    build_add_column_statement,
    build_add_foreign_key_statement,
    build_cancel_session_statement,
    build_create_database_statement,
    build_create_index_statement,
    build_create_table_statements,
    build_drop_column_statement,
    build_drop_database_statement,
    build_drop_foreign_key_statement,
    build_drop_index_statement,
    build_drop_object_statement,
    build_insert_template,
    build_rename_column_statement,
    build_rename_table_statement,
    build_select_template,
    build_truncate_table_statement,
)
from carinasql.sql_script import (
    build_explain_statement,
    format_sql,
    iter_sql_statements,
    split_sql_statements,
    statement_at_offset,
    validate_where_clause,
)
from carinasql.sql_utils import (
    build_batch_insert_statement,
    build_delete_statement,
    build_insert_statement,
    build_row_update_statement,
    format_sql_export_literal,
    qualify_table,
    quote_ident,
)
from carinasql.ui.helpers import format_cell, sanitize_dom_id


def test_quote_ident_by_dialect() -> None:
    assert quote_ident('user"name', "sqlite") == '"user""name"'
    assert quote_ident('user"name', "postgresql") == '"user""name"'
    assert quote_ident("user`name", "mysql") == "`user``name`"


def test_qualify_table() -> None:
    assert qualify_table("public", "orders", "postgresql") == '"public"."orders"'
    assert qualify_table("shop", "orders", "mysql") == "`shop`.`orders`"
    assert qualify_table(None, "orders", "sqlite") == '"orders"'


def test_build_row_update_statement_multi_column_and_validation() -> None:
    sq_sql, sq_params, sq_preview = build_row_update_statement(
        "sqlite", "main", "customers", {"name": "O'Brien"}, {"id": 4}
    )
    assert sq_sql == 'UPDATE "main"."customers" SET "name" = ? WHERE "id" = ?'
    assert sq_params == ["O'Brien", 4]
    assert sq_preview == 'UPDATE "main"."customers" SET "name" = \'O\'\'Brien\' WHERE "id" = 4;'

    sql, params, preview = build_row_update_statement(
        "postgresql",
        "public",
        "orders",
        {"status": "paid", "notes": None},
        {"tenant_id": 3, "id": 7},
    )
    assert (
        sql
        == 'UPDATE "public"."orders" SET "status" = %s, "notes" = %s '
        'WHERE "tenant_id" = %s AND "id" = %s'
    )
    assert params == ["paid", None, 3, 7]
    assert (
        preview
        == 'UPDATE "public"."orders" SET "status" = \'paid\', "notes" = NULL '
        'WHERE "tenant_id" = 3 AND "id" = 7;'
    )

    my_sql, my_params, my_preview = build_row_update_statement(
        "mysql", "app", "items", {"a": "x", "b": 2}, {"id": 5}
    )
    assert my_sql == "UPDATE `app`.`items` SET `a` = %s, `b` = %s WHERE `id` = %s"
    assert my_params == ["x", 2, 5]
    assert my_preview == "UPDATE `app`.`items` SET `a` = 'x', `b` = 2 WHERE `id` = 5;"

    with pytest.raises(ValueError, match="column update"):
        build_row_update_statement("sqlite", "main", "logs", {}, {"id": 1})
    with pytest.raises(ValueError, match="Primary key"):
        build_row_update_statement("sqlite", "main", "logs", {"msg": "hi"}, {})


def test_build_delete_statement() -> None:
    sql, params, preview = build_delete_statement("mysql", "app", "orders", {"id": 15})
    assert sql == "DELETE FROM `app`.`orders` WHERE `id` = %s"
    assert params == [15]
    assert preview == "DELETE FROM `app`.`orders` WHERE `id` = 15;"


def test_build_delete_statement_requires_pk() -> None:
    with pytest.raises(ValueError, match="Primary key"):
        build_delete_statement("postgresql", "public", "logs", {})


def test_sanitize_dom_id_valid_and_collision_resistant() -> None:
    pattern = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_-]*$")
    id_a = sanitize_dom_id("tbl", "conn1", "public", "order.items")
    id_b = sanitize_dom_id("tbl", "conn1", "public", "order_items")
    id_c = sanitize_dom_id("tbl", "conn1", "public", "order items")
    assert pattern.match(id_a)
    assert pattern.match(id_b)
    assert pattern.match(id_c)
    assert len({id_a, id_b, id_c}) == 3
    assert id_a == sanitize_dom_id("tbl", "conn1", "public", "order.items")


def test_format_cell() -> None:
    assert format_cell(None) == "NULL"
    assert format_cell(b"abcd") == "<4 bytes>"
    assert format_cell("line1\nline2\r\nline3") == "line1 line2 line3"
    long_text = "x" * 200
    formatted = format_cell(long_text, max_len=20)
    assert len(formatted) == 20
    assert formatted.endswith("…")


def test_build_insert_statement() -> None:
    sql, params, preview = build_insert_statement(
        "sqlite", "main", "customers", {"name": "An", "email": None}
    )
    assert sql == 'INSERT INTO "main"."customers" ("name", "email") VALUES (?, ?)'
    assert params == ["An", None]
    assert preview == 'INSERT INTO "main"."customers" ("name", "email") VALUES (\'An\', NULL);'

    sql_empty, params_empty, preview_empty = build_insert_statement("sqlite", "main", "logs", {})
    assert sql_empty == 'INSERT INTO "main"."logs" DEFAULT VALUES'
    assert params_empty == []
    assert preview_empty == 'INSERT INTO "main"."logs" DEFAULT VALUES;'

    sql_my, _, _ = build_insert_statement("mysql", "app", "logs", {})
    assert sql_my == "INSERT INTO `app`.`logs` () VALUES ()"


def test_split_sql_statements_and_statement_at_offset() -> None:
    script = (
        "-- leading comment;\n"
        "INSERT INTO t VALUES ('a;b', 'it''s;ok');\n"
        "/* block ; comment */\n"
        "SELECT $$hello;world$$;\n"
        "   -- trailing comment only\n"
    )
    stmts = [text for _, _, text in split_sql_statements(script, dialect="postgresql")]
    assert len(stmts) == 2
    assert stmts[0].startswith("-- leading comment;\nINSERT INTO t VALUES")
    assert stmts[1].startswith("/* block ; comment */\nSELECT $$hello;world$$")

    second_idx = script.index("SELECT $$")
    assert statement_at_offset(script, 5, dialect="postgresql") == stmts[0]
    assert statement_at_offset(script, second_idx + 2, dialect="postgresql") == stmts[1]


def test_split_sql_statements_backslash_by_dialect() -> None:
    sql = "SELECT 'C:\\dir\\'; SELECT 2;"
    assert [s for _, _, s in split_sql_statements(sql, dialect="sqlite")] == [
        "SELECT 'C:\\dir\\'",
        "SELECT 2",
    ]
    assert [s for _, _, s in split_sql_statements(sql, dialect="postgresql")] == [
        "SELECT 'C:\\dir\\'",
        "SELECT 2",
    ]
    # In MySQL, \' escapes the closing quote so the semicolon remains inside the literal
    assert [s for _, _, s in split_sql_statements(sql, dialect="mysql")] == [
        "SELECT 'C:\\dir\\'; SELECT 2;"
    ]


def test_ddl_statement_builders() -> None:
    sql_sq, prev_sq = build_rename_table_statement("sqlite", "main", "old_t", 'new"t')
    assert sql_sq == 'ALTER TABLE "main"."old_t" RENAME TO "new""t"'
    assert prev_sq == sql_sq + ";"

    sql_pg, _ = build_rename_table_statement("postgresql", "public", "old_t", "new_t")
    assert sql_pg == 'ALTER TABLE "public"."old_t" RENAME TO "new_t"'

    sql_my, prev_my = build_rename_table_statement("mysql", "app", "old_t", "new`t")
    assert sql_my == "RENAME TABLE `app`.`old_t` TO `app`.`new``t`"
    assert prev_my == sql_my + ";"

    with pytest.raises(ValueError, match="New table name"):
        build_rename_table_statement("sqlite", "main", "old_t", "   ")

    assert build_truncate_table_statement("sqlite", "main", "orders") == (
        'DELETE FROM "main"."orders"',
        'DELETE FROM "main"."orders";',
    )
    assert build_truncate_table_statement("postgresql", "public", "orders") == (
        'TRUNCATE TABLE "public"."orders"',
        'TRUNCATE TABLE "public"."orders";',
    )
    assert build_truncate_table_statement("mysql", "app", "orders") == (
        "TRUNCATE TABLE `app`.`orders`",
        "TRUNCATE TABLE `app`.`orders`;",
    )

    assert build_drop_object_statement("sqlite", "main", "orders", "table") == (
        'DROP TABLE "main"."orders"',
        'DROP TABLE "main"."orders";',
    )
    assert build_drop_object_statement("postgresql", "public", "v_orders", "view") == (
        'DROP VIEW "public"."v_orders"',
        'DROP VIEW "public"."v_orders";',
    )
    assert build_drop_object_statement("mysql", "app", "v_orders", "view") == (
        "DROP VIEW `app`.`v_orders`",
        "DROP VIEW `app`.`v_orders`;",
    )

    assert build_create_database_statement("postgresql", 'dev"db') == (
        'CREATE DATABASE "dev""db"',
        'CREATE DATABASE "dev""db";',
    )
    assert build_create_database_statement("mysql", "dev`db") == (
        "CREATE DATABASE `dev``db`",
        "CREATE DATABASE `dev``db`;",
    )
    assert build_drop_database_statement("postgresql", "dev_db") == (
        'DROP DATABASE "dev_db"',
        'DROP DATABASE "dev_db";',
    )
    assert build_drop_database_statement("mysql", "dev_db") == (
        "DROP DATABASE `dev_db`",
        "DROP DATABASE `dev_db`;",
    )

    with pytest.raises(ValueError, match="not supported"):
        build_create_database_statement("sqlite", "new_db")
    with pytest.raises(ValueError, match="not supported"):
        build_drop_database_statement("sqlite", "old_db")
    with pytest.raises(ValueError, match="Database name"):
        build_create_database_statement("postgresql", "  ")
    with pytest.raises(ValueError, match="Database name"):
        build_drop_database_statement("mysql", "")


def test_select_and_insert_templates() -> None:
    assert (
        build_select_template("sqlite", "main", "t", [])
        == 'SELECT *\nFROM "main"."t"\nLIMIT 100;'
    )
    assert (
        build_select_template("postgresql", "public", "t", ["id", "name", "email"])
        == 'SELECT "id", "name", "email"\nFROM "public"."t"\nLIMIT 100;'
    )
    assert build_select_template("mysql", "app", "t", ["a", "b", "c", "d", "e"]) == (
        "SELECT\n"
        "    `a`,\n"
        "    `b`,\n"
        "    `c`,\n"
        "    `d`,\n"
        "    `e`\n"
        "FROM `app`.`t`\n"
        "LIMIT 100;"
    )

    assert (
        build_insert_template("sqlite", "main", "logs", [])
        == 'INSERT INTO "main"."logs" DEFAULT VALUES;'
    )
    assert (
        build_insert_template("mysql", "app", "logs", [])
        == "INSERT INTO `app`.`logs` () VALUES ();"
    )
    cols = [
        ("id", "integer", False),
        ("amount", "NUMERIC(10,2)", False),
        ("active", "boolean", False),
        ("name", "varchar(50)", False),
        ("note", "text", True),
    ]
    assert build_insert_template("postgresql", "public", "items", cols) == (
        'INSERT INTO "public"."items" ("id", "amount", "active", "name", "note")\n'
        "VALUES (0, 0, FALSE, '', NULL);"
    )


def test_build_explain_statement() -> None:
    assert (
        build_explain_statement("  -- note\nSELECT * FROM orders;  ", "sqlite")
        == "EXPLAIN QUERY PLAN SELECT * FROM orders"
    )
    assert (
        build_explain_statement("/* hdr */ SELECT 1;;", "postgresql")
        == "EXPLAIN SELECT 1"
    )
    assert build_explain_statement("SELECT 1", "mysql") == "EXPLAIN SELECT 1"
    assert (
        build_explain_statement("EXPLAIN ANALYZE SELECT 1;", "postgresql")
        == "EXPLAIN ANALYZE SELECT 1"
    )
    with pytest.raises(ValueError, match="Empty query"):
        build_explain_statement("  -- comment only\n; ", "sqlite")


def test_format_sql_export_literal() -> None:
    from datetime import date, datetime
    from decimal import Decimal

    assert format_sql_export_literal(None, "sqlite") == "NULL"
    assert format_sql_export_literal(True, "sqlite") == "TRUE"
    assert format_sql_export_literal(False, "postgresql") == "FALSE"
    assert format_sql_export_literal(42, "mysql") == "42"
    assert format_sql_export_literal(Decimal("12.34"), "postgresql") == "12.34"
    assert format_sql_export_literal(3.5, "sqlite") == "3.5"
    assert format_sql_export_literal(float("nan"), "sqlite") == "'nan'"
    assert format_sql_export_literal(b"\x0f\xa0", "sqlite") == "X'0fa0'"
    assert format_sql_export_literal(b"\x0f\xa0", "mysql") == "X'0fa0'"
    assert format_sql_export_literal(b"\x0f\xa0", "postgresql") == "E'\\\\x0fa0'::bytea"
    assert format_sql_export_literal({"k": "v"}, "sqlite") == "'{\"k\": \"v\"}'"
    assert format_sql_export_literal(date(2026, 5, 1), "sqlite") == "'2026-05-01'"
    assert (
        format_sql_export_literal(datetime(2026, 5, 1, 10, 20, 30), "postgresql")
        == "'2026-05-01T10:20:30'"
    )
    assert format_sql_export_literal("O'Brien\\n", "sqlite") == "'O''Brien\\n'"
    assert format_sql_export_literal("a\\b\nc\rd\0'e", "mysql") == "'a\\\\b\\nc\\rd\\0''e'"


def test_format_sql_via_sqlglot() -> None:
    assert format_sql("   ", dialect="sqlite") == ""

    sq = format_sql("select id,name from customers where country='VN' and id>1", dialect="sqlite")
    assert "SELECT\n" in sq
    assert "\nFROM customers\n" in sq
    assert not sq.endswith(";")

    sq_multi = format_sql("select 1; select 2;", dialect="sqlite")
    assert ";\n\n" in sq_multi
    assert sq_multi.endswith(";")

    pg = format_sql("with cte as (select a::int as n from t) select n from cte;", dialect="postgresql")
    assert "WITH cte AS" in pg
    assert pg.endswith(";")

    my = format_sql("select `a`, `b` from `orders` where `status`='paid';", dialect="mysql")
    assert "`orders`" in my
    assert my.endswith(";")

    with pytest.raises(ValueError):
        format_sql("SELECT FROM WHERE (((", dialect="sqlite")


def test_build_cancel_session_statement() -> None:
    assert build_cancel_session_statement("postgresql", 42) == (
        "SELECT pg_cancel_backend(%s)",
        "SELECT pg_cancel_backend(42);",
    )
    assert build_cancel_session_statement("postgresql", 42, terminate=True) == (
        "SELECT pg_terminate_backend(%s)",
        "SELECT pg_terminate_backend(42);",
    )
    assert build_cancel_session_statement("mysql", 108) == (
        "KILL QUERY 108",
        "KILL QUERY 108;",
    )
    assert build_cancel_session_statement("mysql", 108, terminate=True) == (
        "KILL CONNECTION 108",
        "KILL CONNECTION 108;",
    )
    with pytest.raises(ValueError, match="positive integer"):
        build_cancel_session_statement("postgresql", 0)
    with pytest.raises(ValueError, match="positive integer"):
        build_cancel_session_statement("mysql", True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="not supported"):
        build_cancel_session_statement("sqlite", 5)


def test_build_batch_insert_statement() -> None:
    assert build_batch_insert_statement("sqlite", "main", "users", ["id", "name"]) == (
        'INSERT INTO "main"."users" ("id", "name") VALUES (?, ?)',
        'INSERT INTO "main"."users" ("id", "name") VALUES (?, ?);',
    )
    assert build_batch_insert_statement("postgresql", "public", "users", ["a", 'b"c']) == (
        'INSERT INTO "public"."users" ("a", "b""c") VALUES (%s, %s)',
        'INSERT INTO "public"."users" ("a", "b""c") VALUES (%s, %s);',
    )
    assert build_batch_insert_statement("mysql", "shop", "items", ["id", "price"]) == (
        "INSERT INTO `shop`.`items` (`id`, `price`) VALUES (%s, %s)",
        "INSERT INTO `shop`.`items` (`id`, `price`) VALUES (%s, %s);",
    )
    with pytest.raises(ValueError, match="At least one target column"):
        build_batch_insert_statement("sqlite", "main", "users", [])


@pytest.mark.parametrize("chunk_size", [1, 7, 65536])
def test_iter_sql_statements_parity_and_dialects(chunk_size: int) -> None:
    sqlite_sql = (
        "-- leading comment;\n"
        "CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT);\n"
        ";;\n"
        "/* block ; comment */ INSERT INTO t VALUES (1, 'a; ''b'' /* not comment */');\n"
        'INSERT INTO "t" VALUES (2, \'line\nend\') /* trailing */\n'
        "-- trailing comment only;"
    )
    expected_sqlite = [
        "CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT)",
        "INSERT INTO t VALUES (1, 'a; ''b'' /* not comment */')",
        'INSERT INTO "t" VALUES (2, \'line\nend\') /* trailing */\n-- trailing comment only;',
    ]
    got_sqlite = list(
        iter_sql_statements(io.StringIO(sqlite_sql), dialect="sqlite", chunk_size=chunk_size)
    )
    assert got_sqlite == expected_sqlite
    assert len(got_sqlite) == len(split_sql_statements(sqlite_sql, dialect="sqlite"))

    pg_sql = (
        "CREATE FUNCTION f() RETURNS text LANGUAGE sql AS $$ SELECT 'a;b'; $$;\n"
        "CREATE FUNCTION g() RETURNS text LANGUAGE sql AS $tag$ SELECT $inner$;$inner$; $tag$;\n"
        "SELECT 1"
    )
    expected_pg = [s for _, _, s in split_sql_statements(pg_sql, dialect="postgresql")]
    got_pg = list(
        iter_sql_statements(io.StringIO(pg_sql), dialect="postgresql", chunk_size=chunk_size)
    )
    assert got_pg == expected_pg

    mysql_sql = (
        "# mysql hash comment;\n"
        "INSERT INTO `t` VALUES (1, 'it\\'s; fine\\\\');\n"
        "SELECT 2; # inline comment;"
    )
    got_mysql = list(
        iter_sql_statements(io.StringIO(mysql_sql), dialect="mysql", chunk_size=chunk_size)
    )
    assert len(got_mysql) == 2
    assert got_mysql[0] == "INSERT INTO `t` VALUES (1, 'it\\'s; fine\\\\')"
    assert got_mysql[1] == "SELECT 2"

    bom_sql = "\ufeffSELECT 1; SELECT 2;"
    got_bom = list(
        iter_sql_statements(
            io.TextIOWrapper(io.BytesIO(bom_sql.encode("utf-8")), encoding="utf-8-sig"),
            dialect="sqlite",
            chunk_size=chunk_size,
        )
    )
    assert got_bom == ["SELECT 1", "SELECT 2"]


def test_table_designer_ddl_builders_across_dialects() -> None:
    cols = [
        ColumnDef("id", "INTEGER", nullable=False, is_primary_key=True),
        ColumnDef("tenant_id", "INTEGER", nullable=False, is_primary_key=True),
        ColumnDef("email", "TEXT", nullable=False, default="''"),
    ]
    idxs = [IndexDef("idx_users_email", ["email"], unique=True)]
    fks = [
        ForeignKeyDef(
            column="tenant_id",
            ref_table="tenants",
            ref_column="id",
            on_update="CASCADE",
            on_delete="RESTRICT",
            name="fk_users_tenant",
            ref_schema="core",
        )
    ]

    # SQLite: index schema on index name, not ON table; no duplicate PRIMARY KEY clause
    sq_stmts, sq_preview = build_create_table_statements(
        "sqlite", "main", "users", cols, indexes=idxs, foreign_keys=fks
    )
    assert len(sq_stmts) == 2
    assert 'CREATE TABLE "main"."users"' in sq_stmts[0]
    assert 'PRIMARY KEY ("id", "tenant_id")' in sq_stmts[0]
    assert (
        'CONSTRAINT "fk_users_tenant" FOREIGN KEY ("tenant_id") '
        'REFERENCES "tenants" ("id") ON UPDATE CASCADE ON DELETE RESTRICT'
    ) in sq_stmts[0]
    assert sq_stmts[1] == 'CREATE UNIQUE INDEX "main"."idx_users_email" ON "users" ("email")'
    assert sq_preview.endswith(";")

    inline_pk, _ = build_create_table_statements(
        "sqlite",
        "main",
        "notes",
        [ColumnDef("id", "INTEGER PRIMARY KEY AUTOINCREMENT", nullable=False, is_primary_key=True)],
    )
    assert inline_pk[0].count("PRIMARY KEY") == 1

    # PostgreSQL
    pg_stmts, _ = build_create_table_statements(
        "postgresql", "public", "users", cols, indexes=idxs, foreign_keys=fks
    )
    assert pg_stmts[1] == 'CREATE UNIQUE INDEX "idx_users_email" ON "public"."users" ("email")'
    assert build_drop_index_statement("postgresql", "public", "users", "idx_users_email") == (
        'DROP INDEX "public"."idx_users_email"',
        'DROP INDEX "public"."idx_users_email";',
    )
    assert build_add_foreign_key_statement("postgresql", "public", "users", fks[0])[0].startswith(
        'ALTER TABLE "public"."users" ADD CONSTRAINT "fk_users_tenant" FOREIGN KEY'
    )
    assert build_drop_foreign_key_statement("postgresql", "public", "users", "fk_users_tenant") == (
        'ALTER TABLE "public"."users" DROP CONSTRAINT "fk_users_tenant"',
        'ALTER TABLE "public"."users" DROP CONSTRAINT "fk_users_tenant";',
    )

    # MySQL
    my_stmts, _ = build_create_table_statements(
        "mysql", "shop", "users", cols, indexes=idxs, foreign_keys=fks
    )
    assert "CREATE TABLE `shop`.`users`" in my_stmts[0]
    assert my_stmts[1] == "CREATE UNIQUE INDEX `idx_users_email` ON `shop`.`users` (`email`)"
    assert build_drop_index_statement("mysql", "shop", "users", "idx_users_email") == (
        "DROP INDEX `idx_users_email` ON `shop`.`users`",
        "DROP INDEX `idx_users_email` ON `shop`.`users`;",
    )
    assert build_drop_foreign_key_statement("mysql", "shop", "users", "fk_users_tenant") == (
        "ALTER TABLE `shop`.`users` DROP FOREIGN KEY `fk_users_tenant`",
        "ALTER TABLE `shop`.`users` DROP FOREIGN KEY `fk_users_tenant`;",
    )

    # Common ALTER column operations
    assert build_add_column_statement(
        "sqlite", "main", "users", ColumnDef("age", "INTEGER", nullable=False, default="0")
    )[0] == 'ALTER TABLE "main"."users" ADD COLUMN "age" INTEGER NOT NULL DEFAULT 0'
    assert build_drop_column_statement("postgresql", "public", "users", "age")[0] == (
        'ALTER TABLE "public"."users" DROP COLUMN "age"'
    )
    assert build_rename_column_statement("mysql", "shop", "users", "age", "years")[0] == (
        "ALTER TABLE `shop`.`users` RENAME COLUMN `age` TO `years`"
    )

    # SQLite DROP INDEX + unsupported FK ALTER errors
    assert build_drop_index_statement("sqlite", "main", "users", "idx_users_email")[0] == (
        'DROP INDEX "main"."idx_users_email"'
    )
    with pytest.raises(ValueError, match="does not support"):
        build_add_foreign_key_statement("sqlite", "main", "users", fks[0])
    with pytest.raises(ValueError, match="does not support"):
        build_drop_foreign_key_statement("sqlite", "main", "users", "fk_users_tenant")

    # Validation errors
    with pytest.raises(ValueError, match="Table name"):
        build_create_table_statements("sqlite", "main", "  ", cols)
    with pytest.raises(ValueError, match="Duplicate column"):
        build_create_table_statements(
            "sqlite", "main", "dup", [ColumnDef("a", "TEXT"), ColumnDef("A", "INT")]
        )
    with pytest.raises(ValueError, match="different"):
        build_rename_column_statement("sqlite", "main", "users", "a", "a")
    with pytest.raises(ValueError, match="Unsupported ON DELETE"):
        build_create_table_statements(
            "sqlite",
            "main",
            "bad_fk",
            cols,
            foreign_keys=[ForeignKeyDef("tenant_id", "tenants", "id", on_delete="BOGUS")],
        )
    assert build_create_index_statement("sqlite", "main", "users", idxs[0])[0].startswith(
        "CREATE UNIQUE INDEX"
    )


def test_security_hardening_where_ident_expr_and_cell_escaping() -> None:
    from carinasql.ui.helpers import format_cell

    # WHERE clause accepts %, quotes, and trailing -- comment, rejects stacked ';'
    assert validate_where_clause("name LIKE '%An%'", "postgresql") == "name LIKE '%An%'"
    assert validate_where_clause("id % 2 = 0 -- odd check", "mysql") == "id % 2 = 0 -- odd check"
    with pytest.raises(ValueError, match="multiple statements"):
        validate_where_clause("id = 1; DROP TABLE users", "postgresql")

    # Executable DML escapes literal % in PG/MySQL identifiers while keeping preview readable
    exec_sql, params, preview_sql = build_row_update_statement(
        "postgresql",
        "public",
        "metrics",
        {"margin%s": 42},
        {"id": 1},
    )
    assert '"margin%%s"' in exec_sql
    assert '"margin%s"' in preview_sql
    assert params == [42, 1]

    # quote_ident rejects NUL bytes
    with pytest.raises(ValueError, match="NUL"):
        quote_ident("bad\x00col", "sqlite")

    # _validate_column_expr rejects injection tokens and unbalanced quotes/parens
    for bad in ("TEXT; DROP TABLE x", "TEXT -- cmt", "TEXT /* cmt */", "TEXT\x00", "('unclosed", "VARCHAR(10"):
        with pytest.raises(ValueError):
            _validate_column_expr(bad, "type", "postgresql")
    with pytest.raises(ValueError):
        _validate_column_expr("0 # mysql comment", "default", "mysql")

    # format_cell strips ANSI escape sequences and C0/C1 control characters
    cleaned = format_cell("ok\x1b[31mRED\x1b[0m\x07\x85end")
    assert "\x1b" not in cleaned
    assert "\x07" not in cleaned
    assert "\x85" not in cleaned
    assert cleaned == "ok RED  end"

    # Export literals escape MySQL \x1a, PG E'...', and SQLite NUL
    assert "\\Z" in format_sql_export_literal("a\x1ab", "mysql")
    assert format_sql_export_literal("a\\b\nc'd", "postgresql").startswith("E'")
    sqlite_nul = format_sql_export_literal("a\x00b", "sqlite")
    assert sqlite_nul.startswith("CAST(X'") and sqlite_nul.endswith("' AS TEXT)")


def test_dialect_aware_sql_splitter_edge_cases() -> None:
    # SQLite CREATE TRIGGER containing CASE ... END; ... END; stays a single statement
    trig_sql = (
        "CREATE TRIGGER trg_u AFTER INSERT ON items BEGIN "
        "UPDATE items SET tag = CASE WHEN NEW.x > 0 THEN 'p' ELSE 'n' END; "
        "END;\nSELECT 1;"
    )
    stmts = [s for _, _, s in split_sql_statements(trig_sql, dialect="sqlite")]
    assert len(stmts) == 2
    assert stmts[0].startswith("CREATE TRIGGER trg_u") and stmts[0].endswith("END")
    assert stmts[1] == "SELECT 1"
    assert list(iter_sql_statements(io.StringIO(trig_sql), dialect="sqlite", chunk_size=11)) == stmts

    from carinasql.sql_script import strip_leading_comments

    # MySQL # comments and /*!40101 ... */ conditional comments
    my_sql = "# leading comment\n/*!40101 SET NAMES utf8mb4 */;\nSELECT 2 # tail;\nSELECT 3;"
    my_stmts = [s for _, _, s in split_sql_statements(my_sql, dialect="mysql")]
    assert my_stmts == [
        "# leading comment\n/*!40101 SET NAMES utf8mb4 */",
        "SELECT 2 # tail;\nSELECT 3",
    ]
    assert strip_leading_comments(my_stmts[0], dialect="mysql") == "/*!40101 SET NAMES utf8mb4 */"
    assert list(iter_sql_statements(io.StringIO(my_sql), dialect="mysql", chunk_size=9)) == [
        strip_leading_comments(s, dialect="mysql") for s in my_stmts
    ]

    # PostgreSQL E'a\';b' and $tag$...$tag$ dollar quoting
    pg_sql = "SELECT E'a\\';b'; SELECT $fn$a;b$fn$;"
    pg_stmts = [s for _, _, s in split_sql_statements(pg_sql, dialect="postgresql")]
    assert pg_stmts == ["SELECT E'a\\';b'", "SELECT $fn$a;b$fn$"]
    assert list(iter_sql_statements(io.StringIO(pg_sql), dialect="postgresql", chunk_size=7)) == pg_stmts

    # SQLite and MySQL do not treat $...$ as dollar-quoting
    sq_dollar = "SELECT $a; SELECT $b;"
    assert len(split_sql_statements(sq_dollar, dialect="sqlite")) == 2
    assert len(split_sql_statements(sq_dollar, dialect="mysql")) == 2
