# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sidebar object action menu and DDL workflows operating on CarinaApp."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal

from carinasql.config import ConnectionProfile
from carinasql.db import DatabaseDriver, DatabaseError, ImportResult
from carinasql.sql_ddl import (
    build_create_database_statement,
    build_drop_database_statement,
    build_drop_object_statement,
    build_insert_template,
    build_rename_table_statement,
    build_select_template,
    build_truncate_table_statement,
)
from carinasql.sql_utils import qualify_table, quote_ident
from carinasql.ui.connection_manager import close_unique_drivers
from carinasql.ui.modals import (
    ActionOption,
    ConfirmSqlModal,
    CsvImportModal,
    ObjectActionsModal,
    SqlNameModal,
    TableDesignerModal,
    TableDesignResult,
)
from carinasql.ui.sidebar import NodeKey, SidebarTarget

if TYPE_CHECKING:
    from carinasql.ui.app import CarinaApp, DbKey

_MUTATING_ACTIONS = frozenset(
    {
        "rename_table",
        "truncate_table",
        "drop_object",
        "create_database",
        "drop_database",
        "import_csv",
        "run_sql_script",
        "create_table",
        "alter_table",
    }
)


def _filter_readonly(actions: list[ActionOption], profile: ConnectionProfile) -> list[ActionOption]:
    if not profile.read_only:
        return actions
    return [a for a in actions if a.action_id not in _MUTATING_ACTIONS]


def _build_sidebar_actions(
    target: SidebarTarget,
    profile: ConnectionProfile,
) -> tuple[str, str, list[ActionOption]]:
    dialect = profile.dialect
    if target.kind == "ext_object" and target.ext_object is not None:
        ext = target.ext_object
        type_label = ext.object_type.replace("_", " ")
        title = f"Actions: {ext.name}"
        scope = (
            f"{target.database}/{ext.schema}.{ext.name}"
            if target.database
            else f"{ext.schema}.{ext.name}"
        )
        detail = type_label
        if ext.object_type == "trigger" and ext.table_name:
            detail += f" on {ext.table_name}"
        elif ext.object_type in ("function", "procedure") and ext.signature:
            detail += f" ({ext.signature})"
        actions = [
            ActionOption("view_ext_ddl", "View DDL"),
            ActionOption("open_ext_ddl_query", "Open DDL in SQL Tab"),
            ActionOption("copy_name", "Copy Qualified Name"),
        ]
        if ext.object_type == "materialized_view":
            actions.append(ActionOption("gen_select_mview", "Generate SELECT"))
        return (title, f"{profile.name} | {scope} ({detail})", actions)
    if target.kind == "object":
        title = f"Actions: {target.name}"
        scope = (
            f"{target.database}/{target.schema}.{target.name}"
            if target.database
            else f"{target.schema}.{target.name}"
        )
        subtitle = f"{profile.name} | {scope} ({target.object_type})"
        if target.object_type == "table":
            return (
                title,
                subtitle,
                [
                    ActionOption("open_data", "Open Data"),
                    ActionOption("view_ddl", "View DDL"),
                    ActionOption("copy_name", "Copy Qualified Name"),
                    ActionOption("gen_select", "Generate SELECT"),
                    ActionOption("gen_insert", "Generate INSERT"),
                    ActionOption("import_csv", "Import CSV..."),
                    ActionOption("alter_table", "Alter Table..."),
                    ActionOption("rename_table", "Rename Table..."),
                    ActionOption("truncate_table", "Truncate Table..."),
                    ActionOption("drop_object", "Drop Table..."),
                ],
            )
        return (
            title,
            subtitle,
            [
                ActionOption("open_data", "Open Data"),
                ActionOption("view_ddl", "View DDL"),
                ActionOption("copy_name", "Copy Qualified Name"),
                ActionOption("gen_select", "Generate SELECT"),
                ActionOption("drop_object", "Drop View..."),
            ],
        )
    if target.kind == "database":
        title = f"Actions: {target.name}"
        subtitle = f"{profile.name} | database ({'open' if target.connected else 'closed'})"
        actions: list[ActionOption] = []
        if not target.connected:
            actions.append(ActionOption("open_database", "Open Database"))
        else:
            actions.append(ActionOption("new_query", "New SQL Tab"))
            actions.append(ActionOption("run_sql_script", "Run SQL Script..."))
            actions.append(ActionOption("disconnect_database", "Disconnect Database"))
        actions.extend(
            [
                ActionOption("copy_name", "Copy Qualified Name"),
                ActionOption("create_database", "Create Database..."),
                ActionOption("drop_database", "Drop Database..."),
            ]
        )
        return (title, subtitle, actions)
    if target.kind == "schema":
        title = f"Actions: {target.schema}"
        if dialect == "mysql":
            return (
                title,
                f"{profile.name} | database",
                [
                    ActionOption("new_query", "New SQL Tab"),
                    ActionOption("run_sql_script", "Run SQL Script..."),
                    ActionOption("create_table", "Create Table..."),
                    ActionOption("copy_name", "Copy Qualified Name"),
                    ActionOption("create_database", "Create Database..."),
                    ActionOption("drop_database", "Drop Database..."),
                ],
            )
        scope = f"{target.database}.{target.schema}" if target.database else target.schema
        return (
            title,
            f"{profile.name} | schema {scope}",
            [
                ActionOption("new_query", "New SQL Tab"),
                ActionOption("run_sql_script", "Run SQL Script..."),
                ActionOption("create_table", "Create Table..."),
                ActionOption("copy_name", "Copy Qualified Name"),
            ],
        )
    title = f"Actions: {profile.name}"
    subtitle = f"{dialect} ({'connected' if target.connected else 'offline'})"
    if target.connected:
        actions = [
            ActionOption("new_query", "New SQL Tab"),
            ActionOption("run_sql_script", "Run SQL Script..."),
        ]
        if dialect in ("postgresql", "mysql"):
            actions.append(ActionOption("active_sessions", "Active Sessions..."))
            actions.append(ActionOption("create_database", "Create Database..."))
        actions.extend(
            [
                ActionOption("refresh_tree", "Refresh"),
                ActionOption("edit_connection", "Edit Connection..."),
                ActionOption("disconnect_connection", "Disconnect"),
                ActionOption("delete_connection", "Delete Connection..."),
            ]
        )
        return (title, subtitle, actions)
    return (
        title,
        subtitle,
        [
            ActionOption("connect_connection", "Connect"),
            ActionOption("edit_connection", "Edit Connection..."),
            ActionOption("delete_connection", "Delete Connection..."),
        ],
    )


