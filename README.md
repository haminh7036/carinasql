<p align="center"><img src="assets/logo.svg" alt="CarinaSQL" width="560"></p>

# CarinaSQL

Terminal SQL database client for SQLite, PostgreSQL, and MySQL.

## Features

- Supported databases: SQLite (stdlib `sqlite3`), PostgreSQL (optional `psycopg`), MySQL/MariaDB (optional `pymysql`).
- Concurrent multi-database browsing on PostgreSQL servers, with per-tab database switching (`Alt+D`) in SQL tabs.
- Multi-tab workspace: open multiple table/view tabs and multiple SQL editor tabs simultaneously, each keeping independent filter, sort, pagination, editor text, history, and result state.
- Per-table sub-tabs: `Data`, `Columns`, `Indexes`, `Foreign Keys`, and `DDL`.
- Paginated table browsing with column-header sort toggle (`ASC` / `DESC` / none), `WHERE` filter autocomplete, and configurable page size (`50` / `100` / `250` / `500`).
- Staged inline cell editing and row deletion (`Ctrl+S` commits atomically in one transaction with SQL preview; `u` reverts), row insertion (`i`), duplicate row (`Ctrl+D`), and foreign-key navigation (`g`).
- Sidebar object action menu (`a` / `m`): open data/DDL, copy qualified name, generate `SELECT`/`INSERT` templates, rename/truncate/drop tables and views, and create/drop databases (PostgreSQL and MySQL).
- Full cell value viewer (with JSON pretty-printing) and clipboard copy.
- Export table tabs (full matching dataset or active page) and query result sets in CSV, JSON, and SQL `INSERT INTO` formats.
- Multi-statement SQL execution (`;`-separated) with multiple result sets (`[` / `]` switcher), run-statement-at-cursor (`F9` / `Alt+Enter`), query cancellation (`Alt+C`: SQLite `interrupt()`, psycopg `cancel_safe()`/`cancel()`, MySQL `KILL QUERY`), dialect-aware `EXPLAIN` (`F8` / `Alt+E`), `sqlglot` SQL formatting (`Alt+F`), and open/save `.sql` scripts.
- SSL mode and optional SSH tunnel (`asyncssh[bcrypt]`) configuration for PostgreSQL and MySQL connections, with passwords and SSH passphrases stored only in the OS keyring (`keyring`).
- Connection profile storage in the platform config directory (`connections.json`, mode `0600`), workspace session restoration including pane sizes (`workspace.json`), and per-connection SQL history (`history.json`).
- SQL syntax highlighting via `tree-sitter` and `tree-sitter-sql`, plus `sqlglot`-backed schema-aware autocomplete (multi-line clauses, comment/string suppression, CTEs, derived subqueries, and FK `JOIN ... ON` predicates).
- Keyboard-driven focus cycling (`F6` / `Ctrl+G`) and resizable sidebar width / query editor split (mouse drag or `Alt+Left`/`Alt+Right`, `Ctrl+Up`/`Ctrl+Down`).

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
| `a` / `m` (sidebar) | Open object action menu (DDL, generators, DB actions) |
| `e` / `d` / `Delete` (sidebar) | Edit / disconnect / delete highlighted connection or DB |
| `Ctrl+K` / `/` (sidebar) | Open table/view quick-jump dialog |
| `Ctrl+T` | Open new SQL query tab |
| `Ctrl+W` | Close active workspace tab |
| `Ctrl+B` | Toggle schema sidebar |
| `Alt+Left` / `Alt+Right` | Narrow / widen schema sidebar |
| `Ctrl+Up` / `Ctrl+Down` | Shrink / grow SQL editor split in query tab |
| `F6` / `Ctrl+G` | Cycle focus across sidebar, input/editor, and grid |
| `Ctrl+Left` / `Ctrl+Right` | Switch previous / next workspace tab |
| `Ctrl+PageUp` / `Ctrl+PageDown` | Switch previous / next workspace tab |
| `Alt+1` .. `Alt+9` | Jump to workspace tab 1..9 |
| `F5` / `Ctrl+R` | Execute selected SQL (or full editor) in query tab |
| `F9` / `Alt+Enter` | Execute SQL statement at cursor |
| `F8` / `Alt+E` | Run dialect-aware `EXPLAIN` on statement at cursor |
| `Alt+F` | Format selection or full SQL editor via `sqlglot` |
| `Alt+C` | Cancel running query in active query tab |
| `Alt+D` | Switch database in active PostgreSQL query tab |
| `Ctrl+O` / `Ctrl+S` | Open / save `.sql` file in active query tab |
| `[` / `]` (query grid) | Switch previous / next result set |
| `Tab` / `Ctrl+Space` | Open or cycle SQL autocomplete (`Shift+Tab` / `Up`/`Down` move, `Enter` accept, `Esc` close) |
| `Alt+Up` / `Alt+Down` | Navigate persisted query history |
| `Alt+H` | Open filterable query history dialog |
| `/` | Focus `WHERE` filter input (`Enter` / `F5` / `Ctrl+R` apply & return to grid, `Ctrl+L` clear, `Escape` grid) |
| `c` | Clear active `WHERE` filter from table grid |
| `s` | Cycle sort (`ASC` / `DESC` / none) on active table column |
| `[` / `]` (table tab) | Previous / next page in table tab |
| `p` | Cycle page size (`50` / `100` / `250` / `500`) |
| `r` | Reload table data and metadata |
| `i` / `Ctrl+D` | Insert new row / duplicate selected row with SQL preview |
| `e` / `Enter` on cell | Stage inline cell edit (tables with primary key) |
| `d` | Toggle staged delete on selected row |
| `Ctrl+S` / `u` (table tab) | Commit staged changes atomically / revert staged changes |
| `g` | Follow foreign key to filtered target table tab |
| `v` / `y` | View full cell value / copy cell to clipboard |
| `x` | Export rows/results to CSV, JSON, or SQL `INSERT INTO` |
| `1` .. `5` | Switch table sub-tabs (`Data`, `Columns`, `Indexes`, `Foreign Keys`, `DDL`) |
| `Ctrl+Q` | Quit and close active connections |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and contribution guidelines. Engineering and UI template rules live in [AGENTS.md](AGENTS.md).

## License

GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE).
