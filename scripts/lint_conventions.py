#!/usr/bin/env python3
"""Check CarinaSQL-specific UI, style, and documentation conventions."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")
HEX_COLOR_RE = re.compile(r"(?<![A-Za-z0-9_])#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?\b")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
DOC_PATH_RE = re.compile(r"`(src/carinasql/[A-Za-z0-9_./{},-]+?)(?:::([A-Za-z_][A-Za-z0-9_.]*))?`")
BRACE_RE = re.compile(r"\{([^{}]+)\}")
ARCH_BULLET_RE = re.compile(r"^-\s+`(src/carinasql/[A-Za-z0-9_./-]+\.py)`:")
FUNC_TOKEN_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)\(\)`")
ZEROVER_RE = re.compile(r"^0\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
PYPROJECT_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"\s*$')
PYPROJECT_LICENSE_RE = re.compile(r'^license\s*=\s*"GPL-3\.0-or-later"\s*$')
PYPROJECT_LICENSE_FILES_RE = re.compile(r"^license-files\s*=\s*\[")
SPDX_HEADER_LINE = "# SPDX-License-Identifier: GPL-3.0-or-later"
FORBIDDEN_VARIANTS = frozenset({"primary", "error"})


def _fmt(root: Path, path: Path, line: int, rule: str, message: str) -> str:
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = path
    return f"{rel}:{line}: {rule}: {message}"


def _expand_brace_path(raw: str) -> list[str]:
    match = BRACE_RE.search(raw)
    if not match:
        return [raw]
    prefix = raw[: match.start()]
    suffix = raw[match.end() :]
    return [f"{prefix}{part.strip()}{suffix}" for part in match.group(1).split(",") if part.strip()]


def _extract_section(text: str, heading: str) -> tuple[int, list[str]]:
    lines = text.splitlines()
    target = f"## {heading}"
    for idx, line in enumerate(lines):
        if line.strip() == target:
            section_lines: list[str] = []
            for offset in range(idx + 1, len(lines)):
                if lines[offset].startswith("## "):
                    break
                section_lines.append(lines[offset])
            return idx + 2, section_lines
    return 1, []


def _assigned_target_names(node: ast.stmt) -> set[str]:
    names: set[str] = set()
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        names.add(node.target.id)
    return names


def _self_attr_name(target: ast.expr) -> str | None:
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
    ):
        return target.attr
    return None


def _module_symbols(
    path: Path,
    cache: dict[Path, tuple[set[str], dict[str, set[str]], set[str]]],
) -> tuple[set[str], dict[str, set[str]], set[str]]:
    cached = cache.get(path)
    if cached is not None:
        return cached
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    top_level: set[str] = set()
    class_members: dict[str, set[str]] = {}
    all_callables: set[str] = set()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            top_level.add(node.name)
        elif isinstance(node, ast.ClassDef):
            top_level.add(node.name)
            members: set[str] = set()
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    members.add(item.name)
                    for sub in ast.walk(item):
                        if isinstance(sub, ast.Assign):
                            for tgt in sub.targets:
                                attr = _self_attr_name(tgt)
                                if attr:
                                    members.add(attr)
                        elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                            attr = _self_attr_name(sub.target)
                            if attr:
                                members.add(attr)
                else:
                    members.update(_assigned_target_names(item))
            class_members[node.name] = members
        else:
            top_level.update(_assigned_target_names(node))

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_callables.add(node.name)

    result = (top_level, class_members, all_callables)
    cache[path] = result
    return result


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


def check_doc_paths_and_symbols(
    root: Path,
    path: Path,
    text: str,
    cache: dict[Path, tuple[set[str], dict[str, set[str]], set[str]]] | None = None,
) -> list[str]:
    symbol_cache = cache if cache is not None else {}
    issues: list[str] = []

    for lineno, line in enumerate(text.splitlines(), 1):
        for raw_path, symbol in DOC_PATH_RE.findall(line):
            expanded = _expand_brace_path(raw_path)
            for rel in expanded:
                target = root / rel
                if not target.exists():
                    issues.append(
                        _fmt(root, path, lineno, "stale-doc-path", f"path does not exist: {rel}")
                    )
                    continue
                if symbol and target.suffix == ".py":
                    top_level, class_members, _ = _module_symbols(target, symbol_cache)
                    if "." in symbol:
                        cls_name, member_name = symbol.split(".", 1)
                        if cls_name not in class_members or member_name not in class_members[
                            cls_name
                        ]:
                            issues.append(
                                _fmt(
                                    root,
                                    path,
                                    lineno,
                                    "stale-doc-symbol",
                                    f"symbol {symbol!r} not found in {rel}",
                                )
                            )
                    elif symbol not in top_level:
                        issues.append(
                            _fmt(
                                root,
                                path,
                                lineno,
                                "stale-doc-symbol",
                                f"symbol {symbol!r} not found in {rel}",
                            )
                        )

    if path.name == "AGENTS.md":
        start_line, section_lines = _extract_section(text, "Architecture Map")
        for offset, line in enumerate(section_lines):
            bullet = ARCH_BULLET_RE.match(line)
            if not bullet:
                continue
            rel = bullet.group(1)
            target = root / rel
            if not target.exists():
                continue
            _, _, all_callables = _module_symbols(target, symbol_cache)
            lineno = start_line + offset
            for fn_name in FUNC_TOKEN_RE.findall(line):
                if fn_name not in all_callables:
                    issues.append(
                        _fmt(
                            root,
                            path,
                            lineno,
                            "stale-doc-symbol",
                            f"callable '{fn_name}()' not found in {rel}",
                        )
                    )

    return issues


def check_architecture_map_coverage(root: Path, agents_path: Path, text: str) -> list[str]:
    pkg_root = root / "src" / "carinasql"
    if not pkg_root.exists():
        return []
    start_line, section_lines = _extract_section(text, "Architecture Map")
    mapped: set[str] = set()
    for line in section_lines:
        for raw_path, _ in DOC_PATH_RE.findall(line):
            for rel in _expand_brace_path(raw_path):
                mapped.add(rel)

    issues: list[str] = []
    for py_file in sorted(pkg_root.rglob("*.py")):
        if py_file.name in {"__init__.py", "__main__.py"}:
            continue
        rel = py_file.relative_to(root).as_posix()
        if rel not in mapped:
            issues.append(
                _fmt(
                    root,
                    agents_path,
                    start_line,
                    "unmapped-module",
                    f"module {rel} is missing from Architecture Map",
                )
            )
    return issues


def check_version_consistency(root: Path) -> list[str]:
    pyproject = root / "pyproject.toml"
    init_py = root / "src" / "carinasql" / "__init__.py"
    if not pyproject.is_file() or not init_py.is_file():
        return []

    issues: list[str] = []
    pyproject_ver: str | None = None
    in_project = False
    for line in pyproject.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
            continue
        if in_project:
            match = PYPROJECT_VERSION_RE.match(stripped)
            if match:
                pyproject_ver = match.group(1)
                break

    init_ver: str | None = None
    tree = ast.parse(init_py.read_text(encoding="utf-8"), filename=str(init_py))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "__version__"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    init_ver = node.value.value
                    break

    if pyproject_ver is None:
        issues.append(_fmt(root, pyproject, 1, "version-missing", "missing [project].version"))
    if init_ver is None:
        issues.append(_fmt(root, init_py, 1, "version-missing", "missing __version__ literal"))
    if pyproject_ver is not None and init_ver is not None and pyproject_ver != init_ver:
        issues.append(
            _fmt(
                root,
                init_py,
                1,
                "version-mismatch",
                f"__version__ ({init_ver!r}) does not match pyproject.toml ({pyproject_ver!r})",
            )
        )
    if pyproject_ver is not None and not ZEROVER_RE.match(pyproject_ver):
        issues.append(
            _fmt(
                root,
                pyproject,
                1,
                "zerover-policy",
                f"version {pyproject_ver!r} violates ZeroVer (expected 0.<minor>.<patch>)",
            )
        )
    return issues


def check_spdx_headers(root: Path, path: Path, text: str) -> list[str]:
    header_lines = [line.strip() for line in text.splitlines()[:5]]
    if SPDX_HEADER_LINE in header_lines:
        return []
    return [
        _fmt(
            root,
            path,
            1,
            "missing-spdx-header",
            f"missing '{SPDX_HEADER_LINE}' in first 5 lines",
        )
    ]


def check_pyproject_license(root: Path) -> list[str]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return []

    issues: list[str] = []
    has_license = False
    has_license_files = False
    license_classifier_lines: list[int] = []
    in_project = False
    in_classifiers = False

    for lineno, raw in enumerate(pyproject.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
            in_classifiers = False
            continue
        if not in_project:
            continue
        if PYPROJECT_LICENSE_RE.match(stripped):
            has_license = True
        elif PYPROJECT_LICENSE_FILES_RE.match(stripped):
            has_license_files = True
        elif stripped.startswith("classifiers") and "[" in stripped:
            in_classifiers = "]" not in stripped
            if '"License ::' in stripped or "'License ::" in stripped:
                license_classifier_lines.append(lineno)
        elif in_classifiers:
            if '"License ::' in stripped or "'License ::" in stripped:
                license_classifier_lines.append(lineno)
            if "]" in stripped:
                in_classifiers = False

    if not has_license:
        issues.append(
            _fmt(
                root,
                pyproject,
                1,
                "pyproject-license",
                'missing \'license = "GPL-3.0-or-later"\' in [project]',
            )
        )
    if not has_license_files:
        issues.append(
            _fmt(
                root,
                pyproject,
                1,
                "pyproject-license-files",
                "missing 'license-files' declaration in [project]",
            )
        )
    if has_license:
        for lineno in license_classifier_lines:
            issues.append(
                _fmt(
                    root,
                    pyproject,
                    lineno,
                    "pep639-license-classifier",
                    "remove 'License ::' classifier when using SPDX 'license' (PEP 639)",
                )
            )
    return issues


def main(root: Path | None = None) -> int:
    repo_root = (root or Path(__file__).resolve().parent.parent).resolve()
    symbol_cache: dict[Path, tuple[set[str], dict[str, set[str]], set[str]]] = {}
    issues: list[str] = []

    issues.extend(check_version_consistency(repo_root))
    issues.extend(check_pyproject_license(repo_root))

    src_files = sorted((repo_root / "src").rglob("*.py"))
    test_files = sorted((repo_root / "tests").rglob("*.py"))
    md_files = sorted(repo_root.glob("*.md"))

    for path in src_files:
        text = path.read_text(encoding="utf-8")
        issues.extend(check_emoji(repo_root, path, text))
        issues.extend(check_spdx_headers(repo_root, path, text))
        issues.extend(check_python_ui_rules(repo_root, path, text))

    for path in test_files:
        issues.extend(check_emoji(repo_root, path, path.read_text(encoding="utf-8")))

    for path in md_files:
        text = path.read_text(encoding="utf-8")
        issues.extend(check_emoji(repo_root, path, text))
        issues.extend(check_markdown_links(repo_root, path, text))
        issues.extend(check_doc_paths_and_symbols(repo_root, path, text, symbol_cache))
        if path.name == "AGENTS.md":
            issues.extend(check_architecture_map_coverage(repo_root, path, text))

    for issue in issues:
        print(issue, file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