def open_sidebar_actions(app: CarinaApp, target: SidebarTarget) -> None:
    """Open the filterable action dialog for a sidebar tree target."""
    profile = app.profiles.get(target.connection_id)
    if profile is None:
        return
    title, subtitle, actions = _build_sidebar_actions(target, profile)
    actions = _filter_readonly(actions, profile)
    if not actions:
        return

    def _on_action(action_id: str | None) -> None:
        if action_id:
            _dispatch_sidebar_action(app, target, action_id)

    app.push_screen(ObjectActionsModal(title, actions, subtitle=subtitle), _on_action)


def _dispatch_sidebar_action(app: CarinaApp, target: SidebarTarget, action_id: str) -> None:
    profile = app.profiles.get(target.connection_id)
    if action_id in _MUTATING_ACTIONS and profile is not None and profile.read_only:
        app.notify(f"Connection '{profile.name}' is read-only.", severity="warning")
        return
    if action_id == "open_data":
        app.run_worker(
            app.open_table_tab(
                target.connection_id,
                target.schema,
                target.name,
                target.object_type,
                database=target.database,
                subtab_index=0,
            ),
            exclusive=False,
        )
    elif action_id == "view_ddl":
        app.run_worker(
            app.open_table_tab(
                target.connection_id,
                target.schema,
                target.name,
                target.object_type,
                database=target.database,
                subtab_index=4,
            ),
            exclusive=False,
        )
    elif action_id == "view_ext_ddl" and target.ext_object is not None:
        app.run_worker(
            app.open_object_ddl(
                target.connection_id,
                target.ext_object,
                database=target.database,
            ),
            exclusive=False,
        )
    elif action_id == "open_ext_ddl_query" and target.ext_object is not None:
        app.run_worker(
            app.open_object_ddl_in_query(
                target.connection_id,
                target.ext_object,
                database=target.database,
            ),
            exclusive=False,
        )
    elif action_id == "gen_select_mview" and target.ext_object is not None:
        profile = app.profiles.get(target.connection_id)
        if profile is None:
            return
        ext = target.ext_object
        sql = build_select_template(profile.dialect, ext.schema, ext.name, [])
        app.run_worker(
            app.open_query_tab(
                target.connection_id,
                initial_sql=sql,
                database=target.database,
            ),
            exclusive=False,
        )
    elif action_id == "active_sessions":
        app.open_sessions_modal(target.connection_id)
    elif action_id == "copy_name":
        profile = app.profiles.get(target.connection_id)
        if profile is None:
            return
        if target.kind == "object":
            qualified = qualify_table(target.schema, target.name, profile.dialect)
        elif target.kind == "ext_object" and target.ext_object is not None:
            qualified = qualify_table(
                target.ext_object.schema, target.ext_object.name, profile.dialect
            )
        elif target.kind == "database":
            qualified = quote_ident(target.name, profile.dialect)
        elif target.kind == "schema":
            qualified = quote_ident(target.schema, profile.dialect)
        else:
            return
        app.copy_to_clipboard(qualified)
        app.notify(f"Copied: {qualified}")
    elif action_id == "gen_select":
        app.run_worker(_generate_object_sql(app, target, mode="select"), exclusive=False)
    elif action_id == "gen_insert":
        app.run_worker(_generate_object_sql(app, target, mode="insert"), exclusive=False)
    elif action_id == "import_csv":
        app.run_worker(_open_csv_import(app, target), exclusive=False)
    elif action_id == "run_sql_script":
        app.run_worker(_open_run_sql_script(app, target), exclusive=False)
    elif action_id == "create_table":
        app.run_worker(_open_create_table(app, target), exclusive=False)
    elif action_id == "alter_table":
        app.run_worker(_open_alter_table(app, target), exclusive=False)
    elif action_id == "rename_table":
        _prompt_rename_table(app, target)
    elif action_id == "truncate_table":
        _prompt_truncate_table(app, target)
    elif action_id == "drop_object":
        _prompt_drop_object(app, target)
    elif action_id == "create_database":
        _prompt_create_database(app, target)
    elif action_id == "drop_database":
        _prompt_drop_database(app, target)
    elif action_id == "open_database":
        app.run_worker(
            app.ensure_database_driver(target.connection_id, target.name),
            exclusive=False,
        )
    elif action_id == "disconnect_database":
        app.request_disconnect_database(target.connection_id, target.name)
    elif action_id == "new_query":
        app.run_worker(
            app.open_query_tab(target.connection_id, database=target.database),
            exclusive=False,
        )
    elif action_id == "refresh_tree":
        app.run_worker(app.refresh_sidebar(), exclusive=False)
    elif action_id == "connect_connection":
        app.run_worker(app.connect_saved_profile(target.connection_id), exclusive=False)
    elif action_id == "edit_connection":
        app.action_edit_connection(target.connection_id)
    elif action_id == "disconnect_connection":
        app.request_disconnect_connection(target.connection_id)
    elif action_id == "delete_connection":
        app.request_delete_connection(target.connection_id)


