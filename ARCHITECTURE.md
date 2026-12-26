# Architecture

Cross-cutting lifecycles and invariants for CarinaSQL. See [AGENTS.md](AGENTS.md) for the file map and coding conventions, and [README.md](README.md) for setup and usage.

## 1. Connection, Multi-DB, and SSH Tunnel Lifecycle

Connections start in `src/carinasql/ui/app.py::CarinaApp.connect_profile`:

1. Missing database passwords and SSH passphrases are loaded from the OS keyring via `src/carinasql/config.py::ConnectionStore.load_password` and `src/carinasql/config.py::ConnectionStore.load_ssh_passphrase`.
2. When SSH is enabled, `src/carinasql/db/base.py::DatabaseDriver._resolve_connect_target` opens a tunnel via `src/carinasql/ssh.py::create_ssh_tunnel` and connects the DB driver to the local forwarded port.
3. For PostgreSQL servers, `drivers[conn_id]` holds the primary driver and `db_drivers[(conn_id, db)]` tracks each open database. Opening a sibling database goes through `src/carinasql/ui/app.py::CarinaApp.ensure_database_driver` -> `src/carinasql/db/postgres.py::PostgresDriver.open_database`, which shares the existing `SshTunnel` with `owns_tunnel=False`.
4. When a query tab enables manual transaction mode, it allocates a dedicated session via `src/carinasql/db/base.py::DatabaseDriver.clone_session` (sharing `SshTunnel` with `owns_tunnel=False` on PostgreSQL and MySQL; file-backed SQLite opens a separate connection while `:memory:` SQLite reuses the active connection).

**Ownership invariant:** `src/carinasql/ui/connection_manager.py::ConnectionManager` owns active drivers, catalog snapshots, and SSH tunnel handoff. Before `src/carinasql/ui/connection_manager.py::close_unique_drivers` closes a driver that owns a shared `SshTunnel`, running tabs are cancelled, matching tabs are closed, detached query-tab manual sessions (`src/carinasql/ui/app.py::CarinaApp._detach_tab_sessions`) are closed, and a surviving driver for the same connection takes ownership via `src/carinasql/db/base.py::DatabaseDriver.adopt_tunnel`. This applies in:

- `src/carinasql/ui/app.py::CarinaApp.disconnect_database`
- `src/carinasql/ui/app.py::CarinaApp.refresh_sidebar` (via `src/carinasql/ui/connection_manager.py::ConnectionManager.partition_missing_databases`)
- `src/carinasql/ui/sidebar_actions.py::_execute_drop_database` (via `src/carinasql/ui/connection_manager.py::ConnectionManager.adopt_and_remove_database`)

```mermaid
flowchart LR
    P["Primary driver (owns_tunnel=True)"] --> T["SshTunnel (local port)"]
    S["Sibling DB driver (owns_tunnel=False)"] --> T
    P -- "disconnect / drop / refresh" --> A["surviving.adopt_tunnel(old)"]
    A --> C["close_unique_drivers([old])"]
```

## 2. Threading, Locking, and Query Cancellation

