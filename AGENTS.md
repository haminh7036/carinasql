# AGENTS.md

Engineering conventions and architecture reference for CarinaSQL.

## Architecture Map

- `src/carinasql/cli.py`: `build_parser()`, `main()` (`carinasql` / `csql` CLI entry point, `--demo`, DSN/path startup).
- `src/carinasql/config.py`: `ConnectionProfile` (including optional SSH fields), `SecretStore` (OS keyring), `ConnectionStore` (mode `0o600`, no plaintext passwords/passphrases), `write_json_atomic()`, `profile_from_target()`.
- `src/carinasql/ssh.py`: `SshTunnel` (`asyncssh` local port forwarding on a background asyncio thread) and `create_ssh_tunnel()`.
- `src/carinasql/state.py`: `SavedTab`, `WorkspaceState` (including pane dimensions), `WorkspaceStore`, `HistoryStore` (mode `0o600`).
- `src/carinasql/sql_complete.py`: `SchemaCatalog`, `ForeignKeyRef`, `CompletionItem`, `sqlglot`-backed SQL autocomplete engine (CTEs, subqueries, multi-line clauses, comment/string suppression, FK `JOIN ... ON`).
- `src/carinasql/sql_utils.py`: dialect quoting, parameterized `UPDATE`/`DELETE`/`INSERT` and DDL builders (including `build_create_table_statements()` and `ALTER TABLE` helpers), `build_batch_insert_statement()`, `iter_sql_statements()`, `LEADING_COMMENTS_RE`, `sqlglot_dialect_name()`, `format_sql()`, `build_explain_statement()`, `build_cancel_session_statement()`, `format_sql_export_literal()`, DOM ID helper, cell formatting.
- `src/carinasql/db/base.py`: `DatabaseDriver` ABC, `QueryCancelledError`, `ResultSet`, `SchemaObject`, `SessionInfo`, `ImportResult`, `ScriptResult`, shared lock/transaction/pagination/query/staged-write/export/import/script/tunnel lifecycle logic, normalized `DatabaseError`.
- `src/carinasql/db/{sqlite,postgres,mysql}.py`: dialect-specific connection setup, cancellation, schema introspection (extended objects and shared `_query_foreign_keys()` on PostgreSQL/MySQL), and active sessions (`list_sessions()`, `cancel_session()`).
- `src/carinasql/db/demo.py`: sample SQLite DB generator for `carinasql --demo`.
- `src/carinasql/ui/app.tcss`: single source of truth for colors, spacing, borders, and global widget overrides.
- `src/carinasql/ui/modals.py`: `BaseModal` template and all dialogs (including `ExportModal`, `ObjectActionsModal`, `SqlNameModal`, `ObjectDdlModal`, `SessionsModal`, `RunScriptModal`, `CsvImportModal`, `TableDesignerModal`).
- `src/carinasql/ui/sidebar.py`: schema tree (`guide_depth = 2`) and connection actions.
- `src/carinasql/ui/sidebar_actions.py`: sidebar object action menu, DDL/table designer, CSV import, and script runner workflows operating on `CarinaApp`.
- `src/carinasql/ui/splitter.py`: `PaneSplitter` draggable 1-cell divider for resizing adjacent panes.
- `src/carinasql/ui/tabs/{table_tab,query_tab}.py`: independent workspace tab panes (staged edits, CSV import, multi-result sets, streaming `.sql` scripts, cancellation, `EXPLAIN`, format, export).
- `src/carinasql/ui/helpers.py`: SQL syntax detection, CSV inspection/mapping/coercion/streaming helpers, CSV/JSON/SQL `INSERT` export serializers, and shared `prompt_export()`.
- `src/carinasql/ui/app.py`: `CarinaApp` shell, workspace tab lifecycle, multi-DB driver management, keybindings.
- `tests/`: unit tests and async Textual Pilot tests.

See [ARCHITECTURE.md](ARCHITECTURE.md) for cross-cutting lifecycles and invariants.

## Engineering Conventions

