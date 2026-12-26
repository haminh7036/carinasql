"""Unit tests for schema-aware SQL autocomplete."""

from __future__ import annotations

from carinasql.sql_complete import (
    ForeignKeyRef,
    SchemaCatalog,
    get_completions,
    get_filter_completions,
)


def _catalog() -> SchemaCatalog:
    return SchemaCatalog(
        tables={
            "customers": ["id", "name", "email", "created_at"],
            "orders": ["id", "customer_id", "status", "total"],
            "order_items": ["id", "order_id", "sku", "qty"],
        },
        views={"paid_orders": ["id", "customer_id", "total"]},
        schemas=["main"],
        foreign_keys=[
            ForeignKeyRef("orders", "customer_id", "customers", "id", "main", "main"),
            ForeignKeyRef("order_items", "order_id", "orders", "id", "main", "main"),
            ForeignKeyRef("orders", "status", "customers", "", "main", "main"),
        ],
    )


def test_from_context_prioritizes_tables_and_views() -> None:
    sql = "SELECT * FROM o"
    start, items = get_completions(sql, 0, len(sql), _catalog())
    assert start == len("SELECT * FROM ")
    labels = [item.label for item in items]
    assert labels[:2] == ["order_items", "orders"]
    assert all(item.kind in ("table", "view", "schema") for item in items)


def test_dot_context_with_alias_and_table_name() -> None:
    catalog = _catalog()
    sql = "SELECT o. FROM orders o"

    start, items = get_completions(sql, 0, len("SELECT o."), catalog)
    assert start == len("SELECT o.")
    assert [item.label for item in items] == ["customer_id", "id", "status", "total"]
    assert all(item.detail == "orders" for item in items)

    sql2 = "SELECT orders.st FROM orders"
    start2, items2 = get_completions(sql2, 0, len("SELECT orders.st"), catalog, explicit=False)
    assert start2 == len("SELECT orders.")
    assert [item.label for item in items2] == ["status"]

    # Explicit trigger also includes substring matches, ranked after prefix matches
    _, items2_explicit = get_completions(sql2, 0, len("SELECT orders.st"), catalog, explicit=True)
    assert [item.label for item in items2_explicit] == ["status", "customer_id"]


def test_dot_context_with_schema_returns_objects() -> None:
    sql = "SELECT * FROM main."
    start, items = get_completions(sql, 0, len(sql), _catalog())
    assert start == len(sql)
    labels = [item.label for item in items]
    assert "customers" in labels
    assert "orders" in labels
    assert "paid_orders" in labels


def test_general_context_ranks_referenced_columns_first() -> None:
    sql = "SELECT st FROM orders"
    _, items = get_completions(sql, 0, len("SELECT st"), _catalog())
    assert items[0].label == "status"
    assert items[0].kind == "column"
    assert items[0].detail == "orders"


def test_auto_vs_explicit_thresholds() -> None:
    catalog = _catalog()
    assert get_completions("SELECT s", 0, len("SELECT s"), catalog, explicit=False)[1] == []
    assert get_completions("SELECT s", 0, len("SELECT s"), catalog, explicit=True)[1]
    assert get_completions("SELECT * FROM ", 0, len("SELECT * FROM "), catalog, explicit=False)[1] == []
    assert get_completions("SELECT * FROM ", 0, len("SELECT * FROM "), catalog, explicit=True)[1]
    # Exact column name does not auto-open unrelated substring matches
    assert get_completions("SELECT id FROM orders", 0, len("SELECT id"), catalog, explicit=False)[1] == []


def test_filter_completions() -> None:
    cols = ["id", "name", "email", "country", "created_at"]

    # Empty input: auto does nothing, explicit returns columns + WHERE keywords
    assert get_filter_completions("", 0, cols, explicit=False)[1] == []
    start, items = get_filter_completions("", 0, cols, explicit=True)
    assert start == 0
    labels = [item.label for item in items]
    assert "country" in labels
    assert "email" in labels

    # Column prefix
    start2, items2 = get_filter_completions("co", 2, cols, explicit=False)
    assert start2 == 0
    assert [item.label for item in items2] == ["country"]

    # WHERE keyword prefix
    _, items3 = get_filter_completions("status = 'paid' A", 17, cols, explicit=False)
    assert [item.label for item in items3] == ["AND"]

    # Exact column match does not auto-popup
    assert get_filter_completions("id", 2, cols, explicit=False)[1] == []

    # Inside single-quoted string literal suppresses autocomplete
    assert get_filter_completions("country = 'V", 12, cols, explicit=False)[1] == []
    assert get_filter_completions("country = 'V", 12, cols, explicit=True)[1] == []
    # After closing quote (or escaped '' quote), autocomplete works again
    assert get_filter_completions("name = 'O''Brien' A", 19, cols, explicit=False)[1]

    # Comments suppress autocomplete in WHERE filter input
    assert get_filter_completions("country = 'VN' -- c", 19, cols, explicit=True)[1] == []
    assert get_filter_completions("/* c", 4, cols, explicit=True)[1] == []


