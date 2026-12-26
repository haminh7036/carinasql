# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Visual CREATE TABLE / ALTER TABLE designer dialog and pure DDL state machine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    Label,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from carinasql.db import ColumnInfo, ForeignKeyInfo, IndexInfo
from carinasql.sql_ddl import (
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    build_add_column_statement,
    build_add_foreign_key_statement,
    build_create_index_statement,
    build_create_table_statements,
    build_drop_column_statement,
    build_drop_foreign_key_statement,
    build_drop_index_statement,
    build_rename_column_statement,
)
from carinasql.sql_utils import qualify_table
from carinasql.ui.modals.base import BaseModal

_FK_ACTIONS = ("NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT")


def _fk_action_options(default_label: str) -> list[tuple[str, str]]:
    return [(default_label, ""), *((a, a) for a in _FK_ACTIONS)]


@dataclass(slots=True)
class TableDesignResult:
    table_name: str
    statements: list[str]
    preview_sql: str
    dropped_columns: set[str]
    renamed_columns: dict[str, str]


@dataclass(slots=True)
class AlterProjection:
    col_rows: list[tuple[str, ColumnDef, int | None]]
    idx_rows: list[tuple[str, IndexDef, int | None]]
    fk_rows: list[tuple[str, ForeignKeyDef, int | None]]
    statements: list[str]
    dropped_columns: set[str]
    renamed_columns: dict[str, str]


