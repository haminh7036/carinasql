# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Command-line entry point for CarinaSQL."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from carinasql import (
    APP_COPYRIGHT,
    APP_LICENSE_URL,
    APP_NAME,
    __version__,
)
from carinasql.config import ConnectionProfile, profile_from_target
from carinasql.db.demo import ensure_demo_db
from carinasql.ui.app import CarinaApp


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="carinasql",
        description=f"{APP_NAME} - Terminal SQL database client for SQLite, PostgreSQL, and MySQL.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="Optional SQLite file path or DB DSN (sqlite://, postgresql://, mysql://).",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Create and open a sample SQLite database.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=(
            f"{APP_NAME} {__version__}\n"
            f"{APP_COPYRIGHT}\n"
            f"License GPLv3+: GNU GPL version 3 or later <{APP_LICENSE_URL}>.\n"
            "This is free software; there is NO WARRANTY, to the extent permitted by law."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    initial_profile: ConnectionProfile | None = None
    if args.demo:
        demo_path = ensure_demo_db()
        initial_profile = ConnectionProfile(
            name="demo",
            dialect="sqlite",
            file_path=str(demo_path),
        )
    elif args.target:
        try:
            initial_profile = profile_from_target(args.target)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc

    app = CarinaApp(initial_profile=initial_profile, persist_initial=False)
    app.run()


if __name__ == "__main__":
    main()
