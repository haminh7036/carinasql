#!/usr/bin/env python3
"""Check CarinaSQL-specific conventions that general Python linters do not cover."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")
HEX_COLOR_RE = re.compile(r"(?<![A-Za-z0-9_])#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?\b")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
FORBIDDEN_VARIANTS = frozenset({"primary", "error"})


def _fmt(root: Path, path: Path, line: int, rule: str, message: str) -> str:
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = path
    return f"{rel}:{line}: {rule}: {message}"


def check_emoji(root: Path, path: Path, text: str) -> list[str]:
    issues: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        match = EMOJI_RE.search(line)
        if match:
            code = f"U+{ord(match.group(0)):04X}"
            issues.append(
                _fmt(root, path, lineno, "no-emoji", f"decorative symbol {code} is not allowed")
            )
    return issues


def check_python_ui_rules(root: Path, path: Path, text: str) -> list[str]:
    tree = ast.parse(text, filename=str(path))
    issues: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            match = HEX_COLOR_RE.search(node.value)
            if match:
                issues.append(
                    _fmt(
                        root,
                        path,
                        node.lineno,
                        "no-hex-color",
                        f"hardcoded color {match.group(0)}; define tokens in app.tcss",
                    )
                )
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if (
                    kw.arg == "variant"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value in FORBIDDEN_VARIANTS
                ):
                    issues.append(
                        _fmt(
                            root,
                            path,
                            node.lineno,
                            "no-button-variant",
                            f"variant={kw.value.value!r} is forbidden; use .btn-primary/.btn-danger",
                        )
                    )
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "query_one"
                and len(node.args) == 1
                and not node.keywords
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "TabbedContent"
            ):
                issues.append(
                    _fmt(
                        root,
                        path,
                        node.lineno,
                        "bare-tabbed-content",
                        "pass an explicit selector (e.g. '#workspace-tabs' or '.table-subtabs')",
                    )
                )

    issues.sort()
    return issues


def check_markdown_links(root: Path, path: Path, text: str) -> list[str]:
    issues: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for target in MD_LINK_RE.findall(line):
            cleaned = target.strip()
            if not cleaned or cleaned.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel_target = cleaned.split("#", 1)[0]
            if not rel_target:
                continue
            if not (path.parent / rel_target).resolve().exists():
                issues.append(
                    _fmt(root, path, lineno, "broken-link", f"target does not exist: {cleaned}")
                )
    return issues


def main(root: Path | None = None) -> int:
    repo_root = (root or Path(__file__).resolve().parent.parent).resolve()
    issues: list[str] = []

    src_files = sorted((repo_root / "src").rglob("*.py"))
    test_files = sorted((repo_root / "tests").rglob("*.py"))
    md_files = sorted(repo_root.glob("*.md"))

    for path in src_files:
        text = path.read_text(encoding="utf-8")
        issues.extend(check_emoji(repo_root, path, text))
        issues.extend(check_python_ui_rules(repo_root, path, text))

    for path in test_files:
        issues.extend(check_emoji(repo_root, path, path.read_text(encoding="utf-8")))

    for path in md_files:
        text = path.read_text(encoding="utf-8")
        issues.extend(check_emoji(repo_root, path, text))
        issues.extend(check_markdown_links(repo_root, path, text))

    for issue in issues:
        print(issue, file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
