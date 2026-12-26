"""Unit tests for the pure TableDesignState DDL state machine."""

from __future__ import annotations

import pytest

from carinasql.db import ColumnInfo, IndexInfo
from carinasql.ui.modals.table_designer import TableDesignState


def test_table_design_state_create_mode_guards_and_fk_schema() -> None:
    sq = TableDesignState(mode="create", dialect="sqlite", schema="main")
    sq.add_column("id", "INTEGER", nullable=True, is_primary_key=True)
    # PK forces non-null even if caller passed nullable=True
    assert sq.create_cols[0].nullable is False

    sq.add_column("customer_id", "INTEGER", nullable=False)
    sq.add_index("idx_cust", "customer_id")
    sq.add_fk("customer_id", "public.customers", "id")
    assert sq.create_fks[0].ref_schema == ""

    # Dropping a column referenced by an index or FK is blocked in create mode
    with pytest.raises(ValueError, match="referenced"):
        sq.delete_column("", "customer_id", 1)

    sq.delete_index("", "idx_cust", 0)
    with pytest.raises(ValueError, match="referenced"):
        sq.delete_column("", "customer_id", 1)

    sq.delete_fk("", "", 0)
    sq.delete_column("", "customer_id", 1)
    assert [c.name for c in sq.create_cols] == ["id"]

    # PostgreSQL splits schema.table into ref_schema + ref_table
    pg = TableDesignState(mode="create", dialect="postgresql", schema="app")
    pg.add_column("id", "integer", is_primary_key=True)
    pg.add_column("tenant_id", "integer", nullable=False)
    pg.add_fk("tenant_id", "core.tenants", "id")
    assert pg.create_fks[0].ref_schema == "core"
    assert pg.create_fks[0].ref_table == "tenants"


def test_table_design_state_alter_add_rename_drop_and_sqlite_not_null() -> None:
    state = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="notes",
        orig_cols=[
            ColumnInfo("id", "INTEGER", False, None, True),
            ColumnInfo("body", "TEXT", True, None, False),
        ],
        orig_idxs=[IndexInfo("idx_body", False, ["body"])],
    )

    # SQLite ADD COLUMN NOT NULL requires DEFAULT
    with pytest.raises(ValueError, match="DEFAULT"):
        state.add_column("req", "TEXT", nullable=False, default="")

    # add -> rename -> drop tracks original added name & blocks unsafe removal
    state.add_column("tag", "TEXT", nullable=True)
    state.rename_column("ADD", "tag", "label")
    with pytest.raises(ValueError, match="later queued ops"):
        state.delete_column("ADD", "label", 0)

    state.alter_ops.append(("drop_col", "label"))
    proj = state.project_alter()
    assert "label" in proj.dropped_columns or "tag" in proj.dropped_columns

    # Fresh state: add -> add_idx -> block deleting pending column
    state2 = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="notes",
        orig_cols=[ColumnInfo("id", "INTEGER", False, None, True)],
    )
    state2.add_column("score", "INTEGER")
    state2.add_index("idx_score", "score")
    with pytest.raises(ValueError, match="later queued ops"):
        state2.delete_column("ADD", "score", 0)

    # Case-only rename is allowed and does not collide with itself
    state3 = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="notes",
        orig_cols=[ColumnInfo("body", "TEXT", True, None, False)],
    )
    state3.rename_column("", "body", "Body")
    res, preview = state3.build_result()
    assert res is not None
    assert res.renamed_columns == {"body": "Body"}
    assert 'RENAME COLUMN "body" TO "Body"' in preview

    # rename -> drop marks original column name in dropped_columns and clears renamed_columns
    state3.delete_column("REN", "Body", None)
    res2, _ = state3.build_result()
    assert res2 is not None
    assert res2.dropped_columns == {"body"}
    assert res2.renamed_columns == {}
