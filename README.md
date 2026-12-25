<p align="center"><img src="assets/logo.svg" alt="CarinaSQL" width="560"></p>

# CarinaSQL

Terminal SQL database client for SQLite, PostgreSQL, and MySQL.

## Features

- Supported databases: SQLite (stdlib `sqlite3`), PostgreSQL (optional `psycopg`), MySQL/MariaDB (optional `pymysql`).
- Multi-tab workspace: open multiple table/view tabs and multiple SQL editor tabs simultaneously, each keeping independent filter, sort, pagination, editor text, history, and result state.
- Per-table sub-tabs: `Data`, `Columns`, `Indexes`, `Foreign Keys`, and `DDL`.
- Paginated table browsing with column-header sort toggle (`ASC` / `DESC` / none) and `WHERE` filter bar.
- Primary-key-guarded inline cell editing, row insertion, and row deletion with SQL preview confirmation dialogs.
- Full cell value viewer (with JSON pretty-printing) and clipboard copy.
- Configurable page size (`50` / `100` / `250` / `500`), persisted per table tab.
- CSV export from table tabs and query result tabs, plus open/save `.sql` scripts.
- Multi-statement SQL execution (`;`-separated) and run-statement-at-cursor (`F9` / `Alt+Enter`).
- SSL mode configuration for PostgreSQL and MySQL connections.
- Connection management in the sidebar (edit, disconnect, delete saved profile and keyring entry) and table/view quick jump (`Ctrl+K`).
- SQL syntax highlighting via `tree-sitter` and `tree-sitter-sql`, plus schema-aware autocomplete (`Ctrl+Space` or automatic while typing).
- Connection profile storage in the platform config directory (`connections.json`, mode `0600`). Passwords are never written to JSON; optional saving uses the OS keyring (`keyring`), and missing passwords are prompted at connect time.
- Workspace session restoration (`workspace.json`) and per-connection SQL history (`history.json`) when launched without a target argument.
- Keyboard-driven focus cycling (`F6` / `Ctrl+G`) and single-key actions in table tabs.

## Installation

Install from GitHub (SQLite included):

```bash
pip install "git+https://github.com/haminh7036/carinasql.git"
```

With optional PostgreSQL and MySQL drivers:

```bash
pip install "carinasql[postgres,mysql] @ git+https://github.com/haminh7036/carinasql.git"
```

For local development and tests:

```bash
git clone https://github.com/haminh7036/carinasql.git
cd carinasql
pip install -e ".[dev,postgres,mysql]"
```

## Usage

Open the built-in sample SQLite database:

```bash
carinasql --demo
```

Open a specific database file or DSN:

```bash
carinasql ./app.db
carinasql postgresql://user:pass@localhost:5432/mydb
carinasql mysql://user:pass@localhost:3306/mydb
```

The short alias `csql` runs the same entry point.

## Keybindings

| Key | Action |
| --- | --- |
| `Ctrl+N` | Open new connection dialog |
| `e` / `d` / `Delete` (sidebar) | Edit / disconnect / delete highlighted connection |
| `Ctrl+K` / `/` (sidebar) | Open table/view quick-jump dialog |
| `Ctrl+T` | Open new SQL query tab |
| `Ctrl+W` | Close active workspace tab |
| `Ctrl+B` | Toggle schema sidebar |
| `F6` / `Ctrl+G` | Cycle focus across sidebar, input/editor, and grid |
| `Ctrl+Left` / `Ctrl+Right` | Switch previous / next workspace tab |
| `Ctrl+PageUp` / `Ctrl+PageDown` | Switch previous / next workspace tab |
| `Alt+1` .. `Alt+9` | Jump to workspace tab 1..9 |
| `F5` / `Ctrl+R` | Execute selected SQL (or full editor) in query tab |
| `F9` / `Alt+Enter` | Execute SQL statement at cursor |
| `Ctrl+O` / `Ctrl+S` | Open / save `.sql` file in active query tab |
| `Tab` / `Ctrl+Space` | Open or cycle SQL autocomplete (`Shift+Tab` / `Up`/`Down` move, `Enter` accept, `Esc` close) |
| `Alt+Up` / `Alt+Down` | Navigate persisted query history |
| `Alt+H` | Open filterable query history dialog |
| `/` | Focus `WHERE` filter input (`Enter` / `F5` / `Ctrl+R` apply & return to grid, `Ctrl+L` clear, `Escape` grid) |
| `c` | Clear active `WHERE` filter from table grid |
| `s` | Cycle sort (`ASC` / `DESC` / none) on active table column |
| `[` / `]` | Previous / next page in table tab |
| `p` | Cycle page size (`50` / `100` / `250` / `500`) |
| `r` | Reload table data and metadata |
| `i` | Insert new row with SQL preview |
| `e` / `Enter` on cell | Open inline cell editor (tables with primary key) |
| `v` / `y` | View full cell value / copy cell to clipboard |
| `d` | Delete selected row with SQL preview confirmation |
| `x` | Export current rows to CSV |
| `1` .. `5` | Switch table sub-tabs (`Data`, `Columns`, `Indexes`, `Foreign Keys`, `DDL`) |
| `Ctrl+Q` | Quit and close active connections |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and contribution guidelines. Engineering and UI template rules live in [AGENTS.md](AGENTS.md).

## License

GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE).
