"""Textual Pilot tests for export, CSV import, read-only mode, and environment badges."""

from __future__ import annotations

import json
from pathlib import Path

from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TextArea,
    Tree,
)
from tui_helpers import FakeSecretStore, find_tree_node, make_demo_app, open_table_and_wait

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db.demo import ensure_demo_db
from carinasql.state import WorkspaceStore
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    ConnectionModal,
    CsvImportModal,
    EditCellModal,
    ExportModal,
    InsertRowModal,
    ObjectActionsModal,
)
from carinasql.ui.sidebar import SidebarTarget
from carinasql.ui.sidebar_actions import _build_sidebar_actions, _filter_readonly
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


async def test_export_modal_full_table_and_query_active_set(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "orders", "table", page_size=5)
        await pilot.pause(0.3)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        tbl_pane = workspace.query_one(TableTabPane)
        await tbl_pane.apply_filter("status = 'paid'")
        await pilot.pause(0.2)
        assert len(tbl_pane.raw_rows) == 5
        assert tbl_pane.total_rows > 5

        # Export ALL matching rows as SQL INSERT (syncs extension & shows target table input)
        sql_path = tmp_path / "orders_paid.csv"
        tbl_pane.open_export()
        await pilot.pause(0.2)
        assert isinstance(app.screen, ExportModal)
        assert app.screen.query_one("#export-scope", Select).value == "all"
        assert app.screen.query_one("#export-table-field").has_class("hidden")

        app.screen.query_one("#export-path-input", Input).value = str(sql_path)
        app.screen.query_one("#export-format", Select).value = "sql"
        await pilot.pause(0.1)
        assert not app.screen.query_one("#export-table-field").has_class("hidden")
        expected_sql_path = sql_path.with_suffix(".sql")
        assert app.screen.query_one("#export-path-input", Input).value == str(expected_sql_path)
        app.screen.query_one("#export-table-input", Input).value = "orders_backup"
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.3)

        sql_lines = [
            line
            for line in expected_sql_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(sql_lines) == tbl_pane.total_rows
        assert sql_lines[0].startswith('INSERT INTO "main"."orders_backup"')

        # Export active result set (Result 2) from QueryTabPane as JSON
        q_pane = workspace.query_one(QueryTabPane)
        workspace.active = q_pane.pane_id
        await pilot.pause(0.1)
        q_pane.query_one(".query-editor", TextArea).load_text(
            "SELECT id FROM customers LIMIT 2; SELECT id, country FROM customers ORDER BY id LIMIT 4;"
        )
        await q_pane.execute_current_query()
        await pilot.pause(0.2)
        q_pane.select_result_set(1)
        await pilot.pause(0.1)

        json_path = tmp_path / "res2.csv"
        q_pane.open_export()
        await pilot.pause(0.2)
        assert isinstance(app.screen, ExportModal)
        app.screen.query_one("#export-path-input", Input).value = str(json_path)
        app.screen.query_one("#export-format", Select).value = "json"
        await pilot.pause(0.1)
        expected_json_path = json_path.with_suffix(".json")
        assert app.screen.query_one("#export-path-input", Input).value == str(expected_json_path)
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.3)

        parsed = json.loads(expected_json_path.read_text(encoding="utf-8"))
        assert len(parsed) == 4
        assert set(parsed[0].keys()) == {"id", "country"}


