"""Unit tests for schema-aware SQL autocomplete."""

from __future__ import annotations

from carinasql.sql_complete import SchemaCatalog, extract_aliases, get_completions


def _catalog() -> SchemaCatalog:
    return SchemaCatalog(
        tables={
            "customers": ["id", "name", "email", "created_at"],
            "orders": ["id", "customer_id", "status", "total"],
            "order_items": ["id", "order_id", "sku", "qty"],
        },
        views={"paid_orders": ["id", "customer_id", "total"]},
        schemas=["main"],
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
    assert extract_aliases(sql, catalog) == {"o": "orders"}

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
