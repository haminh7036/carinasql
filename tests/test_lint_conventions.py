from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "lint_conventions.py"


def _load_lint_conventions():
    spec = importlib.util.spec_from_file_location("lint_conventions", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lint_conventions = _load_lint_conventions()


def test_check_emoji_flags_decorative_and_allows_functional_glyphs(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    bad = lint_conventions.check_emoji(tmp_path, target, 'TITLE = "OK \U0001f680"\n')
    assert len(bad) == 1
    assert "no-emoji" in bad[0]

    good = lint_conventions.check_emoji(tmp_path, target, 'GLYPHS = "\u2026 \u25b2 \u25bc"\n')
    assert good == []


def test_check_python_ui_rules_flags_violations(tmp_path: Path) -> None:
    target = tmp_path / "ui.py"
    source = (
        'COLOR = "#1e1e2e"\n'
        'BTN = Button("OK", variant="primary")\n'
        'ERR = Button("Delete", variant="error")\n'
        "tabs = self.query_one(TabbedContent)\n"
    )
    issues = lint_conventions.check_python_ui_rules(tmp_path, target, source)
    assert any("no-hex-color" in item for item in issues)
    assert sum("no-button-variant" in item for item in issues) == 2
    assert any("bare-tabbed-content" in item for item in issues)


def test_check_python_ui_rules_allows_valid_patterns(tmp_path: Path) -> None:
    target = tmp_path / "ui.py"
    source = (
        'SELECTOR = "#workspace-tabs"\n'
        'BTN = Button("OK", classes="btn-primary")\n'
        'tabs = self.query_one("#workspace-tabs", TabbedContent)\n'
    )
    assert lint_conventions.check_python_ui_rules(tmp_path, target, source) == []


def test_check_markdown_links(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    doc = tmp_path / "DOC.md"
    text = (
        "[ok](README.md)\n"
        "[anchor](README.md#demo)\n"
        "[web](https://example.com)\n"
        "[missing](MISSING.md)\n"
    )
    issues = lint_conventions.check_markdown_links(tmp_path, doc, text)
    assert len(issues) == 1
    assert "broken-link" in issues[0]
    assert "MISSING.md" in issues[0]


def test_check_doc_paths_and_symbols(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "carinasql"
    pkg.mkdir(parents=True)
    (pkg / "alpha.py").write_text(
        "class Widget:\n"
        "    def __init__(self):\n"
        "        self._running = False\n"
        "    def run(self):\n"
        "        pass\n"
        "def helper():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (pkg / "beta.py").write_text("VALUE = 1\n", encoding="utf-8")

    arch = tmp_path / "ARCHITECTURE.md"
    arch_text = (
        "`src/carinasql/{alpha,beta}.py`\n"
        "`src/carinasql/{alpha,missing}.py`\n"
        "`src/carinasql/alpha.py::helper`\n"
        "`src/carinasql/alpha.py::Widget.run`\n"
        "`src/carinasql/alpha.py::Widget._running`\n"
        "`src/carinasql/alpha.py::gone_fn`\n"
        "`src/carinasql/alpha.py::Widget.missing_attr`\n"
    )
    issues = lint_conventions.check_doc_paths_and_symbols(tmp_path, arch, arch_text)
    assert any("stale-doc-path" in i and "missing.py" in i for i in issues)
    assert any("stale-doc-symbol" in i and "gone_fn" in i for i in issues)
    assert any("stale-doc-symbol" in i and "Widget.missing_attr" in i for i in issues)
    assert len(issues) == 3

    agents = tmp_path / "AGENTS.md"
    agents_text = (
        "## Architecture Map\n"
        "- `src/carinasql/alpha.py`: `helper()`, `run()`, `removed_fn()`.\n"
    )
    map_issues = lint_conventions.check_doc_paths_and_symbols(tmp_path, agents, agents_text)
    assert len(map_issues) == 1
    assert "removed_fn()" in map_issues[0]


def test_check_architecture_map_coverage(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "carinasql"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__main__.py").write_text("", encoding="utf-8")
    (pkg / "mapped.py").write_text("", encoding="utf-8")
    (pkg / "orphan.py").write_text("", encoding="utf-8")
    agents = tmp_path / "AGENTS.md"
    text = "## Architecture Map\n- `src/carinasql/mapped.py`: mapped.\n"

    issues = lint_conventions.check_architecture_map_coverage(tmp_path, agents, text)
    assert len(issues) == 1
    assert "unmapped-module" in issues[0]
    assert "src/carinasql/orphan.py" in issues[0]


def test_check_version_consistency(tmp_path: Path) -> None:
    assert lint_conventions.check_version_consistency(tmp_path) == []

    init_py = tmp_path / "src" / "carinasql" / "__init__.py"
    init_py.parent.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "carinasql"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    init_py.write_text('__version__ = "0.1.0"\n', encoding="utf-8")
    assert lint_conventions.check_version_consistency(tmp_path) == []

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "carinasql"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    init_py.write_text('__version__ = "1.0.0"\n', encoding="utf-8")
    bad_major = lint_conventions.check_version_consistency(tmp_path)
    assert any("zerover-policy" in item for item in bad_major)

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "carinasql"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    init_py.write_text('__version__ = "0.1.0"\n', encoding="utf-8")
    mismatch = lint_conventions.check_version_consistency(tmp_path)
    assert any("version-mismatch" in item for item in mismatch)


def test_check_spdx_headers(tmp_path: Path) -> None:
    target = tmp_path / "mod.py"
    missing = lint_conventions.check_spdx_headers(tmp_path, target, '"""Docstring."""\n')
    assert len(missing) == 1
    assert "missing-spdx-header" in missing[0]

    valid = lint_conventions.check_spdx_headers(
        tmp_path,
        target,
        "# Copyright (C) 2026 Minh Ha\n"
        "# SPDX-License-Identifier: GPL-3.0-or-later\n"
        '"""Docstring."""\n',
    )
    assert valid == []


def test_check_pyproject_license(tmp_path: Path) -> None:
    assert lint_conventions.check_pyproject_license(tmp_path) == []

    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\n'
        'name = "carinasql"\n'
        'license = "GPL-3.0-or-later"\n'
        'license-files = ["LICENSE"]\n'
        'classifiers = [\n'
        '    "Intended Audience :: Developers",\n'
        ']\n',
        encoding="utf-8",
    )
    assert lint_conventions.check_pyproject_license(tmp_path) == []

    pyproject.write_text(
        '[project]\n'
        'name = "carinasql"\n'
        'license = "GPL-3.0-or-later"\n'
        'classifiers = [\n'
        '    "License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)",\n'
        ']\n',
        encoding="utf-8",
    )
    issues = lint_conventions.check_pyproject_license(tmp_path)
    assert any("pyproject-license-files" in item for item in issues)
    assert any("pep639-license-classifier" in item for item in issues)


def test_lint_conventions_passes_on_repository_root() -> None:
    assert lint_conventions.main(REPO_ROOT) == 0
