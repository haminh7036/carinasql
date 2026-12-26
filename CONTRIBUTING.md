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

## Releases (ZeroVer)

CarinaSQL uses **ZeroVer** (`0.<minor>.<patch>`): the major version always remains `0`. Git tags use the format `v0.<minor>.<patch>`.

The release workflow ([.github/workflows/release.yml](.github/workflows/release.yml)) runs only on `v*.*.*` tag pushes and manual `workflow_dispatch` (with `dry_run: true` by default). It does not run on `master` pushes or pull requests.

To cut a release:

1. Update `version` in `pyproject.toml` and `__version__` in `src/carinasql/__init__.py` to the same `0.<minor>.<patch>` value.
2. Add a `## [<version>] - YYYY-MM-DD` section to [CHANGELOG.md](CHANGELOG.md).
3. Run `.venv/bin/ruff check src tests scripts`, `.venv/bin/python scripts/lint_conventions.py`, and `.venv/bin/pytest -v`.
4. Commit the version bump, then tag and push:
   ```bash
   git tag v0.x.y
   git push origin master v0.x.y
   ```

The pipeline runs `verify` (ZeroVer/tag check, `ruff`, `lint_conventions.py`, `audit-licenses`, `pytest`), `build` (wheel, sdist, PyInstaller Linux `x86_64` tarball with `LICENSE` and `THIRD_PARTY_LICENSES.txt`, `.manifest.txt`, smoke test, `SHA256SUMS`), `validate-aur` (`PKGBUILD` + `.SRCINFO` + `makepkg` + `pacman -U` inside `archlinux:base-devel`), `publish-release` (GitHub Release with changelog notes and assets), and `publish-aur` (`carinasql-bin`).

### GitHub Secrets for AUR Publishing

- `AUR_SSH_PRIVATE_KEY`: unencrypted Ed25519 private key whose public key is added to the AUR account. If unset, `publish-aur` logs a message and skips without failing the GitHub Release.
- `AUR_USERNAME` (optional): git commit author name for AUR pushes (defaults to `minhha7036`).
- `AUR_EMAIL` (optional): git commit author email for AUR pushes (defaults to `minhha7036@gmail.com`).

Before publishing the first release, ensure the SSH key has permission to push to `ssh://aur@aur.archlinux.org/carinasql-bin.git`. AUR creates the package base on the first valid push containing `PKGBUILD` and `.SRCINFO`.
