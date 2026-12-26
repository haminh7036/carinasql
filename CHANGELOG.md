# Changelog

All notable changes to CarinaSQL are recorded in this file.
This project follows ZeroVer (`0.<minor>.<patch>`): the major version remains `0`.

## [Unreleased]

## [0.1.1] - 2026-12-27

### Added

- Automated `GPL-3.0-or-later` dependency license compatibility audit (`scripts/release.py audit-licenses`) in the release workflow.
- Bundled `THIRD_PARTY_LICENSES.txt` (including Corresponding Source references, CPython runtime, bundled Python packages, native `.so` libraries, and verbatim license texts) in the standalone Linux `x86_64` tarball and AUR `carinasql-bin` package.
- Per-release dependency manifest (`carinasql-<version>-linux-x86_64.manifest.txt`) included in release assets and `SHA256SUMS`.
- `AboutModal` (`F1` and `About / License` button on the Welcome pane) and multi-line `--version` output displaying copyright, `GPL-3.0-or-later`, and warranty notices.
- Copyright and `SPDX-License-Identifier: GPL-3.0-or-later` headers across all Python modules in `src/carinasql/`, enforced by `scripts/lint_conventions.py` along with PEP 639 `pyproject.toml` checks.
- Terminal demo GIF, static PNG preview screenshot, and `Acknowledgments` section in `README.md`.

### Changed

- Updated `pyproject.toml` to declare PEP 639 `license-files = ["LICENSE"]` without the redundant `License ::` classifier.
- Raised build requirement to `hatchling>=1.27.0` for default Core Metadata 2.4 / PEP 639 support.
- Declared `packaging>=24` explicitly in `[project.optional-dependencies].dev` for `scripts/release.py`.

### Fixed

- Included hidden `.SRCINFO` file in the `aur-pkg` artifact upload in `.github/workflows/release.yml`.
- Added pauses after `Input.value` edits before submitting in modal Pilot tests.

## [0.1.0] - 2026-12-26

### Added

- CLI entry points `carinasql` and `csql` with `--demo` sample SQLite mode, `--version`, and direct file path or DSN startup (`sqlite://`, `postgresql://`, `mysql://`).
- Multi-engine terminal SQL client supporting SQLite, PostgreSQL (with concurrent multi-database browsing and `Alt+D` database switching), and MySQL/MariaDB.
- Multi-tab workspace with table browser (`Data`, `Columns`, `Indexes`, `Foreign Keys`, `DDL`) and SQL query tabs, workspace persistence, query history, Quick Jump (`Ctrl+K`), keyboard focus cycling (`F6` / `Ctrl+G`), and resizable panes.
- Paginated table browsing (`50` / `100` / `250` / `500` rows per page) with column sorting, `WHERE` filter autocomplete, full cell viewer (with JSON pretty-printing), and clipboard copy.
- Staged inline cell editing, row insert/delete/duplicate, primary-key SQL previews, foreign-key navigation (`g`), and sidebar DDL actions (`Create`/`Drop Database`, `Rename`/`Truncate`/`Drop Table`, `Drop View`).
- Multi-statement SQL execution with multiple result sets (`[` / `]`), run-statement-at-cursor (`F9`), query cancellation (`Alt+C`), `EXPLAIN` (`F8`), `sqlglot`-backed formatting (`Alt+F`), row-limit controls (`Alt+L`), and open/save `.sql` files (`Ctrl+O` / `Ctrl+S`).
- Manual transaction mode per query tab (`Auto:ON` / `Manual`) with isolated sessions, `Commit` / `Rollback`, confirmation prompts, and PostgreSQL aborted-transaction handling.
- SQL syntax highlighting (`tree-sitter-sql`) and schema-aware autocomplete powered by `sqlglot` with CTEs, derived subqueries, multi-schema isolation, comment/string suppression, and foreign-key `JOIN ... ON` suggestions.
- Extended schema object browsing (materialized views, functions, procedures, triggers, sequences) with read-only DDL viewer and active sessions/processlist inspection and cancel/terminate for PostgreSQL and MySQL.
- Visual `CREATE TABLE` and `ALTER TABLE` table designer modal with live dialect-aware DDL preview and confirmation.
- CSV batch import (`I`) with delimiter auto-detection, column mapping, preview, and rollback on failure; streaming `.sql` script execution (`Alt+X`) with progress reporting and cancellation.
- CSV, JSON, and SQL `INSERT` export (including full-table and streaming query exports) written with private file mode `0600`.
- Optional SSH tunneling (`asyncssh[bcrypt]`), SSL options, OS keyring credential storage, read-only connection mode, and environment badges (`[DEV]`, `[STG]`, `[PROD]`, `[RO]`).
- Tag-triggered GitHub Actions release pipeline with ZeroVer checks, standalone Linux `x86_64` binary bundling, Arch Linux `makepkg` validation, and `carinasql-bin` AUR publishing.

[Unreleased]: https://github.com/haminh7036/carinasql/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/haminh7036/carinasql/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/haminh7036/carinasql/releases/tag/v0.1.0
