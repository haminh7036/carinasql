#!/usr/bin/env python3
"""Release helpers for ZeroVer checks, notes extraction, AUR rendering, and binary smoke tests."""

from __future__ import annotations

import argparse
import ast
import fcntl
import importlib.metadata as importlib_metadata
import os
import platform
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ZEROVER_RE = re.compile(r"^0\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PLACEHOLDER_RE = re.compile(r"@[A-Z0-9_]+@")
PYPROJECT_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"\s*$')
MD_REF_DEF_RE = re.compile(r"^\[[^\]]+\]:\s+")
SPDX_TOKEN_RE = re.compile(r"\(|\)|[A-Za-z0-9.+-]+")
REPO_URL = "https://github.com/haminh7036/carinasql"

GPL3_COMPATIBLE_LICENSES = frozenset(
    {
        "MIT",
        "MIT-0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "BSD-2-Clause-Patent",
        "ISC",
        "Apache-2.0",
        "PSF-2.0",
        "0BSD",
        "Zlib",
        "CC0-1.0",
        "Unlicense",
        "BSL-1.0",
        "PostgreSQL",
        "HPND",
        "Python-2.0",
        "X11",
        "MPL-2.0",
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "GPL-2.0-or-later",
        "GPL-3.0-only",
        "GPL-3.0-or-later",
        "AGPL-3.0-only",
        "AGPL-3.0-or-later",
    }
)

CLASSIFIER_TO_SPDX: dict[str, str] = {
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: BSD License": "BSD-3-Clause",
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: zlib/libpng License": "Zlib",
    "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)": "LGPL-2.1-only",
    "License :: OSI Approved :: GNU Lesser General Public License v2 or later (LGPLv2+)": (
        "LGPL-2.1-or-later"
    ),
    "License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "License :: OSI Approved :: GNU Lesser General Public License v3 or later (LGPLv3+)": (
        "LGPL-3.0-or-later"
    ),
    "License :: OSI Approved :: GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "License :: OSI Approved :: GNU General Public License v2 or later (GPLv2+)": (
        "GPL-2.0-or-later"
    ),
    "License :: OSI Approved :: GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "License :: OSI Approved :: GNU General Public License v3 or later (GPLv3+)": (
        "GPL-3.0-or-later"
    ),
    "License :: OSI Approved :: GNU Affero General Public License v3": "AGPL-3.0-only",
    "License :: OSI Approved :: GNU Affero General Public License v3 or later (AGPLv3+)": (
        "AGPL-3.0-or-later"
    ),
    "License :: CC0 1.0 Universal (CC0 1.0) Public Domain Dedication": "CC0-1.0",
    "License :: OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
    "License :: OSI Approved :: Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    "License :: Other/Proprietary License": "Proprietary",
}

_LEGACY_LICENSE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^gplv2-or-later\b", re.IGNORECASE), "GPL-2.0-or-later"),
    (re.compile(r"^gpl-?2\.0-or-later\b", re.IGNORECASE), "GPL-2.0-or-later"),
    (re.compile(r"^gpl-?2\.0-only\b", re.IGNORECASE), "GPL-2.0-only"),
    (re.compile(r"^gpl-?3\.0-or-later\b", re.IGNORECASE), "GPL-3.0-or-later"),
    (re.compile(r"^gpl-?3\.0-only\b", re.IGNORECASE), "GPL-3.0-only"),
    (re.compile(r"^lgpl-?3\.0-or-later\b", re.IGNORECASE), "LGPL-3.0-or-later"),
    (re.compile(r"^lgpl-?3\.0-only\b", re.IGNORECASE), "LGPL-3.0-only"),
    (re.compile(r"^mit(?: license)?\b", re.IGNORECASE), "MIT"),
    (re.compile(r"^mit-0\b", re.IGNORECASE), "MIT-0"),
    (re.compile(r"^apache(?:[- ]software)?[- ]license(?:[- ]2\.0)?\b", re.IGNORECASE), "Apache-2.0"),
    (re.compile(r"^apache[- ]2\.0\b", re.IGNORECASE), "Apache-2.0"),
    (re.compile(r"^bsd[- ]3[- ]clause\b", re.IGNORECASE), "BSD-3-Clause"),
    (re.compile(r"^bsd[- ]2[- ]clause\b", re.IGNORECASE), "BSD-2-Clause"),
    (re.compile(r"^isc(?: license)?\b", re.IGNORECASE), "ISC"),
    (re.compile(r"^psf(?:[- ]2\.0)?\b", re.IGNORECASE), "PSF-2.0"),
    (re.compile(r"^python software foundation license\b", re.IGNORECASE), "PSF-2.0"),
)