def _require_driver(app: CarinaApp, target: SidebarTarget) -> DatabaseDriver | None:
    driver = app._get_driver(target.connection_id, target.database)
    if driver is None:
        app.notify("Database connection is not open.", severity="error")
        return None
    return driver


async def _generate_object_sql(
    app: CarinaApp,
    target: SidebarTarget,
    *,
    mode: Literal["select", "insert"],
) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        cols = await asyncio.to_thread(driver.get_columns, target.schema, target.name)
    except DatabaseError as exc:
        app.notify(f"Could not inspect '{target.name}': {exc}", severity="error")
        return
    if mode == "select":
        sql = build_select_template(
            driver.dialect, target.schema, target.name, [c.name for c in cols]
        )
    else:
        sql = build_insert_template(
            driver.dialect,
            target.schema,
            target.name,
            [(c.name, c.data_type, c.nullable) for c in cols],
        )
    await app.open_query_tab(
        target.connection_id,
        initial_sql=sql,
        database=target.database,
    )


async def _open_csv_import(app: CarinaApp, target: SidebarTarget) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        cols = await asyncio.to_thread(driver.get_columns, target.schema, target.name)
    except DatabaseError as exc:
        app.notify(f"Could not inspect '{target.name}': {exc}", severity="error")
        return

    def _on_done(result: ImportResult | None) -> None:
        if result is None:
            return
        open_pane = app._find_open_table_pane(
            target.connection_id, target.database, target.schema, target.name
        )
        if open_pane is not None:
            app.run_worker(open_pane.load_page(), exclusive=False)
        app.notify(
            f"Imported {result.rows_inserted} row(s) into {target.name} "
            f"in {result.elapsed_ms:.1f} ms."
        )

    def _open_modal() -> None:
        app.push_screen(
            CsvImportModal(
                driver=driver,
                schema=target.schema,
                table=target.name,
                columns=cols,
            ),
            _on_done,
        )

    open_pane = app._find_open_table_pane(
        target.connection_id, target.database, target.schema, target.name
    )
    if open_pane is not None and open_pane.has_staged_changes():
        app._guard_staged_tabs([open_pane], action_label="Import", on_proceed=_open_modal)
        return
    _open_modal()


