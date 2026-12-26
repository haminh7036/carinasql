<p align="center"><img src="assets/logo.svg" alt="CarinaSQL" width="560"></p>

# CarinaSQL

Terminal SQL database client for SQLite, PostgreSQL, and MySQL.

<p align="center"><img src="assets/demo.gif" alt="CarinaSQL demo" width="880"></p>

## Features

- SQLite, PostgreSQL (with concurrent multi-database browsing), and MySQL/MariaDB support.
- Multi-tab workspace with table browsing (`Data`, `Columns`, `Indexes`, `Foreign Keys`, `DDL`) and SQL editor tabs.
- Staged inline cell editing, row insert/delete/duplicate, FK navigation, and sidebar DDL actions.
- Multi-statement SQL execution with cancellation, `EXPLAIN`, `sqlglot` formatting, and schema-aware autocomplete.
- CSV, JSON, and SQL `INSERT INTO` export.
- SSL, optional SSH tunneling, OS keyring secret storage, workspace persistence, and resizable panes.

See [FEATURES.md](FEATURES.md) for the full feature list.

## Installation

Arch Linux (AUR, prebuilt binary):

```bash
yay -S carinasql-bin
# or
paru -S carinasql-bin
```

Linux `x86_64` standalone binary (SQLite, PostgreSQL, MySQL, SSH, and `tree-sitter-sql` bundled): download `carinasql-<version>-linux-x86_64.tar.gz` and `SHA256SUMS` from [GitHub Releases](https://github.com/haminh7036/carinasql/releases), verify the checksum, and extract `carinasql` onto your `PATH`.

Install from GitHub with `pip` (SQLite included):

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
| `Ctrl+N` | New connection dialog |
| `Ctrl+T` / `Ctrl+W` | New SQL query tab / close active tab |
| `Ctrl+B` | Toggle schema sidebar |
| `F6` / `Ctrl+G` | Cycle focus across sidebar, editor/filter, and grid |
| `F5` / `Ctrl+R` | Execute SQL (selection or full editor) |
| `F9` / `Alt+Enter` | Execute statement at cursor |
| `Alt+C` | Cancel running query |
| `Tab` / `Ctrl+Space` | SQL autocomplete |
| `/` | Focus `WHERE` filter in table tab (`Ctrl+K` in sidebar for quick-jump) |
| `e` / `Enter`, `d`, `Ctrl+S` | Stage edit / delete and commit changes in table tab |
| `Ctrl+Q` | Quit |

See [KEYBINDINGS.md](KEYBINDINGS.md) for the full keybinding reference.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and contribution guidelines. Engineering and UI template rules live in [AGENTS.md](AGENTS.md).

## Acknowledgments

Thanks to the maintainers and contributors of Python and the open-source libraries that CarinaSQL is built on.

## License

GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE).