@dataclass(slots=True)
class PackageLicenseInfo:
    name: str
    version: str
    license_expr: str
    homepage: str
    license_files: list[tuple[str, str]]
    native_libs: list[str]


def _normalize_pkg_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def is_gpl3_compatible(expr: str) -> bool:
    """Evaluate whether an SPDX license expression is compatible with GPL-3.0-or-later."""
    cleaned = expr.strip()
    if not cleaned:
        return False
    tokens = SPDX_TOKEN_RE.findall(cleaned)
    if not tokens or "".join(tokens) != re.sub(r"\s+", "", cleaned):
        return False
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def consume() -> str:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        return tok

    def parse_or() -> bool:
        val = parse_and()
        while (tok := peek()) is not None and tok.upper() == "OR":
            consume()
            right = parse_and()
            val = val or right
        return val

    def parse_and() -> bool:
        val = parse_atom()
        while (tok := peek()) is not None and tok.upper() == "AND":
            consume()
            right = parse_atom()
            val = val and right
        return val

    def parse_atom() -> bool:
        tok = peek()
        if tok is None:
            raise ValueError("unexpected end of expression")
        if tok == "(":
            consume()
            val = parse_or()
            if peek() != ")":
                raise ValueError("missing closing parenthesis")
            consume()
            return val
        if tok == ")" or tok.upper() in {"AND", "OR", "WITH"}:
            raise ValueError(f"unexpected token {tok!r}")
        base = consume()
        if (nxt := peek()) is not None and nxt.upper() == "WITH":
            consume()
            exc = peek()
            if exc is None or exc in {"(", ")"} or exc.upper() in {"AND", "OR", "WITH"}:
                raise ValueError("missing exception identifier after WITH")
            consume()
        return base in GPL3_COMPATIBLE_LICENSES

    try:
        result = parse_or()
        return result and pos == len(tokens)
    except ValueError:
        return False


def _detect_distribution_license(dist: importlib_metadata.Distribution) -> str:
    """Detect normalized SPDX license expression from installed distribution metadata."""
    expr = (dist.metadata.get("License-Expression") or "").strip()
    if expr and expr.upper() != "UNKNOWN":
        return expr

    legacy = (dist.metadata.get("License") or "").strip()
    if legacy and legacy.upper() != "UNKNOWN":
        first_line = legacy.splitlines()[0].strip()
        if first_line in GPL3_COMPATIBLE_LICENSES:
            return first_line
        for pattern, spdx in _LEGACY_LICENSE_PATTERNS:
            if pattern.match(first_line):
                return spdx

    classifiers = [
        c.strip()
        for c in (dist.metadata.get_all("Classifier") or [])
        if c.strip().startswith("License ::")
    ]
    if classifiers:
        mapped: list[str] = []
        for cls in classifiers:
            spdx = CLASSIFIER_TO_SPDX.get(cls, cls.split("::")[-1].strip())
            if spdx not in mapped:
                mapped.append(spdx)
        return " AND ".join(mapped)

    if legacy and legacy.upper() != "UNKNOWN" and len(legacy.splitlines()) == 1:
        return legacy.splitlines()[0].strip()
    return "UNKNOWN"