async def _open_run_sql_script(app: CarinaApp, target: SidebarTarget) -> None:
    from carinasql.ui.tabs.query_tab import QueryTabPane

    pane_id = await app.open_query_tab(target.connection_id, database=target.database)
    if not pane_id:
        return
    try:
        pane = app._workspace_tabs.get_pane(pane_id)
    except Exception:
        return
    if isinstance(pane, QueryTabPane):
        pane.action_run_sql_script()


async def _open_create_table(app: CarinaApp, target: SidebarTarget) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return

    def _on_design(result: TableDesignResult | None) -> None:
        if result is None:
            return

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                app.run_worker(_execute_create_table(app, target, result), exclusive=False)

        app.push_screen(
            ConfirmSqlModal(
                f"Create Table: {result.table_name}",
                result.preview_sql,
                confirm_label="Create",
                confirm_classes="btn-primary",
            ),
            _on_confirm,
        )

    app.push_screen(
        TableDesignerModal(
            mode="create",
            dialect=driver.dialect,
            schema=target.schema,
        ),
        _on_design,
    )


async def _execute_create_table(
    app: CarinaApp,
    target: SidebarTarget,
    result: TableDesignResult,
) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        await asyncio.to_thread(
            driver.execute_script, result.statements, transactional=True
        )
    except DatabaseError as exc:
        app.notify(f"Create table failed: {exc}", severity="error")
        return
    await app.refresh_sidebar(
        focus_key=("object", target.connection_id, target.database, target.schema, result.table_name)
    )
    app.notify(
        f"Created table {qualify_table(target.schema, result.table_name, driver.dialect)}."
    )


async def _open_alter_table(app: CarinaApp, target: SidebarTarget) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        cols, idxs, fks = await asyncio.gather(
            asyncio.to_thread(driver.get_columns, target.schema, target.name),
            asyncio.to_thread(driver.get_indexes, target.schema, target.name),
            asyncio.to_thread(driver.get_foreign_keys, target.schema, target.name),
        )
    except DatabaseError as exc:
        app.notify(f"Could not inspect '{target.name}': {exc}", severity="error")
        return

    def _on_design(result: TableDesignResult | None) -> None:
        if result is None:
            return

        def _on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return
            open_pane = app._find_open_table_pane(
                target.connection_id, target.database, target.schema, target.name
            )
            if open_pane is not None and open_pane.has_staged_changes():
                app._guard_staged_tabs(
                    [open_pane],
                    action_label="Alter",
                    on_proceed=lambda: app.run_worker(
                        _execute_alter_table(app, target, result), exclusive=False
                    ),
                )
                return
            app.run_worker(_execute_alter_table(app, target, result), exclusive=False)

        app.push_screen(
            ConfirmSqlModal(
                f"Alter Table: {target.name}",
                result.preview_sql,
                confirm_label="Execute",
                confirm_classes="btn-danger" if result.dropped_columns else "btn-primary",
            ),
            _on_confirm,
        )

    app.push_screen(
        TableDesignerModal(
            mode="alter",
            dialect=driver.dialect,
            schema=target.schema,
            table=target.name,
            columns=cols,
            indexes=idxs,
            foreign_keys=fks,
        ),
        _on_design,
    )


