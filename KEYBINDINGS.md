# Keybindings

[Back to README](README.md)

## Global & Workspace

| Key | Action |
| --- | --- |
| `Ctrl+N` | Open new connection dialog |
| `Ctrl+T` | Open new SQL query tab |
| `Ctrl+W` | Close active workspace tab |
| `Ctrl+B` | Toggle schema sidebar |
| `Alt+Left` / `Alt+Right` | Narrow / widen schema sidebar |
| `Ctrl+Up` / `Ctrl+Down` | Shrink / grow SQL editor split in query tab |
| `F6` / `Ctrl+G` | Cycle focus across sidebar, input/editor, and grid |
| `Ctrl+Left` / `Ctrl+Right` | Switch previous / next workspace tab |
| `Ctrl+PageUp` / `Ctrl+PageDown` | Switch previous / next workspace tab |
| `Alt+1` .. `Alt+9` | Jump to workspace tab 1..9 |
| `F1` | Show about, copyright, and license dialog |
| `Ctrl+Q` | Quit and close active connections |

## Schema Sidebar

| Key | Action |
| --- | --- |
| `a` / `m` (sidebar) | Open object action menu (DDL, generators, DB actions) |
| `e` / `d` / `Delete` (sidebar) | Edit / disconnect / delete highlighted connection or DB |
| `Ctrl+K` / `/` (sidebar) | Open table/view quick-jump dialog |

## Active Sessions Modal

| Key | Action |
| --- | --- |
| `r` | Refresh active sessions / processlist |
| `c` | Cancel running query on selected session (with SQL confirmation) |
| `k` | Kill / terminate selected session (with SQL confirmation) |
| `v` | Open full query text in detail viewer |

## SQL Query Tab

| Key | Action |
| --- | --- |
| `F5` / `Ctrl+R` | Execute selected SQL (or full editor) in query tab |
| `F9` / `Alt+Enter` | Execute SQL statement at cursor |
| `F8` / `Alt+E` | Run dialect-aware `EXPLAIN` on statement at cursor |
| `Alt+F` | Format selection or full SQL editor via `sqlglot` |
| `Alt+C` | Cancel running query in active query tab |
| `Alt+L` | Cycle query row fetch limit (`1000` / `5000` / `10000` / unlimited) |
| `Alt+T` | Toggle auto-commit / manual transaction mode in active query tab |
| `Alt+M` | Commit open manual transaction in active query tab |
| `Alt+R` | Roll back open or aborted manual transaction in active query tab |
| `Alt+D` | Switch database in active PostgreSQL query tab |
| `Ctrl+O` / `Ctrl+S` | Open / save `.sql` file in active query tab |
| `Alt+X` | Stream and execute a `.sql` script file from disk |
| `[` / `]` (query grid) | Switch previous / next result set |
| `Tab` / `Ctrl+Space` | Open or cycle SQL autocomplete (`Shift+Tab` / `Up`/`Down` move, `Enter` accept, `Esc` close) |
| `Alt+Up` / `Alt+Down` | Navigate persisted query history |
| `Alt+H` | Open filterable query history dialog |

## Table Tab

| Key | Action |
| --- | --- |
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
| `I` | Import CSV file into the active table |
| `x` | Export rows/results to CSV, JSON, or SQL `INSERT INTO` |
| `1` .. `5` | Switch table sub-tabs (`Data`, `Columns`, `Indexes`, `Foreign Keys`, `DDL`) |