@dataclass(slots=True)
class TableDesignState:
    """Pure CREATE/ALTER table state machine independent of Textual widgets."""

    mode: Literal["create", "alter"]
    dialect: str
    schema: str
    table: str = ""
    orig_cols: list[ColumnInfo] = field(default_factory=list)
    orig_idxs: list[IndexInfo] = field(default_factory=list)
    orig_fks: list[ForeignKeyInfo] = field(default_factory=list)
    create_cols: list[ColumnDef] = field(default_factory=list)
    create_idxs: list[IndexDef] = field(default_factory=list)
    create_fks: list[ForeignKeyDef] = field(default_factory=list)
    alter_ops: list[tuple[str, Any]] = field(default_factory=list)

    def project_alter(self) -> AlterProjection:
        col_rows: list[tuple[str, ColumnDef, int | None]] = [
            (
                "",
                ColumnDef(
                    name=c.name,
                    data_type=c.data_type,
                    nullable=c.nullable,
                    default="" if c.default is None else c.default,
                    is_primary_key=c.is_primary_key,
                ),
                None,
            )
            for c in self.orig_cols
        ]
        idx_rows: list[tuple[str, IndexDef, int | None]] = [
            ("", IndexDef(name=ix.name, columns=list(ix.columns), unique=ix.unique), None)
            for ix in self.orig_idxs
        ]
        fk_rows: list[tuple[str, ForeignKeyDef, int | None]] = [
            (
                "",
                ForeignKeyDef(
                    column=fk.column,
                    ref_table=fk.ref_table,
                    ref_column=fk.ref_column,
                    on_update=fk.on_update,
                    on_delete=fk.on_delete,
                    name=fk.constraint_name,
                    ref_schema=fk.ref_schema,
                ),
                None,
            )
            for fk in self.orig_fks
        ]
        statements: list[str] = []
        dropped_cols: set[str] = set()
        renamed_cols: dict[str, str] = {}

        for op_idx, (kind, payload) in enumerate(self.alter_ops):
            if kind == "add_col":
                col_rows.append(("ADD", payload, op_idx))
                sql, _ = build_add_column_statement(
                    self.dialect, self.schema, self.table, payload
                )
                statements.append(sql)
            elif kind == "drop_col":
                target = str(payload)
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == target:
                        col_rows[i] = ("DROP", cdef, oidx)
                        break
                dropped_any_renamed = False
                for orig_name, cur_name in list(renamed_cols.items()):
                    if cur_name == target:
                        renamed_cols.pop(orig_name, None)
                        dropped_cols.add(orig_name)
                        dropped_any_renamed = True
                if not dropped_any_renamed:
                    dropped_cols.add(target)
                sql, _ = build_drop_column_statement(
                    self.dialect, self.schema, self.table, target
                )
                statements.append(sql)
            elif kind == "rename_col":
                old_name, new_name = payload
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == old_name:
                        col_rows[i] = (
                            "ADD" if st == "ADD" else "REN",
                            ColumnDef(
                                name=new_name,
                                data_type=cdef.data_type,
                                nullable=cdef.nullable,
                                default=cdef.default,
                                is_primary_key=cdef.is_primary_key,
                            ),
                            oidx,
                        )
                        break
                remapped = False
                for orig_name, cur_name in list(renamed_cols.items()):
                    if cur_name == old_name:
                        renamed_cols[orig_name] = new_name
                        remapped = True
                if not remapped:
                    renamed_cols[old_name] = new_name
                sql, _ = build_rename_column_statement(
                    self.dialect, self.schema, self.table, old_name, new_name
                )
                statements.append(sql)
            elif kind == "add_idx":
                idx_rows.append(("ADD", payload, op_idx))
                sql, _ = build_create_index_statement(
                    self.dialect, self.schema, self.table, payload
                )
                statements.append(sql)
            elif kind == "drop_idx":
                idx_name = str(payload)
                for i, (st, idef, oidx) in enumerate(idx_rows):
                    if st != "DROP" and idef.name == idx_name:
                        idx_rows[i] = ("DROP", idef, oidx)
                        break
                sql, _ = build_drop_index_statement(
                    self.dialect, self.schema, self.table, idx_name
                )
                statements.append(sql)
            elif kind == "add_fk":
                fk_rows.append(("ADD", payload, op_idx))
                sql, _ = build_add_foreign_key_statement(
                    self.dialect, self.schema, self.table, payload
                )
                statements.append(sql)
            elif kind == "drop_fk":
                cname = str(payload)
                for i, (st, fdef, oidx) in enumerate(fk_rows):
                    if st != "DROP" and fdef.name == cname:
                        fk_rows[i] = ("DROP", fdef, oidx)
                        break
                sql, _ = build_drop_foreign_key_statement(
                    self.dialect, self.schema, self.table, cname
                )
                statements.append(sql)

        return AlterProjection(
            col_rows=col_rows,
            idx_rows=idx_rows,
            fk_rows=fk_rows,
            statements=statements,
            dropped_columns=dropped_cols,
            renamed_columns=renamed_cols,
        )

    def active_column_names(self) -> set[str]:
        if self.mode == "create":
            return {c.name.lower() for c in self.create_cols}
        proj = self.project_alter()
        return {cdef.name.lower() for st, cdef, _ in proj.col_rows if st != "DROP"}

    def active_index_names(self) -> set[str]:
        if self.mode == "create":
            return {ix.name.lower() for ix in self.create_idxs}
        proj = self.project_alter()
        return {idef.name.lower() for st, idef, _ in proj.idx_rows if st != "DROP"}

    def add_column(
        self,
        name: str,
        dtype: str,
        *,
        nullable: bool = True,
        default: str = "",
        is_primary_key: bool = False,
    ) -> str:
        name = name.strip()
        dtype = dtype.strip()
        default = default.strip()
        if not name or not dtype:
            raise ValueError("Column name and data type are required.")
        if name.lower() in self.active_column_names():
            raise ValueError(f"Column {name!r} already exists.")
        if self.mode == "alter" and self.dialect == "sqlite" and not nullable and not default:
            raise ValueError("SQLite ALTER TABLE ADD COLUMN NOT NULL requires a DEFAULT value.")
        pk = is_primary_key if self.mode == "create" else False
        if pk:
            nullable = False
        cdef = ColumnDef(
            name=name,
            data_type=dtype,
            nullable=nullable,
            default=default,
            is_primary_key=pk,
        )
        if self.mode == "create":
            self.create_cols.append(cdef)
        else:
            self.alter_ops.append(("add_col", cdef))
        return f"Added column {name}."

    def rename_column(self, status: str, old_name: str, new_name: str) -> str:
        if self.mode != "alter":
            raise ValueError("Rename is only available in alter mode.")
        if status == "DROP":
            raise ValueError(f"Cannot rename dropped column {old_name!r}.")
        cleaned = new_name.strip()
        if not cleaned or cleaned == old_name:
            raise ValueError(
                "Enter new column name in the first field before clicking Rename Col."
            )
        if cleaned.lower() != old_name.lower() and cleaned.lower() in self.active_column_names():
            raise ValueError(f"Column {cleaned!r} already exists.")
        self.alter_ops.append(("rename_col", (old_name, cleaned)))
        return f"Queued rename {old_name} -> {cleaned}."

    def delete_column(self, status: str, name: str, op_idx: int | None) -> str:
        if self.mode == "create":
            if op_idx is not None:
                name_low = name.lower()
                in_idx = any(
                    any(c.lower() == name_low for c in ix.columns) for ix in self.create_idxs
                )
                in_fk = any(fk.column.lower() == name_low for fk in self.create_fks)
                if in_idx or in_fk:
                    raise ValueError(
                        f"Column {name!r} is referenced by an index or foreign key; remove it first."
                    )
                self.create_cols.pop(op_idx)
            return f"Removed column {name}."
        if status == "DROP":
            raise ValueError(f"Column {name!r} is already marked DROP.")
        if status == "ADD" and op_idx is not None:
            tracked_names: set[str] = {name}
            orig_payload = self.alter_ops[op_idx][1]
            if isinstance(orig_payload, ColumnDef):
                tracked_names.add(orig_payload.name)
            for k, p in self.alter_ops[op_idx + 1 :]:
                if (
                    (k == "rename_col" and p[0] in tracked_names)
                    or (k == "drop_col" and p in tracked_names)
                    or (k == "add_idx" and any(c in tracked_names for c in p.columns))
                    or (k == "add_fk" and p.column in tracked_names)
                ):
                    raise ValueError(
                        f"Column {name!r} has later queued ops; use Reset to clear."
                    )
            self.alter_ops.pop(op_idx)
            return f"Removed pending column {name}."
        self.alter_ops.append(("drop_col", name))
        return f"Queued DROP COLUMN {name}."

    def add_index(self, idx_name: str, raw_cols: str, *, unique: bool = False) -> str:
        cleaned = idx_name.strip()
        cols = [c.strip() for c in raw_cols.split(",") if c.strip()]
        if not cleaned or not cols:
            raise ValueError("Index name and column(s) are required.")
        if cleaned.lower() in self.active_index_names():
            raise ValueError(f"Index {cleaned!r} already exists.")
        active_cols = self.active_column_names()
        unknown = [c for c in cols if c.lower() not in active_cols]
        if unknown:
            raise ValueError(f"Unknown index column(s): {', '.join(unknown)}.")
        idef = IndexDef(name=cleaned, columns=cols, unique=unique)
        if self.mode == "create":
            self.create_idxs.append(idef)
        else:
            self.alter_ops.append(("add_idx", idef))
        return f"Added index {cleaned}."

    def delete_index(self, status: str, idx_name: str, op_idx: int | None) -> str:
        if self.mode == "create":
            if op_idx is not None:
                self.create_idxs.pop(op_idx)
            return f"Removed index {idx_name}."
        if status == "DROP":
            raise ValueError(f"Index {idx_name!r} is already marked DROP.")
        if status == "ADD" and op_idx is not None:
            self.alter_ops.pop(op_idx)
            return f"Removed pending index {idx_name}."
        if (self.dialect == "mysql" and idx_name.upper() == "PRIMARY") or (
            self.dialect == "sqlite" and idx_name.startswith("sqlite_autoindex_")
        ):
            raise ValueError(f"Cannot drop internal/primary index {idx_name!r}.")
        self.alter_ops.append(("drop_idx", idx_name))
        return f"Queued DROP INDEX {idx_name}."

    def add_fk(
        self,
        col: str,
        ref_table: str,
        ref_col: str,
        *,
        name: str = "",
        on_delete: str = "",
        on_update: str = "",
    ) -> str:
        if self.mode == "alter" and self.dialect == "sqlite":
            raise ValueError("SQLite does not support ALTER TABLE ADD FOREIGN KEY.")
        col = col.strip()
        ref_table = ref_table.strip()
        ref_col = ref_col.strip()
        fk_name = name.strip()
        if not col or not ref_table or not ref_col:
            raise ValueError("FK column, referenced table, and referenced column are required.")
        if col.lower() not in self.active_column_names():
            raise ValueError(f"Unknown FK column: {col!r}.")
        ref_schema = "" if self.dialect == "sqlite" else self.schema
        target_ref_table = ref_table
        if self.dialect != "sqlite" and "." in ref_table:
            parts = ref_table.split(".", 1)
            if parts[0].strip() and parts[1].strip():
                ref_schema, target_ref_table = parts[0].strip(), parts[1].strip()
        fdef = ForeignKeyDef(
            column=col,
            ref_table=target_ref_table,
            ref_column=ref_col,
            on_update=on_update,
            on_delete=on_delete,
            name=fk_name,
            ref_schema=ref_schema,
        )
        if self.mode == "create":
            self.create_fks.append(fdef)
        else:
            self.alter_ops.append(("add_fk", fdef))
        return f"Added FK on {col}."

    def delete_fk(self, status: str, cname: str, op_idx: int | None) -> str:
        if self.mode == "alter" and self.dialect == "sqlite":
            raise ValueError("SQLite does not support ALTER TABLE DROP FOREIGN KEY.")
        if self.mode == "create":
            if op_idx is not None:
                self.create_fks.pop(op_idx)
            return "Removed foreign key."
        if status == "DROP":
            raise ValueError(f"Foreign key {cname!r} is already marked DROP.")
        if status == "ADD" and op_idx is not None:
            self.alter_ops.pop(op_idx)
            return "Removed pending foreign key."
        if not cname:
            raise ValueError("Constraint name is unavailable; cannot generate DROP FOREIGN KEY.")
        self.alter_ops.append(("drop_fk", cname))
        return f"Queued drop FK {cname}."

    def build_result(self, table_name_input: str = "") -> tuple[TableDesignResult | None, str]:
        """Return (pending_result_or_none, preview_or_error_text)."""
        if self.mode == "create":
            table_name = table_name_input.strip()
            if not table_name:
                return None, "-- Enter a table name to preview SQL."
            if not self.create_cols:
                return None, "-- Add at least one column to preview SQL."
            stmts, preview = build_create_table_statements(
                self.dialect,
                self.schema,
                table_name,
                self.create_cols,
                indexes=self.create_idxs,
                foreign_keys=self.create_fks,
            )
            return (
                TableDesignResult(
                    table_name=table_name,
                    statements=stmts,
                    preview_sql=preview,
                    dropped_columns=set(),
                    renamed_columns={},
                ),
                preview,
            )

        proj = self.project_alter()
        if not proj.statements:
            return None, "-- No pending alterations."
        preview = "\n\n".join(f"{s};" for s in proj.statements)
        return (
            TableDesignResult(
                table_name=self.table,
                statements=proj.statements,
                preview_sql=preview,
                dropped_columns=proj.dropped_columns,
                renamed_columns=proj.renamed_columns,
            ),
            preview,
        )