async def _execute_alter_table(
    app: CarinaApp,
    target: SidebarTarget,
    result: TableDesignResult,
) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        await asyncio.to_thread(
            driver.execute_script, result.statements, transactional=True
        )
    except DatabaseError as exc:
        if driver.dialect == "mysql" and len(result.statements) > 1:
            # MySQL implicitly commits each DDL statement, so earlier ops may have applied.
            open_pane = app._find_open_table_pane(
                target.connection_id, target.database, target.schema, target.name
            )
            if open_pane is not None:
                await open_pane.reload_all()
            await app.refresh_sidebar(
                focus_key=("object", target.connection_id, target.database, target.schema, target.name)
            )
        app.notify(f"Alter table failed: {exc}", severity="error")
        return
    open_pane = app._find_open_table_pane(
        target.connection_id, target.database, target.schema, target.name
    )
    if open_pane is not None:
        if open_pane.sort_col is not None:
            mapped = result.renamed_columns.get(open_pane.sort_col, open_pane.sort_col)
            open_pane.sort_col = None if mapped in result.dropped_columns else mapped
            app.save_workspace()
        await open_pane.reload_all()
    await app.refresh_sidebar(
        focus_key=("object", target.connection_id, target.database, target.schema, target.name)
    )
    app.notify(
        f"Altered table {qualify_table(target.schema, target.name, driver.dialect)}."
    )


