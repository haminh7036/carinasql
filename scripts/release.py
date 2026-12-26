#!/usr/bin/env python3
"""Release helpers for ZeroVer checks, notes extraction, AUR rendering, and binary smoke tests."""

from __future__ import annotations

import argparse
import ast
import fcntl
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

ZEROVER_RE = re.compile(r"^0\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PLACEHOLDER_RE = re.compile(r"@[A-Z0-9_]+@")
PYPROJECT_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"\s*$')
MD_REF_DEF_RE = re.compile(r"^\[[^\]]+\]:\s+")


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
        expected_out = f"CarinaSQL {expected_version}"
        if ver_proc.returncode != 0 or ver_proc.stdout.strip() != expected_out:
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

    return parser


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
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