def _load_pyproject_data(path: Path) -> dict[str, object]:
    """Load pyproject.toml using tomllib on 3.11+ or a minimal fallback on 3.10."""
    text = path.read_text(encoding="utf-8")
    try:
        import tomllib  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        # Python 3.10 fallback for [project] version/dependencies and optional-dependencies.
        project: dict[str, object] = {}
        opt_deps: dict[str, list[str]] = {}
        section = ""
        active_list: list[str] | None = None
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip()
                active_list = None
                continue
            if active_list is not None:
                if "]" in line:
                    before = line.split("]", 1)[0]
                    for item in re.findall(r'"([^"]+)"', before):
                        active_list.append(item)
                    active_list = None
                else:
                    for item in re.findall(r'"([^"]+)"', line):
                        active_list.append(item)
                continue
            if section == "project":
                if match := PYPROJECT_VERSION_RE.match(line):
                    project["version"] = match.group(1)
                elif line.startswith("dependencies") and "[" in line:
                    items = re.findall(r'"([^"]+)"', line.split("[", 1)[1])
                    deps = list(items)
                    project["dependencies"] = deps
                    if "]" not in line:
                        active_list = deps
            elif section == "project.optional-dependencies" and "=" in line:
                key, rhs = (part.strip() for part in line.split("=", 1))
                if "[" in rhs:
                    items = re.findall(r'"([^"]+)"', rhs.split("[", 1)[1])
                    deps = list(items)
                    opt_deps[key] = deps
                    if "]" not in rhs:
                        active_list = deps
        if opt_deps:
            project["optional-dependencies"] = opt_deps
        return {"project": project}

    return tomllib.loads(text)


def _read_pyproject_requirements(pyproject_path: Path, extras: Sequence[str]) -> list[str]:
    """Read base and requested optional dependency strings from pyproject.toml."""
    data = _load_pyproject_data(pyproject_path)
    project = data.get("project", {})
    if not isinstance(project, dict):
        raise ValueError(f"Missing [project] table in {pyproject_path}")
    reqs: list[str] = list(project.get("dependencies", []) or [])
    opt_deps = project.get("optional-dependencies", {}) or {}
    if isinstance(opt_deps, dict):
        for extra in extras:
            if extra not in opt_deps:
                raise ValueError(f"Unknown optional-dependency extra {extra!r} in {pyproject_path}")
            reqs.extend(opt_deps[extra])
    return reqs


def _distribution_homepage(dist: importlib_metadata.Distribution) -> str:
    homepage = (dist.metadata.get("Home-page") or "").strip()
    if homepage and homepage.upper() != "UNKNOWN":
        return homepage
    urls = dist.metadata.get_all("Project-URL") or []
    preferred: dict[str, str] = {}
    first = ""
    for entry in urls:
        if "," not in entry:
            continue
        label, url = (part.strip() for part in entry.split(",", 1))
        if not first:
            first = url
        preferred[label.lower()] = url
    for key in ("homepage", "home", "repository", "source", "source code"):
        if key in preferred:
            return preferred[key]
    return first


def _collect_license_files(dist: importlib_metadata.Distribution) -> list[tuple[str, str]]:
    files: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    for entry in sorted(dist.files or [], key=lambda item: str(item)):
        rel = str(entry).replace("\\", "/")
        if ".dist-info/" not in rel:
            continue
        lower_name = Path(rel).name.lower()
        if not any(tok in lower_name for tok in ("license", "copying", "notice", "copyright")):
            continue
        if rel in seen_paths:
            continue
        seen_paths.add(rel)
        located = Path(dist.locate_file(entry))
        if located.is_file():
            content = located.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                files.append((rel, content))
    return files


def _collect_native_libs(dist: importlib_metadata.Distribution) -> list[str]:
    libs: list[str] = []
    for entry in sorted(dist.files or [], key=lambda item: str(item)):
        rel = str(entry).replace("\\", "/")
        if ".libs/" in rel and (rel.endswith(".so") or ".so." in Path(rel).name):
            libs.append(rel)
    return libs


