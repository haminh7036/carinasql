<p align="center"><img src="assets/logo.svg" alt="CarinaSQL" width="560"></p>

# CarinaSQL

Terminal SQL database client for SQLite, PostgreSQL, and MySQL.

## Features

- Supported databases: SQLite (stdlib `sqlite3`), PostgreSQL (optional `psycopg`), MySQL/MariaDB (optional `pymysql`).
- Multi-tab workspace: open multiple table/view tabs and multiple SQL editor tabs simultaneously, each keeping independent filter, sort, pagination, editor text, history, and result state.
- Per-table sub-tabs: `Data`, `Columns`, `Indexes`, `Foreign Keys`, and `DDL`.
- Paginated table browsing with column-header sort toggle (`ASC` / `DESC` / none) and `WHERE` filter bar.
- Primary-key-guarded inline cell editing and row deletion with SQL preview confirmation dialogs.
- CSV export from table tabs and query result tabs.
- SQL syntax highlighting via `tree-sitter` and `tree-sitter-sql`.
- Connection profile storage in the platform config directory (`connections.json`, mode `0600`).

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
| `Ctrl+T` | Open new SQL query tab |
| `Ctrl+W` | Close active workspace tab |
| `Ctrl+B` | Toggle schema sidebar |
| `Ctrl+Left` / `Ctrl+Right` | Switch previous / next workspace tab |
| `Ctrl+PageUp` / `Ctrl+PageDown` | Switch previous / next workspace tab |
| `Alt+1` .. `Alt+9` | Jump to workspace tab 1..9 |
| `F5` / `Ctrl+R` | Execute selected SQL (or full editor) in query tab |
| `Alt+Up` / `Alt+Down` | Navigate in-tab query history |
| `Enter` on cell | Open inline cell editor (tables with primary key) |
| `Ctrl+Q` | Quit and close active connections |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and contribution guidelines. Engineering and UI template rules live in [AGENTS.md](AGENTS.md).

## License

GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE).