class TableDesignerModal(BaseModal[TableDesignResult | None]):
    """Visual CREATE TABLE and ALTER TABLE designer with live dialect-aware DDL preview."""

    dialog_classes = "modal-dialog modal-xl modal-table-designer"

    def __init__(
        self,
        *,
        mode: Literal["create", "alter"],
        dialect: str,
        schema: str,
        table: str = "",
        columns: list[ColumnInfo] | None = None,
        indexes: list[IndexInfo] | None = None,
        foreign_keys: list[ForeignKeyInfo] | None = None,
    ) -> None:
        title = (
            f"Create Table ({schema})"
            if mode == "create"
            else f"Alter Table: {qualify_table(schema, table, dialect)}"
        )
        super().__init__(title)
        self._state = TableDesignState(
            mode=mode,
            dialect=dialect,
            schema=schema,
            table=table,
            orig_cols=list(columns or []),
            orig_idxs=list(indexes or []),
            orig_fks=list(foreign_keys or []),
        )
        self._col_row_meta: list[tuple[str, str, int | None]] = []
        self._idx_row_meta: list[tuple[str, str, int | None]] = []
        self._fk_row_meta: list[tuple[str, str, int | None]] = []
        self._pending_result: TableDesignResult | None = None

    def compose_body(self) -> ComposeResult:
        mode = self._state.mode
        dialect = self._state.dialect
        if mode == "create":
            with Horizontal(classes="td-table-row"):
                yield Static("Table:", classes="td-inline-label")
                yield Input(
                    value=self._state.table,
                    placeholder="new_table_name",
                    id="td-table-name",
                    classes="td-compact-input",
                )
                yield Static(
                    Text(f"{self._state.schema} ({dialect})"),
                    classes="td-scope-meta",
                )
        else:
            target = qualify_table(self._state.schema, self._state.table, dialect)
            yield Static(Text(f"Target: {target} ({dialect})"), classes="modal-meta")

        with TabbedContent(id="td-tabs", classes="td-tabs"):
            with TabPane("Columns", id="td-tab-columns"):
                yield DataTable(id="td-cols-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="td-form-row"):
                    yield Input(
                        placeholder="column_name",
                        id="td-col-name",
                        classes="td-compact-input td-w-name",
                    )
                    yield Input(
                        placeholder="INTEGER / TEXT",
                        id="td-col-type",
                        classes="td-compact-input td-w-type",
                    )
                    yield Input(
                        placeholder="default expr",
                        id="td-col-default",
                        classes="td-compact-input td-w-default",
                    )
                    yield Checkbox("Null", value=True, id="td-col-nullable")
                    if mode == "create":
                        yield Checkbox("PK", value=False, id="td-col-pk")
                with Horizontal(classes="td-action-row"):
                    yield Button("+ Add Col", id="btn-td-add-col")
                    if mode == "alter":
                        yield Button("Rename Col", id="btn-td-rename-col")
                    yield Button(
                        "Drop Col" if mode == "alter" else "Remove Col",
                        id="btn-td-del-col",
                        classes="btn-danger",
                    )
            with TabPane("Indexes", id="td-tab-indexes"):
                yield DataTable(id="td-idx-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="td-form-row"):
                    yield Input(
                        placeholder="idx_name",
                        id="td-idx-name",
                        classes="td-compact-input td-w-name",
                    )
                    yield Input(
                        placeholder="col1, col2",
                        id="td-idx-cols",
                        classes="td-compact-input td-w-cols",
                    )
                    yield Checkbox("Unique", value=False, id="td-idx-unique")
                with Horizontal(classes="td-action-row"):
                    yield Button("+ Add Index", id="btn-td-add-idx")
                    yield Button(
                        "Drop Index" if mode == "alter" else "Remove Index",
                        id="btn-td-del-idx",
                        classes="btn-danger",
                    )
            with TabPane("Foreign Keys", id="td-tab-fks"):
                yield DataTable(id="td-fk-table", cursor_type="row", zebra_stripes=True)
                if mode == "alter" and dialect == "sqlite":
                    yield Static(
                        "SQLite does not support ALTER TABLE ADD/DROP FOREIGN KEY.",
                        id="td-fk-unsupported",
                        classes="modal-status error",
                    )
                else:
                    with Horizontal(classes="td-form-row"):
                        yield Input(
                            placeholder="column",
                            id="td-fk-col",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Input(
                            placeholder="ref_table",
                            id="td-fk-ref-table",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Input(
                            placeholder="ref_col",
                            id="td-fk-ref-col",
                            classes="td-compact-input td-w-fk",
                        )
                    with Horizontal(classes="td-form-row"):
                        yield Input(
                            placeholder="fk_name (opt)",
                            id="td-fk-name",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Select[str](
                            _fk_action_options("On Delete (default)"),
                            value="",
                            allow_blank=False,
                            id="td-fk-on-delete",
                            classes="td-compact-select",
                        )
                        yield Select[str](
                            _fk_action_options("On Update (default)"),
                            value="",
                            allow_blank=False,
                            id="td-fk-on-update",
                            classes="td-compact-select",
                        )
                    with Horizontal(classes="td-action-row"):
                        yield Button("+ Add FK", id="btn-td-add-fk")
                        yield Button(
                            "Drop FK" if mode == "alter" else "Remove FK",
                            id="btn-td-del-fk",
                            classes="btn-danger",
                        )

        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="td-sql-preview", classes="modal-preview")
        yield Static("", id="td-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-td-cancel")
        if self._state.mode == "alter":
            yield Button("Reset", id="btn-td-reset")
        yield Button(
            "Preview & Execute",
            id="btn-td-ok",
            classes="btn-primary",
            disabled=True,
        )

    def on_mount(self) -> None:
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        cols_tbl.add_columns("St", "Column", "Type", "Null", "Default", "PK")
        idx_tbl = self.query_one("#td-idx-table", DataTable)
        idx_tbl.add_columns("St", "Index", "Unique", "Columns")
        fk_tbl = self.query_one("#td-fk-table", DataTable)
        fk_tbl.add_columns("St", "Column", "References", "On Del", "On Upd", "Name")
        self._refresh_all()
        if self._state.mode == "create":
            self.query_one("#td-table-name", Input).focus()
        else:
            self.query_one("#td-col-name", Input).focus()

    def _set_status(self, message: str, kind: str = "") -> None:
        self.set_status("#td-status", message, kind)

    def _refresh_all(self) -> None:
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        idx_tbl = self.query_one("#td-idx-table", DataTable)
        fk_tbl = self.query_one("#td-fk-table", DataTable)
        cols_tbl.clear(columns=False)
        idx_tbl.clear(columns=False)
        fk_tbl.clear(columns=False)
        self._col_row_meta = []
        self._idx_row_meta = []
        self._fk_row_meta = []

        if self._state.mode == "create":
            for i, col in enumerate(self._state.create_cols):
                cols_tbl.add_row(
                    Text("NEW"),
                    Text(col.name),
                    Text(col.data_type),
                    Text("YES" if col.nullable else "NO"),
                    Text(col.default),
                    Text("PK" if col.is_primary_key else ""),
                )
                self._col_row_meta.append(("NEW", col.name, i))
            for i, ix in enumerate(self._state.create_idxs):
                idx_tbl.add_row(
                    Text("NEW"),
                    Text(ix.name),
                    Text("YES" if ix.unique else "NO"),
                    Text(", ".join(ix.columns)),
                )
                self._idx_row_meta.append(("NEW", ix.name, i))
            for i, fk in enumerate(self._state.create_fks):
                ref = f"{fk.ref_table}.{fk.ref_column}"
                if fk.ref_schema and fk.ref_schema != self._state.schema:
                    ref = f"{fk.ref_schema}.{ref}"
                fk_tbl.add_row(
                    Text("NEW"),
                    Text(fk.column),
                    Text(ref),
                    Text(fk.on_delete),
                    Text(fk.on_update),
                    Text(fk.name),
                )
                self._fk_row_meta.append(("NEW", fk.name, i))
        else:
            proj = self._state.project_alter()
            for st, cdef, oidx in proj.col_rows:
                cols_tbl.add_row(
                    Text(st),
                    Text(cdef.name),
                    Text(cdef.data_type),
                    Text("YES" if cdef.nullable else "NO"),
                    Text(cdef.default),
                    Text("PK" if cdef.is_primary_key else ""),
                )
                self._col_row_meta.append((st, cdef.name, oidx))
            for st, idef, oidx in proj.idx_rows:
                idx_tbl.add_row(
                    Text(st),
                    Text(idef.name),
                    Text("YES" if idef.unique else "NO"),
                    Text(", ".join(idef.columns)),
                )
                self._idx_row_meta.append((st, idef.name, oidx))
            for st, fdef, oidx in proj.fk_rows:
                ref = f"{fdef.ref_table}.{fdef.ref_column}"
                if fdef.ref_schema and fdef.ref_schema != self._state.schema:
                    ref = f"{fdef.ref_schema}.{ref}"
                fk_tbl.add_row(
                    Text(st),
                    Text(fdef.column),
                    Text(ref),
                    Text(fdef.on_delete),
                    Text(fdef.on_update),
                    Text(fdef.name),
                )
                self._fk_row_meta.append((st, fdef.name, oidx))

        preview_box = self.query_one("#td-sql-preview", Static)
        ok_btn = self.query_one("#btn-td-ok", Button)
        table_name_input = (
            self.query_one("#td-table-name", Input).value if self._state.mode == "create" else ""
        )
        try:
            pending, text = self._state.build_result(table_name_input)
        except ValueError as exc:
            self._pending_result = None
            preview_box.update(Text(f"-- Error: {exc}"))
            ok_btn.disabled = True
            return
        self._pending_result = pending
        preview_box.update(Text(text))
        ok_btn.disabled = pending is None

    def _add_column(self) -> None:
        name = self.query_one("#td-col-name", Input).value
        dtype = self.query_one("#td-col-type", Input).value
        default = self.query_one("#td-col-default", Input).value
        nullable = self.query_one("#td-col-nullable", Checkbox).value
        is_pk = (
            self.query_one("#td-col-pk", Checkbox).value
            if self._state.mode == "create"
            else False
        )
        try:
            msg = self._state.add_column(
                name, dtype, nullable=nullable, default=default, is_primary_key=is_pk
            )
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.query_one("#td-col-name", Input).value = ""
        self.query_one("#td-col-type", Input).value = ""
        self.query_one("#td-col-default", Input).value = ""
        if self._state.mode == "create":
            self.query_one("#td-col-pk", Checkbox).value = False
        self._set_status(msg, "ok")
        self._refresh_all()

    def _rename_column(self) -> None:
        row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to rename.", "error")
            return
        status, old_name, _ = self._col_row_meta[row_idx]
        new_name = self.query_one("#td-col-name", Input).value
        try:
            msg = self._state.rename_column(status, old_name, new_name)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.query_one("#td-col-name", Input).value = ""
        self._set_status(msg, "ok")
        self._refresh_all()

    def _delete_column(self) -> None:
        row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to remove/drop.", "error")
            return
        status, name, op_idx = self._col_row_meta[row_idx]
        try:
            msg = self._state.delete_column(status, name, op_idx)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self._set_status(msg, "ok")
        self._refresh_all()

    def _add_index(self) -> None:
        idx_name = self.query_one("#td-idx-name", Input).value
        raw_cols = self.query_one("#td-idx-cols", Input).value
        unique = self.query_one("#td-idx-unique", Checkbox).value
        try:
            msg = self._state.add_index(idx_name, raw_cols, unique=unique)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.query_one("#td-idx-name", Input).value = ""
        self.query_one("#td-idx-cols", Input).value = ""
        self.query_one("#td-idx-unique", Checkbox).value = False
        self._set_status(msg, "ok")
        self._refresh_all()

    def _delete_index(self) -> None:
        row_idx = self.query_one("#td-idx-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._idx_row_meta)):
            self._set_status("Select an index row to remove/drop.", "error")
            return
        status, idx_name, op_idx = self._idx_row_meta[row_idx]
        try:
            msg = self._state.delete_index(status, idx_name, op_idx)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self._set_status(msg, "ok")
        self._refresh_all()

    def _add_fk(self) -> None:
        col = self.query_one("#td-fk-col", Input).value
        ref_table = self.query_one("#td-fk-ref-table", Input).value
        ref_col = self.query_one("#td-fk-ref-col", Input).value
        fk_name = self.query_one("#td-fk-name", Input).value
        on_delete = str(self.query_one("#td-fk-on-delete", Select).value)
        on_update = str(self.query_one("#td-fk-on-update", Select).value)
        try:
            msg = self._state.add_fk(
                col,
                ref_table,
                ref_col,
                name=fk_name,
                on_delete=on_delete,
                on_update=on_update,
            )
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.query_one("#td-fk-col", Input).value = ""
        self.query_one("#td-fk-ref-table", Input).value = ""
        self.query_one("#td-fk-ref-col", Input).value = ""
        self.query_one("#td-fk-name", Input).value = ""
        self.query_one("#td-fk-on-delete", Select).value = ""
        self.query_one("#td-fk-on-update", Select).value = ""
        self._set_status(msg, "ok")
        self._refresh_all()

    def _delete_fk(self) -> None:
        row_idx = self.query_one("#td-fk-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._fk_row_meta)):
            self._set_status("Select a foreign key row to remove/drop.", "error")
            return
        status, cname, op_idx = self._fk_row_meta[row_idx]
        try:
            msg = self._state.delete_fk(status, cname, op_idx)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self._set_status(msg, "ok")
        self._refresh_all()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._state.mode == "create" and event.checkbox.id == "td-col-pk" and event.value:
            self.query_one("#td-col-nullable", Checkbox).value = False

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "td-table-name":
            self._refresh_all()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-td-cancel":
            self.dismiss(None)
        elif btn_id == "btn-td-reset":
            self._state.alter_ops.clear()
            self._set_status("Cleared pending changes.")
            self._refresh_all()
        elif btn_id == "btn-td-add-col":
            self._add_column()
        elif btn_id == "btn-td-rename-col":
            self._rename_column()
        elif btn_id == "btn-td-del-col":
            self._delete_column()
        elif btn_id == "btn-td-add-idx":
            self._add_index()
        elif btn_id == "btn-td-del-idx":
            self._delete_index()
        elif btn_id == "btn-td-add-fk":
            self._add_fk()
        elif btn_id == "btn-td-del-fk":
            self._delete_fk()
        elif btn_id == "btn-td-ok":
            if self._pending_result is None:
                self._set_status("No valid DDL changes to execute.", "error")
                return
            self.dismiss(self._pending_result)
