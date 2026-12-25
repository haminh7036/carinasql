from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_repo.py"


def _load_check_repo():
    spec = importlib.util.spec_from_file_location("check_repo", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_repo = _load_check_repo()


def test_check_emoji_flags_decorative_and_allows_functional_glyphs(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    bad = check_repo.check_emoji(tmp_path, target, 'TITLE = "OK \U0001f680"\n')
    assert len(bad) == 1
    assert "no-emoji" in bad[0]

    good = check_repo.check_emoji(tmp_path, target, 'GLYPHS = "\u2026 \u25b2 \u25bc"\n')
    assert good == []


def test_check_python_ui_rules_flags_violations(tmp_path: Path) -> None:
    target = tmp_path / "ui.py"
    source = (
        'COLOR = "#1e1e2e"\n'
        'BTN = Button("OK", variant="primary")\n'
        'ERR = Button("Delete", variant="error")\n'
        "tabs = self.query_one(TabbedContent)\n"
    )
    issues = check_repo.check_python_ui_rules(tmp_path, target, source)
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
    assert check_repo.check_python_ui_rules(tmp_path, target, source) == []


def test_check_markdown_links(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    doc = tmp_path / "DOC.md"
    text = (
        "[ok](README.md)\n"
        "[anchor](README.md#demo)\n"
        "[web](https://example.com)\n"
        "[missing](MISSING.md)\n"
    )
    issues = check_repo.check_markdown_links(tmp_path, doc, text)
    assert len(issues) == 1
    assert "broken-link" in issues[0]
    assert "MISSING.md" in issues[0]


def test_check_repo_passes_on_repository_root() -> None:
    assert check_repo.main(REPO_ROOT) == 0
