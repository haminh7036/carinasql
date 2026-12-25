"""Unit tests for SQL quoting, statement builders, DOM IDs, and formatting."""

from __future__ import annotations

import re

import pytest

from carinasql.sql_utils import (
    build_delete_statement,
    build_insert_statement,
    build_row_update_statement,
    build_update_statement,
    format_cell,
    qualify_table,
    quote_ident,
    sanitize_dom_id,
    split_sql_statements,
    statement_at_offset,
)


def test_quote_ident_by_dialect() -> None:
    assert quote_ident('user"name', "sqlite") == '"user""name"'
    assert quote_ident('user"name', "postgresql") == '"user""name"'
    assert quote_ident("user`name", "mysql") == "`user``name`"


def test_qualify_table() -> None:
    assert qualify_table("public", "orders", "postgresql") == '"public"."orders"'
    assert qualify_table("shop", "orders", "mysql") == "`shop`.`orders`"
    assert qualify_table(None, "orders", "sqlite") == '"orders"'


def test_build_update_statement_sqlite() -> None:
    sql, params, preview = build_update_statement(
        "sqlite", "main", "customers", "name", "O'Brien", {"id": 4}
    )
    assert sql == 'UPDATE "main"."customers" SET "name" = ? WHERE "id" = ?'
    assert params == ["O'Brien", 4]
    assert preview == 'UPDATE "main"."customers" SET "name" = \'O\'\'Brien\' WHERE "id" = 4;'


def test_build_update_statement_postgres_composite_pk_and_null() -> None:
    sql, params, preview = build_update_statement(
        "postgresql", "public", "items", "note", None, {"tenant_id": 2, "item_id": 9}
    )
    assert (
        sql
        == 'UPDATE "public"."items" SET "note" = %s WHERE "tenant_id" = %s AND "item_id" = %s'
    )
    assert params == [None, 2, 9]
    assert "SET \"note\" = NULL" in preview
    assert '"tenant_id" = 2 AND "item_id" = 9' in preview


def test_build_update_statement_requires_pk() -> None:
    with pytest.raises(ValueError, match="Primary key"):
        build_update_statement("sqlite", "main", "logs", "msg", "hi", {})


def test_build_row_update_statement_multi_column_and_validation() -> None:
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
    stmts = [text for _, _, text in split_sql_statements(script)]
    assert len(stmts) == 2
    assert stmts[0].startswith("-- leading comment;\nINSERT INTO t VALUES")
    assert stmts[1].startswith("/* block ; comment */\nSELECT $$hello;world$$")

    second_idx = script.index("SELECT $$")
    assert statement_at_offset(script, 5) == stmts[0]
    assert statement_at_offset(script, second_idx + 2) == stmts[1]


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