def test_multiline_clauses_and_statement_scoping() -> None:
    catalog = _catalog()
    sql = "SELECT *\nFROM\n  o"
    start, items = get_completions(sql, 2, 3, catalog)
    assert start == 2
    assert [item.label for item in items[:2]] == ["order_items", "orders"]
    assert all(item.kind in ("table", "view", "cte", "schema") for item in items)

    join_sql = "SELECT *\nFROM orders o\nLEFT OUTER JOIN\n  c"
    start_j, items_j = get_completions(join_sql, 3, 3, catalog)
    assert start_j == 2
    assert items_j[0].label == "customers"
    assert items_j[0].kind == "table"

    # Multi-statement scoping: alias `c` from statement 1 must not leak into statement 2
    two_stmts = "SELECT c.id FROM customers c;\nSELECT c. FROM orders o"
    _, leaked = get_completions(two_stmts, 1, len("SELECT c."), catalog)
    assert leaked == []


def test_suppress_comments_and_string_literals() -> None:
    catalog = _catalog()
    cases = [
        ("sqlite", "SELECT * FROM orders -- o", 0),
        ("sqlite", "SELECT * FROM /* o", 0),
        ("sqlite", "SELECT * FROM orders WHERE status = 'o", 0),
        ("sqlite", "SELECT * FROM orders WHERE status = 'ok'", 0),
        ("postgresql", "SELECT $$orders", 0),
        ("mysql", "SELECT * FROM orders # o", 0),
        ("mysql", "SELECT * FROM orders WHERE status = 'it\\'s o", 0),
    ]
    for dialect, sql, row in cases:
        _, items = get_completions(sql, row, len(sql), catalog, dialect=dialect, explicit=True)
        assert items == [], f"Expected suppression for {dialect}: {sql!r}"

    # After a closed line comment or block comment, autocomplete resumes
    after_line_comment = "-- comment\nSELECT * FROM o"
    _, items_after = get_completions(after_line_comment, 1, len("SELECT * FROM o"), catalog)
    assert [i.label for i in items_after[:2]] == ["order_items", "orders"]


def test_ctes_and_subquery_aliases() -> None:
    catalog = _catalog()

    # Single CTE + column extraction
    sql = "WITH top_orders AS (SELECT id, total FROM orders) SELECT * FROM to"
    start, items = get_completions(sql, 0, len(sql), catalog)
    assert start == len(sql) - 2
    assert items[0].label == "top_orders"
    assert items[0].kind == "cte"

    cte_dot = "WITH top_orders AS (SELECT id, total FROM orders) SELECT t. FROM top_orders t"
    _, dot_items = get_completions(cte_dot, 0, len("WITH top_orders AS (SELECT id, total FROM orders) SELECT t."), catalog)
    assert [i.label for i in dot_items] == ["id", "total"]

    # Multiple CTEs, explicit column list, RECURSIVE, and SELECT * expansion
    multi_cte = (
        "WITH RECURSIVE c1(cid, cname) AS (SELECT id, name FROM customers), "
        "c2 AS (SELECT * FROM c1) "
        "SELECT x. FROM c2 x"
    )
    _, c2_items = get_completions(multi_cte, 0, multi_cte.index("x.") + 2, catalog)
    assert [i.label for i in c2_items] == ["cid", "cname"]

    # Incomplete CTE body still suggests CTE name after FROM
    incomplete = "WITH draft_cte AS (SELECT FROM\nSELECT * FROM dr"
    _, inc_items = get_completions(incomplete, 1, len("SELECT * FROM dr"), catalog)
    assert any(i.label == "draft_cte" and i.kind == "cte" for i in inc_items)

    # Derived-table subquery alias
    sub_sql = "SELECT * FROM (SELECT id, total FROM orders) sub WHERE sub."
    _, sub_items = get_completions(sub_sql, 0, len(sub_sql), catalog)
    assert [i.label for i in sub_items] == ["id", "total"]