- Blocking DB operations run off the Textual event loop via `asyncio.to_thread`.
- Driver operations in `src/carinasql/db/base.py::DatabaseDriver` (`fetch_page`, `execute_query`, `execute_ddl`, `insert_row`, `apply_staged_changes`, `export_rows`, `export_query`, `import_rows`, `execute_script`, `execute_script_file`) acquire `self._lock` and call `_rollback_quietly` on error so connections do not remain in an aborted transaction state.
- **Read-only invariant:** when `profile.read_only` is true, drivers enforce read-only at session connect time (`SQLite` URI `?mode=ro` + `PRAGMA query_only = ON` and `PRAGMA trusted_schema = OFF`, `PostgreSQL` `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`, `MySQL` `SET SESSION TRANSACTION READ ONLY`), and `src/carinasql/db/base.py::DatabaseDriver._require_writable` rejects `insert_row`, `apply_staged_changes`, `execute_ddl`, `import_rows`, `execute_script`, and `execute_script_file`.
- **CSV import & streaming script execution:** `src/carinasql/db/base.py::DatabaseDriver.import_rows` streams coerced rows in `executemany` batches inside one transaction and rolls back on failure or `cancel_query()`. `src/carinasql/db/base.py::DatabaseDriver.execute_script_file` streams statements from disk via `src/carinasql/sql_script.py::iter_sql_statements` (without loading full scripts into the editor), drains cursor results via `fetchmany(1000)`, reports failing statement index and snippet, and supports single-transaction rollback (with explicit `BEGIN` via `src/carinasql/db/sqlite.py::SQLiteDriver._begin_transaction`) or per-statement commit. `src/carinasql/ui/tabs/query_tab.py::QueryTabPane._active_exec_driver` ensures `Alt+C` cancels the active query, streaming export, or script driver (even when manual transaction mode is enabled).
- **Query row limit & streaming export:** `src/carinasql/db/base.py::DatabaseDriver.execute_query` defaults to `src/carinasql/db/base.py::DEFAULT_QUERY_ROW_LIMIT` using `fetchmany(limit + 1)` to detect truncation without loading unbounded rows; full exports stream through `src/carinasql/db/base.py::DatabaseDriver.export_rows` and `src/carinasql/db/base.py::DatabaseDriver.export_query` via `src/carinasql/db/base.py::DatabaseDriver._stream_cursor` (named server-side cursor on PostgreSQL, `SSCursor` on MySQL).
- **Manual transaction mode:** when `QueryTabPane` disables auto-commit, `execute_query(..., autocommit=False)` and `export_query(..., autocommit=False)` skip automatic commit and rollback. `src/carinasql/db/base.py::DatabaseDriver.transaction_state` reports `"idle"`, `"active"`, or `"aborted"` (SQLite `in_transaction`, PostgreSQL `info.transaction_status`, MySQL `server_status & 1`). `commit_transaction` rejects committing an aborted transaction and `rollback_transaction` recovers. Close-tab, DB-switch, disconnect, delete, drop-DB, reconnect, and quit guard pending transactions via `src/carinasql/ui/app.py::CarinaApp._guard_pending_transactions` and `src/carinasql/ui/modals/common.py::TransactionPromptModal`.
- **SQLite transaction invariant:** `src/carinasql/db/sqlite.py::SQLiteDriver._commit_after_select` commits whenever `conn.in_transaction` is true after row-returning statements (for example, comment-prefixed DML or `WITH ... RETURNING`).
- **Out-of-lock cancellation invariant:** `cancel_query()` never acquires `self._lock`, so it can interrupt an active statement blocked on that lock:
  - `src/carinasql/db/sqlite.py::SQLiteDriver.cancel_query` calls `conn.interrupt()`.
  - `src/carinasql/db/postgres.py::PostgresDriver.cancel_query` calls `cancel_safe()` (falling back to `cancel()`).
  - `src/carinasql/db/mysql.py::MySQLDriver.cancel_query` opens an auxiliary connection to issue `KILL QUERY`.
- In query tabs, `src/carinasql/ui/tabs/query_tab.py::QueryTabPane._query_running` blocks concurrent executions and guards `src/carinasql/ui/tabs/query_tab.py::QueryTabPane.action_switch_database`; closing a tab during execution triggers `cancel_query()` in `on_unmount`.

## 3. Staged Grid Writes and DDL Workflows

- `src/carinasql/ui/tabs/table_tab.py::TableTabPane` buffers inline cell edits and row deletes in memory instead of writing immediately. Editing requires primary key columns (`_ensure_editable`).
- On commit, parameterized SQL is built via `src/carinasql/sql_utils.py::build_row_update_statement` and `src/carinasql/sql_utils.py::build_delete_statement`, previewed for user confirmation, and applied in a single transaction by `src/carinasql/db/base.py::DatabaseDriver.apply_staged_changes`.
- Actions that replace or reload the current page (sort, pagination, filter, reload, page size) go through `src/carinasql/ui/tabs/table_tab.py::TableTabPane._guard_staged` and `src/carinasql/ui/tabs/table_tab.py::TableTabPane._run_guarded`.
- Sidebar object actions and DDL workflows are isolated in `src/carinasql/ui/sidebar_actions.py::open_sidebar_actions`. Standard DDL runs through `src/carinasql/db/base.py::DatabaseDriver.execute_ddl`; PostgreSQL `CREATE DATABASE` / `DROP DATABASE` uses `src/carinasql/db/postgres.py::PostgresDriver._execute_autocommit`.
- CSV import (`src/carinasql/ui/modals/io.py::CsvImportModal`) is reachable from `TableTabPane` (`I` / `Import` button) and table sidebar actions (`Import CSV...`), using helpers in `src/carinasql/csv_import.py::inspect_csv_file`, `src/carinasql/csv_import.py::auto_map_csv_columns`, `src/carinasql/csv_import.py::coerce_csv_value`, and `src/carinasql/csv_import.py::iter_csv_import_rows`. Streaming `.sql` script execution (`src/carinasql/ui/modals/io.py::RunScriptModal`) is reachable from `QueryTabPane` (`Alt+X` / `Script` button) and connection/database/schema sidebar actions (`Run SQL Script...`). Both actions are blocked on `read_only` connections.
- Table designer (`src/carinasql/ui/modals/table_designer.py::TableDesignerModal` backed by `src/carinasql/ui/modals/table_designer.py::TableDesignState`) is reachable from schema (`Create Table...`) and table (`Alter Table...`) sidebar actions, generates dialect-aware DDL via `src/carinasql/sql_ddl.py::build_create_table_statements` and the `ALTER TABLE` builders (`build_add_column_statement`, `build_drop_column_statement`, `build_rename_column_statement`, `build_create_index_statement`, `build_drop_index_statement`, `build_add_foreign_key_statement`, `build_drop_foreign_key_statement`), previews statements via `src/carinasql/ui/modals/common.py::ConfirmSqlModal`, executes through `src/carinasql/db/base.py::DatabaseDriver.execute_script`, and refreshes open `TableTabPane` metadata (updating/clearing `sort_col`), the sidebar tree, and `SchemaCatalog`. `ForeignKeyInfo.constraint_name` is populated on PostgreSQL and MySQL for `DROP CONSTRAINT` / `DROP FOREIGN KEY`; SQLite `ALTER TABLE` FK operations are disabled in the modal. Both actions are hidden on `read_only` connections.