def _prompt_rename_table(app: CarinaApp, target: SidebarTarget) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return

    def _on_name(new_name: str | None) -> None:
        if not new_name:
            return
        sql, preview = build_rename_table_statement(
            driver.dialect, target.schema, target.name, new_name
        )

        def _on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return
            open_pane = app._find_open_table_pane(
                target.connection_id, target.database, target.schema, target.name
            )
            if open_pane is not None and open_pane.has_staged_changes():
                app._guard_staged_tabs(
                    [open_pane],
                    action_label="Rename",
                    on_proceed=lambda: app.run_worker(
                        _execute_rename_table(app, target, new_name, sql),
                        exclusive=False,
                    ),
                )
                return
            app.run_worker(
                _execute_rename_table(app, target, new_name, sql),
                exclusive=False,
            )

        app.push_screen(
            ConfirmSqlModal(
                "Rename Table",
                preview,
                confirm_label="Rename",
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    app.push_screen(
        SqlNameModal(
            f"Rename Table: {target.name}",
            label="New table name",
            initial_value=target.name,
            placeholder="new_table_name",
            confirm_label="Next",
            disallow_value=target.name,
            preview_builder=lambda n: build_rename_table_statement(
                driver.dialect, target.schema, target.name, n
            )[1],
        ),
        _on_name,
    )


async def _execute_rename_table(
    app: CarinaApp,
    target: SidebarTarget,
    new_name: str,
    sql: str,
) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        await asyncio.to_thread(driver.execute_ddl, sql)
    except DatabaseError as exc:
        app.notify(f"Rename table failed: {exc}", severity="error")
        return
    await app._close_tabs_matching(
        target.connection_id,
        database=target.database,
        schema=target.schema,
        table_name=target.name,
    )
    await app.refresh_sidebar(
        focus_key=("object", target.connection_id, target.database, target.schema, new_name)
    )
    app.save_workspace()
    app.notify(f"Renamed table {target.name} -> {new_name}.")


def _prompt_truncate_table(app: CarinaApp, target: SidebarTarget) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    sql, preview = build_truncate_table_statement(driver.dialect, target.schema, target.name)

    def _on_confirm(confirmed: bool | None) -> None:
        if not confirmed:
            return
        open_pane = app._find_open_table_pane(
            target.connection_id, target.database, target.schema, target.name
        )
        if open_pane is not None and open_pane.has_staged_changes():
            app._guard_staged_tabs(
                [open_pane],
                action_label="Truncate",
                on_proceed=lambda: app.run_worker(
                    _execute_truncate_table(app, target, sql), exclusive=False
                ),
            )
            return
        app.run_worker(_execute_truncate_table(app, target, sql), exclusive=False)

    app.push_screen(
        ConfirmSqlModal(
            f"Truncate Table: {target.name}",
            preview,
            confirm_label="Truncate",
            confirm_classes="btn-danger",
        ),
        _on_confirm,
    )


async def _execute_truncate_table(
    app: CarinaApp,
    target: SidebarTarget,
    sql: str,
) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        await asyncio.to_thread(driver.execute_ddl, sql)
    except DatabaseError as exc:
        app.notify(f"Truncate table failed: {exc}", severity="error")
        return
    open_pane = app._find_open_table_pane(
        target.connection_id, target.database, target.schema, target.name
    )
    if open_pane is not None:
        await open_pane.reload_all()
    await app.refresh_sidebar(
        focus_key=("object", target.connection_id, target.database, target.schema, target.name)
    )
    app.notify(
        f"Truncated table {qualify_table(target.schema, target.name, driver.dialect)}."
    )


def _prompt_drop_object(app: CarinaApp, target: SidebarTarget) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    sql, preview = build_drop_object_statement(
        driver.dialect, target.schema, target.name, target.object_type
    )
    kind_title = "View" if target.object_type == "view" else "Table"

    def _on_confirm(confirmed: bool | None) -> None:
        if not confirmed:
            return
        open_pane = app._find_open_table_pane(
            target.connection_id, target.database, target.schema, target.name
        )
        if open_pane is not None and open_pane.has_staged_changes():
            app._guard_staged_tabs(
                [open_pane],
                action_label="Drop",
                on_proceed=lambda: app.run_worker(
                    _execute_drop_object(app, target, sql), exclusive=False
                ),
            )
            return
        app.run_worker(_execute_drop_object(app, target, sql), exclusive=False)

    app.push_screen(
        ConfirmSqlModal(
            f"Drop {kind_title}: {target.name}",
            preview,
            confirm_label="Drop",
            confirm_classes="btn-danger",
        ),
        _on_confirm,
    )


async def _execute_drop_object(
    app: CarinaApp,
    target: SidebarTarget,
    sql: str,
) -> None:
    driver = _require_driver(app, target)
    if driver is None:
        return
    try:
        await asyncio.to_thread(driver.execute_ddl, sql)
    except DatabaseError as exc:
        app.notify(f"Drop {target.object_type} failed: {exc}", severity="error")
        return
    await app._close_tabs_matching(
        target.connection_id,
        database=target.database,
        schema=target.schema,
        table_name=target.name,
    )
    await app.refresh_sidebar(
        focus_key=("schema", target.connection_id, target.database, target.schema, "")
    )
    app.save_workspace()
    app.notify(
        f"Dropped {target.object_type} "
        f"{qualify_table(target.schema, target.name, driver.dialect)}."
    )


def _prompt_create_database(app: CarinaApp, target: SidebarTarget) -> None:
    primary = app.drivers.get(target.connection_id)
    if primary is None or primary.dialect not in ("postgresql", "mysql"):
        return

    def _on_name(db_name: str | None) -> None:
        if db_name:
            app.run_worker(
                _execute_create_database(app, target.connection_id, db_name),
                exclusive=False,
            )

    app.push_screen(
        SqlNameModal(
            "Create Database",
            label="Database name",
            placeholder="new_database",
            confirm_label="Create",
            preview_builder=lambda n: build_create_database_statement(primary.dialect, n)[1],
        ),
        _on_name,
    )


async def _execute_create_database(
    app: CarinaApp,
    connection_id: str,
    db_name: str,
) -> None:
    primary = app.drivers.get(connection_id)
    if primary is None or primary.dialect not in ("postgresql", "mysql"):
        return
    sql, _ = build_create_database_statement(primary.dialect, db_name)
    try:
        await asyncio.to_thread(primary.execute_ddl, sql, autocommit=True)
    except DatabaseError as exc:
        app.notify(f"Create database failed: {exc}", severity="error")
        return
    focus_key: NodeKey = (
        ("database", connection_id, db_name, "", db_name)
        if primary.supports_multi_database
        else ("schema", connection_id, "", db_name, "")
    )
    await app.refresh_sidebar(focus_key=focus_key)
    app.notify(f"Created database {db_name}.")


def _prompt_drop_database(app: CarinaApp, target: SidebarTarget) -> None:
    db_name = target.name if target.kind == "database" else target.schema
    primary = app.drivers.get(target.connection_id)
    if primary is None or primary.dialect not in ("postgresql", "mysql") or not db_name:
        return
    sql, preview = build_drop_database_statement(primary.dialect, db_name)

    def _confirm_drop() -> None:
        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                app.run_worker(
                    _execute_drop_database(app, target.connection_id, db_name, sql),
                    exclusive=False,
                )

        app.push_screen(
            ConfirmSqlModal(
                f"Drop Database: {db_name}",
                preview,
                confirm_label="Drop",
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    pending = app._pending_txn_tabs(
        target.connection_id,
        database=db_name if primary.supports_multi_database else None,
    )
    if pending:
        app._guard_pending_transactions(pending, action_label="Drop", on_proceed=_confirm_drop)
        return
    _confirm_drop()


async def _execute_drop_database(
    app: CarinaApp,
    connection_id: str,
    db_name: str,
    sql: str,
) -> None:
    primary = app.drivers.get(connection_id)
    if primary is None or primary.dialect not in ("postgresql", "mysql"):
        return
    if primary.supports_multi_database:
        key: DbKey = (connection_id, db_name)
        if key in app.db_drivers:
            siblings = [
                drv
                for k, drv in app.db_drivers.items()
                if k[0] == connection_id and k[1] != db_name
            ]
            if siblings:
                exec_driver = siblings[0]
            else:
                all_dbs = app.server_databases.get(connection_id, [])
                candidates = [d for d in all_dbs if d != db_name]
                if not candidates:
                    app.notify(
                        "Cannot drop the only database on this server.",
                        severity="error",
                    )
                    return
                fallback_db = "postgres" if "postgres" in candidates else candidates[0]
                try:
                    fallback_drv = await asyncio.to_thread(primary.open_database, fallback_db)
                except DatabaseError as exc:
                    app.notify(
                        f"Could not switch to '{fallback_db}' before drop: {exc}",
                        severity="error",
                    )
                    return
                app.db_drivers[(connection_id, fallback_db)] = fallback_drv
                exec_driver = fallback_drv
            app._cancel_running_tabs(connection_id, database=db_name)
            await app._close_tabs_matching(connection_id, database=db_name)
            old_sessions = app._detach_tab_sessions(connection_id, database=db_name)
            if old_sessions:
                await asyncio.to_thread(close_unique_drivers, old_sessions)
            old_drv = app.conn_mgr.adopt_and_remove_database(connection_id, db_name)
            if old_drv is not None:
                await asyncio.to_thread(close_unique_drivers, [old_drv])
        else:
            exec_driver = primary
        try:
            await asyncio.to_thread(exec_driver.execute_ddl, sql, autocommit=True)
        except DatabaseError as exc:
            app.notify(f"Drop database failed: {exc}", severity="error")
            await app.refresh_sidebar()
            app.save_workspace()
            return
        await app.refresh_sidebar(focus_key=("connection", connection_id, "", "", ""))
        app.save_workspace()
        app.notify(f"Dropped database {db_name}.")
        return

    try:
        await asyncio.to_thread(primary.execute_ddl, sql, autocommit=True)
    except DatabaseError as exc:
        app.notify(f"Drop database failed: {exc}", severity="error")
        return
    await app._close_tabs_matching(connection_id, schema=db_name)
    await app.refresh_sidebar(focus_key=("connection", connection_id, "", "", ""))
    app.save_workspace()
    app.notify(f"Dropped database {db_name}.")