- Make the smallest complete change that solves the task. Delete dead code instead of preserving unused paths.
- Do not add dependencies when Python stdlib or an installed package covers the need.
- Do not add speculative abstractions, pass-through wrappers, unused options, or "for later" hooks.
- Do not add defensive branches for hypothetical edge cases that do not occur in real-world usage.
- Keep new dependencies compatible with `GPL-3.0-or-later` (no GPLv2-only or proprietary packages).
- Write code, comments, identifiers, docs, and commit messages in English.
- Use Python 3.10+ conventions: `from __future__ import annotations`, modern union syntax (`X | None`), typed signatures, `@dataclass(slots=True)` for data models.
- Never silently swallow errors. Raise or catch `DatabaseError` for DB failures and keep rollback behavior intact.
- Do not mix unrelated formatting changes with behavioral edits.

## Database & Threading

- Put shared driver logic (`fetch_page`, `insert_row`, `apply_staged_changes`, `execute_query`, `execute_ddl`, `export_rows`, locking, closing, tunnel management) in `db/base.py`. Keep dialect files limited to connection lifecycle, cancellation, and metadata queries.
- Run blocking DB calls off the UI event loop with `asyncio.to_thread`.
- Guard every driver mutation behind `self._lock`. Roll back on failure so connections do not stay in an aborted transaction state.
- Inline cell edits and row deletes require primary key values, parameterized SQL from `sql_utils.py`, and user confirmation showing the SQL preview.
- Keep identifier quoting dialect-specific via `quote_ident()` / `qualify_table()`. Validate `sort_col` against real table columns before building `ORDER BY`.
- On SQLite, commit whenever `conn.in_transaction` is true after statements that can return rows (e.g. comment-prefixed DML, `WITH ... RETURNING`).

## UI Conventions

- Define colors, borders, and spacing tokens only in `src/carinasql/ui/app.tcss`. Do not scatter hardcoded palette values across Python files.
- All dialogs must inherit `BaseModal` and keep rounded frames (`border: round`), a divided title bar, and right-aligned flat 1-line buttons.
- Use `.btn-primary` and `.btn-danger` classes instead of Textual's `variant="primary"` or `variant="error"`.
- Always access the outer workspace tabs via `#workspace-tabs` (`self.query_one("#workspace-tabs", TabbedContent)`). Never call bare `query_one(TabbedContent)` because `TableTabPane` contains a nested `TabbedContent`.
- Inside tab panes, query child widgets by scoped CSS classes (e.g. `.data-grid`, `.filter-input`). Do not introduce dynamic `self._xxx_id = f"{pane_id}-..."` fields unless required by `TabbedContent` pane IDs.
- Wrap dynamic labels rendered in Rich/Textual widgets (`Tree`, `Static`) with `rich.text.Text(...)` so literal brackets like `[sqlite]` are not parsed as markup.
- Reuse `prompt_export()` and `export_rows()` from `ui/helpers.py` for CSV, JSON, and SQL `INSERT` exports.
- Keep sidebar buttons and status lines within a 30-column sidebar and single-row toolbars without clipping or wrapping.

## Style & Documentation

- Avoid decorative emoji, Unicode banners, and ASCII art in source code, UI chrome, docs, and commit messages (functional glyphs such as sort arrows and truncation ellipses are allowed).
- Keep prose, comments, docstrings, and docs factual; state mechanisms and behavior rather than promotional adjectives.
- Do not add comments that restate the code. Comment only non-obvious rationale in one line; mark intentional trade-offs with `shortcut: <limit>, <when to upgrade>`.
- Remove unused imports, fields, helpers, and stub functions instead of leaving dead code behind.

## Verification

- Run `.venv/bin/ruff check src tests scripts`, `.venv/bin/python scripts/lint_conventions.py`, and `.venv/bin/pytest -v` and confirm 0 lint errors, 0 convention errors, 0 test failures, and 0 warnings before finishing.
- Update `AGENTS.md` / `ARCHITECTURE.md` in the same change when adding modules or changing lifecycles (`scripts/lint_conventions.py` validates paths, symbols, and module coverage).
- Add or update a focused regression test for every bug fix and new non-trivial branch, parser, or data-write path.
- For UI or TCSS changes, inspect rendered output (live terminal or `app.export_screenshot()` rendered via `rsvg-convert`) for clipping, wrapping, alignment, and border consistency.
- Check `git diff --stat` and `git status -s` to confirm no stray or generated files are left behind.
- Do not commit or push unless the user asks.
- State clearly what was not verified (for example, live PostgreSQL/MySQL servers when none are running locally).