async def test_read_only_mode_env_tags_and_query_row_limit_export(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "issue9.db")
    cfg_path = tmp_path / "connections.json"
    store = ConnectionStore(cfg_path, secrets=FakeSecretStore())
    ws = WorkspaceStore(tmp_path / "workspace.json")

    app = CarinaApp(store=store, workspace_store=ws)
    notices: list[str] = []
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        app.notify = lambda msg, **_: notices.append(str(msg))  # type: ignore[method-assign]

        # 1. Create a production + read-only SQLite connection through ConnectionModal
        await pilot.press("ctrl+n")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)
        app.screen.query_one("#conn-name", Input).value = "prod-db"
        app.screen.query_one("#conn-file", Input).value = str(db_path)
        app.screen.query_one("#conn-environment", Select).value = "production"
        app.screen.query_one("#conn-read-only", Checkbox).value = True
        await pilot.click("#btn-conn-save")
        await pilot.pause(0.4)

        saved = store.load()
        assert len(saved) == 1
        assert saved[0].read_only is True
        assert saved[0].environment == "production"
        conn_id = saved[0].id

        # 2. Sidebar connection label shows [PROD] and [RO]
        tree = app.query_one("#schema-tree", Tree)
        conn_node = find_tree_node(tree, kind="connection")
        assert conn_node is not None
        assert conn_node.data.connection_id == conn_id
        conn_text = str(conn_node.label)
        assert "[PROD]" in conn_text
        assert "[RO]" in conn_text

        # 3. Table tab disables mutating buttons, displays badge, and blocks edits/inserts
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.3)
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        t_pane = workspace.query_one(TableTabPane)
        badge = t_pane.query_one(".conn-env-badge", Static)
        assert not badge.has_class("hidden")
        assert "[PROD]" in str(badge.render())
        assert "[RO]" in str(badge.render())
        for selector in (".btn-insert", ".btn-duplicate", ".btn-edit", ".btn-delete"):
            assert t_pane.query_one(selector, Button).disabled is True
        t_pane.open_edit_selected_cell()
        t_pane.open_insert_row()
        t_pane.open_duplicate_selected_row()
        assert not isinstance(app.screen, (EditCellModal, InsertRowModal))
        assert any("read-only" in n.lower() for n in notices)

        # 4. Sidebar object action menu hides mutating DDL actions when read-only
        tbl_node = find_tree_node(tree, kind="object", name="customers")
        assert tbl_node is not None
        tree.focus()
        tree.move_cursor(tbl_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        opt_list = app.screen.query_one("#actions-list", OptionList)
        labels = [str(opt_list.get_option_at_index(i).prompt) for i in range(opt_list.option_count)]
        assert "Open Data" in labels
        assert "Rename Table..." not in labels
        assert "Truncate Table..." not in labels
        assert "Drop Table..." not in labels
        await pilot.press("escape")
        await pilot.pause(0.1)

        # 5. Query tab shows env/ro tag, cycles row limit with Alt+L, truncates, and streams export
        await app.open_query_tab(conn_id, database="")
        await pilot.pause(0.25)
        q_pane = workspace.query_one(QueryTabPane)
        conn_label = str(q_pane.query_one(".query-conn-label", Static).render())
        assert "[PROD]" in conn_label
        assert "[RO]" in conn_label
        assert q_pane.query_one(".query-toolbar").has_class("env-prod")
        assert str(q_pane.query_one(".btn-row-limit", Button).label) == "Lim:1k"

        await pilot.press("alt+l")
        await pilot.pause(0.05)
        assert str(q_pane.query_one(".btn-row-limit", Button).label) == "Lim:5k"
        await pilot.press("alt+l")
        await pilot.press("alt+l")
        await pilot.pause(0.05)
        assert str(q_pane.query_one(".btn-row-limit", Button).label) == "Lim:All"

        # Use a small row limit directly to verify truncation UI and full streaming export
        q_pane._row_limit = 5
        q_pane.query_one(".btn-row-limit", Button).label = "Lim:5"
        editor = q_pane.query_one(".query-editor", TextArea)
        editor.load_text("SELECT id, name FROM customers ORDER BY id")
        await pilot.press("f5")
        await pilot.pause(0.3)

        assert len(q_pane.raw_rows) == 5
        status_text = str(q_pane.query_one(".query-status", Static).render())
        assert "5+ rows (limit 5)" in status_text

        export_path = tmp_path / "full_query.csv"
        q_pane.open_export()
        await pilot.pause(0.15)
        assert isinstance(app.screen, ExportModal)
        scope_select = app.screen.query_one("#export-scope", Select)
        assert scope_select.value == "all"
        app.screen.query_one("#export-path-input", Input).value = str(export_path)
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.3)

        lines = export_path.read_text(encoding="utf-8").splitlines()
        # 1 header + all 10 seeded customers (beyond row_limit=5)
        assert len(lines) == 11


