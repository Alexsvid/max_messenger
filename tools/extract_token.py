#!/usr/bin/env python3
"""Extract the login token from a pymax session.db.

Usage:
    python tools/extract_token.py [path/to/session.db] [--mask]

The printed token is pasted into the MAX Messenger integration setup dialog
in Home Assistant. Stop the old MAX->MQTT bridge first: running two clients
on one MAX account makes them fight over the session.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "session",
        nargs="?",
        default="session.db",
        help="path to session.db (default: ./session.db)",
    )
    parser.add_argument(
        "--mask",
        action="store_true",
        help="only show the first/last 4 characters (sanity check)",
    )
    args = parser.parse_args()

    db_path = Path(args.session).expanduser()
    if not db_path.is_file():
        sys.exit(f"Session file not found: {db_path}")

    try:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT token FROM sessions ORDER BY rowid DESC LIMIT 5"
            ).fetchall()
    except sqlite3.Error as exc:
        sys.exit(f"Cannot read {db_path}: {exc}")

    tokens = [row[0] for row in rows if row[0]]
    if not tokens:
        sys.exit(f"No tokens found in {db_path} (table 'sessions' is empty).")

    token = tokens[0]
    if len(tokens) > 1:
        print(f"Note: {len(tokens)} tokens found, using the most recent one.")

    if args.mask:
        print(f"{token[:4]}…{token[-4:]} ({len(token)} chars)")
    else:
        print(token)


if __name__ == "__main__":
    main()