def resolve_runtime_distributions(
    root: Path,
    extras: Sequence[str] = (),
    include_pkgs: Sequence[str] = (),
) -> list[importlib_metadata.Distribution]:
    """Resolve installed runtime dependencies from pyproject.toml plus explicit extra packages."""
    from packaging.requirements import Requirement

    clean_extras = [e.strip() for e in extras if e.strip()]
    root_reqs = _read_pyproject_requirements(root / "pyproject.toml", clean_extras)

    seen_extras: dict[str, set[str]] = {}
    distributions: dict[str, importlib_metadata.Distribution] = {}
    queue: deque[tuple[str, set[str]]] = deque()

    def enqueue(raw_req: str, active_extras: set[str]) -> None:
        req = Requirement(raw_req)
        if req.marker:
            envs = [{"extra": ""}, *({"extra": e} for e in active_extras)]
            if not any(req.marker.evaluate(env) for env in envs):
                return
        norm = _normalize_pkg_name(req.name)
        if norm == "carinasql":
            return
        queue.append((req.name, set(req.extras)))

    for raw in root_reqs:
        enqueue(raw, set(clean_extras))

    while queue:
        pkg_name, pkg_extras = queue.popleft()
        norm = _normalize_pkg_name(pkg_name)
        known = seen_extras.get(norm)
        if known is not None and pkg_extras.issubset(known):
            continue
        seen_extras.setdefault(norm, set()).update(pkg_extras)
        try:
            dist = importlib_metadata.distribution(pkg_name)
        except importlib_metadata.PackageNotFoundError as exc:
            raise ValueError(f"Required runtime package is not installed: {pkg_name}") from exc
        distributions[norm] = dist
        for raw_dep in dist.requires or []:
            enqueue(raw_dep, pkg_extras)

    for pkg_name in include_pkgs:
        cleaned = pkg_name.strip()
        if not cleaned:
            continue
        norm = _normalize_pkg_name(cleaned)
        if norm in distributions or norm == "carinasql":
            continue
        try:
            distributions[norm] = importlib_metadata.distribution(cleaned)
        except importlib_metadata.PackageNotFoundError as exc:
            raise ValueError(f"Requested package is not installed: {cleaned}") from exc

    return sorted(
        distributions.values(),
        key=lambda d: (d.metadata.get("Name") or "").lower(),
    )


def audit_licenses(
    root: Path,
    extras: Sequence[str] = (),
    include_pkgs: Sequence[str] = (),
) -> list[PackageLicenseInfo]:
    """Audit runtime dependency licenses for GPL-3.0-or-later compatibility."""
    infos: list[PackageLicenseInfo] = []
    incompatible: list[str] = []
    for dist in resolve_runtime_distributions(root, extras=extras, include_pkgs=include_pkgs):
        name = dist.metadata.get("Name") or ""
        license_expr = _detect_distribution_license(dist)
        info = PackageLicenseInfo(
            name=name,
            version=dist.version,
            license_expr=license_expr,
            homepage=_distribution_homepage(dist),
            license_files=_collect_license_files(dist),
            native_libs=_collect_native_libs(dist),
        )
        infos.append(info)
        if not is_gpl3_compatible(license_expr):
            incompatible.append(f"{name}=={dist.version}: {license_expr!r}")

    if incompatible:
        raise ValueError(
            "Incompatible or unknown dependency license(s) for GPL-3.0-or-later:\n"
            + "\n".join(f"  - {item}" for item in incompatible)
        )
    return infos


