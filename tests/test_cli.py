"""Unit tests for the CarinaSQL CLI entry point."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from carinasql import APP_COPYRIGHT, APP_NAME, __version__
from carinasql.cli import build_parser, main


def test_build_parser_options() -> None:
    parser = build_parser()
    args = parser.parse_args(["--demo"])
    assert args.demo is True
    assert args.target is None

    args_target = parser.parse_args(["sqlite:///tmp/example.db"])
    assert args_target.demo is False
    assert args_target.target == "sqlite:///tmp/example.db"


def test_main_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines[0] == f"{APP_NAME} {__version__}"
    assert APP_COPYRIGHT in captured.out
    assert "GPL" in captured.out
    assert "NO WARRANTY" in captured.out


def test_main_demo_launches_app_without_persisting(tmp_path: Path) -> None:
    demo_file = tmp_path / "demo.db"
    fake_app = MagicMock()
    with (
        patch("carinasql.cli.ensure_demo_db", return_value=demo_file) as mock_demo,
        patch("carinasql.cli.CarinaApp", return_value=fake_app) as mock_app_cls,
    ):
        main(["--demo"])

    mock_demo.assert_called_once_with()
    kwargs = mock_app_cls.call_args.kwargs
    assert kwargs["persist_initial"] is False
    profile = kwargs["initial_profile"]
    assert profile is not None
    assert profile.dialect == "sqlite"
    assert profile.name == "demo"
    assert profile.file_path == str(demo_file)
    fake_app.run.assert_called_once_with()


def test_main_invalid_dsn_exits_with_code_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["ftp://bad-host/db"])
    assert exc.value.code == 2
    assert "Error:" in capsys.readouterr().err
