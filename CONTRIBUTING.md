# Contributing

Thanks for contributing to CarinaSQL. Changes are licensed under **GNU GPLv3 or later (`GPL-3.0-or-later`)**, so opening a pull request means you agree to license your changes under the same license.

## Local Setup

Requires Python 3.10+ (developed on Python 3.14).

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,postgres,mysql]"
```

Run with the sample SQLite database:

```bash
.venv/bin/carinasql --demo
```

Run tests and checks:

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/python scripts/lint_conventions.py
.venv/bin/pytest -v
```

## Practical Guidelines

CarinaSQL values code that is easy to read and maintain over cleverness or strict formality. See [AGENTS.md](AGENTS.md) for conventions and [ARCHITECTURE.md](ARCHITECTURE.md) for cross-cutting lifecycles and invariants.

- Solve the real problem directly. Skip hypothetical edge cases that do not happen in real-world use, extra config flags, and unnecessary abstractions.
- Reuse existing helpers (`src/carinasql/db/base.py`, `src/carinasql/sql_utils.py`, `BaseModal`, `src/carinasql/ui/app.tcss`).
- Write code, comments, docs, and commit messages in English. Keep commits focused using Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`).
- Add a focused test when fixing a real bug or adding non-trivial logic. If you change UI/TCSS, glance at the result in a terminal or via `export_screenshot()`.

## Using AI Tools

AI-assisted pull requests are welcome. Point your tool at [AGENTS.md](AGENTS.md) and review the diff before submitting:

- Make sure every line belongs to the task and is code you are comfortable maintaining.
- Clean out unused imports, dead code, decorative emoji, and unrelated formatting changes.
- Run `.venv/bin/ruff check src tests scripts`, `.venv/bin/python scripts/lint_conventions.py`, and `.venv/bin/pytest -v` and mention anything you could not test locally (for example, a live PostgreSQL or MySQL server).