def generate_notices(
    root: Path,
    version: str,
    output_path: Path,
    *,
    manifest_path: Path | None = None,
    extras: Sequence[str] = (),
    include_pkgs: Sequence[str] = (),
) -> list[PackageLicenseInfo]:
    """Generate THIRD_PARTY_LICENSES.txt and optional dependency manifest after auditing."""
    infos = audit_licenses(root, extras=extras, include_pkgs=include_pkgs)
    py_ver = platform.python_version()
    arch = platform.machine()
    release_url = f"{REPO_URL}/releases/tag/v{version}"
    source_tarball = f"carinasql-{version}.tar.gz"

    lines: list[str] = [
        f"CarinaSQL {version} - Third-Party Licenses and Notices",
        "=" * 60,
        "",
        "CarinaSQL is licensed under GPL-3.0-or-later (see LICENSE).",
        "",
        "Corresponding Source (GPLv3 Section 6)",
        "-" * 38,
        f"Release page: {release_url}",
        f"CarinaSQL source archive: {source_tarball}",
        f"Source repository: {REPO_URL}",
        "Third-party Python packages and native libraries bundled in the standalone",
        "binary are listed below with their exact versions and upstream references.",
        "",
        "CPython Runtime",
        "-" * 15,
        f"CPython {py_ver} | PSF-2.0",
        "License: https://docs.python.org/3/license.html",
        "Source: https://www.python.org/downloads/source/",
        "",
        "Bundled Python Packages",
        "-" * 23,
    ]
    for info in infos:
        url_part = f" | {info.homepage}" if info.homepage else ""
        lines.append(f"{info.name}=={info.version} | {info.license_expr}{url_part}")

    native_entries: list[tuple[str, str]] = []
    for info in infos:
        for lib in info.native_libs:
            native_entries.append((f"{info.name}=={info.version}", lib))

    lines.extend(
        [
            "",
            "Bundled Native Shared Libraries",
            "-" * 31,
        ]
    )
    if native_entries:
        lines.append(
            "Corresponding sources for bundled native libraries are distributed via "
            "each wheel's source distribution and upstream project repositories:"
        )
        for pkg_ref, lib in native_entries:
            lines.append(f"{pkg_ref}: {lib}")
    else:
        lines.append("None detected in the audited environment.")

    lines.extend(
        [
            "",
            "Verbatim Third-Party License Texts",
            "=" * 34,
        ]
    )
    for info in infos:
        lines.extend(
            [
                "",
                f"## {info.name} {info.version} ({info.license_expr})",
            ]
        )
        if info.homepage:
            lines.append(f"URL: {info.homepage}")
        if not info.license_files:
            lines.append("(No license file found in .dist-info.)")
            continue
        for rel_path, content in info.license_files:
            lines.extend(
                [
                    "",
                    f"--- {rel_path} ---",
                    content,
                ]
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    if manifest_path is not None:
        manifest_lines: list[str] = [
            "product=CarinaSQL",
            f"version={version}",
            f"tag=v{version}",
            "license=GPL-3.0-or-later",
            f"repository={REPO_URL}",
            f"release_url={release_url}",
            f"corresponding_source={source_tarball}",
            f"python_version={py_ver}",
            f"architecture={arch}",
            "",
            "[packages]",
        ]
        for info in infos:
            manifest_lines.append(f"{info.name}=={info.version}  # {info.license_expr}")
        manifest_lines.extend(["", "[native_libs]"])
        for pkg_ref, lib in native_entries:
            manifest_lines.append(f"{pkg_ref}: {lib}")
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8", newline="\n")

    return infos


def read_pyproject_version(path: Path) -> str:
    """Read [project].version from pyproject.toml."""
    text = path.read_text(encoding="utf-8")
    try:
        import tomllib  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        # Python 3.10 fallback: scan only the [project] table.
        in_project = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_project = stripped == "[project]"
                continue
            if in_project:
                match = PYPROJECT_VERSION_RE.match(stripped)
                if match:
                    return match.group(1)
        raise ValueError(f"Missing [project].version in {path}") from None

    data = tomllib.loads(text)
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version:
        raise ValueError(f"Missing [project].version in {path}")
    return version


def read_init_version(path: Path) -> str:
    """Read __version__ literal from src/carinasql/__init__.py via AST."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "__version__"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    return node.value.value
    raise ValueError(f"Missing string literal __version__ in {path}")


def verify_version(root: Path, tag: str | None = None) -> str:
    """Verify pyproject.toml and __init__.py match, satisfy ZeroVer, and match optional tag."""
    pyproject_ver = read_pyproject_version(root / "pyproject.toml")
    init_ver = read_init_version(root / "src" / "carinasql" / "__init__.py")
    if pyproject_ver != init_ver:
        raise ValueError(
            f"Version mismatch: pyproject.toml has {pyproject_ver!r}, "
            f"src/carinasql/__init__.py has {init_ver!r}"
        )
    if not ZEROVER_RE.match(pyproject_ver):
        raise ValueError(
            f"Version {pyproject_ver!r} violates ZeroVer policy; expected 0.<minor>.<patch> "
            f"(major version must remain 0)."
        )
    if tag is not None:
        expected_tag = f"v{pyproject_ver}"
        if tag != expected_tag:
            raise ValueError(
                f"Git tag {tag!r} does not match project version {pyproject_ver!r} "
                f"(expected {expected_tag!r})."
            )
    return pyproject_ver


def extract_notes(version: str, changelog_path: Path) -> str:
    """Extract markdown notes for ## [<version>] from CHANGELOG.md, or '' if absent."""
    if not changelog_path.is_file():
        return ""
    header_re = re.compile(rf"^## \[{re.escape(version)}\](?:\s|$)")
    lines = changelog_path.read_text(encoding="utf-8").splitlines()
    collecting = False
    collected: list[str] = []
    for line in lines:
        if collecting:
            if line.startswith("## ") or MD_REF_DEF_RE.match(line):
                break
            collected.append(line)
        elif header_re.match(line):
            collecting = True
    return "\n".join(collected).strip()


def render_pkgbuild(
    version: str,
    sha256: str,
    template_path: Path,
    output_path: Path,
) -> None:
    """Render PKGBUILD from template after validating ZeroVer version and SHA256."""
    if not ZEROVER_RE.match(version):
        raise ValueError(
            f"Version {version!r} violates ZeroVer policy; expected 0.<minor>.<patch>."
        )
    normalized_sha = sha256.strip().lower()
    if not SHA256_RE.match(normalized_sha):
        raise ValueError(f"Invalid SHA256 digest: {sha256!r} (expected 64 lowercase hex chars).")
    rendered = (
        template_path.read_text(encoding="utf-8")
        .replace("@PKGVER@", version)
        .replace("@SHA256@", normalized_sha)
    )
    leftover = PLACEHOLDER_RE.findall(rendered)
    if leftover:
        raise ValueError(f"Unreplaced template placeholder(s): {', '.join(sorted(set(leftover)))}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered.replace("\r\n", "\n"), encoding="utf-8", newline="\n")


def _drain_pty(master_fd: int, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    chunks: list[bytes] = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            ready, _, _ = select.select([master_fd], [], [], min(0.1, remaining))
        except OSError:
            break
        if not ready:
            continue
        try:
            data = os.read(master_fd, 4096)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


def smoke_test_binary(binary: Path, expected_version: str) -> None:
    """Verify standalone binary CLI flags and interactive PTY boot/quit in an isolated env."""
    if not binary.is_file():
        raise ValueError(f"Binary not found: {binary}")
    resolved = binary.resolve()

    with tempfile.TemporaryDirectory(prefix="carina_smoke_") as raw_tmp:
        tmp = Path(raw_tmp)
        cfg_dir = tmp / "cfg"
        data_dir = tmp / "data"
        cfg_dir.mkdir()
        data_dir.mkdir()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp),
            "XDG_CONFIG_HOME": str(cfg_dir),
            "XDG_DATA_HOME": str(data_dir),
            "TERM": "xterm-256color",
        }

        ver_proc = subprocess.run(
            [str(resolved), "--version"],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        expected_header = f"CarinaSQL {expected_version}"
        ver_lines = ver_proc.stdout.splitlines()
        if (
            ver_proc.returncode != 0
            or not ver_lines
            or ver_lines[0].strip() != expected_header
            or "Copyright (C)" not in ver_proc.stdout
            or "GPL" not in ver_proc.stdout
            or "NO WARRANTY" not in ver_proc.stdout
        ):
            raise RuntimeError(
                f"--version check failed: rc={ver_proc.returncode} "
                f"stdout={ver_proc.stdout!r} stderr={ver_proc.stderr!r}"
            )

        help_proc = subprocess.run(
            [str(resolved), "--help"],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        if help_proc.returncode != 0 or "usage: carinasql" not in help_proc.stdout:
            raise RuntimeError(
                f"--help check failed: rc={help_proc.returncode} "
                f"stdout={help_proc.stdout!r} stderr={help_proc.stderr!r}"
            )

        bad_proc = subprocess.run(
            [str(resolved), "ftp://invalid"],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        if bad_proc.returncode != 2 or "Error:" not in bad_proc.stderr:
            raise RuntimeError(
                f"Invalid DSN check failed: rc={bad_proc.returncode} "
                f"stdout={bad_proc.stdout!r} stderr={bad_proc.stderr!r}"
            )

        master_fd, slave_fd = pty.openpty()
        proc: subprocess.Popen[bytes] | None = None
        try:
            fcntl.ioctl(
                slave_fd,
                termios.TIOCSWINSZ,
                struct.pack("HHHH", 36, 120, 0, 0),
            )
            proc = subprocess.Popen(
                [str(resolved), "--demo"],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=env,
                start_new_session=True,
            )
            os.close(slave_fd)
            slave_fd = -1

            _drain_pty(master_fd, 1.8)
            if proc.poll() is not None:
                raise RuntimeError(f"--demo exited early with code {proc.returncode}")

            # Send Ctrl+Q to quit cleanly.
            os.write(master_fd, b"\x11")
            deadline = time.monotonic() + 10.0
            while proc.poll() is None and time.monotonic() < deadline:
                _drain_pty(master_fd, 0.2)
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
                raise RuntimeError("--demo did not exit within 10s after Ctrl+Q")
            if proc.returncode != 0:
                raise RuntimeError(f"--demo exited with non-zero code {proc.returncode}")
        finally:
            if slave_fd >= 0:
                os.close(slave_fd)
            os.close(master_fd)
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        demo_db = data_dir / "carinasql" / "demo.db"
        if not demo_db.is_file():
            raise RuntimeError(f"--demo did not create expected sample database at {demo_db}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CarinaSQL release automation helpers.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify-version", help="Validate ZeroVer version and optional tag.")
    p_verify.add_argument("--tag", default=None, help="Git tag to match (e.g. v0.1.0).")
    p_verify.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)

    p_notes = sub.add_parser("extract-notes", help="Extract release notes from CHANGELOG.md.")
    p_notes.add_argument("version", help="Version without leading 'v' (e.g. 0.1.0).")
    p_notes.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    p_notes.add_argument("--output", type=Path, default=None)

    p_pkg = sub.add_parser("render-pkgbuild", help="Render AUR PKGBUILD from template.")
    p_pkg.add_argument("--version", required=True)
    p_pkg.add_argument("--sha256", required=True)
    p_pkg.add_argument("--template", type=Path, default=Path("packaging/aur/PKGBUILD.tmpl"))
    p_pkg.add_argument("--output", type=Path, default=Path("PKGBUILD"))

    p_smoke = sub.add_parser("smoke-test-binary", help="Smoke-test standalone binary.")
    p_smoke.add_argument("--binary", type=Path, required=True)
    p_smoke.add_argument("--expected-version", required=True)

    p_audit = sub.add_parser(
        "audit-licenses",
        help="Check runtime dependencies for GPL-3.0-or-later compatibility.",
    )
    p_audit.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    p_audit.add_argument("--extras", default="postgres,mysql", help="Comma-separated extras.")
    p_audit.add_argument(
        "--include-pkg",
        action="append",
        default=[],
        help="Extra installed package name to include without traversing its dependencies.",
    )

    p_notices = sub.add_parser(
        "generate-notices",
        help="Audit licenses and generate THIRD_PARTY_LICENSES.txt and optional manifest.",
    )
    p_notices.add_argument("--version", required=True)
    p_notices.add_argument("--output", type=Path, required=True)
    p_notices.add_argument("--manifest-output", type=Path, default=None)
    p_notices.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    p_notices.add_argument("--extras", default="postgres,mysql", help="Comma-separated extras.")
    p_notices.add_argument(
        "--include-pkg",
        action="append",
        default=[],
        help="Extra installed package name to include without traversing its dependencies.",
    )

    return parser


def _parse_extras(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "verify-version":
            version = verify_version(args.root.resolve(), tag=args.tag)
            print(version)
            return 0
        if args.command == "extract-notes":
            notes = extract_notes(args.version, args.changelog)
            if args.output is not None:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(
                    notes + ("\n" if notes else ""),
                    encoding="utf-8",
                    newline="\n",
                )
            elif notes:
                print(notes)
            return 0
        if args.command == "render-pkgbuild":
            render_pkgbuild(args.version, args.sha256, args.template, args.output)
            return 0
        if args.command == "smoke-test-binary":
            smoke_test_binary(args.binary, args.expected_version)
            return 0
        if args.command == "audit-licenses":
            infos = audit_licenses(
                args.root.resolve(),
                extras=_parse_extras(args.extras),
                include_pkgs=args.include_pkg,
            )
            print(f"Audited {len(infos)} dependencies: all compatible with GPL-3.0-or-later.")
            return 0
        if args.command == "generate-notices":
            infos = generate_notices(
                args.root.resolve(),
                args.version,
                args.output,
                manifest_path=args.manifest_output,
                extras=_parse_extras(args.extras),
                include_pkgs=args.include_pkg,
            )
            print(f"Generated notices for {len(infos)} dependencies at {args.output}.")
            return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
