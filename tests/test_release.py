"""Unit tests for scripts/release.py helpers."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RELEASE_SCRIPT = REPO_ROOT / "scripts" / "release.py"


def _load_release():
    spec = importlib.util.spec_from_file_location("release", RELEASE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load_release()


def _write_version_files(root: Path, pyproject_ver: str, init_ver: str) -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "carinasql"\nversion = "{pyproject_ver}"\n',
        encoding="utf-8",
    )
    init_path = root / "src" / "carinasql" / "__init__.py"
    init_path.parent.mkdir(parents=True, exist_ok=True)
    init_path.write_text(f'__version__ = "{init_ver}"\n', encoding="utf-8")


def test_verify_version_zerover_and_tag_matching(tmp_path: Path) -> None:
    _write_version_files(tmp_path, "0.2.3", "0.2.3")
    assert release.verify_version(tmp_path) == "0.2.3"
    assert release.verify_version(tmp_path, tag="v0.2.3") == "0.2.3"

    with pytest.raises(ValueError, match="does not match project version"):
        release.verify_version(tmp_path, tag="v0.2.4")

    _write_version_files(tmp_path, "1.0.0", "1.0.0")
    with pytest.raises(ValueError, match="ZeroVer"):
        release.verify_version(tmp_path, tag="v1.0.0")

    _write_version_files(tmp_path, "0.2.0", "0.2.1")
    with pytest.raises(ValueError, match="Version mismatch"):
        release.verify_version(tmp_path)


def test_extract_notes(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n"
        "## [Unreleased]\n\n- Pending item.\n\n"
        "## [0.2.0] - 2026-12-26\n\n### Added\n\n- Feature A.\n\n"
        "## [0.1.0] - 2026-12-01\n\n- Initial.\n\n"
        "[Unreleased]: https://github.com/haminh7036/carinasql/compare/v0.2.0...HEAD\n"
        "[0.1.0]: https://github.com/haminh7036/carinasql/releases/tag/v0.1.0\n",
        encoding="utf-8",
    )
    assert release.extract_notes("0.2.0", changelog) == "### Added\n\n- Feature A."
    assert release.extract_notes("0.1.0", changelog) == "- Initial."
    assert release.extract_notes("0.9.9", changelog) == ""
    assert release.extract_notes("0.1.0", tmp_path / "MISSING.md") == ""


def test_render_pkgbuild(tmp_path: Path) -> None:
    tmpl = REPO_ROOT / "packaging" / "aur" / "PKGBUILD.tmpl"
    out = tmp_path / "PKGBUILD"
    digest = "a" * 64
    release.render_pkgbuild("0.1.0", digest, tmpl, out)
    content = out.read_text(encoding="utf-8")
    assert "pkgname=carinasql-bin" in content
    assert "pkgver=0.1.0" in content
    assert f"sha256sums=('{digest}')" in content
    assert "options=('!strip' '!debug')" in content
    assert "@PKGVER@" not in content
    assert "@SHA256@" not in content

    with pytest.raises(ValueError, match="ZeroVer"):
        release.render_pkgbuild("1.0.0", digest, tmpl, out)
    with pytest.raises(ValueError, match="Invalid SHA256"):
        release.render_pkgbuild("0.1.0", "not-a-sha", tmpl, out)
