# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building the standalone CarinaSQL Linux x86_64 binary."""

from __future__ import annotations

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

REPO_ROOT = Path(SPECPATH).resolve().parent.parent  # noqa: F821

datas = [
    (str(REPO_ROOT / "src" / "carinasql" / "ui" / "app.tcss"), "carinasql/ui"),
    *collect_data_files("textual"),
    *copy_metadata("keyring"),
    *copy_metadata("secretstorage"),
]
binaries = []
hiddenimports = [
    *collect_submodules("textual.widgets"),
    *collect_submodules("pymysql"),
    *collect_submodules("asyncssh"),
    *collect_submodules("keyring.backends"),
    *collect_submodules("secretstorage"),
    *collect_submodules("jeepney"),
    *collect_submodules("sqlglot.dialects"),
    *collect_submodules("rich._unicode_data"),
]

for pkg_name in (
    "tree_sitter",
    "tree_sitter_sql",
    "psycopg",
    "psycopg_binary",
    "cryptography",
    "bcrypt",
):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg_name)
    datas.extend(pkg_datas)
    binaries.extend(pkg_binaries)
    hiddenimports.extend(pkg_hidden)

a = Analysis(
    [str(REPO_ROOT / "src" / "carinasql" / "cli.py")],
    pathex=[str(REPO_ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

# Fail fast if critical runtime assets or drivers were omitted.
all_data_dests = {entry[0].replace("\\", "/") for entry in a.datas}
all_bin_names = {entry[0].replace("\\", "/") for entry in a.binaries}
all_pure_names = {entry[0] for entry in a.pure}
combined = all_data_dests | all_bin_names | all_pure_names

required_markers = {
    "carinasql/ui/app.tcss": lambda items: "carinasql/ui/app.tcss" in items,
    "psycopg_binary": lambda items: any("psycopg_binary" in name for name in items),
    "pymysql": lambda items: any(name == "pymysql" or name.startswith("pymysql.") for name in items),
    "asyncssh": lambda items: any(name == "asyncssh" or name.startswith("asyncssh.") for name in items),
    "bcrypt": lambda items: any("bcrypt" in name for name in items),
    "tree_sitter_sql": lambda items: any("tree_sitter_sql" in name for name in items),
}
missing = [label for label, check in required_markers.items() if not check(combined)]
if missing:
    raise RuntimeError(f"PyInstaller bundle is missing required components: {', '.join(missing)}")

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="carinasql",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
