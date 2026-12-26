"""Unit tests for scripts/release.py helpers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RELEASE_SCRIPT = REPO_ROOT / "scripts" / "release.py"


def _load_release():
    spec = importlib.util.spec_from_file_location("release", RELEASE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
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
    assert "THIRD_PARTY_LICENSES.txt" in content
    assert "@PKGVER@" not in content
    assert "@SHA256@" not in content

    with pytest.raises(ValueError, match="ZeroVer"):
        release.render_pkgbuild("1.0.0", digest, tmpl, out)
    with pytest.raises(ValueError, match="Invalid SHA256"):
        release.render_pkgbuild("0.1.0", "not-a-sha", tmpl, out)


def test_is_gpl3_compatible() -> None:
    assert release.is_gpl3_compatible("MIT")
    assert release.is_gpl3_compatible("Apache-2.0 OR BSD-3-Clause")
    assert release.is_gpl3_compatible("EPL-2.0 OR GPL-2.0-or-later")
    assert release.is_gpl3_compatible("(EPL-2.0 OR GPL-2.0-or-later) AND MIT")
    assert release.is_gpl3_compatible("LGPL-3.0-only")
    assert release.is_gpl3_compatible("MIT WITH LLVM-exception")

    assert not release.is_gpl3_compatible("")
    assert not release.is_gpl3_compatible("UNKNOWN")
    assert not release.is_gpl3_compatible("GPL-2.0-only")
    assert not release.is_gpl3_compatible("EPL-2.0")
    assert not release.is_gpl3_compatible("Proprietary")
    assert not release.is_gpl3_compatible("MIT AND GPL-2.0-only")
    assert not release.is_gpl3_compatible("(MIT")
    assert not release.is_gpl3_compatible("MIT OR")
    assert not release.is_gpl3_compatible("GPL-2.0-only WITH unknown-exc")


class _FakeMetadata:
    def __init__(self, data: dict[str, str], classifiers: list[str] | None = None) -> None:
        self._data = data
        self._classifiers = classifiers or []

    def get(self, key: str, default: str | None = None) -> str | None:
        return self._data.get(key, default)

    def get_all(self, key: str) -> list[str] | None:
        if key == "Classifier":
            return self._classifiers or None
        return None


class _FakeDist:
    def __init__(
        self,
        name: str,
        version: str,
        metadata: _FakeMetadata,
        *,
        requires: list[str] | None = None,
    ) -> None:
        self.metadata = _FakeMetadata(
            {"Name": name, **metadata._data},
            metadata._classifiers,
        )
        self.version = version
        self.requires = requires
        self.files = []

    def locate_file(self, path: object) -> Path:
        return Path(str(path))


def test_detect_distribution_license() -> None:
    expr_dist = _FakeDist("pkg-a", "1.0", _FakeMetadata({"License-Expression": "MIT OR BSD-2-Clause"}))
    assert release._detect_distribution_license(expr_dist) == "MIT OR BSD-2-Clause"

    cls_dist = _FakeDist(
        "pkg-b",
        "1.0",
        _FakeMetadata({}, ["License :: OSI Approved :: MIT License"]),
    )
    assert release._detect_distribution_license(cls_dist) == "MIT"

    pyi_dist = _FakeDist(
        "pyinstaller",
        "6.22.3",
        _FakeMetadata(
            {
                "License": (
                    "GPLv2-or-later with a special exception which allows to use "
                    "PyInstaller to build and distribute non-free programs (including commercial ones)"
                )
            },
            ["License :: OSI Approved :: GNU General Public License v2 (GPLv2)"],
        ),
    )
    assert release._detect_distribution_license(pyi_dist) == "GPL-2.0-or-later"
    assert release.is_gpl3_compatible(release._detect_distribution_license(pyi_dist))

    multiline_dist = _FakeDist(
        "pkg-multi",
        "1.0",
        _FakeMetadata(
            {"License": "Copyright (c) 2026 Author\nAll rights reserved."},
            ["License :: OSI Approved :: MIT License"],
        ),
    )
    assert release._detect_distribution_license(multiline_dist) == "MIT"

    gpl2_only_dist = _FakeDist(
        "pkg-gpl2",
        "1.0",
        _FakeMetadata({}, ["License :: OSI Approved :: GNU General Public License v2 (GPLv2)"]),
    )
    assert release._detect_distribution_license(gpl2_only_dist) == "GPL-2.0-only"
    assert not release.is_gpl3_compatible(release._detect_distribution_license(gpl2_only_dist))

    bad_dist = _FakeDist("pkg-c", "1.0", _FakeMetadata({"License": "UNKNOWN"}))
    assert release._detect_distribution_license(bad_dist) == "UNKNOWN"


def test_audit_licenses_repo_and_incompatible_failure() -> None:
    infos = release.audit_licenses(REPO_ROOT, extras=["postgres", "mysql"])
    names = {info.name.lower() for info in infos}
    assert "textual" in names
    assert "asyncssh" in names
    assert "psycopg" in names
    assert "pymysql" in names

    bad_dist = _FakeDist("badpkg", "9.9.9", _FakeMetadata({"License-Expression": "GPL-2.0-only"}))
    with (
        patch.object(release, "resolve_runtime_distributions", return_value=[bad_dist]),
        pytest.raises(ValueError, match="badpkg==9.9.9"),
    ):
        release.audit_licenses(REPO_ROOT)


def test_generate_notices_and_manifest(tmp_path: Path) -> None:
    notices_path = tmp_path / "THIRD_PARTY_LICENSES.txt"
    manifest_path = tmp_path / "manifest.txt"
    infos = release.generate_notices(
        REPO_ROOT,
        "0.1.0",
        notices_path,
        manifest_path=manifest_path,
        extras=["postgres", "mysql"],
    )
    assert len(infos) > 0

    notices = notices_path.read_text(encoding="utf-8")
    assert "CarinaSQL 0.1.0" in notices
    assert "Corresponding Source (GPLv3 Section 6)" in notices
    assert "carinasql-0.1.0.tar.gz" in notices
    assert "CPython Runtime" in notices
    assert "PSF-2.0" in notices
    assert "asyncssh==" in notices
    assert "psycopg_binary.libs/" in notices
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in notices

    manifest = manifest_path.read_text(encoding="utf-8")
    assert "version=0.1.0" in manifest
    assert "license=GPL-3.0-or-later" in manifest
    assert "[packages]" in manifest
    assert "[native_libs]" in manifest
    assert "psycopg_binary.libs/" in manifest