## 4. Schema Introspection and SQL Autocomplete

- `src/carinasql/ui/connection_manager.py::ConnectionManager.introspect_driver` collects schemas, tables, views, columns, and foreign keys into a per-database `src/carinasql/sql_complete.py::SchemaCatalog` (including per-schema `schema_tables`/`schema_views` maps), and also collects dialect-supported extended objects (materialized views, functions, procedures, triggers, sequences) via `src/carinasql/db/base.py::DatabaseDriver.list_extended_objects` into `CarinaApp.extended_objects`. Extended object errors fall back to `[]` so restricted permissions do not block table/view browsing.
- Selecting an extended object in `src/carinasql/ui/sidebar.py::Sidebar` opens the read-only `src/carinasql/ui/modals/data.py::ObjectDdlModal` populated via `src/carinasql/db/base.py::DatabaseDriver.get_object_ddl`. Extended groups render collapsed by default and stay excluded from `QuickJumpModal` and `SchemaCatalog`.
- Active sessions / processlist inspection (`src/carinasql/ui/modals/sessions.py::SessionsModal`) is exposed from the connection action menu on drivers with `supports_sessions = True` (`PostgreSQL` `pg_stat_activity`, `MySQL` `SHOW FULL PROCESSLIST`). Query cancellation and session termination build SQL via `src/carinasql/sql_ddl.py::build_cancel_session_statement`, require `ConfirmSqlModal`, reject the active inspection session (`is_current`), and are blocked on `read_only` connections both in UI actions and via `src/carinasql/db/base.py::DatabaseDriver._require_writable`.
- On PostgreSQL and MySQL, single-table and bulk foreign-key lookups share `src/carinasql/db/postgres.py::PostgresDriver._query_foreign_keys` and `src/carinasql/db/mysql.py::MySQLDriver._query_foreign_keys`.
- `src/carinasql/sql_complete.py::get_completions` scopes analysis to the active statement, suppresses completions inside comments and string literals, resolves CTEs/derived subqueries/aliases via `sqlglot` (dialect mapped by `src/carinasql/sql_utils.py::sqlglot_dialect_name`), and dispatches to dot, table, FK `JOIN ... ON`, or general completion paths.
- Table `WHERE` filter suggestions use `src/carinasql/sql_complete.py::get_filter_completions`.
- Foreign-key navigation (`src/carinasql/ui/tabs/table_tab.py::TableTabPane.action_follow_fk`) builds filtered target tabs using dialect-specific literal escaping from `src/carinasql/sql_utils.py::format_sql_export_literal`.

## 5. Persistence and Secret Boundaries

- JSON state files (`connections.json`, `workspace.json`, `history.json`) are written atomically with mode `0o600` via `src/carinasql/config.py::write_json_atomic`.
- `src/carinasql/config.py::ConnectionStore` excludes plaintext passwords and SSH passphrases from `connections.json` and delegates credential storage to `src/carinasql/config.py::SecretStore` (OS keyring).
- `src/carinasql/state.py::WorkspaceStore` persists open tabs and clamped pane dimensions (`SavedTab`, `WorkspaceState`).
- `src/carinasql/state.py::HistoryStore` stores deduplicated, capped SQL history per connection.