async def test_csv_import_modal_from_table_tab_and_sidebar(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    csv_ok = tmp_path / "new_customers.csv"
    csv_ok.write_text(
        "name,email,country,created_at\n"
        "Zoe Import,zoe@example.com,VN,2026-12-01\n"
        "Max Import,max@example.com,US,2026-12-02\n",
        encoding="utf-8",
    )
    csv_bad = tmp_path / "bad_customers.csv"
    csv_bad.write_text(
        "name,email,country,created_at\n"
        "Dup One,dup@example.com,VN,2026-12-01\n"
        "Dup Two,zoe@example.com,US,2026-12-02\n",
        encoding="utf-8",
    )

    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        conn_id = profile.id
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        pane = tabs.get_pane(tabs.active)
        assert isinstance(pane, TableTabPane)
        before_rows = pane.total_rows

        # Open CSV import modal via button
        await pilot.click(".btn-import")
        await pilot.pause(0.15)
        assert isinstance(app.screen, CsvImportModal)
        app.screen.query_one("#csv-path-input", Input).value = str(csv_ok)
        await pilot.click("#btn-csv-load")
        await pilot.pause(0.25)
        assert app.screen.query_one("#csv-preview-table", DataTable).row_count == 2
        assert app.screen.query_one("#btn-csv-ok", Button).disabled is False
        await pilot.click("#btn-csv-ok")
        await pilot.pause(0.3)

        assert not isinstance(app.screen, CsvImportModal)
        assert pane.total_rows == before_rows + 2

        # Constraint failure rolls back and keeps modal open with error
        pane.open_import_csv()
        await pilot.pause(0.15)
        assert isinstance(app.screen, CsvImportModal)
        app.screen.query_one("#csv-path-input", Input).value = str(csv_bad)
        await pilot.click("#btn-csv-load")
        await pilot.pause(0.25)
        await pilot.click("#btn-csv-ok")
        await pilot.pause(0.3)
        assert isinstance(app.screen, CsvImportModal)
        err_text = str(app.screen.query_one("#csv-import-status", Static).render())
        assert "Batch" in err_text or "UNIQUE" in err_text
        assert pane.total_rows == before_rows + 2
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Disabled on views
        view_pane = await open_table_and_wait(
            app, pilot, conn_id, "main", "v_order_summary", "view"
        )
        assert view_pane.query_one(".btn-import", Button).disabled is True

        # Disabled in read-only mode and hidden from sidebar actions
        profile.read_only = True
        ro_pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")
        assert ro_pane.query_one(".btn-import", Button).disabled is True

        tbl_target = SidebarTarget(
            kind="object",
            connection_id=conn_id,
            schema="main",
            name="customers",
            object_type="table",
        )
        _, _, tbl_actions = _build_sidebar_actions(tbl_target, profile)
        filtered = _filter_readonly(tbl_actions, profile)
        assert "import_csv" in {a.action_id for a in tbl_actions}
        assert "import_csv" not in {a.action_id for a in filtered}


async def test_export_modal_sanitizes_path_rejects_dir_overwrite_confirm_and_0600(
    tmp_path: Path,
) -> None:
    import stat

    from carinasql.ui.modals import ConfirmSqlModal

    app, _ = make_demo_app(tmp_path)
    existing = tmp_path / "already.csv"
    existing.write_text("KEEP", encoding="utf-8")
    new_out = tmp_path / "fresh.csv"

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        results: list[object] = []
        app.push_screen(
            ExportModal(
                default_stem="/tmp/evil",
                default_table="customers",
                allow_full_table=False,
                page_row_count=1,
                total_row_count=1,
            ),
            results.append,
        )
        await pilot.pause(0.15)
        assert isinstance(app.screen, ExportModal)
        default_val = app.screen.query_one("#export-path-input", Input).value
        assert "/tmp/evil" not in default_val
        assert default_val.endswith(".csv")

        # Rejects directory path
        app.screen.query_one("#export-path-input", Input).value = str(tmp_path)
        await pilot.pause(0.1)
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ExportModal)
        assert "directory" in str(app.screen.query_one("#export-status", Static).render()).lower()

        # Overwrite confirmation: cancel keeps modal open and file untouched
        app.screen.query_one("#export-path-input", Input).value = str(existing)
        await pilot.pause(0.1)
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-cancel")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ExportModal)
        assert existing.read_text(encoding="utf-8") == "KEEP"

        # Confirm overwrite dismisses ExportModal with ExportConfig
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.15)
        assert len(results) == 1 and results[0] is not None

        # Verify actual helper export writes with mode 0o600
        from carinasql.ui.helpers import export_rows_to_csv

        export_rows_to_csv(new_out, ["id"], [(1,)])
        assert stat.S_IMODE(new_out.stat().st_mode) == 0o600


async def test_csv_import_modal_invalidates_stale_loaded_file(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "csv_stale.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    csv_ok = tmp_path / "valid.csv"
    csv_ok.write_text("name,email,country,created_at\nA,a@x.com,VN,2026-01-01\n", encoding="utf-8")

    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        await app.open_table_tab(profile.id, "main", "customers", "table")
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        pane = tabs.get_pane(tabs.active)
        assert isinstance(pane, TableTabPane)

        pane.open_import_csv()
        await pilot.pause(0.15)
        assert isinstance(app.screen, CsvImportModal)
        app.screen.query_one("#csv-path-input", Input).value = str(csv_ok)
        await pilot.click("#btn-csv-load")
        await pilot.pause(0.25)
        assert app.screen.query_one("#btn-csv-ok", Button).disabled is False
        assert app.screen.query_one("#csv-preview-table", DataTable).row_count == 1

        # Editing path immediately invalidates loaded CSV preview & disables Import button
        app.screen.query_one("#csv-path-input", Input).value = str(tmp_path / "missing.csv")
        await pilot.pause(0.1)
        assert app.screen.query_one("#btn-csv-ok", Button).disabled is True
        assert app.screen.query_one("#csv-preview-table", DataTable).row_count == 0

        # Failed Load keeps Import disabled and preview empty
        await pilot.click("#btn-csv-load")
        await pilot.pause(0.2)
        assert app.screen.query_one("#btn-csv-ok", Button).disabled is True
        assert app.screen.query_one("#csv-preview-table", DataTable).row_count == 0