def test_join_on_fk_suggestions() -> None:
    catalog = _catalog()

    # Empty prefix auto-triggers FK predicate
    sql1 = "SELECT * FROM orders o JOIN customers c ON "
    start1, items1 = get_completions(sql1, 0, len(sql1), catalog, explicit=False)
    assert start1 == len(sql1)
    assert items1[0].label == "c.id = o.customer_id"
    assert items1[0].kind == "join"
    assert items1[0].detail == "FK"
    assert any(i.label == "o.customer_id = c.id" and i.kind == "join" for i in items1)

    # Reverse join order
    sql2 = "SELECT * FROM customers c JOIN orders o ON "
    _, items2 = get_completions(sql2, 0, len(sql2), catalog, explicit=False)
    assert items2[0].label == "o.customer_id = c.id"
    assert items2[0].kind == "join"

    # 3-table join chain
    sql3 = (
        "SELECT * FROM customers c "
        "JOIN orders o ON o.customer_id = c.id "
        "JOIN order_items oi ON "
    )
    _, items3 = get_completions(sql3, 0, len(sql3), catalog, explicit=False)
    assert items3[0].label == "oi.order_id = o.id"

    # `ON c.` puts FK continuation first
    sql4 = "SELECT * FROM orders o JOIN customers c ON c."
    _, items4 = get_completions(sql4, 0, len(sql4), catalog, explicit=False)
    assert items4[0].label == "id = o.customer_id"
    assert items4[0].kind == "join"
    assert any(i.label == "name" and i.kind == "column" for i in items4)

    # `ON c.id = o.` puts matching FK column first
    sql5 = "SELECT * FROM orders o JOIN customers c ON c.id = o."
    _, items5 = get_completions(sql5, 0, len(sql5), catalog, explicit=False)
    assert items5[0].label == "customer_id"
    assert items5[0].kind == "column"

    # Unaliased tables
    sql6 = "SELECT * FROM orders JOIN customers ON "
    _, items6 = get_completions(sql6, 0, len(sql6), catalog, explicit=False)
    assert items6[0].label == "customers.id = orders.customer_id"

    # Empty ref_column FK entry must never produce broken predicates
    assert all("= ." not in i.label and ". =" not in i.label for i in items1 + items2 + items4)


def test_self_join_multi_schema_derived_table_and_union_cte() -> None:
    # Self-join / earlier alias dot completion resolves alias without self-mapping bug
    cat = _catalog()
    sql_on = "SELECT * FROM orders o JOIN customers c ON o."
    _, items_on = get_completions(sql_on, 0, len(sql_on), cat, explicit=False)
    labels_on = [i.label for i in items_on]
    assert "customer_id" in labels_on
    assert all(not lbl.startswith("o.") for lbl in labels_on)

    # Multi-schema isolation via schema_tables
    multi_cat = SchemaCatalog(
        tables={"users": ["id"]},
        views={},
        schemas=["alpha", "beta"],
        schema_tables={
            "alpha": {"users": ["id", "alpha_col"]},
            "beta": {"users": ["id", "beta_col"]},
        },
        schema_views={"alpha": {}, "beta": {}},
    )
    sql_alpha = "SELECT u. FROM alpha.users u"
    _, items_alpha = get_completions(sql_alpha, 0, len("SELECT u."), multi_cat, explicit=True)
    assert "alpha_col" in {i.label for i in items_alpha}
    assert "beta_col" not in {i.label for i in items_alpha}

    # Derived table subquery exposes projected columns on outer alias
    sql_sub = "SELECT sub. FROM (SELECT id AS order_ref, total FROM orders) sub"
    _, items_sub = get_completions(sql_sub, 0, len("SELECT sub."), cat, explicit=True)
    assert "order_ref" in {i.label for i in items_sub}

    # 3-way UNION CTE exposes projected columns from the leftmost SELECT
    sql_union = (
        "WITH all_ids AS ("
        "SELECT id AS entity_id FROM customers "
        "UNION SELECT id FROM orders "
        "UNION SELECT id FROM order_items"
        ") SELECT a. FROM all_ids a"
    )
    _, items_union = get_completions(sql_union, 0, len(sql_union) - len(" FROM all_ids a"), cat, explicit=True)
    assert "entity_id" in {i.label for i in items_union}
