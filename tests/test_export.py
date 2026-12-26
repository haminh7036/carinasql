"""Unit tests for CSV, JSON, and SQL INSERT export helpers."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from carinasql.ui.helpers import (
    export_rows,
    export_rows_to_csv,
    export_rows_to_json,
    export_rows_to_sql_insert,
)


def test_export_rows_to_csv_types(tmp_path: Path) -> None:
    out = tmp_path / "out.csv"
    rows = [
        (1, "O'Brien", None, b"\xab\xcd", {"a": 1}),
    ]
    count = export_rows_to_csv(out, ["id", "name", "note", "blob", "meta"], rows)
    assert count == 1
    with out.open("r", encoding="utf-8", newline="") as fh:
        parsed = list(csv.reader(fh))
    assert parsed == [
        ["id", "name", "note", "blob", "meta"],
        ["1", "O'Brien", "", "abcd", '{"a": 1}'],
    ]


def test_export_rows_to_json_types_and_duplicate_columns(tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    empty = tmp_path / "empty.json"
    assert export_rows_to_json(empty, ["id"], []) == 0
    assert json.loads(empty.read_text(encoding="utf-8")) == []

    rows = [
        (
            1,
            2,
            Decimal("9.99"),
            True,
            float("nan"),
            date(2026, 4, 1),
            datetime(2026, 4, 1, 8, 30, 0),
            b"\x01\x02",
            None,
        ),
        (3, 4, Decimal("0.50"), False, 1.5, None, None, None, {"nested": [1, 2]}),
    ]
    cols = ["id", "id", "amount", "active", "score", "d", "dt", "raw", "extra"]
    count = export_rows_to_json(out, cols, rows)
    assert count == 2
    parsed = json.loads(out.read_text(encoding="utf-8"))
    assert parsed[0] == {
        "id": 1,
        "id_2": 2,
        "amount": "9.99",
        "active": True,
        "score": "nan",
        "d": "2026-04-01",
        "dt": "2026-04-01T08:30:00",
        "raw": "0102",
        "extra": None,
    }
    assert parsed[1]["score"] == 1.5
    assert parsed[1]["extra"] == {"nested": [1, 2]}


def test_export_rows_to_sql_insert_and_sqlite_roundtrip(tmp_path: Path) -> None:
    cols = ["id", "name", "price", "active", "payload", "note"]
    rows = [
        (1, "O'Brien\nLine2", 12.5, True, b"\xde\xad", None),
        (2, "Plain", 0.0, False, b"", "note 'quoted'"),
    ]

    pg_out = tmp_path / "pg.sql"
    export_rows_to_sql_insert(
        pg_out, cols, rows, dialect="postgresql", table="items", schema="public"
    )
    pg_text = pg_out.read_text(encoding="utf-8")
    assert 'INSERT INTO "public"."items" ("id", "name", "price", "active", "payload", "note")' in pg_text
    assert "E'\\\\xdead'::bytea" in pg_text

    my_out = tmp_path / "my.sql"
    export_rows_to_sql_insert(
        my_out, cols, [(1, "a\\b\nc'd", 1.0, False, b"\x0f", None)], dialect="mysql", table="items", schema="app"
    )
    my_text = my_out.read_text(encoding="utf-8")
    assert "INSERT INTO `app`.`items`" in my_text
    assert "'a\\\\b\\nc''d'" in my_text
    assert "X'0f'" in my_text

    sq_out = tmp_path / "sq.sql"
    count = export_rows(
        sq_out, cols, rows, fmt="sql", dialect="sqlite", table="items_copy"
    )
    assert count == 2
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE items_copy ("
            "id INTEGER PRIMARY KEY, name TEXT, price REAL, active INTEGER, payload BLOB, note TEXT)"
        )
        conn.executescript(sq_out.read_text(encoding="utf-8"))
        fetched = conn.execute("SELECT id, name, price, active, payload, note FROM items_copy ORDER BY id").fetchall()
        assert fetched == [
            (1, "O'Brien\nLine2", 12.5, 1, b"\xde\xad", None),
            (2, "Plain", 0.0, 0, b"", "note 'quoted'"),
        ]
    finally:
        conn.close()


def test_csv_import_skips_leading_blank_and_preserves_enum_array(tmp_path: Path) -> None:
    from carinasql.csv_import import coerce_csv_value, iter_csv_import_rows
    from carinasql.db import ColumnInfo

    csv_path = tmp_path / "blank_lead.csv"
    csv_path.write_text("\n\nname,kind\nalpha,internal\n", encoding="utf-8")
    col_name = ColumnInfo("name", "text", True, None, False)
    col_kind = ColumnInfo("kind", "enum('internal','public')", True, None, False)
    col_arr = ColumnInfo("tags", "integer[]", True, None, False)
    col_set = ColumnInfo("flags", "set('a','b')", True, None, False)
    rows = list(
        iter_csv_import_rows(
            csv_path,
            delimiter=",",
            has_header=True,
            column_mapping=[(0, col_name), (1, col_kind)],
        )
    )
    assert rows == [(1, ("alpha", "internal"))]

    assert coerce_csv_value("internal", col_kind, empty_as_null=True) == "internal"
    assert coerce_csv_value("{1,2,3}", col_arr, empty_as_null=True) == "{1,2,3}"
    assert coerce_csv_value("a,b", col_set, empty_as_null=True) == "a,b"
