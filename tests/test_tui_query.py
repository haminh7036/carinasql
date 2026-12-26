"""Textual Pilot tests for query tab execution, autocomplete, transactions, and scripts."""

from __future__ import annotations

import threading
import time as time_mod
from pathlib import Path

from textual.widgets import Button, DataTable, Input, OptionList, Static, TabbedContent, TextArea
from textual.widgets.text_area import Selection
from tui_helpers import make_demo_app

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db import DatabaseError, QueryCancelledError
from carinasql.db.demo import ensure_demo_db
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import FilePathModal, RunScriptModal, TransactionPromptModal
from carinasql.ui.sidebar import SidebarTarget
from carinasql.ui.sidebar_actions import _build_sidebar_actions, _filter_readonly
from carinasql.ui.tabs.query_tab import QueryTabPane


async def test_sql_autocomplete_popup_and_acceptance(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        q_pane = app.query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        popup = q_pane.query_one(".sql-autocomplete", OptionList)

        # Tab on an empty line indents and keeps focus inside editor
        await pilot.press("tab")
        await pilot.pause(0.1)
        assert app.focused is editor
        assert editor.text.startswith(" ")
        editor.load_text("")

        # Tab after 'SELECT * FROM ' opens popup; Tab/Shift+Tab cycle; Enter accepts
        editor.load_text("SELECT * FROM ")
        editor.move_cursor((0, len("SELECT * FROM ")))
        await pilot.press("tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert app.focused is editor
        assert popup.highlighted == 0

        await pilot.press("tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert app.focused is editor
        assert popup.highlighted == 1

        await pilot.press("shift+tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert popup.highlighted == 0

        await pilot.press("enter")
        await pilot.pause(0.1)
        assert popup.display is False
        assert editor.text == "SELECT * FROM customers"

        # Typing prefix opens popup; Enter accepts selected item
        editor.load_text("")
        await pilot.press(*list("SELECT * FROM cu"))
        await pilot.pause(0.1)
        assert popup.display is True
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert editor.text == "SELECT * FROM customers"
        assert popup.display is False

        # Test alias dot completion with Tab cycling + Enter accept + Escape dismiss
        editor.load_text("SELECT o. FROM orders o")
        editor.move_cursor((0, len("SELECT o.")))
        await pilot.pause(0.1)
        await pilot.press("ctrl+space")
        await pilot.pause(0.1)
        assert popup.display is True
        await pilot.press("tab")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert popup.display is False
        assert editor.text.startswith("SELECT o.id FROM orders o")

        await pilot.press("ctrl+space")
        await pilot.pause(0.1)
        assert popup.display is True
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert popup.display is False


async def test_query_statement_at_cursor_and_sql_file_io(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    script_path = tmp_path / "sample.sql"
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        q_pane = app.query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)

        script = "SELECT COUNT(*) AS cnt FROM customers;\nSELECT COUNT(*) AS cnt FROM orders;"
        editor.load_text(script)
        editor.move_cursor((1, 5))
        await pilot.press("f9")
        await pilot.pause(0.2)
        assert q_pane.raw_rows == [(15,)]

        # Save SQL file via Ctrl+S
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FilePathModal)
        app.screen.query_one("#file-path-input", Input).value = str(script_path)
        await pilot.click("#btn-file-ok")
        await pilot.pause(0.2)
        assert script_path.read_text(encoding="utf-8") == script

        # Clear and reload SQL file via Ctrl+O
        editor.load_text("")
        await pilot.press("ctrl+o")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FilePathModal)
        app.screen.query_one("#file-path-input", Input).value = str(script_path)
        await pilot.click("#btn-file-ok")
        await pilot.pause(0.2)
        assert editor.text == script


async def test_query_tab_multi_result_sets_explain_and_format(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        grid = q_pane.query_one(".query-grid", DataTable)

        sql = (
            "SELECT id, name FROM customers ORDER BY id LIMIT 2;\n"
            "SELECT id, status FROM orders ORDER BY id LIMIT 3;"
        )
        editor.load_text(sql)
        await pilot.press("f5")
        await pilot.pause(0.3)

        buttons = list(q_pane.query(".btn-result-set"))
        assert len(buttons) == 2
        assert str(buttons[0].label) == "Result 1 (2)"
        assert str(buttons[1].label) == "Result 2 (3)"
        assert q_pane.columns == ["id", "name"]
        assert len(q_pane.raw_rows) == 2
        assert buttons[0].has_class("btn-result-active")

        # Click Result 2 button
        await pilot.click(buttons[1])
        await pilot.pause(0.1)
        assert q_pane.columns == ["id", "status"]
        assert len(q_pane.raw_rows) == 3
        assert buttons[1].has_class("btn-result-active")

        # Keyboard [ / ] switches result sets when grid is focused
        grid.focus()
        await pilot.pause(0.05)
        await pilot.press("[")
        await pilot.pause(0.05)
        assert q_pane.columns == ["id", "name"]
        await pilot.press("]")
        await pilot.pause(0.05)
        assert q_pane.columns == ["id", "status"]

        # F8 EXPLAIN runs without adding the EXPLAIN statement to history
        history_before = list(q_pane._history)
        editor.focus()
        editor.move_cursor((0, 0))
        await pilot.press("f8")
        await pilot.pause(0.3)
        status_text = str(q_pane.query_one(".query-status").render())
        assert status_text.startswith("EXPLAIN:")
        assert len(q_pane.raw_rows) >= 1
        assert list(q_pane._history) == history_before

        # Alt+F formats full SQL text
        editor.load_text("select id,name from customers where country='VN' and id>1")
        await pilot.press("alt+f")
        await pilot.pause(0.1)
        assert "SELECT\n" in editor.text
        assert "\nFROM customers\n" in editor.text

        # Alt+F formats only selected range when selection is active
        editor.load_text("-- keep\nselect a,b from t;")
        editor.selection = Selection((1, 0), (1, 17))
        await pilot.press("alt+f")
        await pilot.pause(0.1)
        assert editor.text.startswith("-- keep\nSELECT\n")


async def test_query_tab_cancel_active_query(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        real_exec = q_pane.driver.execute_query
        real_cancel = q_pane.driver.cancel_query
        started = threading.Event()
        cancelled = threading.Event()

        def _slow_exec(sql: str, **kwargs: object):
            if "SLOW_SENTINEL" in sql:
                started.set()
                if cancelled.wait(timeout=5.0):
                    raise QueryCancelledError("Query cancelled.")
            return real_exec(sql, **kwargs)  # type: ignore[arg-type]

        def _fast_cancel() -> bool:
            cancelled.set()
            return True

        q_pane.driver.execute_query = _slow_exec  # type: ignore[method-assign]
        q_pane.driver.cancel_query = _fast_cancel  # type: ignore[method-assign]
        try:
            editor.load_text("SELECT 'SLOW_SENTINEL'")
            await pilot.press("f5")
            assert started.wait(timeout=2.0)
            await pilot.pause(0.1)

            assert q_pane.query_one(".btn-run", Button).has_class("hidden")
            assert not q_pane.query_one(".btn-cancel", Button).has_class("hidden")

            await pilot.press("alt+c")
            await pilot.pause(0.3)

            assert cancelled.is_set()
            assert not q_pane.query_one(".btn-run", Button).has_class("hidden")
            assert q_pane.query_one(".btn-cancel", Button).has_class("hidden")
            assert "cancelled" in str(q_pane.query_one(".query-status").render()).lower()

            # Follow-up query works on the same connection
            editor.load_text("SELECT 99 AS ok")
            await pilot.press("f5")
            await pilot.pause(0.3)
            assert q_pane.raw_rows == [(99,)]
        finally:
            q_pane.driver.execute_query = real_exec  # type: ignore[method-assign]
            q_pane.driver.cancel_query = real_cancel  # type: ignore[method-assign]


async def test_autocomplete_join_on_multiline_cte_and_suppression(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.4)
        conn_id = next(iter(app.drivers.keys()))
        catalog = app.catalogs[(conn_id, "")]
        assert any(
            fk.table == "orders" and fk.ref_table == "customers"
            for fk in catalog.foreign_keys
        )

        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        popup = q_pane.query_one(".sql-autocomplete", OptionList)
        editor.focus()

        # JOIN ... ON auto-suggests FK predicate and Enter inserts it
        join_sql = "SELECT * FROM orders o JOIN customers c ON "
        editor.load_text(join_sql)
        editor.move_cursor((0, len(join_sql) - 1))
        await pilot.press("space")
        await pilot.pause(0.1)
        assert popup.display is True
        assert "c.id = o.customer_id" in str(popup.get_option_at_index(0).prompt)
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert "c.id = o.customer_id" in editor.text

        # Multi-line FROM suggests matching tables
        editor.load_text("SELECT *\nFROM\n  ")
        editor.move_cursor((2, 2))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is True
        labels = [str(popup.get_option_at_index(i).prompt) for i in range(popup.option_count)]
        assert any(lbl.startswith("orders [table]") for lbl in labels)
        assert any(lbl.startswith("order_items [table]") for lbl in labels)

        # Comment and string suppress popup
        editor.load_text("SELECT * FROM orders -- ")
        editor.move_cursor((0, len(editor.text)))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is False

        editor.load_text("SELECT * FROM orders WHERE status = '")
        editor.move_cursor((0, len(editor.text)))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is False

        # CTE name suggested after FROM
        cte_sql = "WITH top_o AS (SELECT id, total FROM orders) SELECT * FROM t"
        editor.load_text(cte_sql)
        editor.move_cursor((0, len(cte_sql)))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is True
        assert "top_o [cte]" in str(popup.get_option_at_index(0).prompt)


async def test_manual_transaction_commit_rollback_guards_and_aborted_ui(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        conn_id = next(iter(app.drivers.keys()))
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        q_pane = workspace.query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)

        # Default mode is Auto:ON and transaction bar is hidden
        assert str(q_pane.query_one(".btn-autocommit", Button).label) == "Auto:ON"
        assert q_pane.query_one(".txn-bar").has_class("hidden")
        assert q_pane.query_one(".txn-badge").has_class("hidden")

        # Toggle to Manual mode (Alt+T) -> opens dedicated session
        await pilot.press("alt+t")
        await pilot.pause(0.2)
        assert q_pane.is_manual_mode() is True
        assert q_pane.driver is not app.drivers[conn_id]
        assert str(q_pane.query_one(".btn-autocommit", Button).label) == "Manual"
        assert not q_pane.query_one(".txn-bar").has_class("hidden")
        assert q_pane.query_one(".btn-txn-commit", Button).disabled is True
        assert q_pane.query_one(".btn-txn-rollback", Button).disabled is True

        # UPDATE in manual mode shows TXN OPEN badge and stays isolated from primary driver
        editor.load_text("UPDATE customers SET name = 'Rollback Me' WHERE id = 1")
        await pilot.press("f5")
        await pilot.pause(0.25)
        assert q_pane.has_open_transaction() is True
        assert not q_pane.query_one(".txn-badge").has_class("hidden")
        assert "TXN OPEN" in str(q_pane.query_one(".txn-badge", Static).render())
        assert q_pane.query_one(".btn-txn-commit", Button).disabled is False
        assert q_pane.query_one(".btn-txn-rollback", Button).disabled is False
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Nguyen",)]

        # Alt+R rolls back leaving DB unchanged
        await pilot.press("alt+r")
        await pilot.pause(0.25)
        assert q_pane.has_open_transaction() is False
        assert q_pane.query_one(".txn-badge").has_class("hidden")
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Nguyen",)]

        # UPDATE + Alt+M commits and persists change
        editor.load_text("UPDATE customers SET name = 'Saved Manual' WHERE id = 1")
        await pilot.press("f5")
        await pilot.pause(0.25)
        await pilot.press("alt+m")
        await pilot.pause(0.25)
        assert q_pane.has_open_transaction() is False
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("Saved Manual",)]

        # Toggling Manual -> Auto:ON with open transaction opens TransactionPromptModal
        editor.load_text("UPDATE customers SET name = 'Auto Guard' WHERE id = 1")
        await pilot.press("f5")
        await pilot.pause(0.25)
        await pilot.press("alt+t")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-cancel")
        await pilot.pause(0.1)
        assert q_pane.is_manual_mode() is True
        assert q_pane.has_open_transaction() is True

        # Ctrl+W close-tab guard: Cancel keeps tab, Rollback & Close reverts and closes
        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-cancel")
        await pilot.pause(0.1)
        assert q_pane.pane_id in app._tab_order

        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-rollback")
        await pilot.pause(0.25)
        assert q_pane.pane_id not in app._tab_order
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("Saved Manual",)]

        # Open a new query tab, commit via Ctrl+W -> Commit & Close
        q2_id = await app.open_query_tab(conn_id)
        assert q2_id is not None
        await pilot.pause(0.2)
        q2 = workspace.get_pane(q2_id)
        assert isinstance(q2, QueryTabPane)
        await pilot.press("alt+t")
        await pilot.pause(0.2)
        q2.query_one(".query-editor", TextArea).load_text(
            "UPDATE customers SET name = 'Commit On Close' WHERE id = 1"
        )
        await pilot.press("f5")
        await pilot.pause(0.25)
        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-commit")
        await pilot.pause(0.25)
        assert q2_id not in app._tab_order
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("Commit On Close",)]

        # Disconnect confirmation guard when transaction is open
        q3_id = await app.open_query_tab(conn_id)
        assert q3_id is not None
        await pilot.pause(0.2)
        q3 = workspace.get_pane(q3_id)
        assert isinstance(q3, QueryTabPane)
        await pilot.press("alt+t")
        await pilot.pause(0.2)
        q3.query_one(".query-editor", TextArea).load_text(
            "UPDATE customers SET name = 'Disc Guard' WHERE id = 1"
        )
        await pilot.press("f5")
        await pilot.pause(0.25)
        app.request_disconnect_connection(conn_id)
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-cancel")
        await pilot.pause(0.1)
        assert conn_id in app.drivers

        # Simulated aborted transaction (PostgreSQL INERROR): Commit disabled, Rollback enabled
        state_holder = {"state": "aborted"}

        def _fake_state() -> str:
            return state_holder["state"]

        def _fail_exec(sql: str, **kwargs: object):
            raise DatabaseError(
                "current transaction is aborted\n"
                "Transaction is aborted — run ROLLBACK (Alt+R or Rollback) to recover."
            )

        q3.driver.transaction_state = _fake_state  # type: ignore[method-assign]
        q3.driver.execute_query = _fail_exec  # type: ignore[method-assign]
        q3.query_one(".query-editor", TextArea).load_text("SELECT 1/0")
        await pilot.press("f5")
        await pilot.pause(0.25)
        assert "TXN ABORTED" in str(q3.query_one(".txn-badge", Static).render())
        assert q3.query_one(".txn-bar").has_class("txn-aborted")
        assert q3.query_one(".btn-txn-commit", Button).disabled is True
        assert q3.query_one(".btn-txn-rollback", Button).disabled is False

        # Close-tab modal while aborted hides Commit button
        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        assert len(app.screen.query("#btn-txn-commit")) == 0
        assert len(app.screen.query("#btn-txn-rollback")) == 1

        def _fake_rollback() -> None:
            state_holder["state"] = "idle"

        q3.driver.rollback_transaction = _fake_rollback  # type: ignore[method-assign]
        await pilot.click("#btn-txn-rollback")
        await pilot.pause(0.25)
        assert state_holder["state"] == "idle"
        assert q3_id not in app._tab_order


async def test_streaming_sql_script_runner_in_query_tab_and_cancel(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "script_demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    script_ok = tmp_path / "seed.sql"
    script_ok.write_text(
        "CREATE TABLE script_items (id INTEGER PRIMARY KEY, label TEXT);\n"
        "INSERT INTO script_items VALUES (1, 'one');\n"
        "INSERT INTO script_items VALUES (2, 'two');\n",
        encoding="utf-8",
    )
    script_bad = tmp_path / "bad.sql"
    script_bad.write_text(
        "INSERT INTO script_items VALUES (3, 'three');\n"
        "INSERT INTO missing_tbl VALUES (99);\n",
        encoding="utf-8",
    )

    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        q_pane = tabs.get_pane(tabs.active)
        assert isinstance(q_pane, QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        editor.load_text("SELECT 'keep me';")

        # Run valid streaming script from disk
        q_pane.action_run_sql_script()
        await pilot.pause(0.15)
        assert isinstance(app.screen, RunScriptModal)
        app.screen.query_one("#script-path-input", Input).value = str(script_ok)
        await pilot.click("#btn-script-ok")
        await pilot.pause(0.4)

        assert editor.text == "SELECT 'keep me';"
        status_text = str(q_pane.query_one(".query-status", Static).render())
        assert "3 statements" in status_text
        # Sidebar refreshed with newly created table
        assert any(
            o.name == "script_items"
            for o in app.schema_objects.get((profile.id, ""), {}).get("main", [])
        )

        # Failing script reports statement index and rolls back
        q_pane.action_run_sql_script()
        await pilot.pause(0.15)
        assert isinstance(app.screen, RunScriptModal)
        app.screen.query_one("#script-path-input", Input).value = str(script_bad)
        await pilot.click("#btn-script-ok")
        await pilot.pause(0.35)
        err_text = str(q_pane.query_one(".query-error", Static).render())
        assert "Statement #2" in err_text
        assert q_pane.driver.fetch_page("main", "script_items").total_rows == 2

        # Alt+C cancels an in-flight script execution
        cancel_event = threading.Event()
        orig_exec = q_pane._shared_driver.execute_script_file
        orig_cancel = q_pane._shared_driver.cancel_query

        def _slow_script(*args, **kwargs):
            for _ in range(50):
                if cancel_event.is_set():
                    raise QueryCancelledError("cancelled")
                time_mod.sleep(0.02)
            return orig_exec(*args, **kwargs)

        def _fake_cancel():
            cancel_event.set()
            return orig_cancel()

        q_pane._shared_driver.execute_script_file = _slow_script  # type: ignore[method-assign]
        q_pane._shared_driver.cancel_query = _fake_cancel  # type: ignore[method-assign]
        try:
            q_pane.action_run_sql_script()
            await pilot.pause(0.15)
            assert isinstance(app.screen, RunScriptModal)
            app.screen.query_one("#script-path-input", Input).value = str(script_ok)
            await pilot.click("#btn-script-ok")
            await pilot.pause(0.1)
            await pilot.press("alt+c")
            await pilot.pause(0.25)
            assert cancel_event.is_set()
            assert "cancelled" in str(q_pane.query_one(".query-status", Static).render()).lower()
        finally:
            q_pane._shared_driver.execute_script_file = orig_exec  # type: ignore[method-assign]
            q_pane._shared_driver.cancel_query = orig_cancel  # type: ignore[method-assign]

        # Read-only hides Run SQL Script... in sidebar action menu
        ro_profile = ConnectionProfile(
            name="demo-ro", dialect="sqlite", file_path=str(db_path), read_only=True
        )
        conn_target = SidebarTarget(
            kind="connection",
            connection_id=profile.id,
            connected=True,
        )
        _, _, conn_actions = _build_sidebar_actions(conn_target, ro_profile)
        filtered = _filter_readonly(conn_actions, ro_profile)
        assert "run_sql_script" in {a.action_id for a in conn_actions}
        assert "run_sql_script" not in {a.action_id for a in filtered}


async def test_query_duplicate_columns_markup_safety_file_guards_and_dml_returning_export(
    tmp_path: Path,
) -> None:
    from carinasql.ui.tabs.query_tab import _is_streamable_read_query

    app, _ = make_demo_app(tmp_path)
    bad_utf8 = tmp_path / "bad_utf8.sql"
    bad_utf8.write_bytes(b"\xff\xfe\x80SELECT 1;")
    oversized = tmp_path / "huge.sql"
    oversized.write_bytes(b"SELECT 1;\n" * (550_000))  # > 5 MB

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        notices: list[str] = []
        orig_notify = app.notify

        def _capture_notify(message: str, **kwargs: object) -> None:
            notices.append(str(message))
            orig_notify(message, **kwargs)  # type: ignore[arg-type]

        app.notify = _capture_notify  # type: ignore[method-assign]
        app.notify("bracket [/] check")
        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        grid = q_pane.query_one(".query-grid", DataTable)

        # Duplicate column names + Rich markup brackets in values
        editor.load_text("SELECT 1 AS id, 2 AS id, '[/]' AS tag")
        await pilot.press("f5")
        await pilot.pause(0.25)
        assert q_pane.columns == ["id", "id", "tag"]
        assert q_pane.raw_rows == [(1, 2, "[/]")]
        assert str(grid.get_cell_at((0, 2))) == "[/]"

        # Ctrl+O rejects invalid UTF-8 cleanly
        editor.load_text("SELECT 'keep'")
        await pilot.press("ctrl+o")
        await pilot.pause(0.15)
        assert isinstance(app.screen, FilePathModal)
        app.screen.query_one("#file-path-input", Input).value = str(bad_utf8)
        await pilot.click("#btn-file-ok")
        await pilot.pause(0.2)
        assert editor.text == "SELECT 'keep'"
        assert any("utf" in n.lower() for n in notices)

        # Ctrl+O rejects files larger than 5 MB
        notices.clear()
        await pilot.press("ctrl+o")
        await pilot.pause(0.15)
        assert isinstance(app.screen, FilePathModal)
        app.screen.query_one("#file-path-input", Input).value = str(oversized)
        await pilot.click("#btn-file-ok")
        await pilot.pause(0.2)
        assert editor.text == "SELECT 'keep'"
        assert any("5 mb" in n.lower() for n in notices)

        # Streamable check rejects DML ... RETURNING
        assert _is_streamable_read_query("SELECT * FROM customers", "sqlite") is True
        assert _is_streamable_read_query("WITH x AS (SELECT 1) SELECT * FROM x", "postgresql") is True
        assert (
            _is_streamable_read_query(
                "INSERT INTO customers(name) VALUES ('a') RETURNING id", "sqlite"
            )
            is False
        )
        assert (
            _is_streamable_read_query(
                "WITH d AS (DELETE FROM customers WHERE id = -1 RETURNING id) SELECT * FROM d",
                "postgresql",
            )
            is False
        )
